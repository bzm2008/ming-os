"""Bind a guided Calamares attempt to the kernel disk selected on screen.

Runs only on Live media, before partitioning and immediately before installing
the bootloader. No passwords, user profiles, files on data devices or network.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

STATE = Path("/run/ming-installer")
RECEIPT = "system-disk.json"
DISK = re.compile(r"/dev/(?:[sv]d[a-z]+|xvd[a-z]+|nvme[0-9]+n[1-9][0-9]*|mmcblk[0-9]+)")


def expect(condition):
    if not condition:
        raise ValueError("disk choice could not be verified")


def _read(name):
    path = STATE / name
    with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK), "rb") as fp:
        info = os.fstat(fp.fileno())
        expect(info.st_uid == 0 and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
               and 0 < info.st_size <= 4096 and not info.st_mode & 0o077)
        return json.loads(fp.read(4097))


def mode():
    expect(os.geteuid() == 0 and STATE.resolve(strict=True) == STATE and STATE.is_dir()
           and STATE.stat().st_uid == 0 and not STATE.stat().st_mode & 0o022)
    data = _read("install-mode.json")
    expect(data.get("schema") == "ming-install-mode/v1" and data.get("version") == 1)
    name = data.get("mode")
    expect(name in ("blank_ab", "legacy_mbr", "dual_boot_preserve"))
    if name != "dual_boot_preserve":
        expect((name == "blank_ab") == Path("/sys/firmware/efi").is_dir())
    return name


def _sysfs(number):
    name = f"{os.major(number)}:{os.minor(number)}"
    node = (Path("/sys/dev/block") / name).resolve(strict=True)
    expect((node / "dev").read_text().strip() == name)
    return node


def fingerprint(device):
    expect(isinstance(device, str) and DISK.fullmatch(device))
    statdev = os.lstat(device)
    expect(stat.S_ISBLK(statdev.st_mode))
    node = _sysfs(statdev.st_rdev)
    expect(node.name == Path(device).name and not (node / "partition").exists()
           and (node / "ro").read_text().strip() == "0")
    seq = (node / "diskseq").read_text().strip()
    blocks = (node / "size").read_text().strip()
    expect(re.fullmatch("[1-9][0-9]*", seq) and re.fullmatch("[1-9][0-9]*", blocks))
    return dict(device=device, seq=seq, sectors=int(blocks), dev=statdev.st_rdev, node=str(node))


# sysfs block/size is always in units of 512 bytes, including 4Kn.
# The guided installer declares requiredStorage: 26. The partition
# module alone can truncate the last volume when the device is too small.
GUIDED_MIN_BYTES = 26 * 1024**3
MANUAL_ROOT_MIN_BYTES = 16 * 1024**3


class InsufficientCapacity(ValueError):
    pass


class InvalidManualTarget(ValueError):
    pass


def planned(storage, policy, identify=fingerprint):
    value = storage.value
    # Joining multiple devices with commas can never be a valid disk path.
    device = value("mingWriteDevices")
    expect(type(device) is str and DISK.fullmatch(device))
    info = identify(device)
    if policy != "dual_boot_preserve":
        expect(value("mingErase") is True
               and value("mingChoice") == value("mingSelected") == device
               and value("mingDiskSeq") == info["seq"])
        expect(type(info.get("sectors")) is int and info["sectors"] > 0)
        if info["sectors"] * 512 < GUIDED_MIN_BYTES:
            raise InsufficientCapacity("guided A/B installation requires 26 GiB")
        if policy == "legacy_mbr":
            expect(value("mingPlannedLoader") == device)
        else:
            expect(value("mingPlannedLoader") in ("", None))
    else:
        # Format only a user-confirmed plan. A valid-looking disk alone does
        # not prove which partition was selected as / or which ESP is reused.
        raw_bytes = value("mingManualRootBytes")
        if not (value("mingErase") is not True and value("mingManual") is True
                and value("mingManualRootDisk") == device and value("mingManualRootExt4") is True
                and type(raw_bytes) is str and re.fullmatch(r"[1-9][0-9]{0,19}", raw_bytes)
                and MANUAL_ROOT_MIN_BYTES <= int(raw_bytes) <= info["sectors"] * 512):
            raise InvalidManualTarget("manual ext4 root is not bound to the selected disk")
        if Path("/sys/firmware/efi").is_dir():
            if value("mingManualEspDisk") != device or value("mingManualEspSafe") is not True:
                raise InvalidManualTarget("manual EFI mount is unsafe")
        elif value("mingPlannedLoader") != device:
            raise InvalidManualTarget("manual BIOS loader must target the root disk")
    return dict(info, policy=policy)


def record(storage):
    info = planned(storage, mode())
    fd, temporary = tempfile.mkstemp(prefix=".target-", dir=str(STATE))
    try:
        with os.fdopen(fd, "w") as fp:
            json.dump(info, fp)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(temporary, STATE / RECEIPT)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def recheck(expected=None):
    prior = _read(RECEIPT)
    current = dict(fingerprint(prior["device"]), policy=mode())
    expect(current == prior and (expected is None or current["device"] == expected))
    return current


def physical_disk(number):
    """Accept a direct partition or a single, unambiguous device mapper chain."""
    node = _sysfs(number)
    seen = set()
    while node not in seen and len(seen) < 6:
        seen.add(node)
        if (node / "partition").is_file():
            return str(node.parent)
        slaves = list((node / "slaves").iterdir())
        expect(len(slaves) == 1)
        node = slaves[0].resolve(strict=True)
    raise ValueError("ambiguous block ancestry")


def mount_parent(path):
    expect(path.resolve(strict=True) == path and path.is_dir() and os.path.ismount(path))
    return physical_disk(os.stat(path).st_dev)


def verify_mounted(storage, info, parent=mount_parent):
    root = Path(storage.value("rootMountPoint"))
    expect(root.is_absolute() and root != Path("/") and ".." not in root.parts)
    paths = [root]
    if info["policy"] != "dual_boot_preserve":
        paths += [root/"boot", root/"home"]
    if info["policy"] == "blank_ab" or (info["policy"] == "dual_boot_preserve"
                                         and Path("/sys/firmware/efi").is_dir()):
        expect(storage.value("efiSystemPartition") == "/boot/efi")
        paths += [root/"boot/efi"]
    else:
        loader = storage.value("bootLoader")
        expect(type(loader) is dict and loader.get("installPath") == info["device"])
    expect(all(parent(path) == info["node"] for path in paths))


def run():
    import libcalamares
    try:
        state = recheck()
        verify_mounted(libcalamares.globalstorage, state)
        root = subprocess.check_output(["/usr/local/sbin/ming-installer-verify", "receipt",
                                        "--field", "target"], timeout=12, universal_newlines=True).strip()
        expect(root == libcalamares.globalstorage.value("rootMountPoint"))
    except Exception:
        return ("未能确认引导分区", "安装盘、启动分区或设备身份已改变。已停止安装引导程序，请检查磁盘连接。")
    return None


if __name__ == "__main__":
    expect(len(sys.argv) == 2)
    recheck(sys.argv[1])
