"""Only the maintenance guest can compose B from the read-only, freshly installed A."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile

from contract import FILES, HASH, ID, PIN, bls, menu, require, volumes

A = Path("/original")
B = Path("/target")
TREE = Path("/compose")
BOOT = Path("/shared")
REPO = B / "ostree/repo"
ENV = B / "boot/grub/grubenv"
REF = "ming/amd64/qa-installed"


def run(*args, timeout=120):
    return subprocess.check_output(args, timeout=timeout, universal_newlines=True, stdin=subprocess.DEVNULL).strip()


def digest(*paths):
    value = hashlib.sha256()
    for path in paths:
        with path.open("rb") as stream:
            for data in iter(lambda: stream.read(1048576), b""):
                value.update(data)
    return value.hexdigest()


def event(stage, **detail):
    print("MING_CTRL " + json.dumps(dict(stage=stage, **detail), separators=(",", ":")), flush=True)


def ostree(*args):
    return run("ostree", "--repo=" + str(REPO), *args, timeout=900)


def admin(action, *args):
    return run("ostree", "admin", action, "--sysroot=/target", *args, timeout=480)


def key(home, name):
    args = ("gpg", "--batch", "--no-options", "--homedir", home)
    run(*args, "--pinentry-mode", "loopback", "--passphrase", "", "--quick-generate-key",
        f"{name} <qa@example.invalid>", "ed25519", "sign", "1d")
    fingerprint, = [row.split(":")[9] for row in run(*args, "--with-colons", "--list-keys").splitlines()
                    if row.startswith("fpr:")]
    require(re.fullmatch("[A-F0-9]{40}", fingerprint), "bad ephemeral fingerprint")
    run(*args, "--output", home + "/keyring.gpg", "--export", fingerprint)
    return fingerprint


def sign_and_check(*, pin=PIN, ref=REF, prepare_parent=None, metadata=None):
    from gi.repository import GLib
    with tempfile.TemporaryDirectory() as good, tempfile.TemporaryDirectory() as wrong:
        fingerprint = key(good, "tree")
        key(wrong, "other")
        event("commit-start")
        parent_args = []
        if prepare_parent:
            parent = prepare_parent(fingerprint, good)
            require(re.fullmatch(HASH, parent), "bad parent")
            parent_args.append("--parent=" + parent)
        fields = {"ming.iso": pin[2], "ming.ref": ref, "ming.source": pin[1]}
        require(not fields.keys() & (metadata or {}).keys(), "overlapping signed identity")
        fields.update(metadata or {})
        commit = ostree("commit", "--branch=" + ref, "--subject=Installed Ming pilot",
                        "--tree=dir=/compose", "--tree=dir=/vendor-defaults", "--gpg-sign=" + fingerprint, "--gpg-homedir=" + good,
                        *parent_args, *("--add-metadata-string=" + k + "=" + v for k, v in fields.items()))
        if prepare_parent:
            require(ostree("rev-parse", commit + "^") == parent, "wrong parent")
        require(re.fullmatch(HASH, commit) and ostree("rev-parse", ref) == commit, "ref mismatch")
        obj = REPO / "objects" / commit[:2] / (commit[2:] + ".commit")
        require(digest(obj) == commit, "commit bytes mismatch")
        metadata = GLib.Variant.new_from_bytes(GLib.VariantType.new("a{sv}"),
                     GLib.Bytes.new(obj.with_suffix(".commitmeta").read_bytes()), False)
        sig, = metadata.unpack()["ostree.gpgsigs"]
        for home in (wrong, good):
            status = subprocess.run(["gpgv", "--keyring", home + "/keyring.gpg", "--status-fd=1", "-", obj],
                                    input=bytes(sig), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if home == wrong:
                require(status.returncode != 0 and b"NO_PUBKEY" in status.stdout, "wrong key control")
            else:
                require(status.returncode == 0 and re.findall(rb"VALIDSIG ([0-9A-F]+) ", status.stdout)
                        == [fingerprint.encode()], "bad fixture signature")
            run("gpgconf", "--homedir", home, "--kill", "all")
        for keyname, value in fields.items():
            require(ostree("show", "--print-metadata-key=" + keyname, commit) == repr(value), "identity")
        require("os-release" in ostree("ls", commit, "/usr/etc/os-release")
                and "ming-wm" in ostree("ls", commit, "/usr/bin/ming-wm"), "incomplete merged tree")
        event("signature", commit=commit, fingerprint=fingerprint, wrong_key_rejected=True)
        ostree("fsck", "--quiet")
        return commit


def root_content(source=A, boot=BOOT, *, installed=True):
    # The public tree has only system programs and a minimal vendor identity.
    # Local /etc, secrets, package state, accounts and personal files are excluded.
    for name in ("usr", "var", "dev", "proc", "run", "sys", "sysroot", "boot", "tmp",
                 "home", "root", "opt", "mnt", "media", "srv"):
        (TREE / name).mkdir()
    (TREE / "tmp").chmod(0o1777)
    (TREE / "root").chmod(0o700)
    (TREE / "ostree").symlink_to("sysroot/ostree")
    for name in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
        p = source / name
        if p.is_symlink():
            require(os.readlink(p).lstrip("/") == "usr/" + name, "not merged usr")
            (TREE / name).symlink_to("usr/" + name)
        else:
            require(not p.exists(), "unexpected root directory")
    for name in ("usr", "opt"):
        if (source / name).is_dir():
            run("mount", "--bind", source / name, TREE / name)
    require(not (TREE / "usr/etc").exists(), "existing vendor defaults")
    # /usr is a read-only bind of A. Layer only the vendor default
    # symlink into the commit, never modify A or import the owner's /etc.
    defaults = Path("/vendor-defaults")
    defaults.mkdir(mode=0o755)
    (defaults / "usr/etc").mkdir(parents=True)
    require((source / "usr/lib/os-release").is_file(), "missing OS identity")
    (defaults / "usr/etc/os-release").symlink_to("../lib/os-release")
    require(not (TREE / "etc").exists(), "local configuration in public root")
    modules, = [p for p in (source / "usr/lib/modules").iterdir() if (p / "modules.dep").is_file()]
    release = modules.name
    require(re.fullmatch(r"[0-9A-Za-z+.\-]+-amd64", release), "unexpected module release")
    path = Path("/usr/lib/modules") / release
    path.mkdir(exist_ok=True)
    run("mount", "--bind", modules, path)
    if (boot / ("config-" + release)).is_file():
        run("cp", boot / ("config-" + release), "/boot")
    kernel = boot / ("ming-slots/A/vmlinuz" if installed else "vmlinuz-" + release)
    require(kernel.is_file() and not kernel.is_symlink(), "invalid selected kernel")
    initrd = Path("/tmp/qa-initrd")
    run("mkinitramfs", "-o", initrd, release, timeout=220)
    require("usr/lib/ostree/ostree-prepare-root" in run("lsinitramfs", initrd).splitlines(), "missing hook")
    pair = digest(kernel, initrd)
    run("cp", kernel, TREE / f"boot/vmlinuz-{release}-{pair}")
    run("cp", initrd, TREE / f"boot/initramfs-{release}.img-{pair}")
    event("boot-assets", release=release, linux=digest(kernel), initrd=digest(initrd))
    return digest(kernel), digest(initrd)


def configure(deploy, ids):
    # Copy local state only inside the new, private disposable slot, never into the repo.
    run("cp", "-a", "--remove-destination", "/original/etc/.", deploy / "etc", timeout=180)
    run("cp", "-a", "--remove-destination", "/original/var/.", B / "ostree/deploy/ming/var", timeout=250)
    attach_check(deploy, ids)
    require(all(digest(A / file[1:]) == digest(deploy / file[1:]) for file in FILES), "content mismatch")
    require((deploy / "etc/shadow").read_bytes() == (A / "etc/shadow").read_bytes(), "owner mismatch")


def attach_check(deploy, ids):
    etc = deploy / "etc"
    for name in ("fstab", "ming-ota-slot", "ming-tree-home", "ming-tree-root", "ming-tree-check"):
        require(not (etc / name).is_symlink(), "unsafe local config")
    (etc / "fstab").write_text(f"UUID={ids['B']} / ext4 defaults 0 1\nUUID={ids['home']} /home ext4 defaults 0 2\n")
    (etc / "ming-ota-slot").write_text("B\n")
    (etc / "ming-tree-root").write_text(ids["B"] + "\n")
    (etc / "ming-tree-home").write_text(ids["home"] + "\n")
    run("install", "-m755", "/lab/check-boot", etc / "ming-tree-check")
    units = etc / "systemd/system"
    unit = units / "ming-tree-check.service"
    with unit.open("x") as stream:
        stream.write("""[Unit]
