"""Read-only discovery, bounded queries and explicit local copies for Ming Files.

The optional administrator allowlist /etc/ming-os/storage27.json contains
{"joined": ["<filesystem UUID>", ...]}. A joined ext4/XFS filesystem must
already be mounted at /mnt/ming-storage/<UUID> and have an existing private
<login> directory. Discovery never creates storage roots or mounts devices.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import unquote, urlsplit

HOME = "ming:///home"
ALL = "ming:///all"
RECENT = "ming:///recent"
STARRED = "ming:///starred"
LARGE = "ming:///large"
TITLES = {HOME: "首页", ALL: "我的存储", RECENT: "最近使用", STARRED: "收藏",
          LARGE: "大文件", "ming:///pictures": "图片", "ming:///videos": "视频",
          "ming:///music": "音乐", "ming:///documents": "文档", "ming:///packages": "安装包"}
EXTENSIONS = {
    "pictures": "png jpg jpeg bmp webp avif heic tif tiff svg gif ico raw dng",
    "videos": "mp4 mkv webm mov avi flv m4v mpeg mpg ts 3gp wmv",
    "music": "mp3 wav m4a ogg flac aac opus wma amr",
    "documents": "txt pdf md rtf doc docx ppt pptx xls xlsx csv odt odp ods epub wps et dps",
    "packages": "deb appimage flatpak flatpakref rpm apk exe msi",
}
KINDS = {ext: kind for kind, entries in EXTENSIONS.items() for ext in entries.split()}
MIB = 1024 ** 2
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def category(path):
    return KINDS.get(path.suffix[1:].casefold(), "other")


@dataclass(frozen=True)
class Root:
    path: Path
    device: int
    inode: int
    total: int
    available: int
    fast: bool
    eligible: bool

    @property
    def budget(self):
        # Leave room for ordinary writes and metadata on every target.
        return max(0, self.available - max(256 * MIB, self.total // 20))


@dataclass(frozen=True)
class Inventory:
    roots: tuple
    boundaries: frozenset
    offline: int = 0
    invalid: bool = False
    personal: tuple = ()

    @property
    def eligible(self):
        return tuple(root for root in self.roots if root.eligible)

    @property
    def total(self):
        return sum(root.total for root in self.eligible)

    @property
    def available(self):
        return sum(root.available for root in self.eligible)

    def destination(self, name, size, expected=None):
        if not name or name in (".", "..") or "/" in name or "\0" in name or size < 0:
            raise ValueError("文件名或大小无效。")
        if self.offline or self.invalid:
            raise ValueError("有已加入的空间离线或配置异常。请重新连接或用“复制到…”选择位置。")
        if not self.eligible:
            raise ValueError("没有可自动分配的独立数据空间。请用“复制到…”选择文件夹。")
        choices = self.eligible
        if expected:
            choices = [root for root in choices if root.path == expected.path and
                       (root.device, root.inode) == (expected.device, expected.inode)]
            if not choices:
                raise ValueError("目标空间已变化，请重新连接并预览。")
        for root in self.roots:
            try:
                (root.path / name).lstat()
            except FileNotFoundError:
                continue
            raise FileExistsError("我的存储已有同名项目，请先改名或另选位置。")
        choices = [root for root in choices if root.budget >= size]
        if not choices:
            raise ValueError("单个空间不足，已保留安全余量。请清理大文件或另选位置。")
        return max(choices, key=lambda root: (root.budget, root.fast) if size >= 512 * MIB
                   else (root.fast, root.budget))


@dataclass(frozen=True)
class CopyPlan:
    source: Path
    original: tuple
    root: Root
    name: str

    @property
    def target(self):
        return self.root.path / self.name


@dataclass(frozen=True)
class CopyRecord:
    source: Path
    target: Path
    original: tuple
    directory: tuple
    copied: tuple = ()
    digest: str = ""

    @property
    def pending(self):
        return not self.copied


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_file(path, expected):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or _signature(info) != expected:
        raise ValueError("文件已修改或被替换。请检查原件和副本后重新预览。")


def preview_copy(source_uri, keep_both=True):
    """Choose a name across all roots without creating or reserving anything."""
    source = local_path(source_uri)
    info = source.lstat() if source else None
    if not info or not stat.S_ISREG(info.st_mode) or not str(source).isprintable():
        raise ValueError("只支持名称可显示的本地普通文件。请用“复制到…”选择文件夹。")
    inventory = discover(Path.home())
    name = source.name
    for index in range(1, 101):
        try:
            root = inventory.destination(name, info.st_size)
            return CopyPlan(source, _signature(info), root, name)
        except FileExistsError:
            if not keep_both:
                raise
            suffix = " (副本)" if index == 1 else " (副本 %d)" % index
            name = source.stem + suffix + source.suffix
    raise FileExistsError("已有太多同名副本，请先改名或另选位置。")


def _digest(reader, token):
    import hashlib
    result = hashlib.sha256()
    while True:
        token.raise_if_cancelled()
        chunk = reader.read(MIB)
        if not chunk:
            return result.hexdigest()
        result.update(chunk)


@contextmanager
def _temporary_copy(directory):
    import secrets
    # ext4 and XFS support unnamed files. A crash before linkat then leaves
    # no partial pathname to clean up, even across an unexpected shutdown.
    if hasattr(os, "O_TMPFILE"):
        try:
            fd = os.open(".", os.O_TMPFILE | os.O_RDWR, 0o600, dir_fd=directory)
        except OSError as exc:
            if exc.errno not in (errno.EOPNOTSUPP, errno.EINVAL, errno.EISDIR):
                raise
        else:
            with os.fdopen(fd, "w+b") as stream:
                yield stream, "/proc/self/fd/%d" % fd
            return
    # Portable fallback. Never unlink a different entry at the same name.
    name = ".ming-copy-" + secrets.token_hex(16)
    fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    with os.fdopen(fd, "w+b") as stream:
        try:
            yield stream, name
        finally:
            entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if os.path.samestat(entry, os.fstat(fd)):
                os.unlink(name, dir_fd=directory)


class CopyUncertain(ValueError):
    """Publication may have happened. Keep the pending record for review."""


def _copy(plan, token, progress):
    import hashlib
    token.raise_if_cancelled()
    size = plan.original[2]
    _check_file(plan.source, plan.original)
    root = discover(Path.home()).destination(plan.name, size, plan.root)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(plan.source, flags), "rb") as reader:
        if _signature(os.fstat(reader.fileno())) != plan.original:
            raise ValueError("原文件已变化，请重新预览。")
        directory = os.open(root.path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        published = False
        try:
            current = os.fstat(directory)
            if (current.st_dev, current.st_ino) != (root.device, root.inode):
                raise ValueError("目标空间已变化，请刷新后重试。")
            with _temporary_copy(directory) as (writer, name):
                copied = 0
                digest = hashlib.sha256()
                while copied < size:
                    token.raise_if_cancelled()
                    chunk = reader.read(min(MIB, size - copied))
                    if not chunk:
                        raise ValueError("原文件已变化，请重新预览。")
                    writer.write(chunk)
                    digest.update(chunk)
                    copied += len(chunk)
                    if progress:
                        progress(copied, size)
                writer.flush()
                os.fsync(writer.fileno())
                writer.seek(0)
                written = os.fstat(writer.fileno())
                if written.st_size != size or _digest(writer, token) != digest.hexdigest():
                    raise ValueError("副本校验失败，请检查磁盘后重试。")
                # Recheck membership and collisions, without charging the
                # already allocated bytes a second time or switching roots.
                current_inventory = discover(Path.home())
                if current_inventory.offline:
                    raise CopyUncertain("复制时存储空间离线。请重新连接，检查保存位置后再预览。")
                current_inventory.destination(plan.name, 0, root)
                if not os.path.samestat(current, root.path.lstat()):
                    raise ValueError("目标空间已变化，请重新连接并预览。")
                _check_file(plan.source, plan.original)
                token.raise_if_cancelled()
                anonymous = name.startswith("/")
                ready = os.stat(name, dir_fd=directory, follow_symlinks=anonymous)
                if _signature(written) != _signature(ready):
                    raise ValueError("临时文件已变化，请重新预览。")
                try:
                    os.link(name, plan.name, src_dir_fd=directory, dst_dir_fd=directory,
                            follow_symlinks=anonymous)
                    published = True
                except FileExistsError:
                    raise FileExistsError("已有同名文件，请重新预览或另选位置。") from None
            os.fsync(directory)
            final = os.stat(plan.name, dir_fd=directory, follow_symlinks=False)
            if (_signature(final)[:4] != _signature(written)[:4] or final.st_nlink != 1
                    or not os.path.samestat(current, root.path.lstat())):
                raise CopyUncertain("副本或目标空间已变化，请检查保存位置。")
            if _signature(plan.source.lstat()) != plan.original:
                raise CopyUncertain("保存时原文件已变化，请检查原件和副本。")
            return CopyRecord(plan.source, plan.target, plan.original, (root.device, root.inode),
                              _signature(final), digest.hexdigest())
        except OSError as exc:
            if published:
                raise CopyUncertain("无法确认副本已保存，请重新连接并检查目标文件夹。") from exc
            if exc.errno in (errno.EIO, errno.ENODEV, errno.ENXIO, errno.ESTALE):
                raise CopyUncertain("复制时磁盘连接中断。请重新连接并检查保存位置。") from exc
            raise
        finally:
            os.close(directory)


def copy_file(source_uri, token, progress=None):
    """Compatibility entry point. Unconfirmed conflicts always fail."""
    return _copy(preview_copy(source_uri, keep_both=False), token, progress).target.as_uri()


class InvalidCopyRecord(ValueError):
    def __init__(self, signature):
        super().__init__("复制记录损坏。清除记录后可以重新复制，原件和副本都会保留。")
        self.signature = signature


def read_copy_record(data_dir):
    path = data_dir / "ming-os/storage-copy.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o077 or info.st_size > 65536):
            raise ValueError("复制记录的权限或大小异常。")
        try:
            data = json.loads(stream.read(65537))
            if data is None:
                return None
            record = CopyRecord(Path(data["source"]), Path(data["target"]), tuple(data["original"]),
                                tuple(data["directory"]), tuple(data["copied"]), data["digest"])
            if (not all(p.is_absolute() and p.name and ".." not in p.parts and str(p).isprintable()
                        for p in (record.source, record.target))
                    or record.source == record.target or len(record.directory) != 2
                    or len(record.original) != 5 or len(record.copied) not in (0, 5)
                    or not all(type(n) is int for n in record.original + record.directory + record.copied)
                    or (not record.pending and (record.original[:2] == record.copied[:2]
                        or record.copied[0] != record.directory[0] or record.original[2] != record.copied[2]))
                    or not re.fullmatch("" if record.pending else "[0-9a-f]{64}", record.digest)):
                raise ValueError()
            return record
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise InvalidCopyRecord(_signature(info)) from exc


@contextmanager
def _copy_log(data_dir):
    import tempfile
    # Multiple Ming Files windows share a single most recent copy.
    folder = data_dir / "ming-os"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("其他窗口正在处理副本，请稍后再试。") from None

        def save(record):
            with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as stream:
                try:
                    json.dump(asdict(record) if record else None, stream, default=str)
                    stream.flush()
                    os.fsync(stream.fileno())
                    os.replace(stream.name, folder / "storage-copy.json")
                except Exception:
                    Path(stream.name).unlink(missing_ok=True)
                    raise
                os.fsync(fd)

        yield save
    finally:
        os.close(fd)


def commit_copy(plan, data_dir, token, progress=None, recover=None):
    with _copy_log(data_dir) as save:
        previous = read_copy_record(data_dir)
        state = data_dir / "ming-os/storage-copy.json"
        if state.exists() and state.samefile(plan.source):
            raise ValueError("无法复制正在使用的复制记录。")
        if recover and (recover != previous or not recover.pending or recover.source != plan.source):
            raise ValueError("复制记录已变化，请重新查看上次复制。")
        if previous and previous.pending and not recover:
            raise CopyUncertain("上次复制可能中断。请先检查保存位置，再重新预览或清除记录。")
        token.raise_if_cancelled()
        save(CopyRecord(plan.source, plan.target, plan.original, (plan.root.device, plan.root.inode)))
        try:
            record = _copy(plan, token, progress)
        except CopyUncertain:
            raise
        except Exception:
            save(previous)
            raise
        try:
            save(record)
        except OSError as exc:
            raise CopyUncertain("副本已写入，但未能保存撤销记录。请先检查目标文件夹。") from exc
        return record


def clear_copy_record(record, data_dir):
    with _copy_log(data_dir) as save:
        try:
            current = read_copy_record(data_dir)
            matches = current == record
        except InvalidCopyRecord as error:
            matches = isinstance(record, InvalidCopyRecord) and error.signature == record.signature
        if not matches:
            raise ValueError("复制记录已更新，请重新查看。")
        save(None)


def check_copy_location(record):
    inventory = discover(Path.home())
    for root in inventory.eligible:
        if (root.path == record.target.parent and (root.device, root.inode) == record.directory
                and not inventory.invalid and record.target not in inventory.boundaries):
            info = root.path.lstat()
            if stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == record.directory:
                return root.path
    raise ValueError("原目标空间离线或已变化。请重新连接并检查空间设置。")


def undo_copy(record, data_dir, token, trash):
    """Allow only the last verified copy to go to trash. Never fall back to delete."""
    with _copy_log(data_dir) as save:
        if not record or record.pending or read_copy_record(data_dir) != record:
            raise ValueError("未找到可撤销的副本，请重新查看上次复制。")
        check_copy_location(record)
        for path, identity in ((record.source, record.original), (record.target, record.copied)):
            token.raise_if_cancelled()
            _check_file(path, identity)
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as reader:
                if _signature(os.fstat(fd)) != identity or _digest(reader, token) != record.digest:
                    raise ValueError("原件或副本内容已变化，无法安全撤销。")
        check_copy_location(record)
        _check_file(record.source, record.original)
        _check_file(record.target, record.copied)
        token.raise_if_cancelled()
        trash(record.target.as_uri(), token)
        try:
            save(None)
        except OSError as exc:
            raise ValueError("副本已移到回收站，但复制记录未更新。请稍后清除记录。") from exc


def mounts(source=Path("/proc/self/mountinfo")):
    result = {}
    with source.open(encoding="utf-8", errors="surrogateescape") as stream:
        for line in stream:
            fields, separator, fs = line.partition(" - ")
            parts = fields.split()
            if separator and len(parts) >= 6 and fs.split():
                path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), parts[4])
                result[Path(path)] = (parts[2], parts[3], fs.split()[0], parts[5].split(","))
    return result


def fixed_disk(number, sysfs=Path("/sys/dev/block")):
    """Return SSD/HDD or None when physical origin cannot be proven."""
    try:
        node = (sysfs / number).resolve(strict=True)
        if any(p.startswith(("usb", "mmc", "virtual", "firewire", "thunderbolt")) for p in node.parts):
            return None
        drive = node.parent if (node / "partition").exists() else node
        if (drive / "removable").read_text().strip() != "0":
            return None
        speed = (drive / "queue/rotational").read_text().strip()
        return {"0": True, "1": False}.get(speed)
    except (OSError, RuntimeError, ValueError):
        return None


def inspect_root(path, mountpoint, table, uuid=None):
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path:
        raise ValueError("数据目录不可用")
    fs = os.statvfs(path)
    block = fs.f_frsize or fs.f_bsize
    # Kernel-reserved blocks are not user capacity.
    available = max(0, fs.f_bavail) * block
    total = max(0, fs.f_blocks - fs.f_bfree) * block + available
    number = "%d:%d" % (os.major(info.st_dev), os.minor(info.st_dev))
    disk, source, kind, options = table.get(mountpoint, ("", "", "", ()))
    protected = {entry[0] for point, entry in table.items()
                 if point == Path("/") or point.parts[1:2] in (("boot",), ("usr",), ("var",), ("recovery",))}
    internal = (disk == number and source == "/" and disk not in protected
                and kind in {"ext4", "xfs"} and "rw" in options
                and not fs.f_flag & os.ST_RDONLY and os.access(path, os.W_OK | os.X_OK | os.R_OK))
    fast = fixed_disk(disk) if internal else None
    if uuid is not None:
        device = (Path("/dev/disk/by-uuid") / uuid).stat()
        if not (fast is not None and stat.S_ISBLK(device.st_mode) and device.st_rdev == info.st_dev
                and info.st_uid == os.getuid() and path not in table
                and not any((mountpoint / marker).exists()
                            for marker in ("etc/os-release", "Windows", "EFI", "boot", "Recovery"))):
            raise ValueError("已加入的空间无法核实")
    return Root(path, info.st_dev, info.st_ino, total, available, bool(fast), fast is not None)


def _preferences(home):
    return home / ".config/ming-os/personal-storage.json"


def personal_roots(home):
    """Only store filesystem UUIDs and direct child names, never mount paths."""
    try:
        data = json.loads(_preferences(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    if not isinstance(data, dict) or len(data) > 16:
        raise ValueError("个人空间配置无效。")
    for uuid, name in data.items():
        if (not UUID.fullmatch(uuid) or not isinstance(name, str) or not name
                or name.startswith(".") or "/" in name or not name.isprintable()):
            raise ValueError("个人空间名称或设备编号无效。")
    return tuple(data.items())


def _write_preferences(home, entries):
    import tempfile
    path = _preferences(home)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as stream:
            temp = Path(stream.name)
            json.dump(entries, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()


def _mounted_data(table):
    import pwd
    name = pwd.getpwuid(os.getuid()).pw_name
    parents = {Path("/mnt"), Path("/mnt/ming-storage"),
               Path("/media") / name, Path("/run/media") / name}
    numbers = {}
    for point, (number, source, kind, options) in table.items():
        if (point.parent in parents and source == "/" and kind in ("ext4", "xfs")
                and "rw" in options and fixed_disk(number) is not None):
            numbers.setdefault(number, []).append(point)
    if not numbers:
        return {}
    result = {}
    for entry in Path("/dev/disk/by-uuid").iterdir():
        if not UUID.fullmatch(entry.name):
            continue
        try:
            info = entry.stat()
        except OSError:
            continue
        number = "%d:%d" % (os.major(info.st_rdev), os.minor(info.st_rdev))
        if stat.S_ISBLK(info.st_mode) and len(numbers.get(number, ())) == 1:
            result[entry.name] = numbers[number][0]
    return result


def join_folder(home, path):
    """Opt in an existing private data directory. Never mount or create it."""
    if (not path or not path.is_absolute() or path.name.startswith(".")
            or not path.name.isprintable() or path.resolve(strict=True) != path):
        raise ValueError("请选择已挂载内置盘上的普通文件夹。")
    table = mounts()
    uuid = next((u for u, point in _mounted_data(table).items() if path.parent == point), None)
    if not uuid:
        raise ValueError("请在已挂载内置数据盘的根目录选择自己的文件夹。支持 ext4 和 XFS。")
    root = inspect_root(path, path.parent, table, uuid)
    if path.stat().st_mode & 0o077:
        raise ValueError("请选择仅自己有权访问的个人文件夹。")
    inventory = discover(home)
    if inventory.invalid or inventory.offline:
        raise ValueError("请先处理离线空间或无效配置。")
    if any(r.device == root.device for r in inventory.roots):
        raise ValueError("该数据盘已经加入。")
    entries = dict(personal_roots(home))
    if len(entries) >= 16:
        raise ValueError("已达到个人空间数量上限。")
    entries[uuid] = path.name
    _write_preferences(home, entries)


def leave_folder(home, uuid, expected):
    entries = dict(personal_roots(home))
    if entries.get(uuid) != expected or uuid not in entries:
        raise ValueError("空间配置已改变，请刷新后重试。")
    del entries[uuid]
    _write_preferences(home, entries)


def discover(home, config=Path("/etc/ming-os/storage27.json")):
    try:
        table = mounts()
    except OSError:
        table = {}
    roots = []
    try:
        point = home if home in table else home.parent
        roots.append(inspect_root(home, point, table))
    except (OSError, RuntimeError, ValueError):
        pass
    invalid = False
    try:
        joined = json.loads(config.read_text(encoding="utf-8"))["joined"]
        if not isinstance(joined, list) or len(joined) > 32 or not all(
                isinstance(item, str) and UUID.fullmatch(item) for item in joined):
            raise ValueError()
    except FileNotFoundError:
        joined = []
    except (ValueError, KeyError, TypeError, OSError):
        joined, invalid = [], True
    offline = 0
    for uuid in dict.fromkeys(joined):
        point = Path("/mnt/ming-storage") / uuid
        try:
            if point not in table:
                raise ValueError()
            import pwd
            root = inspect_root(point / pwd.getpwuid(os.getuid()).pw_name, point, table, uuid)
            if all(item.device != root.device for item in roots):
                roots.append(root)
        except (OSError, RuntimeError, ValueError, KeyError):
            offline += 1
    personal = ()
    try:
        personal = personal_roots(home)
        points = _mounted_data(table) if personal else {}
    except (OSError, ValueError, RuntimeError):
        points, invalid = {}, True
    for uuid, name in personal:
        try:
            point = points[uuid]
            path = point / name
            root = inspect_root(path, point, table, uuid)
            if path.stat().st_mode & 0o077 or any(r.device == root.device for r in roots):
                raise ValueError("目录权限或设备已改变")
            roots.append(root)
        except (KeyError, ValueError, RuntimeError, OSError):
            offline += 1
    return Inventory(tuple(roots), frozenset(table), offline, invalid, personal)


def local_path(uri):
    parsed = urlsplit(uri)
    if parsed.scheme == "file" and not parsed.netloc and parsed.path.startswith("/"):
        try:
            path = Path(unquote(parsed.path, errors="strict"))
        except UnicodeError:
            return None
        if ".." not in path.parts and "\0" not in str(path):
            return path
    return None


def read_stars(file):
    try:
        result = json.loads(file.read_text(encoding="utf-8"))
        if isinstance(result, list):
            return [uri for uri in result if isinstance(uri, str) and uri.startswith("file:///")][:1000]
    except (OSError, ValueError):
        pass
    return []


def toggle_star(file, uri):
    import tempfile
    items = read_stars(file)
    if uri in items:
        items.remove(uri)
    else:
        if len(items) >= 1000:
            raise ValueError("最多收藏 1000 个项目。")
        items.insert(0, uri)
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=file.parent, delete=False) as out:
        json.dump(items, out)
    os.replace(out.name, file)
    return uri in items


def recent_uris(file):
    from datetime import datetime
    import heapq
    import xml.etree.ElementTree as ET
    try:
        if file.stat().st_size > 4 * MIB:
            return []
        nodes = ET.parse(file).iter("bookmark")
        def order(node):
            try:
                stamp = node.get("visited") or node.get("modified") or ""
                return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            except (ValueError, OverflowError, OSError):
                return 0
        return [node.get("href", "") for node in heapq.nlargest(256, nodes, key=order)]
    except (OSError, ET.ParseError, LookupError, ValueError):
        return []


@dataclass
class Snapshot:
    inventory: Inventory
    usage: dict
    partial: bool = False
    modified_fallback: bool = False
    interrupted: bool = False


def walk(snapshot, token, recursive, show_hidden, limit, seconds):
    """Never descend through symlinks, nested mounts, or a replaced directory."""
    deadline = time.monotonic() + seconds
    pending = [(root.path, root.device, root.inode) for root in snapshot.inventory.roots]
    visited = 0
    while pending:
        path, device, inode = pending.pop()
        token.raise_if_cancelled()
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                current = os.fstat(fd)
                if (device, inode) != (current.st_dev, current.st_ino):
                    snapshot.partial = True
                    continue
                with os.scandir(fd) as entries:
                    for entry in entries:
                        visited += 1
                        if visited > limit or (visited % 64 == 0 and time.monotonic() > deadline):
                            snapshot.partial = True
                            return
                        if visited % 256 == 0:
                            time.sleep(.002)
                        token.raise_if_cancelled()
                        if not show_hidden and entry.name.startswith("."):
                            continue
                        child = path / entry.name
                        if child in snapshot.inventory.boundaries:
                            continue
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            snapshot.partial = True
                            continue
                        if info.st_dev != device:
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            if recursive and len(pending) < 4096:
                                pending.append((child, device, info.st_ino))
                            elif recursive:
                                snapshot.partial = True
                        elif not stat.S_ISREG(info.st_mode):
                            continue
                        yield child, info
            finally:
                os.close(fd)
        except OSError:
            snapshot.partial = True


def find_entry(uri, inventory, show_hidden):
    try:
        path = local_path(uri)
        if not path:
            return None
        for root in inventory.roots:
            if root.path not in path.parents:
                continue
            rel = path.relative_to(root.path)
            if not show_hidden and any(name.startswith(".") for name in rel.parts):
                return None
            if any(p in inventory.boundaries for p in (path, *rel_parents(path, root.path))):
                return None
            info = path.lstat()
            if (info.st_dev == root.device and path.resolve(strict=True) == path
                    and (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
                return path, info
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def rel_parents(path, root):
    for parent in path.parents:
        if parent == root:
            break
        yield parent


def query(request, token, item_class, home, data_dir):
    import heapq
    import mimetypes
    inventory = discover(home)
    snapshot = Snapshot(inventory, {})
    uri = request.uri
    needle = request.search_text.casefold()
    overview = uri == HOME and not needle
    if overview:
        try:
            record = read_copy_record(data_dir)
            snapshot.interrupted = bool(record and record.pending)
        except (OSError, ValueError):
            snapshot.interrupted = True
    recent = overview or uri == RECENT
    entries = []
    if recent or uri == STARRED:
        uris = (recent_uris(data_dir / "recently-used.xbel") if recent
                else read_stars(data_dir / "ming-os/files-stars.json"))
        for link in dict.fromkeys(uris):
            token.raise_if_cancelled()
            match = find_entry(link, inventory, request.show_hidden)
            if match and (not recent or stat.S_ISREG(match[1].st_mode)):
                entries.append(match)
                if overview and len(entries) == 5:
                    break
    if recent and not entries:
        snapshot.modified_fallback = True
    if overview or snapshot.modified_fallback or (not recent and uri != STARRED):
        newest = []
        counted = set()
        devices = {root.device for root in inventory.eligible}
        recursive = uri != ALL or bool(needle)
        for path, info in walk(snapshot, token, recursive, request.show_hidden,
                               10000 if overview else 100000, 1.5 if overview else 12):
            directory = stat.S_ISDIR(info.st_mode)
            if recent:
                if directory:
                    continue
                key = info.st_dev, info.st_ino
                if overview and info.st_dev in devices and key not in counted:
                    counted.add(key)
                    kind = category(path)
                    snapshot.usage[kind] = snapshot.usage.get(kind, 0) + info.st_blocks * 512
                if snapshot.modified_fallback:
                    heapq.heappush(newest, (info.st_mtime, path, info))
                    if len(newest) > (5 if overview else 256):
                        heapq.heappop(newest)
                continue
            if needle and needle not in path.name.casefold():
                continue
            if uri == LARGE and (directory or info.st_size < 100 * MIB):
                continue
            if uri not in {ALL, HOME, LARGE} and (directory or uri != "ming:///" + category(path)):
                continue
            if len(entries) >= 5000:
                snapshot.partial = True
                break
            entries.append((path, info))
        if snapshot.modified_fallback:
            entries = [(path, info) for _, path, info in sorted(newest, reverse=True)]
    items = []
    for path, info in entries:
        token.raise_if_cancelled()
        if needle and needle not in path.name.casefold():
            continue
        name = path.name.encode("utf-8", "replace").decode()
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        items.append(item_class(path.as_uri(), name, name, stat.S_ISDIR(info.st_mode),
                                path.name.startswith("."), info.st_size, info.st_mtime,
                                content_type, content_type.split("/")[0] + "-x-generic-symbolic"))
    return items, snapshot
