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
ACCOUNT_ERRORS = {
    "expired": "登录已过期，请重新授权。",
    "keyring": "请解锁系统密钥环后重试。",
    "offline": "暂时无法连接 Scallion，请检查网络后重试。",
    "timeout": "Scallion 响应超时，请重试。",
    "denied": "授权被拒绝，请重试。",
    "quota": "授权请求过于频繁，请稍后重试。",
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


def _request(method, route, payload=None, timeout=12):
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
            body = None if payload is None else json.dumps(payload).encode("utf-8")
            headers = {} if body is None else {"Content-Type": "application/json"}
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


def status():
    try:
        data = _request("GET", "/account-state")
    except AccountError as error:
        if error.code != "not_found":
            raise
        data = _request("GET", "/account")
    username, error = data.get("username"), data.get("error")
    return {"loggedIn": data.get("loggedIn") is True, "username": username if isinstance(username, str) else None,
            "error": error if isinstance(error, str) else None}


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


def logout():
    return _request("POST", "/logout", timeout=62)
