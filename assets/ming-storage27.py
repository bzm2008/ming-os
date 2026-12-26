"""Read-only discovery and bounded, cancellable queries for Ming Files.

The optional administrator allowlist /etc/ming-os/storage27.json contains
{"joined": ["<filesystem UUID>", ...]}. A joined ext4/XFS filesystem must
already be mounted at /mnt/ming-storage/<UUID> and have an existing private
<login> directory. We never set up directories, mount devices or move files.
"""

from dataclasses import dataclass
from datetime import datetime
import heapq
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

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

    def destination(self, name, size):
        if not name or name in (".", "..") or "/" in name or size < 0:
            raise ValueError("文件名或大小无效。")
        if self.offline or self.invalid:
            raise ValueError("有已加入的空间离线或配置异常。请重新连接或用“复制到…”选择位置。")
        if not self.eligible:
            raise ValueError("没有可自动分配的独立数据空间。请用“复制到…”选择文件夹。")
        if any(os.path.lexists(root.path / name) for root in self.roots):
            raise FileExistsError("我的存储已有同名项目，请先改名或另选位置。")
        choices = [root for root in self.eligible if root.budget >= size]
        if not choices:
            raise ValueError("单个空间不足，已保留安全余量。请清理大文件或另选位置。")
        return max(choices, key=lambda root: (root.budget, root.fast) if size >= 512 * MIB
                   else (root.fast, root.budget))


def copy_file(source_uri, token, progress=None):
    """Publish complete copies only, never overwrite a file created mid-copy."""
    source = local_path(source_uri)
    if not source or not stat.S_ISREG(source.lstat().st_mode):
        raise ValueError("只支持本地普通文件。请用“复制到…”选择文件夹。")
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as reader:
        initial = os.fstat(reader.fileno())
        if not stat.S_ISREG(initial.st_mode):
            raise ValueError("源文件已变化。")
        target = discover(Path.home()).destination(source.name, initial.st_size)
        # Pin the verified directory through the whole copy. A disappearing
        # mount must never redirect writes to its empty mountpoint.
        directory = os.open(target.path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            current = os.fstat(directory)
            if (current.st_dev, current.st_ino) != (target.device, target.inode):
                raise ValueError("目标空间已变化，请刷新后重试。")
            token.raise_if_cancelled()
            name = ".ming-copy-" + secrets.token_hex(16)
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            try:
                with os.fdopen(out, "wb") as writer:
                    copied = 0
                    while copied < initial.st_size:
                        token.raise_if_cancelled()
                        chunk = reader.read(min(MIB, initial.st_size - copied))
                        if not chunk:
                            break
                        writer.write(chunk)
                        copied += len(chunk)
                        if progress:
                            progress(copied, initial.st_size)
                    writer.flush()
                    os.fsync(writer.fileno())
                final = os.fstat(reader.fileno())
                if (copied != initial.st_size or copied != final.st_size
                        or initial.st_mtime_ns != final.st_mtime_ns):
                    raise ValueError("复制时源文件发生变化，请重试。")
                token.raise_if_cancelled()
                try:
                    os.link(name, source.name, src_dir_fd=directory, dst_dir_fd=directory)
                except FileExistsError:
                    raise FileExistsError("已有同名文件，请改名或另选位置。") from None
            finally:
                os.unlink(name, dir_fd=directory)
            # The file data is already durable. Also persist the final directory entry.
            try:
                os.fsync(directory)
            except OSError as exc:
                raise ValueError("已写入文件，但无法确认目录已保存。请检查目标空间后再操作。") from exc
            return (target.path / source.name).as_uri()
        finally:
            os.close(directory)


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
        path = Path(unquote(parsed.path))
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
    inventory = discover(home)
    snapshot = Snapshot(inventory, {})
    uri = request.uri
    needle = request.search_text.casefold()
    overview = uri == HOME and not needle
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
