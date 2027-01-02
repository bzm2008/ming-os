"""Only the disposable guest's active, ordinary session asks UDisks to mount.

No privilege relaxation and no automated authentication. Restrict every call
to the read-only virtual USB device containing our two synthetic files.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HOME = Path("/home/mingtester")
START = Path("/run/ming-storage-joined")
LIB = Path("/usr/local/lib/ming-os")
PAYLOAD = b"Ming storage synthetic data - original content\r\n"


def check(ok):
    if not ok:
        raise ValueError("unexpected removable media")


def run():
    if not START.exists():
        return
    check(os.geteuid() == os.getuid() >= 1000 and Path.home() == HOME and sys.flags.isolated)
    check(START.is_file() and START.stat().st_uid == 0 and not START.stat().st_mode & 0o022)
    check(Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAStorage"
          and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
          and set(os.listdir("/sys/class/net")) == {"lo"} and not Path("/run/live/medium").exists())
    sys.path.insert(0, str(LIB))
    import ming_storage_disks as disks
    import ming_storage_routes as routes
    # Allow the authentication agent and active session to settle.
    time.sleep(7)
    result = {"passed": False, "stage": "inventory"}
    try:
        if hasattr(disks, "ntfs_note"):
            inventory = disks.snapshot()
            nvme, = [d for d in inventory.disks if d["transport"] == "nvme" and d["size"] == 216*1024**2]
            members = [v for v in inventory.volumes if v["disk"] == nvme["path"]]
            ntfs = [v for v in members if v["filesystem"] == "ntfs"]
            # The actual bits were read back while constructing the synthetic
            # files. The desktop cannot infer them on unmounted data volumes.
            check(len(ntfs) == 2 and all(not v["mountpoint"] and v["can_mount"]
                  and "未确认" in v["reason"] and "只读" in v["reason"] for v in ntfs))
            locked, = [v for v in members if v["filesystem"] == "bitlocker"]
            check(locked["state"] == "encrypted" and not locked["can_mount"] and not locked["mountpoint"])
            result.update(signature_locked=True, nvme_ntfs_count=len(ntfs), nvme_ntfs_unmounted_unknown=True)
        for fs in ("ntfs", "vfat"):
            result["stage"] = fs
            inventory = disks.snapshot()
            drive, = [d for d in inventory.disks if d["transport"] == "usb" and d["size"] == 128*1024**2]
            volume, = [v for v in inventory.volumes if v["filesystem"] == fs and v["can_mount"]
                       and v["disk"] == drive["path"]]
            check(drive["size"] == 128*1024**2 and drive["transport"] == "usb" and drive["removable"])
            check((Path("/sys/class/block") / Path(drive["path"]).name / "ro").read_text().strip() == "1")
            result["stage"] = fs + "-mount"
            point = Path(disks.read_only_mount(inventory, volume))
            check(os.statvfs(point).f_flag & os.ST_RDONLY)
            result["stage"] = fs + "-read"
            sample = point / "Evidence.txt"
            check(sample.resolve(strict=True) == sample and sample.is_file() and sample.stat().st_size == len(PAYLOAD))
            check(sample.read_bytes() == PAYLOAD)
            check("ro" in routes.storage.mounts()[point][3])
            result[fs + "_sha256"] = hashlib.sha256(sample.read_bytes()).hexdigest()
            if fs == "vfat":
                nested = point / "Documents/Evidence.txt"
                check(nested.resolve(strict=True) == nested and nested.is_file()
                      and nested.stat().st_dev == point.stat().st_dev and nested.read_bytes() == PAYLOAD)
                result["existing_directory"] = True
            elif hasattr(disks, "ntfs_note"):
                result["stage"] = "ntfs-signature"
                refreshed = disks.snapshot()
                current, = [v for v in refreshed.volumes if v["path"] == volume["path"]]
                check("检测到休眠文件头" in current["reason"] and current["state"] == "readonly")
                result["synthetic_hibr_header"] = True
        result.update(passed=True, stage="verified")
    except Exception as exc:
        result.update(error=type(exc).__name__)
    with (HOME / ".qa-storage-readonly.json").open("x") as stream:
        json.dump(result, stream)
        stream.flush()
        os.fsync(stream.fileno())
    subprocess.run(["/usr/bin/zenity", "--info", "--title=Storage", "--text=Storage check complete"],
                   timeout=75, check=False)
    helper = Path("/usr/lib/ming-os/storage-browser.py")
    if helper.is_file() and helper.lstat().st_uid == 0:
        subprocess.run(["/usr/bin/python3", "-IB", str(helper)], timeout=250, check=True)


if __name__ == "__main__":
    run()
