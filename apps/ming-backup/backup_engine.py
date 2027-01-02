"""Local-only backup, verified restore and import. No mount or system changes."""
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from datetime import datetime
import errno
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import uuid
from zipfile import BadZipFile, ZipFile, ZIP_STORED

VERSION = "ming-backup/1"
MAX_FILES = 100_000
MAX_MANIFEST = 32 * 1024 * 1024
BLOCK = 1024 * 1024
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
CREATE = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
CHANGED = "文件或磁盘已变化，请重新预览。"
CORRUPT = "备份格式不受支持或内容损坏，请选择完整的铭备 ZIP 文件。"


class BackupError(Exception):
    pass


@dataclass(frozen=True)
class Entry:
    path: str
    size: int
    digest: str = ""
    identity: tuple = ()
    data: bytes | None = None
    mtime_ns: int | None = None
    source_name: str = ""


class Skipped:
    """Bound memory for directories with many excluded items."""

    def __init__(self):
        self.count = 0
        self.examples = []

    def add(self, path):
        self.count += 1
        if len(self.examples) < 3:
            self.examples.append(path)


@dataclass(frozen=True)
class Plan:
    mode: str
    source: Path
    destination: Path
    origin_id: tuple
    target_id: tuple
    name: str
    entries: tuple
    skipped: int
    notes: tuple
    free: int
    required: int
    collision: bool

    @property
    def total(self):
        return sum(item.size for item in self.entries)

    @property
    def output(self):
        return self.destination / self.name


def report(phase, done=0, total=0):
    """Callbacks may raise BackupError to cancel between blocks."""


def valid(path):
    return (isinstance(path, str) and path.isprintable() and "\\" not in path
            and len(path.encode("utf-8")) <= 3072 and len(path.split("/")) <= 80
            and all(p and p not in (".", "..") and ":" not in p and len(p.encode()) <= 255
                    for p in path.split("/")))


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def directory(parent, relative="", create=False):
    """Open each component relative to an anchored directory, never following links."""
    if relative and not valid(relative):
        raise BackupError("路径过长，或含有不支持的字符。")
    fd = os.dup(parent) if isinstance(parent, int) else os.open(parent, DIRECTORY)
    try:
        for part in relative.split("/") if relative else ():
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def read_file(parent, item):
    folder, _, name = (item.source_name or item.path).rpartition("/")
    with directory(parent, folder) as fd:
        current = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(current.st_mode) or identity(current) != item.identity:
            raise BackupError(CHANGED)
        with os.fdopen(os.open(name, READ, dir_fd=fd), "rb") as stream:
            if identity(os.fstat(stream.fileno())) != item.identity:
                raise BackupError(CHANGED)
            yield stream
            if identity(os.fstat(stream.fileno())) != item.identity:
                raise BackupError(CHANGED)


def walk(root, prefix, skipped, progress, accept=None):
    """Yield visible files only for import. Full backups include hidden files."""
    with directory(root, prefix) as folder, os.scandir(folder) as children:
        device = os.fstat(root).st_dev
        for child in children:
            progress("正在整理文件清单")
            path = prefix + "/" + child.name if prefix else child.name
            if not valid(path):
                raise BackupError("发现过长的路径或不支持的文件名，请缩小选择范围，或调整文件名。")
            info = child.stat(follow_symlinks=False)
            if info.st_dev != device or (accept and child.name.startswith(".")):
                skipped.add(path)
            elif stat.S_ISDIR(info.st_mode):
                yield from walk(root, path, skipped, progress, accept)
            elif stat.S_ISREG(info.st_mode) and (not accept or accept(path)):
                yield Entry(path, info.st_size, identity=identity(info), mtime_ns=info.st_mtime_ns)
            else:
                skipped.add(path)


