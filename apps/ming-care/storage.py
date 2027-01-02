"""User-only file operations. No recursive deletion or traversal through links."""
from contextlib import contextmanager
from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid


class CareError(Exception):
    pass


@dataclass(frozen=True)
class Item:
    path: str
    kind: str
    device: int
    inode: int
    size: int
    modified: int
    changed: int


VAULT = ".local/share/ming-care/items"
RULES = {
    "缩略图": (r"\.cache/thumbnails/(?:normal|large|x-large|xx-large)/[a-f0-9]{32}\.png", 7),
    "失败的预览记录": (r"\.cache/thumbnails/fail/gnome-thumbnail-factory/[a-f0-9]{32}\.png", 7),
    "字体缓存": (r"\.cache/fontconfig/[a-f0-9]{32}-(?:le|be)(?:32|64)\.cache-\d+", 30),
}
AREAS = [f".cache/thumbnails/{name}" for name in
         ("normal", "large", "x-large", "xx-large", "fail/gnome-thumbnail-factory")] + [".cache/fontconfig"]
ISOLATED = "文件隔离"


def valid_path(path):
    return (isinstance(path, str) and path and not path.startswith("/")
            and all(piece not in ("", ".", "..") for piece in path.split("/"))
            and path.isprintable())


@contextmanager
def directory(home, relative, create=False):
    """Anchor all descendants to directory handles, even during renames."""
    if relative and not valid_path(relative):
        raise CareError("目录不在允许的范围。")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(home, flags)
    try:
        for part in relative.split("/") if relative else ():
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            following = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = following
        yield fd
    finally:
        os.close(fd)


