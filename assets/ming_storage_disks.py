"""Read-only disk discovery and a deliberately narrow UDisks browser.

Never probe with a mount. Never ask UDisks to unlock, force, repair, remount
or handle an fstab device (fstab would override our read-only options).
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import subprocess

FIELDS = "NAME,PATH,TYPE,SIZE,FSTYPE,UUID,MOUNTPOINTS,PTTYPE,PARTTYPE,PARTLABEL,LABEL,TRAN,RM,HOTPLUG,MAJ:MIN,RO"
DEVICE = re.compile(r"/dev/[a-zA-Z0-9]+")
RESERVED = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI 启动分区",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft 保留分区",
    "21686148-6449-6e6f-744e-656564454649": "BIOS 启动分区",
    "0xef": "EFI 启动分区",
}
RECOVERY = {"de94bba4-06d1-4d40-a16a-bfd50179d6ac", "0x27", "0x12"}
POOLS = {"e75caf8f-f680-4cee-afa3-b001e56efc2d", "5808c8aa-7e8f-42e0-85d2-e1e90434cfb3",
         "af9b60a0-1431-4f62-bc68-3311714a69ad", "0x42"}
READ_OPTIONS = {"ext2": "", "ext3": ",noload", "ext4": ",noload",
                "exfat": "", "vfat": "", "ntfs": ",norecover"}
NTFS_NOTE = "未验证休眠与脏标志。如有异常，请回 Windows 完全关机或检查卷。"


def classify(node, system_disk, mounts):
    fs = (node.get("fstype") or "").lower()
    part = (node.get("parttype") or "").lower()
    uuid = (node.get("uuid") or "").lower()
    if part in RESERVED:
        return "system", RESERVED[part]
    if part in RECOVERY:
        return "recovery", "恢复分区，保留原状"
    if part in POOLS or fs in {"ldm_member", "isw_raid_member", "linux_raid_member",
                                "lvm2_member", "zfs_member", "storage_spaces", "spaces_member"}:
        return "pool", "存储池或逻辑卷成员，请在原系统访问完整卷组"
    if fs in {"bitlocker", "crypto_luks", "crypto_bitlk"}:
        return "encrypted", "加密卷，请在受信系统中使用原有密钥解锁"
    if (fs == "swap" or any((node.get(key) or "").upper().startswith(("MING-", "MING_"))
                             for key in ("partlabel", "label"))
            or any(not p.startswith(("/mnt/", "/media/", "/run/media/")) for p in mounts)):
        return "system", "系统、个人主目录或保留空间，不参与自动写入"
    if node.get("children") or len(mounts) > 1:
        return "blocked", "存在其他映射或重复挂载，请先核实位置"
    if not fs:
        return "unknown", "未读取到文件系统，保留原状"
    if system_disk and fs not in ("ntfs", "exfat", "vfat"):
        return "system", "与系统、启动或主目录共用磁盘，保留原状"
    if mounts:
        return "mounted", "已挂载，沿用原权限"
    if fs not in READ_OPTIONS:
        return "blocked", "已识别，尚无安全的只读挂载配置"
    if not uuid or not DEVICE.fullmatch(node["path"]):
        return "blocked", "设备标识不完整，无法确认身份"
    return "available", "可只读浏览。"


@dataclass(frozen=True)
class Snapshot:
    disks: list
    volumes: list
    # Local TOCTOU checks only. Never return disk identifiers to the CLI.
    identity: dict

    def public(self):
        return {"schema": 1, "disks": self.disks, "volumes": self.volumes}


def disk_sequence(path):
    try:
        return int((Path("/sys/class/block") / Path(path).name / "diskseq").read_text())
    except (OSError, ValueError):
        return None


def system_tree(node):
    return any(m in ("/", "/boot", "/home", "/usr", "/run/live/medium")
               for m in node.get("mountpoints") or []) or any(
                   system_tree(child) for child in node.get("children") or [])


def parse(payload, sequence=disk_sequence):
    disks, volumes, identities = [], [], {}
    for disk in payload["blockdevices"]:
        path = disk["path"]
        if (disk["type"] != "disk" or not DEVICE.fullmatch(path)
                or Path(path).name.startswith(("zram", "ram", "loop", "nbd"))):
            continue
        bus = disk.get("tran") or ("virtio" if path.startswith("/dev/vd") else "unknown")
        table = disk.get("pttype") or "unknown"
        disks.append(dict(path=path, size=int(disk["size"]), transport=bus,
                          removable=bool(disk.get("rm") or disk.get("hotplug") or bus == "usb"),
                          partition_table="mbr" if table == "dos" else table))
        seq = sequence(path)
        system_disk = system_tree(disk)
        for node in disk.get("children") or [disk]:
            if node["type"] not in ("disk", "part"):
                node = disk
            name = node["path"]
            if name in identities:
                continue
            mounts = [m for m in node.get("mountpoints") or [] if m]
            state, reason = classify(node, system_disk, mounts)
            fs = (node.get("fstype") or "").lower()
            point = mounts[0] if state == "mounted" else ""
            if point:
                try:
                    if os.statvfs(point).f_flag & os.ST_RDONLY:
                        state, reason = "readonly", "已只读挂载"
                    if not os.access(point, os.R_OK | os.X_OK):
                        state, reason, point = "blocked", "当前账户没有浏览权限", ""
                except OSError:
                    state, reason, point = "blocked", "设备离线或挂载点失效", ""
            if state == "available" and not seq:
                state, reason = "blocked", "无法核实设备连接顺序，请重新连接"
            if fs in {"ntfs", "ntfs3"}:
                reason += " " + NTFS_NOTE
            volumes.append(dict(path=name, disk=path, size=int(node["size"]), filesystem=fs,
                                state=state, reason=reason, mountpoint=point, can_mount=state == "available"))
            identities[name] = (seq, node["maj:min"], node.get("uuid"), fs, node["size"])
    return Snapshot(disks, volumes, identities)


def snapshot():
    data = subprocess.check_output(["/usr/bin/lsblk", "--json", "--bytes", "--tree", "--output", FIELDS],
                                   timeout=5, stderr=subprocess.DEVNULL)
    return parse(json.loads(data))


def verify(snapshot_before, volume, fresh):
    name = volume["path"]
    if (volume not in fresh.volumes or name not in fresh.identity or
            snapshot_before.identity.get(name) != fresh.identity[name]):
        raise ValueError("设备已变化，请刷新后重试。")


def read_only_mount(before, volume):
    import dbus
    if os.getuid() == 0 or not volume["can_mount"] or volume["filesystem"] not in READ_OPTIONS:
        raise ValueError("仅支持普通用户只读浏览已识别的数据分区。")
    verify(before, volume, snapshot())
    name = volume["path"]
    _, number, uid, fs, _ = before.identity[name]
    bus = dbus.SystemBus()
    base = "org.freedesktop.UDisks2"
    obj = bus.get_object(base, "/org/freedesktop/UDisks2/block_devices/" + Path(name).name)
    props = dbus.Interface(obj, "org.freedesktop.DBus.Properties").GetAll(base + ".Block", timeout=5)
    info = Path(name).lstat()
    if (not stat.S_ISBLK(info.st_mode) or not DEVICE.fullmatch(name)
            or number != f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
            or props["DeviceNumber"] != info.st_rdev or props["IdUUID"] != uid
            or props["IdType"] != fs or props["Configuration"] or props["HintIgnore"]):
        raise ValueError("设备受系统管理或身份已变化，未请求挂载。")
    interface = dbus.Interface(obj, base + ".Filesystem")
    options = "ro,nodev,nosuid,noexec,nosymfollow" + READ_OPTIONS[fs]
    verify(before, volume, snapshot())
    try:
        point = str(interface.Mount({"fstype": fs, "options": options}, timeout=90))
    except dbus.DBusException:
        raise ValueError("未完成只读挂载。请检查权限和文件系统，勿强行修复。"
                         + (NTFS_NOTE if fs == "ntfs" else "")) from None
    after = snapshot()
    if (after.identity.get(name) != before.identity[name] or not any(
            v["path"] == name and v["state"] == "readonly" and v["mountpoint"] == point
            for v in after.volumes)):
        raise ValueError("未能确认只读挂载结果，请在磁盘工具中核查。")
    return point
