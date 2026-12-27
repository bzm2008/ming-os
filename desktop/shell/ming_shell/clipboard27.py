"""Explicit session history. No file reads, remote lookups or disk cache."""
from dataclasses import dataclass
import re
import struct
import time
import unicodedata
from urllib.parse import quote, unquote, urlsplit
import zlib

LIMIT = 20
MAX_BYTES = 4096
MAX_FILES = 16
MAX_FILE_BYTES = 16 * 1024
MAX_PNG = 1024 * 1024
MAX_TOTAL = 4 * MAX_PNG
MAX_PINNED = 5
TTL = 15 * 60
PIN_TTL = 60 * 60
URI = "text/uri-list"
GNOME_FILES = "x-special/gnome-copied-files"
PNG = "image/png"
_IMAGES = {PNG, "image/jpeg", "image/bmp", "image/tiff", "image/webp", "image/gif",
           "image/x-bmp", "image/x-icon", "image/x-ico", "image/vnd.microsoft.icon"}
_TEXT = ("text/plain;charset=utf-8", "text/plain")
# X11 may include protocol aliases. Reject unknown targets before any read.
_PROTOCOL = {"targets", "timestamp", "multiple", "save_targets",
             "utf8_string", "text", "string", "compound_text"}
_SENSITIVE = re.compile(
    r"密码|口令|密钥|验证码|校验码|动态码|令牌|助记词|私钥|恢复码|授权码|安全码|身份证|银行卡"
    r"|pass(?:word|phrase|code|wd)|private[ _-]?key|api[ _-]?key|secret|token"
    r"|authorization|bearer\s|cookie|credentials?|recovery[ _-]?code|\b(?:pin|otp|totp)\b"
    r"|://[^\s/]*@|[?&][^\s=]+="
    r"|\d{4,}|(?:\d[ -]?){6,}|[a-z0-9_+/=.-]{24,}"
    r"|(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|eyJ)[a-z0-9_.-]+", re.I)


def plain_target(targets):
    """先检查完整格式清单，拒绝夹带保密标记的 text/plain。"""
    offered = {}
    for target in targets:
        name = target.lower()
        if name in _TEXT:
            offered[name] = target
        elif name not in _PROTOCOL:
            return None
    return next((offered[name] for name in _TEXT if name in offered), None)


def choose_target(targets, media=False):
    offered = {name.lower(): name for name in targets}
    names = set(offered) - _PROTOCOL
    if media and PNG in names and names <= _IMAGES:
        return offered[PNG]
    if media and names.intersection((URI, GNOME_FILES)) and names <= {URI, GNOME_FILES, *_TEXT}:
        # Prefer the explicit copy/cut indicator. A cut must never be replayed.
        return offered.get(GNOME_FILES) or offered[URI]
    return plain_target(offered.values())


def byte_limit(target):
    return {PNG: MAX_PNG, URI: MAX_FILE_BYTES, GNOME_FILES: MAX_FILE_BYTES}.get(target.lower(), MAX_BYTES)


def matches_raw_targets(raw, requested):
    # GDK X11 removes unknown non-MIME targets, including the KDE password
    # hint. Never infer safety from the GDK list alone. Only text aliases may
    # be rewritten by GDK; a copy/cut indicator must never be downgraded.
    if not raw or len(raw) > 128:
        return False
    selected = choose_target(raw, media=True)
    if not selected:
        return False
    selected, requested = selected.lower(), requested.lower()
    return selected == requested or selected in _TEXT and requested in _TEXT


def filtered(data):
    """整条拒收，禁止截断后误收、不可见控制符和常见凭证。无法识别所有密码。"""
    if not data or len(data) > MAX_BYTES:
        return None
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(ch not in "\n\r\t" and unicodedata.category(ch).startswith("C") for ch in value):
        return None
    check = unicodedata.normalize("NFKC", value).strip()
    if not check or _SENSITIVE.search(check):
        return None
    # 无明显键名的混合字符口令或短验证码。宁可少收，不猜测来源。
    for word in check.split():
        if word.isascii() and len(word) >= 6 and any(c.isalpha() for c in word):
            if any(c.isdigit() or c in "!@#$%^&*=" for c in word):
                return None
    return value


@dataclass(frozen=True, repr=False)
class Attachment:
    mime: str
    data: bytes
    label: str