def unique(items):
    result = []
    seen = set()
    for item in items:
        if not valid(item.path) or item.path in seen:
            raise BackupError("清单中有重复或无效的文件名。")
        seen.add(item.path)
        result.append(item)
        if len(result) > MAX_FILES:
            raise BackupError("一次最多处理 10 万个文件，请分批操作。")
    if not result:
        raise BackupError("没有找到可处理的文件。请检查所选文件夹和范围。")
    for path in seen:
        while "/" in path:
            path = path.rpartition("/")[0]
            if path in seen:
                raise BackupError("同一路径被同时用作文件和文件夹。")
    return tuple(sorted(result, key=lambda file: file.path))


def transfer(stream, item, progress, phase, done, total, output=None):
    sha = hashlib.sha256()
    remaining = item.size
    progress(phase, done, total)
    while remaining:
        chunk = stream.read(min(remaining, BLOCK))
        if not chunk:
            raise BackupError(CHANGED)
        remaining -= len(chunk)
        sha.update(chunk)
        if output is not None:
            output.write(chunk)
        progress(phase, done + item.size - remaining, total)
    if stream.read(1):
        raise BackupError(CHANGED)
    digest = sha.hexdigest()
    if item.digest and digest != item.digest:
        raise BackupError(f"校验未通过：{item.path}")
    return digest


def manifest(entries):
    content = {"format": VERSION, "files": [
        {"path": i.path, "size": i.size, "sha256": i.digest, "mtime_ns": i.mtime_ns} for i in entries]}
    data = json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode()
    if len(data) > MAX_MANIFEST:
        raise BackupError("文件清单过大，请分批备份。")
    return data


