"""Version-safe handoff to mature desktop Office editors."""
from pathlib import Path
import os
import shutil
import stat
import subprocess
import tempfile
from .core import KINDS, WorkbenchError
from .export import save_new

ENGINES = {
    "docx": ("Writer", "--writer"),
    "xlsx": ("Calc", "--calc"),
    "pptx": ("Impress", "--impress"),
    "pdf": ("Draw", "--draw"),
}


def _private_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    attrs = path.lstat()
    if not stat.S_ISDIR(attrs.st_mode) or attrs.st_uid != os.getuid() or stat.S_IMODE(attrs.st_mode) != 0o700:
        raise WorkbenchError("工作副本目录不是当前用户的私有目录。")
    return path


def copy_directory(library, record):
    library.id_guard(record["id"])
    if record["kind"] not in KINDS or type(record["revision"]) is not int or record["revision"] < 1:
        raise WorkbenchError("文档版本无效。")
    return _private_dir(_private_dir(library.root / "office-copies") / record["id"])


def _existing_file(path):
    try:
        attrs = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(attrs.st_mode) or attrs.st_uid != os.getuid():
        raise WorkbenchError("工作副本不是当前用户的普通文件。")
    return True


def latest_copy(library, record):
    directory = copy_directory(library, record)
    prefix = "working-r"
    suffix = "." + record["kind"]
    candidates = []
    for child in directory.iterdir():
        n = child.name
        if n.startswith(prefix) and n.endswith(suffix):
            sv = n[len(prefix):-len(suffix)].split("-")
            if len(sv) == 2 and all(x.isascii() and x.isdecimal() and len(x) <= 9 for x in sv) and _existing_file(child):
                candidates.append((int(sv[0]), int(sv[1]), child))
    return max(candidates, default=(0, 0, None))[2]


def work_copy(library, record, *, new=False):
    previous = latest_copy(library, record)
    if previous and not new:
        return previous
    directory = copy_directory(library, record)
    for number in range(1, 1000):
        candidate = directory / f'working-r{record["revision"]}-{number}.{record["kind"]}'
        if _existing_file(candidate):
            continue
        try:
            save_new(record, candidate)
        except WorkbenchError:
            if _existing_file(candidate):
                continue
            raise
        return candidate
    raise WorkbenchError("该版本的手动副本太多，请先整理副本。")


def open_manual(path, kind, finder=shutil.which, start=subprocess.Popen):
    name, flag = ENGINES[kind]
    tool = finder("libreoffice")
    if not tool:
        raise WorkbenchError(f"未找到 LibreOffice {name}。请安装对应组件，再从这里打开。")
    if not _existing_file(path):
        raise WorkbenchError("找不到手动编辑副本。")
    # Pass a local absolute filename as its own argument, never shell interpolation.
    return start([tool, flag, str(Path(path).absolute())])


def open_native(path, finder=shutil.which, start=subprocess.Popen):
    """Launch the optional desktop editor in Simplified Chinese for an existing copy."""
    tool = finder("desktopeditors")
    if not tool:
        raise WorkbenchError("没有找到办公编辑器，请先安装桌面编辑器。")
    if not _existing_file(path):
        raise WorkbenchError("找不到手动编辑副本。")
    return start([tool, "--lang=zh-CN", str(Path(path).absolute())])


def export_manual(library, record, target):
    src = latest_copy(library, record)
    if not src:
        raise WorkbenchError("还没有手动编辑副本。")
    target = Path(target)
    if target.suffix.lower() != src.suffix:
        raise WorkbenchError(f"另存必须使用 {src.suffix} 扩展名。")
    temp_fd, temp_file = tempfile.mkstemp(prefix=".papyrus-office-", dir=target.parent)
    try:
        with os.fdopen(temp_fd, "wb") as out:
            src_fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(src_fd, "rb") as stream:
                st = os.fstat(stream.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                    raise WorkbenchError("手动编辑副本不是当前用户的普通文件。")
                shutil.copyfileobj(stream, out, length=1024 * 1024)
                after = os.fstat(stream.fileno())
                if (st.st_mtime_ns, st.st_size) != (after.st_mtime_ns, after.st_size):
                    raise WorkbenchError("文件正在保存，请完成保存后再导出。")
            out.flush()
            os.fsync(out.fileno())
        os.link(temp_file, target)  # Preserve edits byte-for-byte; never overwrite.
    except FileExistsError as error:
        raise WorkbenchError("目标文件已存在，请选择其他文件名。") from error
    finally:
        os.unlink(temp_file)
    return target