def _png(data):
    # Check framing and dimensions without decompressing pixels/metadata in
    # the shell. No thumbnailer or path resolver is invoked on clipboard data.
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 57:
        return None
    pos, pixels = 8, False
    for _ in range(256):
        if pos + 12 > len(data):
            return None
        size, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + size
        if end + 4 > len(data) or zlib.crc32(data[pos+4:end]) != struct.unpack_from(">I", data, end)[0]:
            return None
        if pos == 8:
            if kind != b"IHDR" or size != 13:
                return None
            width, height = struct.unpack_from(">II", data, pos + 8)
            if not (0 < width <= 4096 and 0 < height <= 4096 and width * height <= 4_194_304):
                return None
        elif kind == b"IDAT":
            pixels |= size > 0
        elif kind == b"IEND":
            if pixels and not size and end + 4 == len(data):
                return Attachment(PNG, data, f"PNG · {width} × {height}")
            return None
        elif kind not in (b"PLTE", b"tRNS", b"pHYs", b"sRGB", b"gAMA", b"cHRM", b"bKGD", b"sBIT"):
            # No text, EXIF, embedded profiles or animation chunks.
            return None
        pos = end + 4
    return None


def _files(data, target):
    try:
        lines = data.decode("utf-8").replace("\r\n", "\n").rstrip("\n").split("\n")
        if target == GNOME_FILES and lines.pop(0) != "copy":
            return None
        if not 1 <= len(lines) <= MAX_FILES:
            return None
        names, uris = [], []
        for uri in lines:
            if not uri.startswith("file:///") or not uri.isprintable() or re.search(r"%(?![\da-fA-F]{2})", uri):
                return None
            parsed = urlsplit(uri)
            path = unquote(parsed.path, errors="strict")
            parts = path.split("/")[1:]
            if (parsed.netloc or parsed.query or parsed.fragment or not path.isprintable()
                    or any(not part or part.startswith(".") for part in parts)
                    or re.search(r"(?i)\.(?:pem|key|p12|pfx|kdbx?|gpg|asc)$", path)
                    or _SENSITIVE.search(unicodedata.normalize("NFKC", path))):
                return None
            names.append(parts[-1])
            uris.append("file://" + quote(path))
    except (ValueError, UnicodeError):
        return None
    payload = ("\r\n".join(uris) + "\r\n").encode()
    if len(payload) <= MAX_FILE_BYTES:
        return Attachment(URI, payload, " · ".join(names))


def preview(item):
    return item.label if isinstance(item, Attachment) else " ".join(item.split())


def size(item):
    return len(item.data) if isinstance(item, Attachment) else len(item.encode())


class History:
    """每次变更、清空或停用都会撤销上一条异步读取的资格。"""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.enabled = False
        self.media = False
        self.items = []
        self.pins = set()
        self.when = {}
        self.generation = 0

    def clear(self):
        self.generation += 1
        self.items.clear()
        self.pins.clear()
        self.when.clear()

    def disable(self):
        self.enabled = False
        self.media = False
        self.clear()

    def changed(self):
        self.generation += 1
        return self.generation

    def remove(self, item):
        if item in self.when:
            self.items.remove(item)
            self.pins.discard(item)
            del self.when[item]

    def set_media(self, enabled):
        self.changed()
        self.media = enabled and self.enabled
        if not self.media:
            for item in self.items[:]:
                if isinstance(item, Attachment):
                    self.remove(item)

    def expire(self):
        now = self.clock()
        count = len(self.items)
        for item, stamp in list(self.when.items()):
            if now - stamp >= (PIN_TTL if item in self.pins else TTL):
                self.remove(item)
        return len(self.items) != count

    def pin(self, item):
        self.expire()
        if item not in self.when:
            return False
        if item in self.pins:
            self.pins.remove(item)
        elif len(self.pins) < MAX_PINNED:
            self.pins.add(item)
        else:
            return False
        self.when[item] = self.clock()
        return True

    def matching(self, query=""):
        query = unicodedata.normalize("NFKC", query).casefold().strip()
        return sorted((item for item in self.items
                       if query in unicodedata.normalize("NFKC", preview(item)).casefold()),
                      key=lambda item: item not in self.pins)

    def accept(self, generation, data, target="text/plain"):
        target = target.lower()
        if (not self.enabled or generation != self.generation or not data
                or len(data) > byte_limit(target)):
            return False
        if target in _TEXT:
            value = filtered(data)
        elif self.media and target == PNG:
            value = _png(bytes(data))
        elif self.media and target in (URI, GNOME_FILES):
            value = _files(data, target)
        else:
            return False
        if value is None:
            return False
        self.expire()
        if sum(size(i) for i in self.pins if i != value) + size(value) > MAX_TOTAL:
            return False
        if value in self.items:
            self.items.remove(value)
        self.items.insert(0, value)
        self.when[value] = self.clock()
        total = sum(map(size, self.items))
        while len(self.items) > LIMIT or total > MAX_TOTAL:
            oldest = next(i for i in reversed(self.items) if i not in self.pins)
            self.remove(oldest)
            total -= size(oldest)
        return True
