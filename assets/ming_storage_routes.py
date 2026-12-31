"""Per-user opt-in placement, only for cooperating application writes.

The policy contains no arbitrary destination paths. Membership in Ming Files
is necessary but insufficient: the user separately approves a private directory
inode on a non-system filesystem. An open directory descriptor pins the mount
for each transfer. No mounts, changes to XDG defaults, or symlinks are made.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys


def _storage():
    spec = importlib.util.spec_from_file_location("ming_storage27", Path(__file__).with_name("ming-storage27.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


storage = _storage()
MIB = storage.MIB
POLICY = "storage-policy-v1.json"
UNAVAILABLE = "授权盘离线、身份改变或空间不足。请重新连接、调整首选盘或关闭自动保存。"
FOLDERS = {"applications": ".ming-appimages", "browser": "Ming Downloads", "photos": "Ming 图片", "scratch": ".ming-recorder-cache",
           "downloads": "Ming 下载", "videos": "Ming 录屏", "pictures": "Ming 截图",
           "music": "Ming 音乐", "packages": "Ming 安装包", "cache": ".ming-app-cache"}
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MARKER = ".ming-storage-id"
DEFAULT = {"version": 1, "enabled": False, "approved": {}, "bindings": {}, "preferred": "", "transfer": None}


def _mount_id(fd):
    # st_dev alone cannot distinguish a same-filesystem bind mount.
    if sys.platform != "linux":
        return None
    for line in Path("/proc/self/fdinfo/%d" % fd).read_text().splitlines():
        if line.startswith("mnt_id:"):
            return int(line.split()[1])
    raise ValueError("无法核实挂载身份。")


def _child(parent, name, create=False, private=False):
    if not name or name in (".", "..") or "/" in name:
        raise ValueError("无效目录。")
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            os.fsync(parent)
        except FileExistsError:
            pass
    fd = os.open(name, DIR, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if private and (info.st_uid != os.getuid() or info.st_mode & 0o077 or
                        info.st_dev != os.fstat(parent).st_dev or _mount_id(fd) != _mount_id(parent)):
            raise ValueError("目录不是此盘上的个人私有目录。")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _directory(path):
    if not path.is_absolute():
        raise ValueError("需要绝对目录。")
    fd = os.open("/", DIR)
    try:
        for part in path.parts[1:]:
            new = _child(fd, part)
            os.close(fd)
            fd = new
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _state_dir(home, create):
    with _directory(home) as parent:
        device = os.fstat(parent).st_dev
        def check(fd):
            info = os.fstat(fd)
            if (info.st_uid != os.getuid() or info.st_mode & 0o022 or info.st_dev != device
                    or _mount_id(fd) != _mount_id(parent)):
                raise ValueError("个人设置目录的设备或权限已改变。")

        check(parent)
        config = _child(parent, ".config", create)
        try:
            check(config)
            area = _child(config, "ming-os", create)
            try:
                check(area)
                yield area
            finally:
                os.close(area)
        finally:
            os.close(config)


def _load(directory):
    try:
        fd = os.open(POLICY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return dict(DEFAULT, approved={}, bindings={})
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_size > 65536):
            raise ValueError("保存策略权限异常。")
        data = json.loads(stream.read(65537))
    if isinstance(data, dict):
        # Experimental inode-only grants remain visible, but inactive. Only
        # renewed consent may bind them to a particular private directory.
        data.setdefault("bindings", {})
    if (not isinstance(data, dict) or set(data) != set(DEFAULT) or data["version"] != 1
            or type(data["enabled"]) is not bool or not isinstance(data["approved"], dict)
            or len(data["approved"]) > 16 or any(not storage.UUID.fullmatch(key) or type(inode) is not int
                                               for key, inode in data["approved"].items())
            or not isinstance(data["bindings"], dict) or not data["bindings"].keys() <= data["approved"].keys()
            or any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v)
                   for v in data["bindings"].values())
            or not isinstance(data["preferred"], str)
            or data["preferred"] and data["preferred"] not in data["approved"]):
        raise ValueError("无法识别保存策略。")
    record = data["transfer"]
    if record is not None and (not isinstance(record, dict) or
            set(record) != {"purpose", "source", "name", "uuid", "size", "digest", "pending"} or
            any(not isinstance(record[k], str) for k in ("purpose", "source", "name", "uuid", "digest")) or
            record["purpose"] not in FOLDERS or not storage.UUID.fullmatch(record["uuid"]) or
            not record["name"].isprintable() or Path(record["name"]).name != record["name"] or
            record["name"].startswith(".") or type(record["size"]) is not int or
            type(record["pending"]) is not bool):
        raise ValueError("无法识别迁移记录。")
    return data


def policy(home):
    try:
        with _state_dir(home, False) as folder:
            return _load(folder)
    except FileNotFoundError:
        return dict(DEFAULT, approved={}, bindings={})


def _store(folder, state):
    import secrets
    name = ".storage-" + secrets.token_hex(16)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    with os.fdopen(fd, "wb") as stream:
        stream.write(json.dumps(state, ensure_ascii=False).encode())
        stream.flush()
        os.fsync(fd)
        os.replace(name, POLICY, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)


@contextmanager
def _lock(home):
    with _state_dir(home, True) as folder:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("有迁移或保存设置正在进行。") from None
        yield folder, _load(folder)


def drive(number):
    node = (Path("/sys/dev/block") / number).resolve(strict=True)
    return node.parent if (node / "partition").exists() else node


def _number(device):
    return "%d:%d" % (os.major(device), os.minor(device))


def _medium(root, protected):
    disk = drive(_number(root.device))
    if disk in protected or storage.fixed_disk(_number(root.device)) is None:
        raise ValueError("不使用系统盘、外接或来源不明的设备。")
    # Reject degraded or detached media. Absence of SMART information does
    # not constitute a health pass. Do not wake a drive for a self-test.
    if (disk / "ro").read_text().strip() != "0":
        raise ValueError("设备只读。")
    state = disk / "device/state"
    if state.exists() and state.read_text().strip() not in ("running", "live", "active"):
        raise ValueError("设备尚未就绪。")
    if any((node / "removable").is_file() and (node / "removable").read_text().strip() == "removable"
           for node in disk.parents):
        raise ValueError("可移除的总线。")
    seq = int((disk / "diskseq").read_text())
    if seq <= 0:
        raise ValueError("设备连接标识不可用。")
    healthy = None
    try:
        import dbus
        bus = dbus.SystemBus()
        service = "org.freedesktop.UDisks2"

        def read(obj, interface, key):
            props = dbus.Interface(bus.get_object(service, obj), "org.freedesktop.DBus.Properties")
            return props.Get(service + "." + interface, key, timeout=1)

        obj = read("/org/freedesktop/UDisks2/block_devices/" + disk.name, "Block", "Drive")
        if read(obj, "Drive", "MediaRemovable") or read(obj, "Drive", "ConnectionBus") in ("usb", "sdio", "ieee1394"):
            raise ValueError("可移除设备。")
        if read(obj, "Drive.Ata", "SmartUpdated") and read(obj, "Drive.Ata", "SmartEnabled"):
            healthy = not bool(read(obj, "Drive.Ata", "SmartFailing"))
    except ImportError:
        pass
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise
        # Non-ATA devices may expose no ATA interface.
        healthy = None
    if healthy is False:
        raise ValueError("设备报告健康警告。")
    return seq, healthy


@dataclass(frozen=True)
class Target:
    uuid: str
    root: object
    generation: int
    healthy: object
    mount_id: int = 0

    @property
    def budget(self):
        return max(0, self.root.available - max(self.root.total // 10, 512 * MIB))

    @property
    def key(self):
        return self.uuid, self.root.device, self.root.inode, self.root.path, self.generation, self.mount_id


def _system_drives(home, table):
    # Exclude the physical parents too: a different partition of the drive
    # holding /usr, EFI or the deployment root is not an independent target.
    protected = {drive(_number(os.stat(path).st_dev)) for path in ("/", home, "/boot")}
    for point, (number, _, _, _) in table.items():
        if (point in (Path("/boot/efi"), Path("/usr"), Path("/var"), Path("/sysroot"),
                      Path("/recovery"), Path("/run/live/medium"))
                and not number.startswith("0:")):
            protected.add(drive(number))
    return protected


def targets(home):
    """No implicit promotion of joined folders, external disks, or /home."""
    inv = storage.discover(home)
    if inv.invalid or not inv.personal:
        return []
    table = storage.mounts()
    try:
        protected = _system_drives(home, table)
        mapped = storage._mounted_data(table)
    except (ValueError, RuntimeError, OSError):
        return []
    results = []
    for uuid, name in inv.personal:
        if uuid not in mapped:
            continue
        path = mapped[uuid] / name
        for root in inv.eligible:
            if root.path != path:
                continue
            try:
                seq, healthy = _medium(root, protected)
                if any(path in point.parents for point in table):
                    continue
                if storage.inspect_root(path, path.parent, table, uuid).inode != root.inode:
                    continue
                with _directory(path) as fd, _directory(path.parent) as volume:
                    info = os.fstat(fd)
                    if ((info.st_dev, info.st_ino) != (root.device, root.inode)
                            or info.st_uid != os.getuid() or info.st_mode & 0o077
                            or _mount_id(fd) != _mount_id(volume)):
                        continue
                    results.append(Target(uuid, root, seq, healthy, _mount_id(fd)))
            except (OSError, RuntimeError, ValueError):
                continue
    return results


def _root_ok(target, fd):
    info = os.fstat(fd)
    return ((info.st_dev, info.st_ino) == (target.root.device, target.root.inode)
            and (not target.mount_id or _mount_id(fd) == target.mount_id)
            and info.st_uid == os.getuid() and not info.st_mode & 0o077)


def _identity(fd, create=False):
    """Opaque directory identity only, never a credential or a device serial.

    An ext4 inode number can be reused after deletion. Never recreate a lost
    marker on a background write. Only explicit enrollment may create it.
    """
    try:
        marker = os.open(MARKER, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    except FileNotFoundError:
        if not create:
            raise
        import secrets
        with storage._temporary_copy(fd) as (stream, temporary):
            stream.write(secrets.token_hex(32).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
            os.link(temporary, MARKER, src_dir_fd=fd, dst_dir_fd=fd,
                    follow_symlinks=temporary.startswith("/"))
        os.fsync(fd)
        return _identity(fd)
    with os.fdopen(marker, "rb") as stream:
        info = os.fstat(marker)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size != 64 or info.st_dev != os.fstat(fd).st_dev
                or _mount_id(fd) != _mount_id(marker)):
            raise ValueError("目录标识权限或类型异常。")
        value = stream.read(65)
        if not re.fullmatch(b"[0-9a-f]{64}", value):
            raise ValueError("目录标识无效。")
        return value.decode("ascii")


def authorized(state, target):
    if (state["approved"].get(target.uuid) != target.root.inode
            or target.uuid not in state["bindings"]):
        return False
    try:
        with _directory(target.root.path) as fd:
            return _root_ok(target, fd) and _identity(fd) == state["bindings"][target.uuid]
    except (OSError, ValueError):
        return False


def leave(home, uuid, name):
    # Removal also revokes the automatic write grant. A new membership must
    # not restore an old grant without a separate explicit approval.
    if uuid in policy(home)["approved"]:
        configure(home, "revoke", uuid)
    storage.leave_folder(home, uuid, name)


def configure(home, action, target=None):
    with _lock(home) as (folder, state):
        approved = state["approved"]
        if action == "disable":
            state["enabled"] = False
        elif action == "unpin":
            state["preferred"] = ""
        elif action == "enable" and approved:
            state["enabled"] = True
        elif action == "clear":
            state["transfer"] = None
        elif action in ("approve", "prefer") and target and any(t.key == target.key for t in targets(home)):
            if target.uuid not in approved and len(approved) >= 16:
                raise ValueError("已达到自动保存授权上限，请先撤销不再使用的目录。")
            if action == "prefer" and target.uuid in approved and not authorized(state, target):
                raise ValueError("目录身份已变化，请重新授权。")
            with _directory(target.root.path) as fd:
                if not _root_ok(target, fd):
                    raise ValueError("目录或挂载已改变。")
                state["bindings"][target.uuid] = _identity(fd, create=True)
            approved[target.uuid] = target.root.inode
            state["enabled"] = True
            if action == "prefer":
                state["preferred"] = target.uuid
        elif action == "revoke" and target in approved:
            del approved[target]
            state["bindings"].pop(target, None)
            if target == state["preferred"]:
                state["preferred"] = ""
            if not approved:
                state["enabled"] = False
        else:
            raise ValueError("设备已变化或尚未授权，请刷新后再试。")
        _store(folder, state)


def allows_programs(fd):
    return not os.fstatvfs(fd).f_flag & (os.ST_RDONLY | getattr(os, "ST_NOEXEC", 8))


def _executable_target(target):
    try:
        with _directory(target.root.path) as fd:
            return _root_ok(target, fd) and allows_programs(fd)
    except (OSError, ValueError):
        return False


def choose(state, choices, purpose, size=0):
    if purpose not in FOLDERS or type(size) is not int or size < 0:
        raise ValueError("不支持此保存类型或大小。")
    if not state["enabled"]:
        return None
    # ESR needs a minimum reservation before exporting its download
    # directory. The settings preview must agree with the actual launch.
    minimum = 128 * MIB if purpose == "browser" else MIB
    candidates = [t for t in choices if t.root.eligible and t.generation > 0
                  and t.healthy is not False and t.budget >= max(size, minimum) and authorized(state, t)
                  and (purpose != "applications" or _executable_target(t))]
    if state["preferred"]:
        # Never silently substitute a different disk for the user's pin.
        candidates = [t for t in candidates if t.uuid == state["preferred"]]

    def rank(t):
        speed_first = purpose in ("pictures", "photos", "cache", "scratch") or (purpose != "videos" and size < 512 * MIB)
        space = t.budget / max(1, t.root.total)
        return (space >= 0.15, t.healthy is True,
                (t.root.fast, t.budget) if speed_first else (t.budget, t.root.fast))
    return max(candidates, key=rank, default=None)


def route(home, purpose, size=0):
    state = policy(home)
    if not state["enabled"]:
        return None
    return choose(state, targets(home), purpose, size)


@dataclass(frozen=True)
class Lease:
    directory: int
    path: Path
    target: Target
    purpose: str

    @property
    def pinned(self):
        return Path("/proc/self/fd") / str(self.directory)

    @contextmanager
    def child(self, home, name):
        self.verify(home)
        fd = _child(self.directory, name, create=True, private=True)
        try:
            child = Lease(fd, self.path / name, self.target, self.purpose)
            child.verify(home)
            yield child
        finally:
            os.close(fd)

    def validate_transfer(self, fd, size):
        # The receiver duplicated the descriptor before the chooser closed.
        Lease(fd, self.path, self.target, self.purpose).verify(Path.home(), size)

    def space(self, size=0):
        fs = os.fstatvfs(self.directory)
        available = fs.f_bavail * (fs.f_frsize or fs.f_bsize)
        if fs.f_flag & os.ST_RDONLY or available < size + max(self.target.root.total // 10, 512 * MIB):
            raise ValueError(UNAVAILABLE)

    def verify(self, home, size=0):
        state = policy(home)
        fresh = next((t for t in targets(home) if t.key == self.target.key), None)
        if (not fresh or not state["enabled"] or not authorized(state, fresh)
                or state["preferred"] and state["preferred"] != fresh.uuid):
            raise ValueError("设备已离线或不再授权，已停止写入。")
        with _directory(self.path) as fd:
            info = os.fstat(fd)
            if (not os.path.samestat(os.fstat(self.directory), info) or info.st_mode & 0o077
                    or _mount_id(fd) != _mount_id(self.directory)
                    or info.st_uid != os.getuid()):
                raise ValueError("目标目录已替换。")
        self.space(size)


@contextmanager
def lease(home, purpose, size=0, expected=None):
    state = policy(home)
    target = choose(state, targets(home), purpose, size) if state["enabled"] else None
    if state["enabled"] and not target:
        raise ValueError(UNAVAILABLE)
    if expected and (not target or target.key != expected.key):
        raise ValueError("预览位置已变化，请重新确认。")
    if not target:
        yield None
        return
    root = target.root
    with _directory(root.path) as folder:
        if not _root_ok(target, folder) or _identity(folder) != state["bindings"][target.uuid]:
            raise ValueError("目标目录身份或权限已变化。")
        fd = _child(folder, FOLDERS[purpose], True, True)
        try:
            item = Lease(fd, root.path / FOLDERS[purpose], target, purpose)
            item.verify(home, size)
            yield item
        finally:
            os.close(fd)


def migrate(home, source, purpose, expected, progress):
    """Publish a verified independent file. No remove or symlink operation.

    The durable pending record precedes the first data write. An interrupted
    commit either leaves the destination absent or fully populated. Never retry
    over an existing file, even if it has the same size and name.
    """
    import hashlib
    if (purpose not in ("downloads", "pictures", "music", "videos", "packages") or home not in source.parents or
            any(p.startswith(".") for p in source.relative_to(home).parts)
            or not str(source).isprintable() or source.name.endswith((".part", ".crdownload"))):
        raise ValueError("请选择主目录内已完成的非隐藏个人文件。")
    if purpose == "packages" and storage.category(source) != "packages":
        raise ValueError("请选择下载的安装包。")
    if purpose in ("pictures", "music", "videos") and storage.category(source) != purpose:
        raise ValueError("文件与媒体类别不符。")
    with _lock(home) as (directory, state), _directory(source.parent) as parent:
        if state["transfer"] and state["transfer"]["pending"]:
            raise ValueError("请先检查上次迁移位置并清除记录。")
        table = storage.mounts()
        if any(p in table for p in (source, *storage.rel_parents(source, home))):
            raise ValueError("不能跨越嵌套挂载点。")
        fd = os.open(source.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        with os.fdopen(fd, "rb") as reader:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or info.st_dev != home.stat().st_dev or info.st_mode & 0o7000):
                raise ValueError("只支持自己拥有、没有硬链接的普通个人文件。")
            size = info.st_size
            with lease(home, purpose, size, expected) as item:
                if not item:
                    raise ValueError("目标不可用或没有足够剩余空间。原件已保留。")
                try:
                    os.stat(source.name, dir_fd=item.directory, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise FileExistsError("已有同名文件，请保留原件并检查保存位置。")
                state["transfer"] = dict(source=str(source), name=source.name, size=size, purpose=purpose,
                                         uuid=item.target.uuid, digest="", pending=True)
                _store(directory, state)
                with storage._temporary_copy(item.directory) as (writer, name):
                    digest = hashlib.sha256()
                    done = 0
                    while done < size:
                        chunk = reader.read(min(MIB, size - done))
                        if not chunk:
                            raise ValueError("源文件已变化。")
                        item.space(size - done)
                        writer.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        progress(done, size * 2)
                    writer.flush()
                    os.fsync(writer.fileno())
                    writer.seek(0)
                    actual = hashlib.sha256()
                    while done < size * 2:
                        chunk = writer.read(min(MIB, size * 2 - done))
                        if not chunk:
                            raise ValueError("副本不完整。")
                        actual.update(chunk)
                        done += len(chunk)
                        progress(done, size * 2)
                    if writer.read(1) or actual.digest() != digest.digest():
                        raise ValueError("副本校验失败。")
                    # Never grant execute permission to downloaded packages or
                    # silently broaden the owner's permissions on the copy.
                    os.fchmod(writer.fileno(), info.st_mode & 0o600)
                    os.utime(writer.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
                    os.fsync(writer.fileno())
                    written = os.fstat(writer.fileno())
                    item.verify(home)
                    with _directory(source.parent) as original:
                        entry = os.stat(source.name, dir_fd=original, follow_symlinks=False)
                        if storage._signature(entry) != storage._signature(info):
                            raise ValueError("原件已改变。")
                    anonymous = name.startswith("/")
                    ready = os.stat(name, dir_fd=item.directory, follow_symlinks=anonymous)
                    if storage._signature(written) != storage._signature(ready):
                        raise ValueError("副本已改变。")
                    os.link(name, source.name, src_dir_fd=item.directory, dst_dir_fd=item.directory,
                            follow_symlinks=anonymous)
                os.fsync(item.directory)
                final = os.stat(source.name, dir_fd=item.directory, follow_symlinks=False)
                if not os.path.samestat(final, written) or final.st_nlink != 1 or final.st_size != size:
                    raise ValueError("副本身份异常，请检查保存位置。")
                item.verify(home)
                state["transfer"].update(pending=False, digest=digest.hexdigest())
                _store(directory, state)
                return item.path / source.name
