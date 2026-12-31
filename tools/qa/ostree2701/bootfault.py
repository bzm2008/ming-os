"""Offline signed OSTree fault lab, only on explicitly identified KVM disks."""
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import subprocess

import controller as lab
import grub_controller as grub
from ostree_deploy import OfflineSysroot, Release, REMOTE, REF, parse_bls, require, require_maintenance_guest, run, sha256

MIB = 1024 * 1024
BOOT = lab.ROOT / "boot"
FILLER = BOOT / ".ming-qa-allocated"
DURABLE = ("grub/ming.cfg", "grub/grubenv")
PRELOAD = lab.LAB / "bootfault-intercept.so"


def scope():
    require_maintenance_guest(lab.ROOT)
    require(BOOT.is_mount() and BOOT.resolve() == BOOT
            and (Path("/sys/block/vdc/serial").read_text().strip() == "MINGTREE-BOOT")
            and not Path("/dev/vdd").exists()
            and BOOT.stat().st_dev == Path("/dev/vdc").stat().st_rdev != lab.ROOT.stat().st_dev
            and run("blockdev", "--getsize64", "/dev/vdc") == str(192*MIB)
            and "ext4" == run("findmnt", "-n", "-o", "FSTYPE", "--mountpoint", BOOT),
            "unexpected QA boot disk")


def space(where):
    stats = os.statvfs(where)
    return stats.f_bavail * stats.f_frsize


def original_state(sysroot, a):
    entries = sysroot.entries()
    require(entries and entries[0]["checksum"] == a.checksum, "A is no longer default")
    path = (lab.ROOT / entries[0]["link"].lstrip("/")).resolve(strict=True)
    home = lab.ROOT / "ostree/deploy/ming/var/home/owner"
    files = {}
    for name in ("before.txt", "state.json"):
        f = home / name
        st = f.stat()
        require(f.resolve() == f and f.is_file() and st.st_mode & 0o777 == 0o600
                and (st.st_uid, st.st_gid) == (1000, 1000), "owner or permission changed")
        files[name] = dict(digest=sha256(f), inode=st.st_ino, mode=st.st_mode & 0o777)
    return dict(entries=[e["checksum"] for e in entries], link=entries[0]["link"],
                loader=os.readlink(BOOT / "loader"), files=files,
                linux=entries[0]["linux"], initrd=entries[0]["initrd"],
                oobe=sha256(lab.ROOT / "ostree/deploy/ming/var/lib/ming/oobe"),
                etc=sha256(path / "etc/site"), grub=[sha256(BOOT / f) for f in DURABLE])


def stable_payload(state):
    return {k: state[k] for k in ("files", "linux", "initrd", "oobe", "etc", "grub")}


def seed():
    lab.prepare(separate_boot=True)
    sysroot = OfflineSysroot(lab.ROOT)
    entries = sysroot.entries()
    labels = {}
    for path in (BOOT / "loader/entries").glob("*.conf"):
        text = path.read_text()
        labels[parse_bls(text)["link"]] = text
    cfg = grub.config(grub.selections(entries, labels)).replace("(hd0)/boot/", "(hd1)/")
    (BOOT / "grub").mkdir(mode=0o700)
    cfg_path = BOOT / DURABLE[0]
    with cfg_path.open("x") as file:
        file.write(cfg)
    run("grub-script-check", cfg_path)
    run("grub-editenv", BOOT / DURABLE[1], "create")
    run("grub-editenv", BOOT / DURABLE[1], "set", "next_entry=")
    require(grub.next_entry() == "", "failed to establish fixed original selection")


class DeployObserver(OfflineSysroot):
    def __init__(self, root, mode):
        super().__init__(root)
        self.mode = mode

    def admin(self, action, *args):
        require(action == "deploy" and "--not-as-default" in args,
                "test must go through real default-preserving deploy")
        command = ("ostree", "admin", action, "--sysroot=" + str(self.root), *args)
        if self.mode == "pressure":
            return subprocess.check_output(command, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                           timeout=120, text=True)
        require(self.mode in ("pre", "post"), "invalid interruption boundary")
        # Only this separately compiled QA audit library is loaded and only
        # into the deliberate real libostree deploy. Witnesses go to console.
        env = {**os.environ, "LD_PRELOAD": str(PRELOAD), "MING_QA_LOADER_CUT": self.mode}
        subprocess.run(command, stdin=subprocess.DEVNULL, env=env, timeout=120, check=True)
        raise RuntimeError("libostree deploy returned without a cut witness")


@contextmanager
def occupy():
    require(space(BOOT) >= 36*MIB, "boot fixture already full")
    try:
        with FILLER.open("xb", buffering=0) as stream:
            start = space(BOOT) - 4*MIB
            os.posix_fallocate(stream.fileno(), 0, start)
            stream.seek(start)
            for _ in range(2048):
                try:
                    stream.write(bytes(4096))
                except OSError as err:
                    if err.errno != errno.ENOSPC:
                        raise
                    break
            else:
                raise RuntimeError("kernel did not report ENOSPC on the isolated /boot")
            os.fsync(stream.fileno())
        yield
    finally:
        if FILLER.is_file():
            FILLER.unlink()


def fault(mode, a, b):
    sysroot = DeployObserver(lab.ROOT, mode)
    before = original_state(sysroot, a)
    require(before["entries"] == [a.checksum] and grub.next_entry() == "",
            "not a cold A baseline")
    if mode in ("pre", "post"):
        with lab.serve("cut-loader"):
            sysroot.stage(b, a)
        return
    with occupy():
        boot_free, root_free = space(BOOT), space(lab.ROOT)
        require(boot_free <= 4096 and root_free >= 128*MIB, "wrong pressure target")
        try:
            with lab.serve("boot-pressure"):
                sysroot.stage(b, a)
        except subprocess.CalledProcessError as err:
            require(err.cmd[:3] == ("ostree", "admin", "deploy")
                    and "No space left on device" in (err.stderr or ""),
                    "unexpected real deploy error: " + str(err.stderr)[-450:])
            detail = err.stderr.strip().splitlines()[-1][-400:]
        else:
            raise RuntimeError("real OSTree deployment accepted a full boot filesystem")
        require(sysroot.command("rev-parse", REMOTE + ":" + REF) == b.checksum,
                "failure occurred before verified B pull")
        require(original_state(sysroot, a) == before, "active boot or owner state changed")
    lab.event("pressure", boot_free_bytes=boot_free, sysroot_free_bytes=root_free,
              kernel_enospc=True, actual_deploy=True, verified_ref=b.checksum,
              preserved=True, diagnostic=detail, boot_space_restored=space(BOOT))


def main(mode):
    scope()
    if mode == "seed":
        seed()
        return
    a, b = [Release(**item) for item in json.loads((lab.LAB / "plan.json").read_bytes())]
    a.validate(None)
    b.validate(a)
    if mode in ("pressure", "pre", "post"):
        fault(mode, a, b)
    elif mode in ("baseline", "audit"):
        sysroot = OfflineSysroot(lab.ROOT)
        sysroot.command("fsck", "--quiet")
        state = original_state(sysroot, a)
        require(grub.next_entry() == "" and set(state["entries"]) <= {a.checksum, b.checksum},
                "untrusted boot or trial marked")
        lab.event(mode, fsck=True, no_pending_trial=True, state=state)
    else:
        raise RuntimeError("unregistered boot fault phase")


if __name__ == "__main__":
    import sys
    main(sys.argv[1])
