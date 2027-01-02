"""Native admin deployment and rollback in an offline, throwaway filesystem tree."""
from pathlib import Path
import re
import subprocess

from compose import inventory
from compose_pair import LAB, SOURCE, repo, run, used
from pins import HEX, REFS, require, sha256
from transport import serve

BASE = LAB / "sysroot"
DEST = BASE / "ostree/repo"
REMOTE = "ming-pair"


def admin(action, *args):
    return run("ostree", "admin", action, "--sysroot=" + str(BASE), *args)


def enroll(folder, key):
    repo(folder, "remote", "add", "--gpg-import=" + str(key), "--set=gpg-verify=true",
         "--set=gpg-verify-summary=true", REMOTE, "http://127.0.0.1:38402")
    for option in ("gpg-verify-summary", "gpg-verify"):
        require(repo(folder, "config", "get", 'remote "' + REMOTE + '".' + option) == "true",
                "missing signed metadata policy")


def initialize(key):
    require(not BASE.exists(), "not a fresh disposable target")
    BASE.mkdir()
    run("ostree", "admin", "init-fs", BASE)
    repo(DEST, "config", "set", "sysroot.bootloader", "none")
    admin("os-init", "ming")
    enroll(DEST, key)


def pull(folder, side, tree, mode):
    ref = REFS[side]
    with serve(SOURCE, mode, tree["commit"]) as record:
        process = subprocess.run(["ostree", "--repo=" + str(folder), "pull", "--disable-static-deltas",
                                  "--network-retries=0", REMOTE, ref], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1100)
    if mode in ("wrong-key", "summary", "interrupt", "damage"):
        require(process.returncode != 0 and (mode == "wrong-key" or record.injected > 0),
                "negative control not exercised")
        if mode == "wrong-key":
            require(re.search(rb"(?i)gpg|signature|public key", process.stderr), "unrelated rejection")
        require(not (folder / "refs/remotes" / REMOTE / ref).exists(), "failed transfer published a ref")
        return dict(reason=mode, code=process.returncode, injected=record.injected)
    if process.returncode:
        raise RuntimeError("native pull failure: " + process.stderr.decode(errors="replace")[-400:])
    commit = repo(folder, "rev-parse", REMOTE + ":" + ref)
    require(commit == tree["commit"], "unexpected remote head")
    for key, value in tree["metadata"].items():
        require(repo(folder, "show", "--print-metadata-key=" + key, commit) == repr(value),
                "bound release metadata differs")
    if mode == "incremental":
        require(repo(folder, "rev-parse", commit + "^") == tree["parent"], "unexpected parent")
    repo(folder, "fsck", "--quiet")
    return record


def deployed(tree):
    return BASE / "ostree/deploy/ming/deploy" / (tree["commit"] + ".0")


def entries(expected):
    folder = BASE / "boot/loader/entries"
    require(folder.resolve() in [BASE / "boot/loader.0/entries", BASE / "boot/loader.1/entries"],
            "unsafe loader directory")
    rows = []
    for entry in folder.glob("*.conf"):
        require(entry.is_file() and not entry.is_symlink(), "invalid BLS file")
        data = entry.read_text()
        options, = re.findall(r"^options (.+)$", data, re.M)
        priority, = re.findall(r"^version ([0-9]+)$", data, re.M)
        link, = [arg[7:] for arg in options.split() if arg.startswith("ostree=")]
        require(re.fullmatch(r"/ostree/boot\.[01]/ming/" + HEX + "/[0-9]+", link)
                and sorted(options.split()) == sorted(["ostree=" + link, "ro", "root=LABEL=MING-QA"]),
                "unknown boot options")
        target = (BASE / link[1:]).resolve(strict=True)
        require(target.parent == BASE / "ostree/deploy/ming/deploy"
                and re.fullmatch(HEX + r"\.0", target.name), "invalid deployment path")
        tree, = [item for item in expected if deployed(item) == target]
        for key, stem in (("linux", "vmlinuz-"), ("initrd", "initramfs-")):
            raw, = re.findall("^" + key + r" (.+)$", data, re.M)
            require(re.fullmatch(r"/(?:boot/)?ostree/ming-" + link.split("/")[-2] + "/" +
                                 stem + r"[A-Za-z0-9+.\-]+", raw), "unexpected boot assets")
            file = BASE / "boot" / (raw[6:] if raw.startswith("/boot/") else raw[1:])
            require(file.resolve() == file and sha256(file) == tree[key], "unbound kernel or initrd")
        rows.append(dict(priority=int(priority), commit=tree["commit"], link=link))
    rows.sort(key=lambda row: -row["priority"])
    require([row["commit"] for row in rows] == [tree["commit"] for tree in expected]
            and len(set(row["priority"] for row in rows)) == len(rows), "wrong native default")
    return rows


def install(tree, previous=None):
    opts = ["--not-as-default"] if previous else []
    admin("deploy", "--retain", "--os=ming", "--karg=root=LABEL=MING-QA", "--karg=ro",
          *opts, tree["commit"])
    ordered = [previous, tree] if previous else [tree]
    rows = entries(ordered)
    checkout = deployed(tree)
    require(inventory(checkout / "usr") == tree["usr"], "usr content or filesystem metadata changed")
    if tree["opt"] is not None:
        require(inventory(checkout / "opt") == tree["opt"], "opt content or metadata changed")
    require((checkout / "etc/ming-version").read_text().strip() == tree["iso"]["version"],
            "wrong default version")
    settings = checkout / "etc/ming-tree-pilot"
    if previous:
        require(settings.read_bytes() == b"local setting\n", "missing merged config")
    else:
        with settings.open("xb") as stream:
            stream.write(b"local setting\n")
    return dict(entries=rows, repo_bytes=used(DEST), sysroot_bytes=used(BASE), verified_inventory=True,
                status=admin("status"))


def switch(previous, current):
    entries([previous, current])
    admin("set-default", "1")
    rows = entries([current, previous])
    require((deployed(current) / "etc/ming-tree-pilot").read_bytes() == b"local setting\n",
            "lost config after switch")
    return dict(entries=rows, status=admin("status"))
