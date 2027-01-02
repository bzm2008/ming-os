"""Explicit desktop-only plans. Pin directories, never overwrite, keep undo in memory."""
from contextlib import ExitStack, contextmanager
import ctypes
from dataclasses import dataclass
import itertools
import os
from pathlib import Path
import stat
import sys

FOLDER = "桌面图片"
SUFFIXES = set(".png .jpg .jpeg .gif .webp .heic .avif .bmp .tif .tiff".split())
MAX_PICTURES = 50


@dataclass(frozen=True)
class Change:
    before: str
    after: str
    fingerprint: tuple
    conflict: bool


@dataclass(frozen=True)
class Plan:
    root: Path
    root_id: tuple
    folder_id: tuple
    mode: str
    changes: tuple
    partial: bool = False
    created_folder: bool = False


@contextmanager
def directory(path, parent=None):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def identity(fd):
    info = os.fstat(fd)
    return info.st_dev, info.st_ino


def fingerprint(parent, name):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        return ()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def exists(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def preview(root, mode, prefix="照片"):
    if mode not in ("sort", "rename") or not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("请选择本机桌面。")
    prefix = prefix.strip()
    if mode == "rename" and (not prefix or not prefix.isprintable() or len(prefix) > 40
                             or "/" in prefix or prefix.startswith(".")):
        raise ValueError("前缀须为 1 至 40 个可见字符，不能包含斜杠或以点开头。")
    with ExitStack() as stack:
        desktop = stack.enter_context(directory(root))
        target, folder_id = desktop, ()
        if mode == "sort" and exists(desktop, FOLDER):
            target = stack.enter_context(directory(FOLDER, desktop))
            folder_id = identity(target)
            if folder_id[0] != identity(desktop)[0]:
                raise ValueError("目标位于其他磁盘，请在文件管理器中整理。")
        with os.scandir(desktop) as entries:
            names = [entry.name for entry in itertools.islice(entries, 1501)]
        changes = []
        partial = len(names) > 1500
        for name in sorted(names[:1500]):
            suffix = Path(name).suffix
            if name.startswith(".") or not name.isprintable() or suffix.lower() not in SUFFIXES:
                continue
            stamp = fingerprint(desktop, name)
            if not stamp or stamp[0] != identity(desktop)[0]:
                continue
            if len(changes) == MAX_PICTURES:
                partial = True
                break
            new = name if mode == "sort" else f"{prefix}-{len(changes) + 1:03d}{suffix}"
            conflict = (mode == "rename" or bool(folder_id)) and exists(target, new)
            changes.append(Change(name, new, stamp, conflict))
        return Plan(root, identity(desktop), folder_id, mode, tuple(changes), partial)


def move(source, old, target, new):
    # Atomic no-replace, including a destination created after preview. No
    # fallback to os.rename() because that can silently replace a user's file.
    libc = ctypes.CDLL(None, use_errno=True)
    mac = sys.platform == "darwin"
    rename = getattr(libc, "renameatx_np" if mac else "renameat2", None)
    if rename is None:
        raise OSError("系统不支持安全移动。")
    if rename(source, os.fsencode(old), target, os.fsencode(new), 4 if mac else 1):
        raise OSError(ctypes.get_errno(), "文件已更改或无法移动。")


def apply(plan, undo=False):
    """Return only successful changes as undo candidates, and every skipped name."""
    completed, skipped = [], []
    folder_id, created = plan.folder_id, plan.created_folder
    with ExitStack() as stack:
        desktop = stack.enter_context(directory(plan.root))
        if identity(desktop) != plan.root_id or plan.root.resolve(strict=True) != plan.root:
            raise ValueError("桌面位置已改变，请重新预览。")
        other = desktop
        if plan.mode == "sort" and plan.changes:
            if not folder_id:
                if undo:
                    raise ValueError("无法撤销未执行的操作。")
                os.mkdir(FOLDER, 0o700, dir_fd=desktop)
                created = True
            other = stack.enter_context(directory(FOLDER, desktop))
            if folder_id and identity(other) != folder_id:
                raise ValueError("目标文件夹已改变，请重新预览。")
            folder_id = identity(other)
        source, target = (other, desktop) if undo else (desktop, other)
        for item in plan.changes:
            old, new = (item.after, item.before) if undo else (item.before, item.after)
            try:
                if item.conflict or fingerprint(source, old) != item.fingerprint:
                    skipped.append(old)
                    continue
                move(source, old, target, new)
                completed.append(item)
            except OSError:
                skipped.append(old)
        if created and (undo or not completed):
            try:
                with directory(FOLDER, desktop) as check:
                    if identity(check) == folder_id:
                        os.rmdir(FOLDER, dir_fd=desktop)
            except OSError:
                pass  # Preserve a folder that now contains other files.
    return Plan(plan.root, plan.root_id, folder_id, plan.mode, tuple(completed),
                created_folder=created), skipped