def archive_entries(archive):
    members = archive.infolist()
    if (not 2 <= len(members) <= MAX_FILES + 1
            or members[-1].filename != "manifest.json" or members[-1].file_size > MAX_MANIFEST
            or any(i.compress_type != ZIP_STORED or i.flag_bits & 1 or i.compress_size != i.file_size
                   or i.filename != i.orig_filename or stat.S_ISLNK(i.external_attr >> 16)
                   for i in members)):
        raise BackupError(CORRUPT)
    data = json.loads(archive.read(members[-1]))
    if (not isinstance(data, dict) or data.get("format") != VERSION
            or not isinstance(data.get("files"), list) or len(data["files"]) != len(members) - 1):
        raise BackupError(CORRUPT)
    items = []
    for row, member in zip(data["files"], members):
        if (not isinstance(row, dict) or not valid(row.get("path"))
                or member.filename != "files/" + row["path"]
                or type(row.get("size")) is not int or row["size"] != member.file_size
                or not isinstance(row.get("sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", row["sha256"])):
            raise BackupError(CORRUPT)
        modified = row.get("mtime_ns")
        if modified is not None and (type(modified) is not int or abs(modified) >= 2 ** 63):
            raise BackupError(CORRUPT)
        items.append(Entry(row["path"], row["size"], row["sha256"], mtime_ns=modified))
    return unique(items)


class BoundedReader:
    """Reject oversized ZIP metadata before the ZIP library allocates it."""

    def __init__(self, stream):
        self.stream = stream
        self.seek = stream.seek
        self.tell = stream.tell
        self.seekable = stream.seekable
        self.size = os.fstat(stream.fileno()).st_size

    def read(self, size=-1):
        if (self.size - self.tell() if size < 0 else size) > MAX_MANIFEST + 16 * BLOCK:
            raise BackupError(CORRUPT)
        return self.stream.read(size)


@contextmanager
def archive_reader(stream):
    try:
        with ZipFile(BoundedReader(stream)) as archive:
            yield archive
    except (BadZipFile, ValueError, RuntimeError, EOFError, OverflowError) as exc:
        raise BackupError(CORRUPT) from exc


def verify(stream, progress, expected=None):
    with archive_reader(stream) as archive:
        entries = archive_entries(archive)
        if expected is not None and entries != tuple(expected):
            raise BackupError("写入的备份清单未通过回读校验。")
        total = sum(i.size for i in entries)
        done = 0
        for item in entries:
            with archive.open("files/" + item.path) as data:
                transfer(data, item, progress, "正在逐个校验备份", done, total)
            done += item.size
        return entries


def free_bytes(fd):
    info = os.fstatvfs(fd)
    if info.f_flag & os.ST_RDONLY:
        raise BackupError("目标磁盘只读，请选择可写的位置。")
    return info.f_bavail * info.f_frsize


def available_name(target, name, suffix=""):
    for number in range(1, 10001):
        candidate = name + (f"（{number}）" if number > 1 else "") + suffix
        try:
            os.stat(candidate, dir_fd=target, follow_symlinks=False)
        except FileNotFoundError:
            return candidate, number > 1
    raise BackupError("重名文件过多，请选择另一个位置。")


def selected(path):
    path = Path(path)
    if path.is_symlink():
        raise BackupError("请选择原始文件或目录，不能选择符号链接。")
    path = path.resolve(strict=True)
    if path == Path("/") or path.parts[1] in ("dev", "proc", "sys"):
        raise BackupError("请选择普通数据目录或铭备 ZIP 文件。")
    return path


def preview(mode, source, destination, groups=(), progress=report):
    if mode not in ("backup", "restore", "migrate"):
        raise BackupError("不支持此操作。")
    source, destination = selected(source), selected(destination)
    if destination.is_relative_to(source):
        raise BackupError("请在来源文件夹之外选择保存位置。")
    skipped, notes = Skipped(), []
    progress("正在检查磁盘空间")
    with directory(destination) as target:
        target_id = identity(os.fstat(target))[:2]
        free = free_bytes(target)
        if mode == "restore":
            info = source.lstat()
            origin_id = identity(info)
            with directory(source.parent) as base, read_file(base, Entry(
                    source.name, info.st_size, identity=origin_id)) as stream:
                entries = verify(stream, progress)
            name, collision = available_name(target, "恢复的文件")
        else:
            with directory(source) as root:
                origin_id = identity(os.fstat(root))[:2]
                if origin_id == target_id:
                    raise BackupError("来源和保存位置相同，请更换位置。")
                if mode == "migrate":
                    from windows_import import windows_files
                    entries = unique(windows_files(root, groups, skipped, notes, progress))
                    name, collision = available_name(target, "来自 Windows")
                else:
                    entries = unique(walk(root, "", skipped, progress))
                    title = datetime.now().strftime("铭备 %Y-%m-%d %H-%M-%S")
                    name, collision = available_name(target, title, ".zip")
                    if origin_id[0] == target_id[0]:
                        notes.append("来源与备份在同一文件系统。建议另存一份到外接硬盘。")
        total = sum(i.size for i in entries)
        if mode == "backup":
            overhead = len(manifest(entries)) + 64 * len(entries)
            if overhead > MAX_MANIFEST:
                raise BackupError("文件清单过大，请分批备份。")
            overhead += sum(200 + len(i.path.encode()) * 2 for i in entries)
        else:
            overhead = os.fstatvfs(target).f_frsize * len(entries)
        if skipped.count:
            notes.append("跳过的项目包括 " + "、".join(skipped.examples))
        return Plan(mode, source, destination, origin_id, target_id, name, entries,
                    skipped.count, tuple(notes), free, total + overhead + BLOCK, collision)


def write_archive(plan, root, fd, progress):
    total, done = plan.total, 0
    records = []
    with os.fdopen(os.dup(fd), "w+b") as raw:
        with ZipFile(raw, "w", compression=ZIP_STORED) as archive:
            for item in plan.entries:
                with read_file(root, item) as stream, archive.open(
                        "files/" + item.path, "w", force_zip64=True) as output:
                    digest = transfer(stream, item, progress, "正在备份", done, total, output)
                records.append(Entry(item.path, item.size, digest, mtime_ns=item.mtime_ns))
                done += item.size
            archive.writestr("manifest.json", manifest(records))
        raw.flush()
        os.fsync(raw.fileno())
        raw.seek(0)
        verify(raw, progress, records)


def write_copy(folder, item, source, progress, done, total):
    path, _, name = item.path.rpartition("/")
    with directory(folder, path, create=True) as parent:
        with os.fdopen(os.open(name, CREATE, 0o600, dir_fd=parent), "w+b") as out:
            digest = transfer(source, item, progress, "正在复制", done * 2, total * 2, out)
            out.flush()
            if item.mtime_ns is not None:
                os.utime(out.fileno(), ns=(item.mtime_ns, item.mtime_ns))
            os.fsync(out.fileno())
            out.seek(0)
            check = Entry(item.path, item.size, digest)
            transfer(out, check, progress, "正在回读副本", done * 2 + item.size, total * 2)
        os.fsync(parent)


def copy_entries(plan, root, folder, progress):
    total, done = plan.total, 0
    if plan.mode == "migrate":
        for item in plan.entries:
            with (read_file(root, item) if item.data is None else BytesIO(item.data)) as source:
                write_copy(folder, item, source, progress, done, total)
            done += item.size
    else:
        item = Entry(plan.source.name, plan.origin_id[2], identity=plan.origin_id)
        with read_file(root, item) as raw, archive_reader(raw) as archive:
            if archive_entries(archive) != plan.entries:
                raise BackupError(CHANGED)
            for item in plan.entries:
                with archive.open("files/" + item.path) as source:
                    write_copy(folder, item, source, progress, done, total)
                done += item.size
    os.fsync(folder)


def publish(target, temporary, name):
    """Atomic, same-volume publication. Never replace even an empty folder."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, exclusive = libc.renameatx_np, 4  # RENAME_EXCL
    else:
        rename, exclusive = libc.renameat2, 1  # RENAME_NOREPLACE on Debian
    if rename(target, os.fsencode(temporary), target, os.fsencode(name), exclusive):
        error = ctypes.get_errno()
        if error in (errno.EEXIST, errno.ENOTEMPTY):
            raise BackupError("有人新建了同名文件，请重新预览以保留两份。")
        if error in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise BackupError("此磁盘不支持安全保存，请改选其他本地磁盘。")
        raise OSError(error, os.strerror(error))


def execute(plan, progress=report):
    with directory(plan.destination) as target:
        if identity(os.fstat(target))[:2] != plan.target_id:
            raise BackupError(CHANGED)
        if free_bytes(target) < plan.required:
            raise BackupError("可用空间不足，请选择其他磁盘。")
        parent = plan.source.parent if plan.mode == "restore" else plan.source
        temporary = ".ming-backup-" + uuid.uuid4().hex + ".partial"
        with directory(parent) as root:
            if plan.mode != "restore" and identity(os.fstat(root))[:2] != plan.origin_id:
                raise BackupError(CHANGED)
            progress("正在准备写入")
            if plan.mode == "backup":
                staging = os.open(temporary, CREATE, 0o600, dir_fd=target)
            else:
                os.mkdir(temporary, 0o700, dir_fd=target)
                staging = os.open(temporary, DIRECTORY, dir_fd=target)

            def own_staging():
                current = os.stat(temporary, dir_fd=target, follow_symlinks=False)
                return os.path.samestat(current, os.fstat(staging))

            try:
                if plan.mode == "backup":
                    write_archive(plan, root, staging, progress)
                else:
                    copy_entries(plan, root, staging, progress)
                progress("正在完成校验")
                with directory(plan.destination) as current:
                    if identity(os.fstat(current))[:2] != plan.target_id or not own_staging():
                        raise BackupError(CHANGED)
                publish(target, temporary, plan.name)
                os.fsync(target)
            except Exception:
                # Never delete a collision or a replacement at our former staging path.
                try:
                    if own_staging():
                        if plan.mode == "backup":
                            os.unlink(temporary, dir_fd=target)
                        else:
                            shutil.rmtree(temporary, dir_fd=target)
                except OSError:
                    pass
                raise
            finally:
                os.close(staging)
    return plan.output