def snapshot(path, kind, info):
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise CareError("只支持自己拥有、没有其他硬链接的普通文件。")
    return Item(path, kind, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def in_scope(item):
    if not valid_path(item.path):
        return False
    if item.kind == ISOLATED:
        return not any(p.startswith(".") for p in item.path.split("/"))
    if item.kind not in RULES:
        return False
    pattern, days = RULES[item.kind]
    return bool(re.fullmatch(pattern, item.path)) and item.modified < time.time_ns() - days * 86400 * 10**9


@contextmanager
def source_file(home, path, kind):
    if not valid_path(path):
        raise CareError("请在个人文件夹内选择普通文件。")
    folder, _, name = path.rpartition("/")
    with directory(home, folder) as parent:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        item = snapshot(path, kind, info)
        if not in_scope(item):
            raise CareError("仅支持指定的缓存或个人文件夹内的非隐藏文件。")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as handle:
            if item != snapshot(path, kind, os.fstat(fd)):
                raise CareError("文件已变化，请重新检查。")
            yield parent, name, handle, item


def cache_preview(home, limit=500):
    items, skipped = [], 0
    for folder in AREAS:
        try:
            with directory(home, folder) as parent, os.scandir(parent) as entries:
                for entry in entries:
                    path = folder + "/" + entry.name
                    for kind, (pattern, _) in RULES.items():
                        if not re.fullmatch(pattern, path):
                            continue
                        try:
                            item = snapshot(path, kind, entry.stat(follow_symlinks=False))
                            if in_scope(item):
                                if len(items) >= limit:
                                    return items, skipped, True
                                items.append(item)
                        except (CareError, OSError):
                            skipped += 1
        except FileNotFoundError:
            continue
        except OSError:
            skipped += 1
    return items, skipped, False


@contextmanager
def vault(home, create=False):
    with directory(home, VAULT, create) as folder:
        info = os.fstat(folder)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise CareError("保管目录需要由当前用户独占，请检查权限。")
        yield folder


@contextmanager
def vault_slot(folder, key):
    fd = os.open(key, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise CareError("记录目录权限已变化。")
        yield fd
    finally:
        os.close(fd)


def stage(home, item):
    """One atomic, same-filesystem rename after persisting the recovery record."""
    with source_file(home, item.path, item.kind) as (parent, name, handle, current):
        if current != item:
            raise CareError("文件已变化，请重新检查。")
        with vault(home, True) as folder:
            if os.fstat(folder).st_dev != item.device:
                raise CareError("文件位于另一块磁盘，未移动。")
            key = uuid.uuid4().hex
            os.mkdir(key, 0o700, dir_fd=folder)
            slot = os.open(key, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            moved = False
            try:
                fd = os.open("record.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=slot)
                with os.fdopen(fd, "w", encoding="utf-8") as record:
                    json.dump(asdict(item), record)
                    record.flush()
                    os.fsync(fd)
                os.fsync(slot)
                os.fsync(folder)
                if snapshot(item.path, item.kind, os.stat(name, dir_fd=parent, follow_symlinks=False)) != item:
                    raise CareError("文件已变化，请重新检查。")
                os.rename(name, "data", src_dir_fd=parent, dst_dir_fd=slot)
                moved = True
                placed = os.stat("data", dir_fd=slot, follow_symlinks=False)
                if not os.path.samestat(placed, os.fstat(handle.fileno())):
                    # Source changed in the final rename window. Return that entry
                    # without ever overwriting anything that reappeared meanwhile.
                    os.link("data", name, src_dir_fd=slot, dst_dir_fd=parent, follow_symlinks=False)
                    os.unlink("data", dir_fd=slot)
                    moved = False
                    raise CareError("文件已变化，请重新检查。")
                if item.kind == ISOLATED:
                    os.fchmod(handle.fileno(), 0o600)
                os.fsync(slot)
                os.fsync(parent)
            finally:
                try:
                    if not moved:
                        try:
                            os.unlink("record.json", dir_fd=slot)
                        except FileNotFoundError:
                            pass
                        os.rmdir(key, dir_fd=folder)
                finally:
                    os.close(slot)
            return key


def read_item(slot):
    fd = os.open("record.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=slot)
    with os.fdopen(fd, "rb") as stream:
        snapshot("record.json", "record", os.fstat(fd))
        item = Item(**json.loads(stream.read(65536)))
    info = os.stat("data", dir_fd=slot, follow_symlinks=False)
    current = snapshot(item.path, item.kind, info)
    if not in_scope(item) or (current.device, current.inode, current.size, current.modified) != (
            item.device, item.inode, item.size, item.modified):
        raise CareError("文件记录与内容不一致，请手动核对。")
    return item


def stored_items(home):
    results, unreadable = [], 0
    try:
        with vault(home) as folder:
            for key in os.listdir(folder):
                if not re.fullmatch("[a-f0-9]{32}", key):
                    continue
                try:
                    with vault_slot(folder, key) as slot:
                        results.append((key, read_item(slot)))
                except (CareError, TypeError, ValueError, OSError):
                    unreadable += 1
    except FileNotFoundError:
        pass
    return results, unreadable


def recover(home, key, expected, purge=False):
    if not re.fullmatch("[a-f0-9]{32}", key):
        raise CareError("记录不存在。")
    with vault(home) as folder, vault_slot(folder, key) as slot:
        item = read_item(slot)
        if item != expected:
            raise CareError("内容已变化，请重新选择。")
        if purge:
            if item.kind not in RULES:
                raise CareError("只能清空已暂存的缓存。")
        else:
            target, _, name = item.path.rpartition("/")
            with directory(home, target, create=item.kind != ISOLATED) as parent:
                try:
                    os.link("data", name, src_dir_fd=slot, dst_dir_fd=parent, follow_symlinks=False)
                except FileExistsError as error:
                    raise CareError("原位置已有同名文件，保留两份，请先处理冲突。") from error
                os.fsync(parent)
        os.unlink("data", dir_fd=slot)
        os.unlink("record.json", dir_fd=slot)
        os.rmdir(key, dir_fd=folder)
        os.fsync(folder)
