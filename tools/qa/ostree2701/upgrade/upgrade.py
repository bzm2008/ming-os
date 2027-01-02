"""Offline controller for the disposable upgrade. No execution on the runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import socket
import stat

from contract import FILES, HASH, ID, PIN, bls, require
from deploy import (A, B, BOOT, ENV, REPO, admin, attach_check, digest, event,
                    mount_slots, ostree, root_content, run, sign_and_check)
from identity import ACCOUNT, BUILD, COMPAT, CONFIG, OLD, PATCH, REF, STATUS, menu

SOURCE = Path("/patch")
VAR = B / "ostree/deploy/ming/var"
HOME = Path("/home")
ADDON = ENV.with_name("ming-tree-qa.cfg")


def used(path):
    return int(run("du", "-s", "-B1", path).split()[0])


def parent(fingerprint, good, objects):
    # Install A remains the real fallback. Its immutable payload is a reuse
    # seed only, not an independently bootable native deployment.
    old = Path("/old-programs")
    old.mkdir()
    for name in ("usr", "opt"):
        if (A / name).is_dir():
            (old / name).mkdir()
            run("mount", "--bind", A / name, old / name)
    commit = ostree("commit", "--branch=" + OLD, "--subject=Installed Ming C23 programs",
                    "--tree=dir=" + str(old), "--gpg-sign=" + fingerprint, "--gpg-homedir=" + good,
                    "--add-metadata-string=ming.ref=" + OLD, "--add-metadata-string=ming.iso=" + PIN[2],
                    "--add-metadata-string=ming.source=" + PIN[1])
    require(re.fullmatch(HASH, commit) and ostree("rev-parse", OLD) == commit, "bad old ref")
    require(ostree("show", "--print-metadata-key=ming.iso", commit) == repr(PIN[2]),
            "unbound parent payload")
    # Record the actual pre-upgrade bare objects. Keep the inode set in
    # memory only. A larger st_nlink after deploy alone would not prove reuse.
    for directory in (REPO / "objects").iterdir():
        if re.fullmatch("[a-f0-9]{2}", directory.name):
            for path in directory.glob("*.file"):
                st = path.lstat()
                if stat.S_ISREG(st.st_mode):
                    objects.add((st.st_dev, st.st_ino))
    require(len(objects) > 10000, "incomplete C23 seed")
    event("parent", commit=commit, ref=OLD, repository_bytes=used(REPO), seed_files=len(objects))
    return commit


def package_receipt(db):
    # Compare the complete name/version listing, not just the kernel.
    args = ("--admindir=" + str(db),)
    require(not run("dpkg", *args, "--audit"), "unfinished package database")
    packages = run("dpkg-query", *args, "-W")
    require(len(packages.splitlines()) > 500 and "ming-tea\t" in packages and "ming-music\t" in packages,
            "incomplete package inventory")
    return hashlib.sha256((packages + "\n").encode()).hexdigest()


def configure(root, ids, build, plan, migration, evidence):
    # The SHA-pinned ISO provides all vendor defaults and the matching, private
    # stateroot /var. Only this machine's identity and its approved account
    # records cross from A. Neither A's dpkg nor its system accounts cross.
    etc = root / "etc"
    run("cp", "-a", "--remove-destination", "/patch/etc/.", etc, timeout=180)
    run("cp", "-a", "--remove-destination", "/patch/var/.", VAR, timeout=240)
    for name in ("hostname", "hosts", "machine-id", "ming-update/slots.json"):
        src, dest = A / "etc" / name, etc / name
        require(src.resolve(strict=True) == src and src.is_file() and src.stat().st_uid == 0
                and dest.parent.resolve() == dest.parent and not dest.is_symlink(), "unsafe local identity")
        run("cp", "-a", "--remove-destination", src, dest)
    for name in ("ming-update/owner-pending.json", "ming-update/owner-claimed.json",
                 "systemd/system/multi-user.target.wants/ming-owner-setup.service",
                 "lightdm/lightdm.conf.d/99-ming-live.conf", "polkit-1/rules.d/47-ming-live.rules"):
        require(not os.path.lexists(etc / name), "unexpected enrollment or live state")
    migration["install_accounts"](etc, plan, etc / "ming-update/account-migration.json", build["build_id"])
    migration["check_login"](etc)
    attach_check(root, ids)
    require(digest(VAR / "lib/dpkg/status") == evidence["status"] and
            package_receipt(VAR / "lib/dpkg") == evidence["packages"], "package database drift")
    for name, value in evidence["files"].items():
        require(digest(root / name[1:]) == value, "program/config mismatch")
    with (etc / "ming-tree-evidence").open("x") as out:
        json.dump(evidence, out)


def compose(ids, args):
    require(set(B.iterdir()) <= {B / "lost+found"}, "nonempty B")
    free = os.statvfs(B)
    require(free.f_bavail * free.f_frsize > 7 * 1024**3, "slot too small")
    require(Path("/sys/block/vdc/serial").read_text().strip() == "MINGQA-PATCH"
            and run("blockdev", "--getro", "/dev/vdc") == "1"
            and run("blockdev", "--getsize64", "/dev/vdc") == args["size"]
            and 1024**3 <= int(args["size"]) < PATCH[3] and digest(Path("/dev/vdc")) == args["squash"],
            "wrong or writable payload")
    run("modprobe", "squashfs")
    run("mount", "-t", "squashfs", "-o", "ro,nodev,nosuid,noexec", "/dev/vdc", SOURCE)
    build = json.loads((SOURCE / "etc/ming-os-build.json").read_bytes())
    require(build["source_commit"] == PATCH[1] and build["version"] == "27.0.1"
            and build["build_id"] == args["build"] == BUILD and build["profile"] == "release-candidate"
            and build["architecture"] == "amd64" and build["release_eligible"] is True
            and build["xiahai_included"] is False, "unbound patch")
    require(not (HOME / ".ming-ota/ab-transaction.json").exists(), "live A/B transaction")
    account, compat = [SOURCE / "usr/local/sbin" / name for name in ("ming-slot-users", "ming-state-compat")]
    require(digest(account) == ACCOUNT and digest(compat) == COMPAT, "unreviewed migration policy")
    # Execute only these independently source-pinned helpers inside the
    # maintenance guest. Existing validator drops uid before inspecting HOME.
    run("install", "-m755", compat, "/usr/local/sbin/ming-state-compat")
    migration = runpy.run_path(str(account))
    plan = migration["preflight"](A / "etc", SOURCE / "etc", build)
    event("preflight", account_policy_sha256=ACCOUNT, validator_sha256=COMPAT)
    run("ostree", "admin", "init-fs", B)
    ostree("config", "set", "sysroot.bootloader", "none")
    admin("os-init", "ming")
    kernel, initrd = root_content(SOURCE, SOURCE / "boot", installed=False)
    require(kernel == args["kernel"], "kernel differs from ISO /live/vmlinuz")
    modules, = [item for item in (SOURCE / "usr/lib/modules").iterdir() if (item / "modules.dep").is_file()]
    files = {name: digest(SOURCE / name[1:]) for name in (*FILES, *CONFIG)}
    require(all(files[name] != digest(A / name[1:]) for name in FILES), "not a different system")
    packages = package_receipt(SOURCE / "var/lib/dpkg")
    require(packages == args["packages"], "inventory differs from build")
    status = digest(SOURCE / STATUS[1:])
    evidence = dict(files=files, status=status, packages=packages, kernel=modules.name,
                    source=PATCH[1], build_id=build["build_id"])
    # Default version files are in the signed tree and independently compared
    # with effective local settings. Never include credentials or machine IDs.
    for name in ("ming-version", "ming-os-build.json"):
        run("cp", "-a", SOURCE / "etc" / name, "/vendor-defaults/usr/etc")
    event("payload", **evidence)
    old_objects = set()
    commit = sign_and_check(pin=PATCH, ref=REF, prepare_parent=lambda key, home: parent(key, home, old_objects),
                            metadata={"version": "27.0.1", "ming.build": build["build_id"],
                                      "ming.squash": args["squash"], "ming.status": status,
                                      "ming.inventory": packages, "ming.kernel": kernel})
    event("deploy-start")
    admin("deploy", "--os=ming", "--retain", "--karg=root=UUID=" + ids["B"], "--karg=rw", "--karg=quiet", commit)
    entry, = (B / "boot/loader/entries").glob("*.conf")
    text = entry.read_text()
    link, linux, ramdisk = bls(text, ids["B"])
    root = (B / link[1:]).resolve(strict=True)
    require(root == B / "ostree/deploy/ming/deploy" / (commit + ".0"), "wrong deployment")
    require((digest(B / linux[1:]), digest(B / ramdisk[1:])) == (kernel, initrd), "wrong BLS pair")
    configure(root, ids, build, plan, migration, evidence)
    # Require real shared objects, not just a small diff reported by a tool.
    shared = set()
    for directory, folders, names in os.walk(root / "usr"):
        for name in names:
            st = (Path(directory) / name).lstat()
            inode = st.st_dev, st.st_ino
            if stat.S_ISREG(st.st_mode) and st.st_nlink > 1 and inode in old_objects:
                shared.add(inode)
    require(len(shared) > 10000, "insufficient hardlinked parent objects")
    ENV.parent.mkdir(exist_ok=True)
    with ADDON.open("x") as out:
        out.write(menu(ids, text))
    run("grub-script-check", ADDON)
    run("grub-editenv", ENV, "create")
    event("deployed", commit=commit, ref=REF, link=link, cfg_sha256=digest(ADDON), bls=text,
          repository_bytes=used(REPO), used_bytes=used(B), fsck=True, shared_usr_objects=len(shared))


def main():
    require(os.geteuid() == 0 and os.getpid() != 1 and socket.if_nameindex() == [(1, "lo")]
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingTreeInstalled"
            and Path("/sys/block/vdb/serial").read_text().strip() == "MINGQA-INSTALLED"
            and Path("/sys/block/vda/serial").read_text().strip() == "MINGQA-MAINT"
            and not Path("/dev/vdd").exists() and run("blockdev", "--getsize64", "/dev/vdb") == str(48*1024**3),
            "not the isolated maintenance VM")
    args = dict(x[5:].split("=", 1) for x in Path("/proc/cmdline").read_text().split() if x.startswith("ming."))
    mode, values = args["phase"], args["ids"].split(",")
    require(len(values) == len(set(values)) == 4 and all(re.fullmatch(ID, i) for i in values)
            and mode in ("seed", "trial", "return") and Path("/dev/vdc").exists() == (mode == "seed"),
            "bad input or media")
    ids = dict(zip(("A", "B", "boot", "home"), values))
    parts = mount_slots(ids)
    event("confirmed-volumes", mode=mode)
    if mode == "seed":
        run("mount", "-t", "ext4", "-o", "ro,noload,nosuid,nodev,noexec", parts[ids["home"]], HOME)
        compose(ids, args)
    else:
        require(run("grub-editenv", ENV, "list") == "qa_next=" and
                digest(BOOT / "grub/custom.cfg") == digest(ADDON) == args["addon"]
                and ostree("rev-parse", REF) == args["commit"], "stale selection")
    selection = "reject" if mode == "seed" else "trial"
    run("grub-editenv", ENV, "set", "qa_next=" + selection)
    require(run("grub-editenv", ENV, "list") == "qa_next=" + selection, "selection did not persist")
    event("armed", mode=mode, selection=selection)


if __name__ == "__main__":
    main()
