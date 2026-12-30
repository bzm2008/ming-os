"""Publish only bundled blank document templates, never a vendor binary or script."""
import errno
from io import BytesIO
import os
from pathlib import Path
import secrets
import stat
import zipfile


TEMPLATE_DIRECTORY = Path("/usr/share/ming-os/office-templates")
TEMPLATE_UID = 0
MAX_TEMPLATE = 128 * 1024
KINDS = {
    "docx": ("新建 Word 文档", "新建文档"),
    "xlsx": ("新建 Excel 表格", "新建表格"),
    "pptx": ("新建 PowerPoint 演示文稿", "新建演示文稿"),
}
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
NO_HARDLINK = {errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS, errno.EPERM}
MAIN = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}


def _read(kind):
    if kind not in KINDS:
        raise ValueError("不支持的办公文件格式。")
    if TEMPLATE_DIRECTORY.resolve(strict=True) != TEMPLATE_DIRECTORY:
        raise ValueError("办公模板目录不可用。")
    fd = os.open(TEMPLATE_DIRECTORY, DIR)
    try:
        directory = os.fstat(fd)
        if directory.st_uid != TEMPLATE_UID or directory.st_mode & 0o022:
            raise ValueError("办公模板目录权限异常。")
        source = os.open("blank." + kind, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(source, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != TEMPLATE_UID
                    or info.st_mode & 0o022 or not 0 < info.st_size <= MAX_TEMPLATE):
                raise ValueError("办公模板文件不可用。")
            data = stream.read(MAX_TEMPLATE + 1)
            if len(data) != info.st_size:
                raise ValueError("办公模板文件无效。")
            try:
                with zipfile.ZipFile(BytesIO(data)) as package:
                    members = package.infolist()
                    names = {part.filename for part in members}
                    if (len(members) > 256 or len(names) != len(members)
                            or sum(part.file_size for part in members) > 2 * 1024**2
                            or not {"[Content_Types].xml", MAIN[kind]} <= names
                            or any(part.filename.casefold().endswith("vbaproject.bin") for part in members)
                            or package.testzip() is not None):
                        raise ValueError("办公模板格式或内容无效。")
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
                raise ValueError("办公模板文件无效。") from None
            return data
    finally:
        os.close(fd)


def available():
    entries = []
    for kind, (label, _stem) in KINDS.items():
        try:
            _read(kind)
        except (OSError, ValueError):
            continue
        entries.append((kind, label))
    return tuple(entries)


def _unlink_owned(directory, name, stream):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    if os.path.samestat(info, os.fstat(stream.fileno())):
        os.unlink(name, dir_fd=directory)


def _write_exclusive(directory, name, data, check):
    # FAT/exFAT and some mount drivers cannot publish via a hard link. A
    # destination-local O_EXCL creation still cannot replace an existing file.
    with os.fdopen(os.open(name, NEW_FILE, 0o600, dir_fd=directory), "wb") as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            check()
        except BaseException:
            _unlink_owned(directory, name, out)
            raise


def create_blank(parent, kind, *, check=lambda: None):
    """Copy a known template on the destination filesystem without clobbering."""
    check()
    data = _read(kind)
    parent = Path(parent)
    if not parent.is_absolute() or ".." in parent.parts:
        raise ValueError("请选择本地文件夹。")
    fd = os.open(parent, DIR)
    name = ".ming-office-" + secrets.token_hex(16)
    try:
        temp = os.open(name, NEW_FILE, 0o600, dir_fd=fd)
        with os.fdopen(temp, "wb") as stream:
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                for index in range(1, 101):
                    check()
                    stem = KINDS[kind][1] + ("" if index == 1 else f" ({index})")
                    target = stem + "." + kind
                    try:
                        os.link(name, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    except FileExistsError:
                        continue
                    except OSError as error:
                        if error.errno not in NO_HARDLINK:
                            raise
                        try:
                            _write_exclusive(fd, target, data, check)
                        except FileExistsError:
                            continue
                    return parent / target
                raise FileExistsError("同名办公文件太多。")
            finally:
                _unlink_owned(fd, name, stream)
    finally:
        os.close(fd)