Description=Check detached QA tree and independent home
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=oneshot
ExecStart=/etc/ming-tree-check
TimeoutStartSec=30
""")
    (units / "multi-user.target.wants/ming-tree-check.service").symlink_to("../" + unit.name)
    # Only unit states and presence flags are exported. No journal lines,
    # account material, process arguments or user inputs leave the guest.
    diag = etc / "ming-tree-diagnostics"
    with diag.open("x") as stream:
        stream.write("""#!/bin/bash
exec >/dev/ttyS0 2>&1
[[ $(cat /sys/class/dmi/id/product_name) == MingTreeInstalled && $(ls /sys/class/net) == lo ]] || exit 1
for t in 1 2; do
    sleep 16
    for item in lightdm systemd-logind dbus ming-slot-users systemd-user-sessions; do
        state=$(systemctl show -p ActiveState --value "$item.service")
        case $state in active|failed|activating|inactive|deactivating) echo "QA_UNIT $item $state";; esac
    done
    for kind in Xorg lightdm; do
        if pgrep -x "$kind" >/dev/null; then echo "QA_PROCESS $kind"; fi
    done
    if [[ -S /tmp/.X11-unix/X0 ]]; then echo QA_X11_READY; fi
    if [[ -s /var/log/lightdm/seat0-greeter.log ]]; then echo QA_GREETER_LOG; fi
    for tag in 'Read-only file system' 'Permission denied' 'Failed to start' 'No such file or directory'; do
        if journalctl --no-pager -b -u lightdm.service -u systemd-logind.service | grep -iF "$tag" >/dev/null; then
            echo "QA_FAULT ${tag%% *}"
        fi
    done
