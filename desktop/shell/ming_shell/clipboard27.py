"""剪贴板历史的保守筛选。仅处理有明确格式的短纯文本，不做磁盘缓存。"""
import re
import unicodedata

LIMIT = 20
MAX_BYTES = 4096
_TEXT = ("text/plain;charset=utf-8", "text/plain")
# X11 可能同时声明文本编码别名和选择协议本身的目标。未知目标一律拒绝，
# 包括密码管理器的保密提示、富文本、图片和文件列表。
_PROTOCOL = {"targets", "timestamp", "multiple", "save_targets",
             "utf8_string", "text", "string", "compound_text"}
_SENSITIVE = re.compile(
    r"密码|口令|密钥|验证码|校验码|动态码|令牌|助记词|私钥|恢复码|授权码"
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


class History:
    """每次变更、清空或停用都会撤销上一条异步读取的资格。"""

    def __init__(self):
        self.enabled = False
        self.items = []
        self.generation = 0

    def clear(self):
        self.generation += 1
        self.items.clear()

    def disable(self):
        self.enabled = False
        self.clear()

    def changed(self):
        self.generation += 1
        return self.generation

    def accept(self, generation, data):
        if not self.enabled or generation != self.generation:
            return False
        value = filtered(data)
        if value is None:
            return False
        if value in self.items:
            self.items.remove(value)
        self.items.insert(0, value)
        del self.items[LIMIT:]
        return True
