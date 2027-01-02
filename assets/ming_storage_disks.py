"""Read-only disk discovery and a deliberately narrow UDisks browser.

Never probe with a mount. Never ask UDisks to unlock, force, repair, remount
or handle an fstab device (fstab would override our read-only options).
"""
from contextlib import contextmanager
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
NTFS_NOTE = "休眠和卷脏标志未确认。请先在 Windows 完全关机，异常时检查卷。"
WINDOWS_FILESYSTEMS = frozenset({"ntfs", "ntfs3", "exfat", "vfat", "fat", "fat32"})
MOUNT_DRIVER = {"ntfs": {"ntfs", "ntfs3", "fuseblk"}, "ntfs3": {"ntfs3"},
                "vfat": {"vfat"}, "exfat": {"exfat", "fuseblk"},
                "ext2": {"ext2", "ext4"}, "ext3": {"ext3", "ext4"}, "ext4": {"ext4"},
                "xfs": {"xfs"}, "btrfs": {"btrfs"}, "f2fs": {"f2fs"}}
VOLUME_ICONS = {"system": "computer-symbolic", "encrypted": "changes-prevent-symbolic",
                "recovery": "document-revert-symbolic", "pool": "drive-multidisk-symbolic",
                "available": "drive-harddisk-symbolic", "unknown": "dialog-question-symbolic",
                "readonly": "changes-prevent-symbolic", "mounted": "folder-open-symbolic",
                "blocked": "dialog-warning-symbolic"}


def _mount_id(fd):
    for line in Path("/proc/self/fdinfo/%d" % fd).read_text().splitlines():
        if line.startswith("mnt_id:"):
            return int(line.split()[1])
    raise ValueError("挂载信息不可用。")


def _mounted_device(name, point, fs, source=Path("/proc/self/mountinfo")):
    # The fuseblk device number need not match the backing block number.
    # Bind aliases and stacked mounts are ambiguous; never infer a root.
    found = []
    with source.open(encoding="utf-8", errors="surrogateescape") as stream:
        for line in stream:
            head, sep, tail = line.partition(" - ")
            fields, mount = head.split(), tail.split()
            if not sep or len(fields) < 6 or len(mount) < 2:
                continue
            path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            if path == point:
                found.append((fields, mount))
    if len(found) != 1:
        raise ValueError("挂载点不唯一。")
    fields, mount = found[0]
    if (fields[3] != "/" or mount[1] != name or not DEVICE.fullmatch(name)
            or mount[0] not in MOUNT_DRIVER.get(fs, ())):
        raise ValueError("无法确认原始分区。")
    return int(fields[0]), mount[0], "ro" in fields[5].split(",")


@contextmanager
def _open_root(point, mount_id):
    path = Path(point)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("不支持此挂载点。")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if _mount_id(fd) != mount_id:
            raise ValueError("目录所在分区已改变。")
        yield fd
    finally:
        os.close(fd)


def _ntfs3_state(device, root=Path("/proc/fs/ntfs3")):
    # Linux 6.12 /proc/fs/ntfs3/<device>/volinfo lines 6 and 7 are
    # respectively the real (at mount) and current in-memory dirty flags.
    if not DEVICE.fullmatch(device):
        return None
    try:
        with (root / Path(device).name / "volinfo").open("rb") as stream:
            raw = stream.read(257)
    except OSError:
        return None
    if len(raw) > 256 or not re.fullmatch(rb"ntfs[0-9]+[.][0-9]+\n(?:[0-9]+\n){4}"
                                          rb"(?:clean|dirty)\n(?:clean|dirty)\n?", raw):
        return None
    return tuple(word == b"dirty" for word in raw.splitlines()[5:])


