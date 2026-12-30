"""Account operations for the Ming Settings client of the system SCA broker."""

import http.client
import json
import os
import re
import socket
import stat
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit


_ACTIVATE = ("/usr/bin/gdbus", "call", "--session", "--dest", "os.ming.AI1",
             "--object-path", "/os/ming/AI1", "--method", "os.ming.AI1.InitializeSCA")
_LIMIT = 512 * 1024
SERVICES = {
    "ming-tea.chat": ("铭荼 · 云端对话", "也适用于未标注应用名的兼容对话请求。"),
    "ming-tea.speech": ("铭荼 · 语音转写", "允许将语音发给转写服务。"),
    "ming-tea.im": ("铭荼 · 消息连接", "允许申请新连接。已有绑定请在铭荼中解除。"),
    "papyrus.chat": ("Papyrus · 文档助手", "允许发送问题和主动附上的文档内容。"),
    "ming-browser.chat": ("若蘅 · 网页问答", "仅在发送问题时使用所选内容和当前对话。"),
    "ming-music.chat": ("听岚 · AI 找歌", "仅发送确认的搜索词，曲库和播放记录留在本机。"),
    "ming-tea.search": ("铭荼 · 手动生成资讯", "搜索需单独确认，赠送次数用完后可能按次收费。"),
    "ming-browser.search": ("若蘅 · 侧栏联网搜索", "搜索词和结果由账户服务保存。赠送次数用完后可能按次收费。"),
    "ming-search.chat": ("全局搜索 · 询问 AI", "仅发送确认页展示的文字。本机搜索始终可用。"),
    "ming-reader.chat": ("铭阅 · 选段摘要", "仅发送预览后主动确认的文字。"),
    "ming-tools.chat": ("便签 · AI 整理", "仅发送本次选中并确认的便签文字。"),
    "ming-media-assist.speech": ("媒体助手 · 语音转写", "允许发送选定的音频。"),
    "ming-media-assist.chat": ("媒体助手 · 云端摘要", "允许发送需要摘要的文字。"),
}
ACCOUNT_ERRORS = {
    "server": "未能读取 Scallion 服务信息，请稍后重试。",
    "auth": "请先在设置中登录 Ming 账户。",
    "conflict": "账户已变化，请刷新后重新确认。",
    "preferences": "无法读取或保存本机云服务偏好。",
    "credit_balance_empty": "当前账户余额不足。",
    "expired": "登录已过期，请重新授权。",
    "keyring": "请解锁系统密钥环后重试。",
    "offline": "暂时无法连接 Scallion，请检查网络后重试。",
    "timeout": "Scallion 响应超时，请重试。",
    "denied": "授权被拒绝，请重试。",
    "quota": "额度或请求频率已达上限，请稍后重试。",
    "chat_unavailable": "站点暂未提供桌面聊天，未切换到其他收费接口。",
    "text_only": "当前只支持纯文字，请移除非文字内容。",
    "billing_blocked": "暂不能仅使用套餐或免费次数，未使用按量余额。",
    "broker_unavailable": "系统 Scallion 服务暂不可用。",
}


class AccountError(Exception):
    def __init__(self, code):
        super().__init__(ACCOUNT_ERRORS.get(code, "Scallion 未完成操作，请重试。"))
        self.code = code


def _verify_path(path, file_type, mode):
    info = path.lstat()
    if info.st_uid != os.getuid() or stat.S_IFMT(info.st_mode) != file_type or stat.S_IMODE(info.st_mode) != mode:
        raise AccountError("broker_unavailable")


class _BrokerConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        local = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            local.settimeout(self.timeout)
            local.connect(str(self.path))
        except OSError:
            local.close()
            raise
        self.sock = local