done
""")
    diag.chmod(0o755)
    monitor = units / "ming-tree-diag.service"
    with monitor.open("x") as stream:
        stream.write("""[Unit]
Description=Fixed-state witness for the disposable Ming desktop
ConditionVirtualization=vm
After=local-fs.target
[Service]
Type=simple
ExecStart=/etc/ming-tree-diagnostics
RuntimeMaxSec=60
""")
    (units / "multi-user.target.wants/ming-tree-diag.service").symlink_to("../" + monitor.name)


def compose(ids):
    require(set(os.listdir(B)) <= {"lost+found"}, "standby not empty")
    free = os.statvfs(B)
    require(free.f_bavail * free.f_frsize > 7 * 1024**3, "slot too small")
    run("ostree", "admin", "init-fs", B)
    ostree("config", "set", "sysroot.bootloader", "none")
    admin("os-init", "ming")
    kernel, initrd = root_content()
    commit = sign_and_check()
    event("deploy-start")
    admin("deploy", "--os=ming", "--retain", "--karg=root=UUID=" + ids["B"], "--karg=rw", "--karg=quiet", commit)
    entry, = (B / "boot/loader/entries").glob("*.conf")
    text = entry.read_text()
    link, linux, ramdisk = bls(text, ids["B"])
    deploy = (B / link[1:]).resolve(strict=True)
    require(deploy == B / "ostree/deploy/ming/deploy" / (commit + ".0"), "unexpected deployment")
    require(digest(B / linux[1:]) == kernel and digest(B / ramdisk[1:]) == initrd, "mismatched BLS")
    configure(deploy, ids)
    ENV.parent.mkdir(exist_ok=True)
    config = ENV.with_name("ming-tree-qa.cfg")
    with config.open("x") as stream:
        stream.write(menu(ids, text))
    run("grub-script-check", config)
    run("grub-editenv", ENV, "create")
    event("deployed", commit=commit, link=link, cfg_sha256=digest(config),
          repository_bytes=int(run("du", "-s", "-B1", REPO).split()[0]),
          used_bytes=int(run("du", "-s", "-B1", B).split()[0]), fsck=True)


def mount_slots(ids):
    values = tuple(ids.values())
    parts = {}
    for path in Path("/sys/block/vdb").glob("vdb[0-9]*"):
        require(re.fullmatch("vdb[0-9]{1,2}", path.name), "bad partition")
        dev = "/dev/" + path.name
        kind = subprocess.run(["blkid", "-p", "-s", "TYPE", "-o", "value", dev], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if kind.returncode == 0 and kind.stdout.strip() == b"ext4":
            uid = run("blkid", "-p", "-s", "UUID", "-o", "value", dev)
            require(uid not in parts, "duplicate volume")
            parts[uid] = dev
    require(set(parts) == set(values), "unmatched physical layout")
    run("mount", "-t", "ext4", "-o", "ro,noload", parts[ids["A"]], A)
    run("mount", "-t", "ext4", "-o", "ro,noload", parts[ids["boot"]], BOOT)
    require(volumes(json.loads((A / "etc/ming-update/slots.json").read_bytes())) == ids, "slot mismatch")
    build = json.loads((A / "etc/ming-os-build.json").read_bytes())
    require(build["source_commit"] == PIN[1] and build["version"] == "27.0.0"
            and (A / "etc/ming-ota-slot").read_text().strip() == "A", "wrong baseline")
    run("mount", "-t", "ext4", "-o", "nodev,nosuid", parts[ids["B"]], B)
    require(B.is_mount() and B.stat().st_dev == os.stat(parts[ids["B"]]).st_rdev, "bad synthetic slot")
    return parts


def main():
    require(os.geteuid() == 0 and os.getpid() != 1 and socket.if_nameindex() == [(1, "lo")]
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingTreeInstalled"
            and Path("/sys/block/vdb/serial").read_text().strip() == "MINGQA-INSTALLED"
            and Path("/sys/block/vda/serial").read_text().strip() == "MINGQA-MAINT"
            and not Path("/dev/vdc").exists() and run("blockdev", "--getsize64", "/dev/vdb") == str(48*1024**3),
            "not the isolated maintenance VM")
    args = Path("/proc/cmdline").read_text().split()
    mode, = [x.split("=")[1] for x in args if x.startswith("ming.phase=")]
    raw, = [x.split("=")[1] for x in args if x.startswith("ming.ids=")]
    values = raw.split(",")
    require(len(values) == len(set(values)) == 4 and all(re.fullmatch(ID, i) for i in values)
            and mode in ("seed", "trial", "return"), "bad controller input")
    ids = dict(zip(("A", "B", "boot", "home"), values))
    mount_slots(ids)
    event("confirmed-volumes", mode=mode)
    if mode == "seed":
        compose(ids)
    else:
        require(run("grub-editenv", ENV, "list") == "next_entry=", "stale one-shot")
    next_entry = "reject" if mode == "seed" else "trial"
    run("grub-editenv", ENV, "set", "next_entry=" + next_entry)
    require(run("grub-editenv", ENV, "list") == "next_entry=" + next_entry, "selection did not persist")
    event("armed", mode=mode, selection=next_entry)


if __name__ == "__main__":
    main()
