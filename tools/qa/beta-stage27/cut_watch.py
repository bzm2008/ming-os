"""Read-only guest observation of a real B extraction. Never stop the worker."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

BASE = Path("/var/lib/ming-previous")
MARK = BASE / "cut-started"
TX = Path("/home/.ming-ota/ab-transaction.json")
MOUNT = Path("/run/ming-ota-inactive")
GRUB = Path("/boot/grub/grubenv")
STAGER = "/usr/local/sbin/ming-ota-ab-stage"
STATUS = Path("/run/ming-beta-cut-ready")
QA = Path("/usr/local/lib/ming-beta-qa")
MIB = 1024**2


def verified_args(child, parent, doc):
    return (len(child) == 5 and Path(child[0]).name == "unsquashfs"
            and child[1:4] == ["-f", "-d", str(MOUNT)]
            and re.fullmatch(r"/run/ming-ota-iso\.[a-zA-Z0-9]{6}/live/filesystem\.squashfs", child[4])
            and len(parent) == 11 and Path(parent[0]).name == "bash"
            and parent[1:4] == [STAGER, "--require-beta-release", "--iso"]
            and re.fullmatch(r"/var/lib/ming-update/ab-staging/beta-[a-zA-Z0-9_-]+\.iso", parent[4])
            and parent[5:] == ["--version", doc["version"], "--build-id", doc["build_id"],
                               "--checksum", doc["checksum"]])


def io_ready(written, sectors, used, files):
    # Require both real filesystem allocations and actual block I/O to the
    # UUID-bound inactive partition. Never authorize a cut on elapsed time.
    return (128*MIB <= written <= 1536*MIB and sectors >= 4096
            and used >= 128*MIB and files >= 150)


def read_args(proc):
    return [arg.decode("utf-8") for arg in (proc/"cmdline").read_bytes().split(b"\0")[:-1]]


def extraction(doc):
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if (proc/"comm").read_bytes().strip() != b"unsquashfs":
                continue
            assert proc.stat().st_uid == 0 and (proc/"exe").samefile("/usr/bin/unsquashfs")
            ppid = re.search(r"^PPid:\s+([0-9]+)$", (proc/"status").read_text(), re.M).group(1)
            parent = Path("/proc") / ppid
            assert parent.stat().st_uid == 0 and (parent/"exe").samefile("/usr/bin/bash")
            if verified_args(read_args(proc), read_args(parent), doc):
                return proc
        except (FileNotFoundError, ProcessLookupError):
            continue
    return None


def check_no_commit():
    assert not os.path.lexists(TX)
    env = GRUB.read_bytes().splitlines()
    assert not any(s.startswith(b"next_entry=") and s != b"next_entry=" for s in env)
    assert not any(s.startswith(b"saved_entry=") and s not in (
        b"saved_entry=", "saved_entry=Ming OS 高级启动>Ming OS slot A".encode()) for s in env)
    assert not (MOUNT / "etc/ming-ota-slot").exists()


def check_disk():
    assert __debug__ and os.geteuid() == 0 and sys.platform == "linux"
    assert Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAPrevious"
    assert Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
    assert os.listdir("/sys/class/net") == ["lo"] and not Path("/run/live/medium").exists()
    assert (QA/"armed").read_text() == "first"
    assert Path("/etc/ming-version").read_text().strip() == "27.0.0-rc.2"
    assert Path("/etc/ming-ota-slot").read_text().strip() == "A"
    status = json.loads(subprocess.check_output(["/usr/local/sbin/ming-ota-ab", "status"], timeout=10))
    assert status["active_slot"] == "A" and status["inactive_slot"] == "B"
    spec = status["inactive"]
    assert spec["device"] == "/dev/disk/by-uuid/" + spec["uuid"]
    device = Path(spec["device"]).resolve(strict=True)
    assert re.fullmatch(r"/dev/vda[1-9][0-9]*", str(device)) and device.is_block_device()
    assert device.stat().st_rdev not in {os.stat(p).st_dev for p in ("/", "/home", "/boot")}
    assert not MOUNT.is_mount()
    check_no_commit()
    return device


def recover():
    assert MARK.read_bytes() == b"armed\n"
    print("CUT_A_BOOT", flush=True)
    uid = subprocess.check_output(["id", "-u", "mingtester"], timeout=5).strip()
    assert 1000 <= int(uid) < 60000 and Path("/home/mingtester").stat().st_uid == int(uid)
    for _ in range(240):
        if all(subprocess.run(["pgrep", "-u", uid, *criterion], timeout=3,
                              stdout=subprocess.DEVNULL).returncode == 0 for criterion in
               (["-x", "ming-session"], ["-x", "ming-wm"], ["-f", r"^((/usr/bin/)?python3[^ ]* )?(/usr/bin/)?ming-shell( |$)"])):
            break
        time.sleep(1)
    else:
        raise TimeoutError()
    with (BASE/"continuity.py").open("rb") as script:
        subprocess.run(["/usr/sbin/runuser", "-u", "mingtester", "--", "/usr/bin/env", "-i",
                        "PATH=/usr/bin:/bin", "LANG=C.UTF-8", "HOME=/home/mingtester",
                        "/usr/bin/python3", "-IB", "-", "recovered"], stdin=script,
                       stdout=subprocess.DEVNULL, check=True, timeout=30)
    check_no_commit()
    assert not MOUNT.is_mount()
    print("CUT_A_READBACK", flush=True)
    STATUS.write_text("retry")


def watch(device):
    doc = json.loads((QA/"release.json").read_bytes())
    assert doc["version"] == "27.0.0-rc.3" and doc["architecture"] == "amd64"
    sector_file = Path("/sys/class/block") / device.name / "stat"
    start = int(sector_file.read_text().split()[6])
    # The durable checkpoint belongs only to the test runner. It is written
    # before any download and never created again on the second A boot.
    assert BASE.resolve() == BASE and BASE.stat().st_uid == 0
    assert stat.S_IMODE(BASE.stat().st_mode) == 0o700
    with MARK.open("xb") as handle:
        handle.write(b"armed\n")
        handle.flush()
        os.fsync(handle.fileno())
    fd = os.open(BASE, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    print("CUT_ARMED", flush=True)
    STATUS.write_text("first")
    end = time.monotonic()+750
    while time.monotonic() < end:
        if MOUNT.is_mount():
            assert MOUNT.resolve() == MOUNT and os.stat(MOUNT).st_dev == device.stat().st_rdev
            proc = extraction(doc)
            if proc:
                observe(proc, device, sector_file, start, doc)
                return
        time.sleep(.12)
    raise TimeoutError()


def observe(proc, device, sector_file, start, doc):
    print("CUT_EXTRACTOR", flush=True)
    end = time.monotonic()+130
    while time.monotonic() < end:
        counts = dict(line.split(": ") for line in (proc/"io").read_text().splitlines())
        fs = os.statvfs(MOUNT)
        progress = (int(counts["write_bytes"]), int(sector_file.read_text().split()[6]) - start,
                    (fs.f_blocks - fs.f_bfree) * fs.f_frsize, fs.f_files - fs.f_ffree)
        if io_ready(*progress):
            assert os.stat(MOUNT).st_dev == device.stat().st_rdev
            check_no_commit()
            assert extraction(doc) == proc
            print("CUT_WRITING:" + ":".join(map(str, progress)) + ";", flush=True)
            # No sync, signal, lock, or pause inside the guest. If QMP is
            # too late, the host must reject the run.
            while proc.exists() and time.monotonic() < end:
                time.sleep(.02)
            print("CUT_MISSED", flush=True)
            return
        time.sleep(.05)
    raise TimeoutError()


if __name__ == "__main__":
    try:
        device = check_disk()
        if MARK.exists():
            recover()
        else:
            watch(device)
    except Exception as exc:
        import traceback
        line = traceback.extract_tb(exc.__traceback__)[-1].lineno
        print(f"CUT_REFUSED:{line};", flush=True)
        raise