def _request(method, route, payload=None, timeout=12, *, app=None, content_type=None, revision=None):
    if content_type is not None and (route != "/speech/transcribe"
                                     or content_type not in {"audio/wav", "audio/ogg", "audio/webm", "audio/mp4"}
                                     or not isinstance(payload, bytes) or not 0 < len(payload) <= 1024 * 1024):
        raise AccountError("bad_request")
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision)):
        raise AccountError("conflict")
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute():
        raise AccountError("broker_unavailable")
    directory = runtime / "ming-ai"
    socket_path = directory / "sca.sock"
    try:
        _verify_path(runtime, stat.S_IFDIR, 0o700)
        for attempt in range(2):
            conn = _BrokerConnection(socket_path, timeout)
            try:
                _verify_path(directory, stat.S_IFDIR, 0o700)
                _verify_path(socket_path, stat.S_IFSOCK, 0o600)
                conn.connect()
                break
            except (FileNotFoundError, ConnectionRefusedError):
                conn.close()
                if attempt or subprocess.run(_ACTIVATE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                             timeout=4).returncode != 0:
                    raise AccountError("broker_unavailable")
        try:
            body = payload if content_type or payload is None else json.dumps(payload).encode("utf-8")
            headers = {} if body is None else {"Content-Type": content_type or "application/json"}
            if route == "/v1/chat/completions" and app is None:
                app = "ming-search"
            if app:
                headers["X-Ming-App"] = app
            if revision is not None:
                headers["X-Ming-Revision"] = revision
            conn.request(method, route, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read(_LIMIT + 1)
            if len(raw) > _LIMIT:
                raise AccountError("server")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise AccountError("server")
            if response.status >= 400:
                error = result.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                raise AccountError(code if isinstance(code, str) else "server")
            return result
        finally:
            conn.close()
    except (OSError, http.client.HTTPException, subprocess.TimeoutExpired, ValueError) as error:
        raise AccountError("broker_unavailable") from error


def session():
    """Read the opaque local revision. Never forward credentials to a client."""
    try:
        data = _request("GET", "/account-state")
    except AccountError as error:
        if error.code != "not_found":
            raise
        data = _request("GET", "/account")
    result = display_state(data)
    revision = data.get("revision")
    if result["loggedIn"] and isinstance(revision, str) and re.fullmatch("[0-9a-f]{64}", revision):
        result["revision"] = revision
    return result


def status():
    state = session()
    state.pop("revision", None)
    return state


def display_text(text):
    return text if isinstance(text, str) and 0 < len(text) <= 256 and text.isprintable() else None


def display_state(data):
    logged = data.get("loggedIn") is True
    error = data.get("error")
    return {"loggedIn": logged, "username": display_text(data.get("username")) if logged else None,
            "error": error if isinstance(error, str) and error in ACCOUNT_ERRORS else "server" if error else None}


def usage_text(data):
    """Present only the funding source allowed by the system chat contract."""
    def amount(value, money=False):
        if type(value) not in (int, float) or not 0 <= value < 1e15:
            return None
        return ("¥" + str(value)) if money else (str(value) + " 次")

    mode = data.get("mode")
    usage = data.get("usage")
    auto = data.get("autoFree")
    parts = []
    if mode == "payg":
        message = "当前账户只有按量余额；系统聊天不会使用这笔余额。"
        return ("上次获取的账户资格 · " + message) if data.get("error") else message
    if mode in ("free", "paid") and isinstance(usage, dict):
        money = usage.get("currency") == "CNY"
        if money == (mode == "paid"):
            labels = (("balance", "套餐预算剩余"), ("used", "套餐已用"), ("limit", "套餐预算上限")) if money else (
                ("remaining", "Free 剩余"), ("used", "本月已用"), ("limit", "月度上限"))
            for key, caption in labels:
                value = amount(usage.get(key), money)
                if value is not None:
                    parts.append(f"{caption} {value}")
    if mode == "paid" and isinstance(auto, dict):
        remaining = auto.get("remaining")
        if type(remaining) is int and 0 <= remaining < 1e15:
            parts.append(f"套餐内 Auto 剩余 {remaining} 次")
    text = " · ".join(parts)
    if data.get("error") and text:
        return "上次获取的额度 · " + text
    return text or "服务暂未提供额度信息"


def profile(refresh=False, revision=None):
    data = _request("GET", "/account?refresh=1" if refresh else "/account", revision=revision)
    state = display_state(data)
    if not state["loggedIn"]:
        return state
    plan = data.get("plan")
    details = []
    if isinstance(plan, dict):
        name = display_text(plan.get("name")) or display_text(plan.get("key"))
        if name:
            details.append(name)
        expires = display_text(plan.get("expires_at"))
        if expires:
            details.append("到期 " + expires)
    mode = {"free": "免费", "paid": "付费", "payg": "按量计费"}.get(str(data.get("mode")))
    if mode and mode not in details:
        details.append(mode)
    if isinstance(data.get("models"), list):
        count = sum(1 for item in data["models"] if isinstance(item, dict) and item.get("available") is not False)
        details.append(f"可选模型 {count} 个")
    state["subscription"] = " · ".join(details) or "服务暂未提供订阅信息"
    state["usage"] = usage_text(data)
    return state


def preferences(change=None):
    if change is None:
        data = _request("GET", "/preferences")
    else:
        name, allowed = change
        if name not in SERVICES or type(allowed) is not bool:
            raise AccountError("preferences")
        data = _request("POST", "/preferences", {"capability": name, "allowed": allowed})
    switches = data.get("capabilities")
    if not isinstance(switches, dict):
        raise AccountError("preferences")
    if change is not None and switches.get(name) is not allowed:
        raise AccountError("preferences")
    return {key: switches[key] for key in SERVICES if type(switches.get(key)) is bool}


def begin():
    response = _request("POST", "/login/start")
    url, device, code = (response.get(key) for key in ("verificationUrl", "deviceCode", "userCode"))
    interval, expires = response.get("interval"), response.get("expiresIn")
    if (not isinstance(url, str) or len(url) > 2048 or re.search(r"[\\\s]", url)
            or not isinstance(device, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", device)
            or not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,32}", code)
            or type(interval) is not int or not 1 <= interval <= 60
            or type(expires) is not int or not 1 <= expires <= 900):
        raise AccountError("server")
    try:
        parsed = urlsplit(url)
    except ValueError as error:
        raise AccountError("server") from error
    if parsed.scheme != "https" or parsed.netloc != "sca-hub.cn" or not parsed.path.startswith("/"):
        raise AccountError("server")
    return {"url": url, "device": device, "code": code, "interval": interval,
            "deadline": time.monotonic() + expires}


def poll(ticket, cancelled):
    interval = ticket["interval"]
    while True:
        remaining = ticket["deadline"] - time.monotonic()
        if remaining <= 0 or cancelled.wait(min(interval, remaining)) or time.monotonic() >= ticket["deadline"]:
            return "expired"
        try:
            result = _request("POST", "/login/poll", {"deviceCode": ticket["device"]}, timeout=54)
        except AccountError as error:
            if error.code not in ("offline", "timeout", "broker_unavailable"):
                raise
            continue
        status = result.get("status")
        if status in ("approved", "denied", "expired"):
            return status
        if status == "slow_down":
            interval = min(60, interval + 2)
        elif status != "pending":
            raise AccountError("server")


def logout(revision=None):
    return _request("POST", "/logout", timeout=62, revision=revision)
