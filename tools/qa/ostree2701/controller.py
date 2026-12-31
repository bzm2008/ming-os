"""Runs on the maintenance guest only. The test origin never has a non-loopback NIC."""
import contextlib
from dataclasses import asdict
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from ostree_deploy import REF, REMOTE, OfflineSysroot, Release, require, require_maintenance_guest, run

LAB = Path("/lab")
ROOT = Path("/target")
SOURCE = LAB / "archive"
TREE = LAB / "tree"
PORT = 38371


def event(key, **details):
    print("MING_EVENT " + json.dumps({"kind": key, **details}, separators=(",", ":")), flush=True)


def source(*args):
    return run("ostree", "--repo=" + str(SOURCE), *args)


def usage(path):
    return int(run("du", "-s", "-B1", path).split()[0])


def fixture():
    for name in ("usr/lib", "usr/etc", "usr/bin", "usr/sbin", "boot", "sysroot", "var",
                 "proc", "dev", "sys", "run", "tmp"):
        (TREE / name).mkdir(parents=True, exist_ok=True)
    for link, target in (("bin", "usr/bin"), ("sbin", "usr/sbin"), ("home", "var/home"),
                         ("ostree", "sysroot/ostree"), ("usr/bin/sh", "busybox")):
        (TREE / link).symlink_to(target)
    shutil.copy("/bin/busybox", TREE / "usr/bin/busybox")
    if (LAB / "grub-probe").is_file():
        shutil.copy(LAB / "grub-probe", TREE / "usr/lib/grub-probe")
    shutil.copy(LAB / "guest-init", TREE / "usr/sbin/init")
    (TREE / "usr/sbin/init").chmod(0o755)
    (TREE / "usr/etc/passwd").write_text("owner:x:1000:1000::/home/owner:/bin/sh\n")
    (TREE / "usr/etc/site").write_text("vendor-default\n")
    (TREE / "usr/lib/os-release").write_text('ID=ming-qa\nNAME="Ming QA"\nPRETTY_NAME="Ming QA"\n')
    (TREE / "usr/etc/os-release").symlink_to("../lib/os-release")
    directory = TREE / "usr/lib/modules" / (LAB / "kernel-release").read_text().strip()
    directory.mkdir(parents=True)
    shutil.copy(LAB / "kernel", directory / "vmlinuz")
    shutil.copy(LAB / "initrd", directory / "initramfs.img")
    (TREE / "usr/lib/shared.dat").write_bytes(hashlib.shake_256(b"unchanged").digest(4 * 1024**2))


def key(home, label):
    gpg = ("gpg", "--no-options", "--batch", "--homedir", home)
    run(*gpg, "--pinentry-mode", "loopback", "--passphrase", "", "--quick-generate-key",
        f"{label} <qa@example.invalid>", "ed25519", "sign", "1d")
    fingerprints = [line.split(":")[9] for line in run(*gpg, "--with-colons", "--list-keys").splitlines()
                    if line.startswith("fpr:")]
    require(len(fingerprints) == 1 and re.fullmatch("[A-F0-9]{40}", fingerprints[0]), "key identity")
    run(*gpg, "--output", LAB / (label + ".gpg"), "--export", fingerprints[0])
    return ["--gpg-homedir=" + str(home), "--gpg-sign=" + fingerprints[0]]


def publish(sequence, parent, signer, summary):
    (TREE / "usr/lib/ming-generation").write_text(str(sequence) + "\n")
    (TREE / "usr/etc/ming-policy").write_text(f"policy-{sequence}\n")
    (TREE / "usr/lib/delta.dat").write_bytes(hashlib.shake_256(str(sequence).encode()).digest(1024**2))
    opts = ["--parent=" + parent] if parent else []
    checksum = source("commit", "--branch=" + REF, "--subject=pilot-" + str(sequence),
                      "--tree=dir=" + str(TREE), "--add-metadata-string=ming.arch=amd64",
                      "--add-metadata-string=ming.ref=" + REF,
                      "--add-metadata-string=ming.sequence=" + str(sequence),
                      "--add-metadata-string=version=27.0." + str(sequence - 1), *opts, *signer)
    source("summary", "--update", *summary)
    return Release(checksum, parent, sequence)


