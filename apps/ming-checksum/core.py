"""Local SHA-256 verification for Ming 文件校验."""
from dataclasses import dataclass
import hashlib
import hmac
import os
import re
import stat

HEX = re.compile(r"[0-9a-fA-F]{64}")
GNU = re.compile(r"([0-9a-fA-F]{64})[ \t]+(\*?.+)")
BSD = re.compile(r"SHA256 \((.+)\) = ([0-9a-fA-F]{64})", re.IGNORECASE)
MAX_MANIFEST = 1024 * 1024


class VerificationError(ValueError):
    pass


class Cancelled(VerificationError):
    pass


@dataclass(frozen=True)
class Verification:
    actual: str
    expected: str
    size: int

    @property
    def matches(self):
        return hmac.compare_digest(self.actual, self.expected)


def open_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise VerificationError("请选择本机的普通文件。")
    except BaseException:
        stream.close()
        raise
    return stream


def expected_from_text(text, target_name):
    text = text.strip().lstrip("\ufeff")
    if HEX.fullmatch(text):
        return text.lower()
    matches = set()
    named = False
    for line in text.splitlines():
        if line.startswith("\\"):
            continue
        gnu, bsd = GNU.fullmatch(line), BSD.fullmatch(line)
        if gnu:
            digest, name = gnu.groups()
            name = name.removeprefix("*")
        elif bsd:
            name, digest = bsd.groups()
        else:
            continue
        named = True
        if name.replace("\\", "/").rsplit("/", 1)[-1] == target_name:
            matches.add(digest.lower())
    if len(matches) > 1:
        raise VerificationError("清单中同名文件有不同的 SHA-256 值，无法确定该用哪一个。")
    if matches:
        return next(iter(matches))
    if named:
        raise VerificationError("清单里找不到与所选文件同名的记录。若文件已重命名，请粘贴来源提供的 SHA-256 值。")
    raise VerificationError("请输入 64 位十六进制 SHA-256，或选择支持 GNU/BSD 格式的 SHA-256 清单。")


def expected_from_file(path, target_name):
    with open_regular(path) as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    if len(raw) > MAX_MANIFEST:
        raise VerificationError("校验清单大于 1 MiB，请改为粘贴该文件的 SHA-256 值。")
    try:
        return expected_from_text(raw.decode("utf-8-sig"), target_name)
    except UnicodeDecodeError as err:
        raise VerificationError("校验清单不是 UTF-8 文本，请改为粘贴 SHA-256 值。") from err


def verify(path, expected, on_progress=None, cancelled=None):
    if not HEX.fullmatch(expected):
        raise VerificationError("需要一个有效的 SHA-256 值。")

    def checkpoint():
        if cancelled and cancelled():
            raise Cancelled("校验已取消。")

    def identity(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    checkpoint()
    sha = hashlib.sha256()
    done = 0
    with open_regular(path) as stream:
        before = os.fstat(stream.fileno())
        if on_progress:
            on_progress(0, before.st_size)
        while True:
            checkpoint()
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            sha.update(chunk)
            done += len(chunk)
            if on_progress:
                on_progress(done, before.st_size)
        checkpoint()
        if (done != before.st_size
                or identity(before) != identity(os.fstat(stream.fileno()))
                or identity(before) != identity(os.stat(path))):
            raise VerificationError("校验期间文件发生变化，请重新选择文件后再试。")
    return Verification(sha.hexdigest(), expected.lower(), done)