def _hibernation_header(fd):
    # A missing, short or unrecognized file does not prove a clean shutdown.
    # Never read memory pages, follow links, or inspect a read-write mount.
    if not os.fstatvfs(fd).f_flag & os.ST_RDONLY:
        return False
    try:
        original = os.stat("hiberfil.sys", dir_fd=fd, follow_symlinks=False)
        if (not stat.S_ISREG(original.st_mode) or original.st_size < 4096 or
                original.st_nlink != 1 or original.st_dev != os.fstat(fd).st_dev):
            return False
        handle = os.open("hiberfil.sys", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        try:
            if (os.path.samestat(original, os.fstat(handle)) and _mount_id(fd) == _mount_id(handle)
                    and os.fstatvfs(handle).f_flag & os.ST_RDONLY):
                return os.read(handle, 4) in (b"HIBR", b"hibr")
        finally:
            os.close(handle)
    except OSError:
        pass
    return False


def ntfs_note(device, point, fs):
    if not point:
        return NTFS_NOTE
    try:
        mount_id, driver, readonly = _mounted_device(device, point, fs)
        with _open_root(point, mount_id) as fd:
            flags = _ntfs3_state(device) if driver == "ntfs3" else None
            hibernation = readonly and _hibernation_header(fd)
    except (OSError, ValueError):
        return NTFS_NOTE
    if not flags and not hibernation:
        return NTFS_NOTE
    details = "检测到休眠文件头，可能处于休眠或快速启动。" if hibernation else "休眠状态未确认。"
    if flags is None:
        details += "卷脏标志未知。"
    elif any(flags):
        details += "卷脏标志已置位（挂载时或当前）。"
    else:
        details += "挂载时与当前的卷脏标志均未置位，未验证文件完整性。"
    return details + "如有异常，请在 Windows 完全关机并检查卷。"


def preview_only(volume):
    return volume["filesystem"] in WINDOWS_FILESYSTEMS and volume["state"] == "mounted"


def list_preview(before, volume, parts=(), offset=0, count=80):
    """Bounded, no-atime listing of a previously mounted Windows directory.

    This is a local preview, not a remount or a system-wide access control.
    No child launch, content read, thumbnail, symlink or nested mount traversal.
    """
    if not preview_only(volume) or not 0 <= offset <= 100000 or not 1 <= count <= 160:
        raise ValueError("仅支持预览已挂载的 Windows 数据目录。")
    if len(parts) > 64 or any(not p or "/" in p or p in (".", "..") for p in parts):
        raise ValueError("目录路径无效。")
    verify(before, volume, snapshot())
    name, point = volume["path"], volume["mountpoint"]
    mount, _, _ = _mounted_device(name, point, volume["filesystem"])
    rows = []
    with _open_root(point, mount) as root:
        flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY | os.O_NOATIME
        fd = os.open(".", flags, dir_fd=root)
        try:
            for part in parts:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                if _mount_id(fd) != mount:
                    raise ValueError("无法跨过其他挂载点。")
            with os.scandir(fd) as entries:
                for index, entry in enumerate(entries):
                    if index < offset:
                        continue
                    if index == offset + count:
                        return rows, True
                    info = entry.stat(follow_symlinks=False)
                    kind = "directory" if stat.S_ISDIR(info.st_mode) else (
                        "file" if stat.S_ISREG(info.st_mode) else "restricted")
                    rows.append((entry.name, kind, info.st_size))
        finally:
            os.close(fd)
    return rows, False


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
        detachable = any(str(disk.get(flag)).lower() in ("1", "true", "yes") for flag in ("rm", "hotplug"))
        disks.append(dict(path=path, size=int(disk["size"]), transport=bus,
                          removable=detachable or bus in ("usb", "ieee1394", "sdio", "thunderbolt"),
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
            if state == "mounted" and fs in WINDOWS_FILESYSTEMS:
                reason = "已有可写挂载，此处仅预览目录，不改原有权限。"
            if fs in {"ntfs", "ntfs3"}:
                reason += " " + ntfs_note(name, point, fs)
            volumes.append(dict(path=name, disk=path, size=int(node["size"]), filesystem=fs,
                                state=state, reason=reason, mountpoint=point, can_mount=state == "available"))
            identities[name] = (seq, node["maj:min"], node.get("uuid"), fs, node["size"])
    return Snapshot(disks, volumes, identities)


def sidebar_volumes(before):
    """Order physical rows by parent disk, not by GIO visibility or mount directory.

    Discovery never implies write authorization. Keep protected partitions in
    the inventory, so an inaccessible disk does not silently disappear.
    """
    external = {disk["path"]: disk["removable"] for disk in before.disks}
    rows = [(external[item["disk"]], item) for item in before.volumes
            if item["disk"] in external and DEVICE.fullmatch(item["path"])]
    return sorted(rows, key=lambda row: row[0])


def sidebar_title(volume):
    fs = volume["filesystem"]
    if not re.fullmatch(r"[a-z0-9_+.:-]{1,32}", fs):
        fs = "未识别"
    return Path(volume["path"]).name + " · " + fs.upper()


def snapshot():
    data = subprocess.check_output(["/usr/bin/lsblk", "--json", "--bytes", "--tree", "--output", FIELDS],
                                   timeout=5, stderr=subprocess.DEVNULL)
    return parse(json.loads(data))


def verify(snapshot_before, volume, fresh):
    name = volume["path"]
    if (volume not in fresh.volumes or name not in fresh.identity or
            snapshot_before.identity.get(name) != fresh.identity[name]):
        raise ValueError("设备已变化，请刷新后重试。")


def verified_location(before, volume):
    """Return an actual current mount, never the empty directory under it."""
    if volume["state"] not in ("mounted", "readonly") or not volume["mountpoint"] or preview_only(volume):
        raise ValueError("此分区不能直接浏览，请检查磁盘状态。")
    verify(before, volume, snapshot())
    point = volume["mountpoint"]
    mount, driver, readonly = _mounted_device(volume["path"], point, volume["filesystem"])
    if readonly != (volume["state"] == "readonly"):
        raise ValueError("挂载权限已改变，请刷新后重试。")
    with _open_root(point, mount) as fd:
        device = os.fstat(fd).st_dev
        if (driver != "fuseblk" and before.identity[volume["path"]][1] !=
                "%d:%d" % (os.major(device), os.minor(device))):
            raise ValueError("分区身份已改变，请刷新后重试。")
        if bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY) != readonly:
            raise ValueError("挂载权限已改变，请刷新后重试。")
    return point, mount


def open_location(before, volume, confirm_mount=False):
    """Only a confirmed, available unmounted data volume may invoke UDisks."""
    if not volume["can_mount"]:
        return verified_location(before, volume)
    if not confirm_mount:
        raise ValueError("请先确认只读打开此分区。")
    point = read_only_mount(before, volume)
    fresh = snapshot()
    name = volume["path"]
    match = next((item for item in fresh.volumes if item["path"] == name
                  and item["mountpoint"] == point and item["state"] == "readonly"), None)
    if match is None or fresh.identity.get(name) != before.identity.get(name):
        raise ValueError("无法确认原只读卷，请重新连接。")
    return verified_location(fresh, match)


def guard_location(path, guards):
    """Reject stale navigation and operation requests after a detach or remount."""
    if path is None:
        return
    for point in (path, *path.parents):
        if point in guards:
            with _open_root(str(point), guards[point]):
                return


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
    except dbus.DBusException as exc:
        reason = getattr(exc, "get_dbus_name", lambda: "")() or ""
        if "NotAuthorized" in reason or reason.endswith(".Cancelled"):
            raise ValueError("未获得只读挂载权限。请在本机授权后重试，或联系设备拥有者。") from None
        if reason.endswith((".NotSupported", ".OptionNotPermitted")):
            raise ValueError("缺少兼容的文件系统驱动，或系统不允许安全只读挂载。请先核对驱动和挂载策略。") from None
        raise ValueError("未完成只读挂载。请检查权限和文件系统，勿强行修复。"
                         + (NTFS_NOTE if fs == "ntfs" else "")) from None
    after = snapshot()
    if (after.identity.get(name) != before.identity[name] or not any(
            v["path"] == name and v["state"] == "readonly" and v["mountpoint"] == point
            for v in after.volumes)):
        raise ValueError("未能确认只读挂载结果，请在磁盘工具中核查。")
    return point