class Server(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path.lstrip("/")
        file = SOURCE / path
        if not file.is_file() or not file.resolve().is_relative_to(SOURCE):
            self.send_error(404)
            return
        data = file.read_bytes()
        stats = self.server.stats
        mode = stats["mode"]
        if mode == "summary" and path == "summary.sig":
            data = data[:-4]
            stats["injected"] += 1
        large = path.endswith(".filez") and len(data) > 500000
        if mode == "corrupt" and large:
            data = data[:len(data)//2] + b"CORRUPTED"
            stats["injected"] += 1
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if mode in ("cut", "disconnect") and large:
            self.wfile.write(data[:4096])
            self.wfile.flush()
            stats["injected"] += 1
            if mode == "cut":
                os.sync()
                print("MING_CUT_READY", flush=True)
                time.sleep(60)
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.wfile.write(data)
        stats["body_bytes"] += len(data)
        if path.startswith("objects/"):
            stats["objects"].append(path)


@contextlib.contextmanager
def serve(mode):
    class Origin(http.server.HTTPServer):
        allow_reuse_address = True

    with Origin(("127.0.0.1", PORT), Server) as server:
        server.stats = dict(mode=mode, injected=0, body_bytes=0, objects=[])
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.stats
        finally:
            server.shutdown()
            worker.join(3)


def transfer(mode, stats):
    paths = stats["objects"]
    event(mode, objects=len(paths), body_bytes=stats["body_bytes"], object_paths=paths)


def deployment(sysroot, item):
    return (sysroot.root / item["link"][1:]).resolve(strict=True)


def prepare(*, separate_boot=False):
    run("ostree", "admin", "init-fs", ROOT)
    run("ostree", "--repo=" + str(ROOT / "ostree/repo"), "config", "set", "sysroot.bootloader", "none")
    sysroot = OfflineSysroot(ROOT)
    sysroot.admin("os-init", "ming")
    source("init", "--mode=archive")
    fixture()
    if separate_boot:
        (TREE / "usr/lib/ming-qa-split-boot").touch()
    with tempfile.TemporaryDirectory() as good, tempfile.TemporaryDirectory() as wrong:
        signing = key(good, "trusted")
        other = key(wrong, "untrusted")
        sysroot.command("remote", "add", "--gpg-import=/lab/trusted.gpg", "--set=gpg-verify=true",
                        "--set=gpg-verify-summary=true", REMOTE, f"http://127.0.0.1:{PORT}")
        a = publish(1, "", signing, signing)
        with serve("initial") as initial:
            entries = sysroot.stage(a, None)
        transfer("initial", initial)
        var = ROOT / "ostree/deploy/ming/var"
        home = var / "home/owner"
        home.mkdir(parents=True, mode=0o700)
        os.chown(home, 1000, 1000)
        (var / "lib/ming").mkdir(parents=True)
        (var / "lib/ming/oobe").write_text("done\n")
        (deployment(sysroot, entries[0]) / "etc/site").write_text("preserve-local\n")
        event("baseline", entries=entries, sysroot_bytes=usage(ROOT), repo_bytes=usage(sysroot.repo))
        # Trusted summary over a child signed by an unrelated key.
        bad = publish(2, a.checksum, other, signing)
        reject(sysroot, "wrong-key", bad, a, entries)
        # Ensure the valid commit cannot collide with the rejected one even within one second.
        (TREE / "usr/lib/reviewed").write_text("signed-release\n")
        if separate_boot:
            # Give B a distinct but valid initramfs to require a real boot
            # asset write, not just a tiny BLS update that may fit a tail block.
            module_dir, = (TREE / "usr/lib/modules").iterdir()
            with (module_dir / "initramfs.img").open("ab") as stream:
                stream.write(bytes(4096))
        b = publish(2, a.checksum, signing, signing)
        for home in (good, wrong):
            run("gpgconf", "--homedir", home, "--kill", "all")
    (LAB / "plan.json").write_text(json.dumps([asdict(a), asdict(b)]))
    event("pinned", a=asdict(a), b=asdict(b), status=sysroot.admin("status"))


def reject(sysroot, mode, target, current, entries):
    try:
        with serve(mode) as stats:
            sysroot.stage(target, current)
    except subprocess.CalledProcessError as exc:
        require("pull" in exc.cmd and (stats["injected"] or mode == "wrong-key"), "unrelated failure")
        require(sysroot.entries() == entries, "failed pull changed loader selection")
        event("rejected", mode=mode, exit=exc.returncode, injected=stats["injected"])
        return
    raise RuntimeError("accepted a negative control: " + mode)


def upgrade(stage):
    sysroot = OfflineSysroot(ROOT)
    a, b = [Release(**item) for item in json.loads((LAB / "plan.json").read_bytes())]
    entries = sysroot.entries()
    if stage == "promote":
        require([row["checksum"] for row in entries] == [a.checksum, b.checksum], "unexpected order")
        sysroot.admin("set-default", "1")
        entries = sysroot.entries()
        require([row["checksum"] for row in entries] == [b.checksum, a.checksum], "promotion failed")
        event("promoted", entries=entries, status=sysroot.admin("status"))
        return
    require([row["checksum"] for row in entries] == [a.checksum], "wrong original deployment")
    if stage == "cut":
        with serve("cut"):
            sysroot.stage(b, a)
        raise RuntimeError("power cut did not run")
    # Separate disposable repo copies preserve the incremental transfer measurement.
    for mode in ("summary", "disconnect", "corrupt"):
        with tempfile.TemporaryDirectory(dir="/lab") as temp:
            backup = Path(temp) / "repo"
            shutil.copytree(sysroot.repo, backup, symlinks=True)
            original = sysroot.repo
            try:
                sysroot.repo = backup
                reject(sysroot, mode, b, a, entries)
            finally:
                sysroot.repo = original
    with serve("incremental") as stats:
        entries = sysroot.stage(b, a)
    transfer("incremental", stats)
    # Independent full download of exactly B, not a comparison against an unrelated A.
    with tempfile.TemporaryDirectory(dir="/lab") as temp:
        cold = ("ostree", "--repo=" + temp)
        run(*cold, "init", "--mode=bare")
        run(*cold, "remote", "add", "--gpg-import=/lab/trusted.gpg", "--set=gpg-verify=true",
            "--set=gpg-verify-summary=true", REMOTE, f"http://127.0.0.1:{PORT}")
        with serve("fresh") as fresh:
            run(*cold, "pull", "--disable-static-deltas", REMOTE, REF)
        require(run(*cold, "rev-parse", REMOTE + ":" + REF) == b.checksum, "wrong cold reference")
        transfer("fresh", fresh)
    old, new = [deployment(sysroot, item) for item in entries]
    shared = [name for name in ("usr/lib/shared.dat", "usr/bin/busybox")
              if (old / name).samefile(new / name)]
    require(len(shared) == 2, "no hard-link reuse")
    require(not (old / "usr/lib/delta.dat").samefile(new / "usr/lib/delta.dat"), "unchanged fixture")
    require((new / "etc/site").read_text() == "preserve-local\n", "lost local override")
    event("updated", entries=entries, status=sysroot.admin("status"), shared=shared,
          sysroot_bytes=usage(ROOT), repo_bytes=usage(sysroot.repo))


if __name__ == "__main__":
    require_maintenance_guest(ROOT)
    require(Path.cwd() == LAB and sys.argv[1] in ("seed", "cut", "update", "promote"), "bad stage")
    if sys.argv[1] == "seed":
        prepare()
    else:
        upgrade(sys.argv[1])
