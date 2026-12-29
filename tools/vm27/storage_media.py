"""Small, synthetic partition *files*. No host block devices, loop or mounts.

The only outputs are O_EXCL files below the current private CI scratch
directory. No filesystem writer is ever given a disk device or disk image.
The assembled disk images are solely attached to the guest as read-only.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

MIB = 1024 ** 2
SIZES = {"windows": 128, "legacy": 80, "blank": 48}
TEXT = b"Ming storage synthetic data - original content\r\n"
INTEGRATION_01 = "49a7523fac54e09456107caeb4c2c6de1ddf2771"


def features(commit, browser_present):
    # Only the exact first candidate predates managed downloads, marker
    # binding, and scratch routing. Missing files on a later image must fail.
    if commit == INTEGRATION_01:
        check(not browser_present)
        return False
    check(re.fullmatch("[0-9a-f]{40}", commit) and browser_present)
    return True


def check(ok):
    if not ok:
        raise ValueError("unexpected storage media")


def _regular(path, size):
    info = path.lstat()
    check(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
          and info.st_nlink == 1 and info.st_uid == os.geteuid() and info.st_size == size)


def _new(path, size):
    with path.open("xb") as stream:
        stream.truncate(size)
    _regular(path, size)


def _run(command, stdin=b""):
    return subprocess.run(command, input=stdin, check=True, timeout=35,
                          stdout=subprocess.PIPE).stdout


def _partition(work, fs, size):
    path = work / (fs + ".part")
    _new(path, size*MIB)
    sample = work / "Evidence.txt"
    # These are newly created standalone data blobs, never a whole disk.
    # No physical or existing partition is selected or modified.
    if fs == "ntfs":
        _run(["mkntfs", "-Q", "-F", "-s", "512", "-L", "Archive", str(path)])
        _run(["ntfscp", str(path), str(sample), "/Evidence.txt"])
        check(_run(["ntfscat", str(path), "/Evidence.txt"]) == TEXT)
        # A header marker only. No Windows software, user memory or actual
        # suspended state. Never call a read-write probe or repair tool.
        signature = work / "header.bin"
        with signature.open("xb") as stream:
            stream.write(b"HIBR" + bytes(4092))
        _run(["ntfscp", str(path), str(signature), "/hiberfil.sys"])
        check(_run(["ntfscat", str(path), "/hiberfil.sys"]) == signature.read_bytes())
    elif fs == "vfat":
        _run(["mformat", "-i", str(path), "-v", "Public", "::"])
        _run(["mcopy", "-i", str(path), str(sample), "::Evidence.txt"])
        check(_run(["mtype", "-i", str(path), "::Evidence.txt"]) == TEXT)
        _run(["mmd", "-i", str(path), "::Documents"])
        _run(["mcopy", "-i", str(path), str(sample), "::Documents/Evidence.txt"])
        check(_run(["mtype", "-i", str(path), "::Documents/Evidence.txt"]) == TEXT)
    elif fs == "exfat":
        _run(["mkfs.exfat", "-L", "Legacy", str(path)])
    else:
        raise ValueError("bad fixture type")
    _regular(path, size*MIB)
    check(_run(["blkid", "-p", "-o", "value", "-s", "TYPE", str(path)]).decode().strip() == fs)
    return path


def create(root):
    check(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("CI") == "true"
          and root.resolve(strict=True) == root and root.parent == Path("/tmp")
          and re.fullmatch(r"ming27-[a-z0-9_]{8}", root.name)
          and stat.S_ISDIR(root.lstat().st_mode) and root.stat().st_uid == os.geteuid()
          and not root.stat().st_mode & 0o077)
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        work = Path(scratch)
        with (work / "Evidence.txt").open("xb") as stream:
            stream.write(TEXT)
        parts = {fs: _partition(work, fs, size) for fs, size in
                 (("ntfs", 64), ("vfat", 32), ("exfat", 64))}
        for name, size in SIZES.items():
            path = root / (name + ".raw")
            _new(path, size*MIB)
            if name == "blank":
                continue
            if name == "windows":
                spec = """label: gpt
unit: sectors

start=2048, size=131072, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7
start=133120, size=65536, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7
start=198656, size=16384, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B
start=215040, size=16384, type=DE94BBA4-06D1-4D40-A16A-BFD50179D6AC
start=231424, size=16384, type=E75CAF8F-F680-4CEE-AFA3-B001E56EFC2D
"""
                extents = [(1, "ntfs"), (65, "vfat")]
            else:
                spec = "label: dos\nunit: sectors\n\nstart=2048, size=131072, type=7\n"
                extents = [(1, "exfat")]
            _run(["sfdisk", "--no-reread", "--no-tell-kernel", "--wipe", "never",
                  "--wipe-partitions", "never", str(path)], spec.encode())
            _regular(path, size*MIB)
            with path.open("r+b") as output:
                for offset, fs in extents:
                    output.seek(offset*MIB)
                    with parts[fs].open("rb") as source:
                        shutil.copyfileobj(source, output, MIB)
                output.flush()
                os.fsync(output.fileno())
    return digests(root)


def digests(root):
    result = {}
    for key, size in SIZES.items():
        path = root / (key + ".raw")
        _regular(path, size*MIB)
        with path.open("rb") as stream:
            result[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def devices(root):
    # AHCI emulation rejects read-only drives. Check it separately with
    # the private reattached ext4 fixture after the installer is gone.
    dev = {"windows": "usb-storage,drive=windows,serial=WinTest,removable=on",
           "legacy": "nvme,drive=legacy,serial=ExTest",
           "blank": "virtio-blk-pci,drive=blank,serial=BlankTest"}
    args = []
    for name in SIZES:
        args += ["-drive", f"file={root}/{name}.raw,if=none,format=raw,readonly=on,id={name}",
                 "-device", dev[name]]
    return args
