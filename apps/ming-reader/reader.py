"""Local PDF snapshots and private per-document annotations. No GTK dependency."""
import fcntl
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit


MAX_PDF = 64 * 1024 * 1024
MAX_NOTES = 2 * 1024 * 1024
NOTE_LENGTH = 32000
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def local_path(argument):
    if not argument or "\x00" in argument:
        raise ValueError("请选择本机 PDF 文件。")
    uri = urlsplit(argument)
    if uri.scheme:
        if uri.scheme != "file" or uri.netloc not in ("", "localhost") or uri.query or uri.fragment:
            raise ValueError("请先将文件下载到本机，再打开 PDF。")
        argument = unquote(uri.path)
        if not argument.startswith("/") or "\x00" in argument:
            raise ValueError("文件地址无效。")
    path = Path(argument).absolute()
    if path.suffix.lower() != ".pdf":
        raise ValueError("请选择扩展名为 .pdf 的文件。")
    return path


def read_regular(path, limit, private=False):
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("只能读取普通文件，请勿选择链接或设备。")
    fd = os.open(path, READ)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not os.path.samestat(before, info) or not stat.S_ISREG(info.st_mode):
            raise ValueError("文件已变化，请重新打开。")
        if private and (info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError("批注文件权限异常。")
        if not 0 < info.st_size <= limit:
            raise ValueError("文件为空或超过大小限制。")
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
            raise ValueError("文件已变化，请重新打开。")
        return data


def snapshot(argument):
    path = local_path(argument)
    data = read_regular(path, MAX_PDF)
    if b"%PDF-" not in data[:1024]:
        raise ValueError("无法识别 PDF 文件。")
    return path.name, sha256(data).hexdigest(), data


def page_size(page):
    if not page:
        raise ValueError("无法读取此页。")
    width, height = page.get_size()
    if not all(math.isfinite(n) and 1 <= n <= 14400 for n in (width, height)):
        raise ValueError("此页尺寸超出可显示范围。")
    return width, height


def data_folder():
    root = Path(os.environ.get("XDG_DATA_HOME", ""))
    return (root if root.is_absolute() else Path.home() / ".local/share") / "ming-reader"


class Notebook:
    """One editable annotation per page. Reject stale writes from another window."""

    def __init__(self, digest, count, folder=None):
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("文档编号无效。")
        self.folder = folder or data_folder()
        self.path = self.folder / (digest + ".json")
        self.count = count
        self.undo = None
        if self.folder.exists():
            self._check_folder()
        self.notes = self._read()

    def _check_folder(self):
        info = self.folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("请检查本机批注目录的所有者与权限。")

    def _validate(self, page, text):
        if (type(page) is not int or not 1 <= page <= self.count or
                not isinstance(text, str) or not text.strip() or "\0" in text or len(text) > NOTE_LENGTH):
            raise ValueError("每页批注需要 1 至 32000 个字符。")
        text.encode("utf-8")

    def _read(self):
        try:
            raw = read_regular(self.path, MAX_NOTES, private=True)
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or len(data) > self.count:
                raise ValueError
            notes = {}
            for key, text in data.items():
                page = int(key)
                if str(page) != key:
                    raise ValueError
                self._validate(page, text)
                notes[page] = text
            return notes
        except (ValueError, RecursionError):
            raise ValueError("本机批注文件异常，已保留原文件。") from None

    def _write(self, notes):
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_folder()
        raw = json.dumps(notes, ensure_ascii=False, sort_keys=True).encode()
        if len(raw) > MAX_NOTES:
            raise ValueError("此文档的批注已超过 2 MiB。")
        guard = os.open(self.folder, READ | os.O_DIRECTORY)
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self._read() != self.notes:
                raise ValueError("批注已在其他窗口更改，请重新打开文档后再编辑。")
            if not notes:
                self.path.unlink()
            else:
                with NamedTemporaryFile(dir=self.folder, delete=False) as stream:
                    try:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
                        os.replace(stream.name, self.path)
                    finally:
                        Path(stream.name).unlink(missing_ok=True)
            self.notes = notes
        finally:
            os.close(guard)

    def change(self, page, text):
        if text is not None:
            self._validate(page, text)
        old = self.notes.get(page)
        if old == text:
            return
        draft = self.notes.copy()
        if text is None:
            draft.pop(page)
        else:
            draft[page] = text
        self._write(draft)
        self.undo = (page, old)

    def revert(self):
        if self.undo is not None:
            page, old = self.undo
            self.change(page, old)
            self.undo = None
            return page
