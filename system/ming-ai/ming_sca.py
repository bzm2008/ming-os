"""Session-local SCA account and OpenAI completions broker."""

import asyncio
import base64
import concurrent.futures
import ctypes
import hmac
import sys
import fcntl
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import stat
import struct
import threading
import time
from urllib.parse import urlsplit
import uuid

import aiohttp
from aiohttp import web

ORIGIN = "https://sca-hub.cn"
DEVICE = "/api/ming-agent/auth/device"
COMPAT_DEVICE = "/api/ming-tea/auth/device"
MODEL_API = "/api/dev-api/software-auto/v1"
DESKTOP_CHAT = MODEL_API + "/ming-os/chat/completions"
SPEECH_API = "/api/ming-agent/auth/speech/transcribe"
SPEECH_MODEL = "XingChenAGI/XingChenGSR-V1.0"
SPEECH_TYPES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/wav"}
DEVICE_CODE = re.compile(r"[A-Za-z0-9_-]{1,128}")
JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
INVALID_BEARER = re.compile(r'''Bearer[ \t]+error[ \t]*=[ \t]*(?:"invalid_token"|invalid_token)''', re.IGNORECASE)
MAX_REQUEST = 2 * 1024 * 1024
MAX_RESPONSE = 16 * 1024 * 1024
MAX_ACCOUNT = 256 * 1024
MAX_SEARCH_REQUEST = 16 * 1024
MAX_SEARCH_RESPONSE = 2 * 1024 * 1024
MAX_SEARCH_RESULTS = 10
MAX_CONNECTIONS = 16
MAX_MODELS = 4
IDLE_SECONDS = 300
LOGIN_TIMEOUT = 8
SEARCH_TIMEOUT = 45
CHAT_TIMEOUT = 120
ACCOUNT_KEYRING_WAIT = 1.5
# Local preferences for cooperating clients. X-Ming-App is a routing hint,
# never an authenticated process identity or permission to access local data.
# Tea and the browser predate this header. Keep their unlabelled requests in
# the same switch as their labelled counterparts.
SERVICE_ROUTES = {
    "/v1/chat/completions": ("chat", ("ming-tea", "papyrus", "ming-search", "ming-media-assist", "ming-reader", "ming-tools",
                                      "ming-browser", "ming-music")),
    "/search": ("search", ("ming-browser", "ming-tea")),
    "/speech/transcribe": ("speech", ("ming-tea", "ming-media-assist")),
    "/im/session": ("im", ("ming-tea",)),
    "/im/connect-session": ("im", ("ming-tea",)),
}
CAPABILITIES = {f"{app}.{action}" for action, apps in SERVICE_ROUTES.values() for app in apps}
MESSAGES = {
    "bad_request": "请求格式无效。",
    "too_large": "请求超出大小限制。",
    "not_found": "SCA 接口不存在。",
    "busy": "SCA 服务正忙，请稍后再试。",
    "auth": "请先登录 SCA 账户。",
    "expired": "SCA 登录已过期，请重新登录。",
    "denied": "SCA 拒绝了此请求。",
    "quota": "SCA 额度或频率已达上限。",
    "chat_unavailable": "站点暂未提供桌面聊天。不会切换至其他收费接口。",
    "text_only": "系统 AI 目前只支持纯文字，请去掉截图、文件和工具结果后重试。",
    "billing_blocked": "当前无法确认仅使用套餐或免费次数，未使用按量余额。",
    "search_balance_empty": "没有可用的赠送搜索次数，按次搜索余额不足。请在 SCA 查看搜索额度和余额。",
    "credit_balance_empty": "按量余额为 0，请先充值或选择 Free 模型。",
    "conflict": "请求已处理或登录状态有变化，请检查账户后重试。",
    "preferences": "无法读取或保存本机云服务偏好。",
    "offline": "暂时无法连接 SCA。",
    "software_tools_unavailable": "当前 SCA 套餐暂无可用的工具调用模型，请稍后重试或选择其他模型。",
    "timeout": "SCA 响应超时。",
    "server": "SCA 返回了无效响应。",
    "keyring": "无法访问系统密钥环。",
    "broker_unavailable": "SCA 本地服务不可用。",
}


class BrokerError(Exception):
    def __init__(self, code, status):
        super().__init__(code)
        self.code = code
        self.status = status


def error_response(error, request_id=None):
    headers = {"Cache-Control": "no-store"}
    if request_id:
        headers["X-Request-ID"] = request_id
    return web.json_response({"error": {"code": error.code, "message": MESSAGES[error.code]}},
                             status=error.status, headers=headers)


def finish_task(task):
    if not task.cancelled():
        task.exception()


class SecretTool:
    """Keep the token and display name together as one Secret Service item."""

    attributes = ("service", "os.ming.AI1", "account", "sca")

    async def _run(self, *args, secret=None, timeout=2):
        try:
            process = await asyncio.create_subprocess_exec(
                "/usr/bin/secret-tool", *args, *self.attributes,
                stdin=asyncio.subprocess.PIPE if secret is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                output, errors = await asyncio.wait_for(process.communicate(secret), timeout)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        except (OSError, asyncio.TimeoutError) as error:
            raise BrokerError("keyring", 503) from error
        if process.returncode == 1 and not errors and args[0] in {"lookup", "clear"}:
            return b""
        if process.returncode or len(output) > 16 * 1024:
            raise BrokerError("keyring", 503)
        return output

    async def lookup(self):
        value = await self._run("lookup", timeout=40)
        if not value:
            return None
        try:
            return json.loads(value)
        except ValueError as error:
            raise BrokerError("keyring", 503) from error

    async def store(self, entry):
        await self._run("store", "--label=Ming SCA account", secret=json.dumps(entry).encode(), timeout=40)

    async def clear(self):
        await self._run("clear", timeout=8)


class BetaKeys(SecretTool):
    """A separate Secret Service record. It never holds the SCA JWT."""
    attributes = ("service", "os.ming.Updates", "account", "beta-device-v1")

    async def store(self, entry):
        await self._run("store", "--label=Ming OS beta device", secret=json.dumps(entry).encode(), timeout=40)


class MacKeyring:
    """Use the user's login Keychain without exposing secrets through command arguments."""

    service = b"os.ming.AI1"
    account = b"sca"

    def _access(self, operation, entry=None):
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        pointer = ctypes.c_void_p
        size = ctypes.c_uint32
        security.SecKeychainFindGenericPassword.argtypes = [pointer, size, ctypes.c_char_p, size,
            ctypes.c_char_p, ctypes.POINTER(size), ctypes.POINTER(pointer), ctypes.POINTER(pointer)]
        security.SecKeychainAddGenericPassword.argtypes = [pointer, size, ctypes.c_char_p, size,
            ctypes.c_char_p, size, ctypes.c_char_p, ctypes.POINTER(pointer)]
        security.SecKeychainItemModifyAttributesAndData.argtypes = [pointer, pointer, size, ctypes.c_char_p]
        security.SecKeychainItemFreeContent.argtypes = [pointer, pointer]
        security.SecKeychainItemDelete.argtypes = [pointer]
        cf.CFRelease.argtypes = [pointer]
        length, data, item = size(), pointer(), pointer()
        status = security.SecKeychainFindGenericPassword(None, len(self.service), self.service,
            len(self.account), self.account, ctypes.byref(length), ctypes.byref(data), ctypes.byref(item))
        try:
            if status not in (0, -25300):
                raise BrokerError("keyring", 503)
            if operation == "lookup":
                if status == -25300:
                    return None
                if length.value > 16384:
                    raise BrokerError("keyring", 503)
                return json.loads(ctypes.string_at(data, length.value))
            if operation == "clear":
                if status == 0 and security.SecKeychainItemDelete(item):
                    raise BrokerError("keyring", 503)
                return None
            payload = json.dumps(entry).encode()
            if status == -25300:
                status = security.SecKeychainAddGenericPassword(None, len(self.service), self.service,
                    len(self.account), self.account, len(payload), payload, None)
            else:
                status = security.SecKeychainItemModifyAttributesAndData(item, None, len(payload), payload)
            if status:
                raise BrokerError("keyring", 503)
        finally:
            if data:
                security.SecKeychainItemFreeContent(None, data)
            if item:
                cf.CFRelease(item)

    async def lookup(self):
        return await asyncio.to_thread(self._access, "lookup")

    async def store(self, entry):
        await asyncio.to_thread(self._access, "store", entry)

    async def clear(self):
        await asyncio.to_thread(self._access, "clear")


def check_token(token):
    if not isinstance(token, str) or len(token) > 8192 or not JWT.fullmatch(token):
        raise BrokerError("auth", 401)
    claims = token.split(".")[1]
    try:
        expiry = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["exp"]
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)):
            raise ValueError
    except (ValueError, KeyError, TypeError) as error:
        raise BrokerError("auth", 401) from error
    # The unverified exp claim is used only for early expiry. SCA verifies the actual JWT.
    if not time.time() < expiry <= time.time() + 2**32:
        raise BrokerError("expired", 401)


def display_text(value, limit):
    if isinstance(value, str) and value and len(value) <= limit and not any(ord(c) < 32 for c in value):
        return value
    return None


def verification_url(value):
    try:
        url = urlsplit(value or "")
        if (display_text(value, 2048) and url.scheme == "https" and url.netloc == "sca-hub.cn"
                and url.path.startswith("/") and "\\" not in value):
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise BrokerError("server", 502)


def search_url(value):
    try:
        url = urlsplit(value or "")
        if (display_text(value, 2048) and url.scheme in {"http", "https"} and url.hostname
                and not url.username and not url.password and "\\" not in value):
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise BrokerError("server", 502)


def search_content(value, limit):
    if not isinstance(value, str) or not value or len(value) > limit:
        return None
    if any(ord(character) < 32 and character not in "\r\n\t" for character in value) or "\x7f" in value:
        return None
    content = " ".join(value.split())
    return content or None


def public_search(value, request):
    if not isinstance(value.get("results"), list):
        raise BrokerError("server", 502)
    projected = []
    for entry in value["results"][:MAX_SEARCH_RESULTS]:
        if not isinstance(entry, dict):
            raise BrokerError("server", 502)
        title = display_text(entry.get("title"), 300)
        content = search_content(entry.get("content"), 6000)
        published = entry.get("published")
        score = entry.get("score")
        if (not title or not content or (published is not None and not display_text(published, 80))
                or (score is not None and (isinstance(score, bool) or not isinstance(score, (int, float))
                                           or not math.isfinite(score) or abs(score) >= 1e15))):
            raise BrokerError("server", 502)
        projected.append({"title": title, "url": search_url(entry.get("url")), "content": content,
                          "published": published, "score": score})
    result = {"topic": request["topic"], "depth": request["depth"], "results": projected}
    for field, limit in (("topic", 80), ("depth", 32)):
        if field in value:
            text = display_text(value[field], limit)
            if not text:
                raise BrokerError("server", 502)
            result[field] = text
    # Fast searches return sources without a generated summary.
    raw_answer = value.get("answer")
    if isinstance(raw_answer, str) and len(raw_answer) <= 20_000 and not raw_answer.strip(" \r\n\t"):
        return result
    if raw_answer is not None:
        answer = search_content(raw_answer, 20_000)
        if not answer:
            raise BrokerError("server", 502)
        result["answer"] = answer
    return result


async def load_body(stream, limit):
    body = bytearray()
    async for chunk in stream.iter_chunked(16384):
        body.extend(chunk)
        if len(body) > limit:
            raise BrokerError("too_large", 413)
    return body


async def load_json(stream, limit):
    value = json.loads(await load_body(stream, limit))
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return value


def public_usage(value):
    if isinstance(value.get("quota"), dict):
        value = {**value, **value["quota"]}
    money = value.get("mode") == "paid" or any(k in value for k in ("remaining_rmb", "used_rmb", "budget_rmb"))
    fields = ({"balance": ("remaining_rmb", "remaining"), "used": ("used_rmb", "used"), "limit": ("budget_rmb", "limit")}
              if money else {"remaining": ("monthly_remaining", "remaining"), "used": ("monthly_used", "used"),
                             "limit": ("monthly_limit", "limit")})
    usage = {}
    for name, aliases in fields.items():
        for key in aliases:
            if type(value.get(key)) in (int, float) and abs(value[key]) < 1e15:
                usage[name] = value[key]
                break
    if usage and money:
        usage["currency"] = "CNY"
    return usage


def public_models(value):
    entries = value.get("data")
    if not isinstance(entries, list):
        raise ValueError("invalid models")

    def valid_price(entry, key):
        price = entry.get(key)
        if isinstance(price, bool) or not isinstance(price, (int, float)):
            return None
        if not math.isfinite(price) or price < 0 or price >= 1e12:
            return None
        return price

    models = []
    for entry in entries[:100]:
        model_id = display_text(entry.get("id"), 256) if isinstance(entry, dict) else None
        if model_id:
            model = {"id": model_id, "name": display_text(entry.get("display_name"), 256) or model_id}
            if type(entry.get("available")) is bool:
                model["available"] = entry["available"]
            tokens = entry.get("context_tokens")
            if type(tokens) is int and 0 < tokens < 100_000_000:
                model["contextTokens"] = tokens
            currency = display_text(entry.get("currency"), 8)
            if currency:
                model["currency"] = currency
            billing_mode = display_text(entry.get("billing_mode"), 24)
            if billing_mode:
                model["billingMode"] = billing_mode
            billing_unit = display_text(entry.get("billing_unit"), 64)
            if billing_unit:
                model["billingUnit"] = billing_unit
            billing_hint = display_text(entry.get("billing_hint"), 160)
            if billing_hint:
                model["billingHint"] = billing_hint
            price_basis = display_text(entry.get("price_basis"), 64)
            if price_basis:
                model["priceBasis"] = price_basis
            required_tier = display_text(entry.get("requires_tier"), 32)
            if required_tier:
                model["requiresTier"] = required_tier
            for source, target in (("payg_input_per_1m", "paygInputPer1m"),
                                   ("payg_output_per_1m", "paygOutputPer1m"),
                                   ("input_rmb_per_1m", "inputRmbPer1m"),
                                   ("output_rmb_per_1m", "outputRmbPer1m"),
                                   ("input_price", "inputPrice"),
                                   ("output_price", "outputPrice"),
                                   ("call_rmb", "paygCallPrice"),
                                   ("call_price", "callPrice")):
                price = valid_price(entry, source)
                if price is not None:
                    model[target] = price
            unavailable_reason = display_text(entry.get("unavailable_reason"), 256)
            if unavailable_reason:
                model["unavailableReason"] = unavailable_reason
            models.append(model)
    return models


def ensure_private(path, file_type, mode):
    info = path.lstat()
    if stat.S_IFMT(info.st_mode) != file_type or stat.S_IMODE(info.st_mode) != mode or info.st_uid != os.getuid():
        raise BrokerError("broker_unavailable", 503)
    return info


class ServicePreferences:
    """Keep only service switches on disk. No identities, prompts or tokens."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "services.json"

    def read(self):
        try:
            ensure_private(self.directory, stat.S_IFDIR, 0o700)
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                    raise ValueError
                raw = source.read(4097)
                if len(raw) > 4096:
                    raise ValueError
                value = json.loads(raw)
            if not isinstance(value, dict) or not all(type(flag) is bool for flag in value.values()):
                raise ValueError
        except FileNotFoundError:
            value = {}
        except (OSError, ValueError, BrokerError, RecursionError) as error:
            raise BrokerError("preferences", 503) from error
        # The pre-existing explicit send actions remain available by default.
        # Unlabelled Tea search used to share the browser switch. Keep a
        # previous denial when splitting these permissions on upgrade.
        value.setdefault("ming-tea.search", value.get("ming-browser.search", True))
        return {name: value.get(name, True) for name in sorted(CAPABILITIES)}

    def update(self, name, allowed):
        if not isinstance(name, str) or name not in CAPABILITIES or type(allowed) is not bool:
            raise BrokerError("bad_request", 400)
        switches = self.read()
        switches[name] = allowed
        try:
            self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            ensure_private(self.directory, stat.S_IFDIR, 0o700)
            temp = self.directory / (".services-" + uuid.uuid4().hex)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "wb") as target:
                    target.write(json.dumps(switches, sort_keys=True).encode())
                    target.flush()
                    os.fsync(fd)
                os.replace(temp, self.path)
            finally:
                temp.unlink(missing_ok=True)
        except (BrokerError, OSError) as error:
            raise BrokerError("preferences", 503) from error
        return self.read()


class LocalServer(web.Server):
    def connection_made(self, handler, transport):
        local_socket = transport.get_extra_info("socket")
        if hasattr(socket, "SO_PEERCRED"):
            _, uid, _ = struct.unpack("3i", local_socket.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != os.getuid():
                transport.close()
                return
        if len(self.connections) >= MAX_CONNECTIONS:
            transport.close()
            return
        super().connection_made(handler, transport)
        # Bound even connections that never finish sending HTTP headers.
        self.deadlines[handler] = asyncio.get_running_loop().call_later(CHAT_TIMEOUT + 15, transport.close)

    def connection_lost(self, handler, exc=None):
        deadline = self.deadlines.pop(handler, None)
        if deadline:
            deadline.cancel()
        super().connection_lost(handler, exc)


class ScaBroker:
    def __init__(self, runtime_dir, *, keyring=None, request_upstream=None, host_proof=None,
                 preferences_dir=None, desktop=False):
        # Standalone Tea and hosted relays have a separate billing policy.
        self.desktop = desktop
        self.runtime_dir = Path(runtime_dir)
        self.path = self.runtime_dir / "ming-ai" / "sca.sock"
        self.preferences = ServicePreferences(preferences_dir or self.path.parent)
        self.service_requests = {}
        self.keyring = keyring if keyring is not None else (MacKeyring() if sys.platform == "darwin" else SecretTool())
        self.host_proof = host_proof
        self.beta = None
        self.beta_revocation = None
        if sys.platform == "linux" and keyring is None and Path("/etc/ming-version").is_file():
            # The desktop installs these files together. Keep compatibility
            # with a standalone, non-OS installation of the application.
            if Path(__file__).with_name("ming_beta.py").is_file():
                from ming_beta import BetaChannel
                self.beta = BetaChannel(self, BetaKeys())
        self.request_upstream = request_upstream if request_upstream is not None else (
            lambda client, method, path, **options: client.request(method, ORIGIN + path, **options))
        self.last_activity = time.monotonic()
        self.active = 0
        self.active_models = 0
        self.login_lock = asyncio.Lock()
        self.login = None
        self.poll_task = None
        self.lookup_task = None
        self.rejected_token = None
        self.account_state_key = os.urandom(32)
        self.account_requests = {}
        self.account_generation = 0
        self.changing_session = False
        self.search_prompt = asyncio.Lock()
        self.metadata = None
        self.metadata_until = 0
        self.runner = None
        self.site = None
        self.client = None
        self.lock_fd = None
        self.socket_info = None

    async def start(self):
        if not self.runtime_dir.is_absolute():
            raise BrokerError("broker_unavailable", 503)
        ensure_private(self.runtime_dir, stat.S_IFDIR, 0o700)
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        ensure_private(self.path.parent, stat.S_IFDIR, 0o700)
        lock_path = self.path.parent / "sca.lock"
        self.lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            ensure_private(lock_path, stat.S_IFREG, 0o600)
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                ensure_private(self.path, stat.S_IFSOCK, 0o600)
                self.path.unlink()
            except FileNotFoundError:
                pass
            quiet_logger = logging.Logger("ming-sca-local")
            quiet_logger.addHandler(logging.NullHandler())
            server = LocalServer(self.handle, handler_cancellation=True, keepalive_timeout=5,
                                 logger=quiet_logger, access_log=None, max_line_size=4096, max_field_size=4096,
                                 auto_decompress=False)
            server.deadlines = {}
            self.runner = web.ServerRunner(server, shutdown_timeout=0.1, access_log=None)
            self.client = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=MAX_CONNECTIONS, force_close=True),
                                                cookie_jar=aiohttp.DummyCookieJar(), trust_env=True,
                                                json_serialize=lambda value: json.dumps(
                                                    value, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                                                auto_decompress=False, read_bufsize=512 * 1024)
            # aiohttp treats every GET as replayable. A successful device poll consumes the approval.
            self.client._retry_connection = False
            await self.runner.setup()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(self.path))
                self.socket_info = self.path.lstat()
                self.path.chmod(0o600)
                self.site = web.SockSite(self.runner, listener.dup(), backlog=MAX_CONNECTIONS)
                await self.site.start()
        except (Exception, asyncio.CancelledError):
            await self.close()
            raise

    async def close(self):
        if self.runner is not None:
            await self.runner.cleanup()
        for task in (self.poll_task, self.lookup_task):
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self.beta_revocation:
            await asyncio.gather(self.beta_revocation, return_exceptions=True)
        if self.client is not None:
            await self.client.close()
        if self.lock_fd is not None:
            try:
                if self.socket_info and os.path.samestat(self.socket_info, self.path.lstat()):
                    self.path.unlink()
            except FileNotFoundError:
                pass
            finally:
                os.close(self.lock_fd)
                self.lock_fd = None

    def idle(self):
        now = time.monotonic()
        return (not self.active and (not self.beta or not self.beta.outstanding())
                and (not self.beta_revocation or self.beta_revocation.done())
                and (not self.poll_task or self.poll_task.done())
                and (not self.lookup_task or self.lookup_task.done())
                and (not self.runner or not self.runner.server.connections)
                and (not self.login or now >= self.login["deadline"])
                and now - self.last_activity >= IDLE_SECONDS)

    async def stop_if_idle(self):
        if self.idle():
            await self.site.stop()
            return True
        return False

    async def handle(self, request):
        routes = {
            ("GET", "/account"): self.account,
            ("GET", "/account?refresh=1"): self.account,
            ("GET", "/account-state"): self.account_state,
            ("GET", "/preferences"): self.service_preferences,
            ("POST", "/preferences"): self.service_preferences,
            ("POST", "/login/start"): self.start_login,
            ("POST", "/login/poll"): self.poll_login,
            ("POST", "/logout"): self.logout,
            ("POST", "/im/session"): self.im_session,
            ("POST", "/im/connect-session"): self.im_session,
            ("POST", "/speech/transcribe"): self.speech,
            ("POST", "/search"): self.search,
            ("POST", "/v1/chat/completions"): self.chat,
        }
        if self.beta:
            from ming_beta import ROUTES
            routes.update({("POST", "/beta/"+action):self.beta.handle for action in ROUTES})
        handler = routes.get((request.method, request.raw_path))
        if handler is None:
            return error_response(BrokerError("not_found", 404))
        self.active += 1
        try:
            if request.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise BrokerError("bad_request", 400)
            if request.content_length and request.content_length > MAX_REQUEST:
                raise BrokerError("too_large", 413)
            if request.raw_path in SERVICE_ROUTES:
                if self.changing_session:
                    raise BrokerError("conflict", 409)
                action, apps = SERVICE_ROUTES[request.raw_path]
                app = request.headers.get("X-Ming-App", apps[0])
                if app not in apps:
                    raise BrokerError("bad_request", 400)
                capability = f"{app}.{action}"
                if not self.preferences.read()[capability]:
                    raise BrokerError("denied", 403)
                self.service_requests[asyncio.current_task()] = (capability, request.transport)
            async with asyncio.timeout(CHAT_TIMEOUT + 5):
                result = await handler(request)
            result.force_close()
            return result
        except BrokerError as error:
            result = error_response(error)
        except asyncio.TimeoutError:
            result = error_response(BrokerError("timeout", 504))
        except (aiohttp.ClientError, OSError):
            result = error_response(BrokerError("offline", 503))
        except Exception:
            result = error_response(BrokerError("server", 502))
        finally:
            self.service_requests.pop(asyncio.current_task(), None)
            self.account_requests.pop(asyncio.current_task(), None)
            self.active -= 1
            self.last_activity = time.monotonic()
        result.force_close()
        return result

    async def service_preferences(self, request):
        if request.method == "POST":
            try:
                async with asyncio.timeout(5):
                    data = await load_json(request.content, 1024)
                if set(data) != {"capability", "allowed"}:
                    raise ValueError
            except (ValueError, RecursionError) as error:
                raise BrokerError("bad_request", 400) from error
            name = data["capability"]
            switches = self.preferences.update(name, data["allowed"])
            if not switches[name]:
                for task, (capability, transport) in self.service_requests.items():
                    if capability == name:
                        self.stop_request(task, transport)
        else:
            switches = self.preferences.read()
        return web.json_response({"capabilities": switches}, headers={"Cache-Control": "no-store"})

    def upstream(self, method, path, *, token=None, payload=None, request_id=None, timeout=LOGIN_TIMEOUT,
                 stream=False, data=None, content_type=None):
        headers = {"Accept": "text/event-stream" if stream else "application/json",
                   "Accept-Encoding": "identity"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if request_id:
            headers["Idempotency-Key"] = request_id
        if content_type:
            headers["Content-Type"] = content_type
        return self.request_upstream(
            self.client, method, path, headers=headers, json=payload, data=data, allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=timeout, connect=min(8, timeout), sock_read=min(65, timeout)),
        )

    async def check_status(self, response, token=None):
        status = response.status
        if status == 200:
            return
        rejected = status == 401 or (status == 403 and any(
            INVALID_BEARER.fullmatch(header.strip()) for header in response.headers.getall("WWW-Authenticate", [])
        ))
        if rejected and token:
            self.reject_session(token)
            raise BrokerError("expired", 401)
        if status in (403, 409, 429):
            raise BrokerError({403: "denied", 409: "conflict", 429: "quota"}[status], status)
        if status == 402 and response.content_type == "application/json":
            try:
                payload = await load_json(response.content, MAX_ACCOUNT)
                error = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(error, dict) and error.get("code") == "credit_balance_empty":
                    raise BrokerError("credit_balance_empty", 402)
            except ValueError:
                pass
            except BrokerError:
                raise
        if status == 402:
            raise BrokerError("quota", 429)
        if status in (408, 504):
            raise BrokerError("timeout", 504)
        if status == 503 and response.content_type == "application/json":
            try:
                payload = await load_json(response.content, MAX_ACCOUNT)
                if isinstance(payload.get("error"), dict) and payload["error"].get("code") == "software_tools_unavailable":
                    raise BrokerError("software_tools_unavailable", 503)
            except ValueError:
                pass
            except BrokerError as error:
                if error.code == "software_tools_unavailable":
                    raise
        if status in (502, 503):
            raise BrokerError("offline", 503)
        if status in (400, 422, 413):
            raise BrokerError("bad_request" if status != 413 else "too_large", status)
        raise BrokerError("server", 502)

    async def upstream_json(self, method, path, *, token=None, timeout=LOGIN_TIMEOUT):
        async with self.upstream(method, path, token=token, timeout=timeout) as response:
            await self.check_status(response, token)
            try:
                return await load_json(response.content, MAX_ACCOUNT)
            except (ValueError, BrokerError) as error:
                raise BrokerError("server", 502) from error

    async def credentials(self, request=None):
        if self.changing_session:
            raise BrokerError("conflict", 409)
        generation = self.account_generation
        if self.lookup_task is None or self.lookup_task.done():
            self.lookup_task = asyncio.create_task(self.keyring.lookup())
            self.lookup_task.add_done_callback(finish_task)
        try:
            entry = await asyncio.wait_for(asyncio.shield(self.lookup_task), ACCOUNT_KEYRING_WAIT)
        except asyncio.TimeoutError as error:
            # Let a Secret Service unlock prompt finish while the account UI remains responsive.
            raise BrokerError("keyring", 503) from error
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise BrokerError("keyring", 503) from None
        if generation != self.account_generation:
            raise BrokerError("conflict", 409)
        if entry is None:
            raise BrokerError("auth", 401)
        token = entry.get("token") if isinstance(entry, dict) else None
        try:
            check_token(token)
        except BrokerError as error:
            if error.code == "expired":
                self.reject_session(token)
            raise
        if token == self.rejected_token:
            raise BrokerError("expired", 401)
        if request is not None:
            expected = request.headers.get("X-Ming-Revision")
            if expected is not None and expected != self.revision(token):
                raise BrokerError("conflict", 409)
            self.account_requests[asyncio.current_task()] = (token, request.transport)
        return token, display_text(entry.get("username"), 256)

    def revision(self, token):
        return hmac.digest(self.account_state_key, token.encode("ascii"), "sha256").hex()

    @staticmethod
    def stop_request(task, transport):
        if transport is not None:
            transport.abort()
        task.cancel()

    def reject_session(self, token):
        self.rejected_token = token
        if self.beta and (not self.beta_revocation or self.beta_revocation.done()):
            self.beta_revocation = asyncio.create_task(self.beta.disconnect())
            self.beta_revocation.add_done_callback(finish_task)
        for task, (active_token, transport) in self.account_requests.items():
            if task in self.service_requests and task != asyncio.current_task() and token == active_token:
                self.stop_request(task, transport)

    def cancel_account_requests(self):
        self.account_generation += 1
        self.account_state_key = os.urandom(32)
        # Include pre-authentication body reads. A slow unlabelled request
        # started under A must never be completed using B's credentials.
        for task, (_, transport) in (self.account_requests | self.service_requests).items():
            self.stop_request(task, transport)

    async def account_state(self, _request):
        try:
            token, username = await self.credentials()
        except BrokerError as error:
            result = {"loggedIn": False}
            if error.code != "auth":
                result["error"] = error.code
        else:
            result = {"loggedIn": True, "revision": self.revision(token)}
            if username:
                result["username"] = username
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def account(self, request):
        try:
            token, username = await self.credentials(request)
        except BrokerError as error:
            result = {"loggedIn": False}
            if error.code != "auth":
                result["error"] = error.code
            return web.json_response(result, headers={"Cache-Control": "no-store"})

        result = {"loggedIn": True}
        if self.desktop:
            result["revision"] = self.revision(token)
        if username:
            result["username"] = username
        cached = self.metadata[1] if self.metadata and self.metadata[0] == token else {}
        if request.query.get("refresh") == "1" or not cached or time.monotonic() >= self.metadata_until:
            try:
                models, usage = await asyncio.gather(
                    self.upstream_json("GET", MODEL_API + "/models", token=token, timeout=4),
                    self.upstream_json("GET", MODEL_API + "/usage", token=token, timeout=4),
                    return_exceptions=True,
                )
                if token == self.rejected_token:
                    result = {"loggedIn": False, "error": "expired"}
                else:
                    if isinstance(models, Exception):
                        raise models
                    if isinstance(usage, Exception):
                        raise usage
                    cached = {"models": public_models(models), "usage": public_usage(usage)}
                    if usage.get("mode") in ("free", "paid", "payg"):
                        cached["mode"] = usage["mode"]
                    if self.desktop:
                        expected = {"free": "free", "paid": "auto"}.get(cached.get("mode"))
                        cached["models"] = [item for item in cached["models"] if item["id"] == expected]
                    plan = usage.get("tier") or usage.get("plan")
                    if isinstance(plan, dict):
                        cached["plan"] = {field: display_text(plan[field], 256) for field in ("key", "name", "expires_at")
                                          if display_text(plan.get(field), 256) is not None}
                    auto = usage.get("auto_free")
                    if isinstance(auto, dict):
                        cached["autoFree"] = {field: auto[field] for field in ("limit", "used", "remaining")
                                              if type(auto.get(field)) in (int, float)}
                    self.metadata = token, cached
                    self.metadata_until = time.monotonic() + 15
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                result["error"] = "offline"
            except BrokerError as error:
                result["error"] = "offline" if error.code == "timeout" else error.code
            except ValueError:
                result["error"] = "server"
        if result["loggedIn"]:
            result.update(cached)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def speech(self, request):
        token, _ = await self.credentials(request)
        if request.content_type not in SPEECH_TYPES:
            raise BrokerError("bad_request", 415)
        data = await load_body(request.content, 1024 * 1024)
        if not data:
            raise BrokerError("bad_request", 400)
        async with self.upstream("POST", SPEECH_API, token=token, data=data, content_type=request.content_type,
                                 timeout=35) as response:
            await self.check_status(response, token)
            value = await load_json(response.content, MAX_ACCOUNT)
        text = value.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 16_000:
            raise BrokerError("server", 502)
        return web.json_response({"text": text.strip(), "model": SPEECH_MODEL}, headers={"Cache-Control": "no-store"})

    async def confirm_search(self, username, app, query):
        # Query and display name travel through stdin only. A caller-provided
        # label can never grant this permission. Require a fresh local action.
        title = "铭荼资讯" if app == "ming-tea" else "若蘅"
        safe = lambda text: "".join(c if c.isprintable() else "�" for c in text)
        detail = (f"{title}申请联网搜索一次。\n账户：{safe(username or '当前账户')}\n\n"
                  "Scallion 会保存搜索词和结果。搜索与桌面聊天分开计费。"
                  "赠送次数用完后，继续本次搜索可能从账户余额按次扣费。\n\n"
                  f"本次搜索词\n{safe(query)}")
        try:
            process = await asyncio.create_subprocess_exec(
                "/usr/bin/zenity", "--text-info", "--title=Ming 账户 · 单次联网搜索",
                "--width=530", "--height=360", "--checkbox=我同意本次搜索可能按次扣费",
                "--ok-label=搜索一次", "--cancel-label=取消",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(process.communicate(detail.encode()), 35)
                return process.returncode == 0
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        except (OSError, asyncio.TimeoutError):
            return False

    async def search(self, request):
        try:
            async with asyncio.timeout(8):
                value = await load_json(request.content, MAX_SEARCH_REQUEST)
            if set(value) != {"query", "topic", "depth"}:
                raise ValueError
            search_request = {}
            for field, limit in (("query", 2000), ("topic", 80), ("depth", 32)):
                text = value.get(field)
                if not isinstance(text, str) or not text.strip() or not display_text(text, limit):
                    raise ValueError
                search_request[field] = text.strip()
        except (ValueError, RecursionError) as error:
            raise BrokerError("bad_request", 400) from error

        if self.desktop and request.headers.get("X-Ming-Search-Intent") != "manual":
            raise BrokerError("denied", 403)
        token, username = await self.credentials(request)
        if self.desktop:
            if self.search_prompt.locked():
                raise BrokerError("busy", 503)
            async with self.search_prompt:
                if not await self.confirm_search(username, request.headers.get("X-Ming-App"), search_request["query"]):
                    raise BrokerError("denied", 403)
                if (await self.credentials(request))[0] != token:
                    raise BrokerError("conflict", 409)
        self.metadata_until = 0
        async with self.upstream("POST", "/api/ai-assistant/search", token=token, payload=search_request,
                                 timeout=SEARCH_TIMEOUT) as response:
            if response.status == 402:
                raise BrokerError("search_balance_empty", 402)
            await self.check_status(response, token)
            try:
                result = await load_json(response.content, MAX_SEARCH_RESPONSE)
            except (ValueError, BrokerError) as error:
                raise BrokerError("server", 502) from error
        return web.json_response(public_search(result, search_request), headers={"Cache-Control": "no-store"})

    async def im_session(self, request):
        token, _ = await self.credentials(request)
        role = "connect" if request.raw_path == "/im/connect-session" else "relay"
        payload = {"role": role}
        if self.host_proof and role == "relay":
            payload["hostProof"] = self.host_proof
        async with self.upstream("POST", "/api/ming-agent/auth/im/session", token=token,
                                 payload=payload) as response:
            await self.check_status(response, token)
            value = await load_json(response.content, MAX_ACCOUNT)
        url = urlsplit(str(value.get("hubUrl", "")))
        if (url.scheme not in ("https", "http") or not url.hostname or url.username or url.password
                or url.query or url.fragment or url.path not in ("", "/")
                or (url.scheme == "http" and url.hostname not in ("127.0.0.1", "localhost", "::1"))):
            raise BrokerError("server", 502)
        ticket = value.get("token")
        user = value.get("user")
        user_id = str(user.get("id", "")) if isinstance(user, dict) else ""
        if (not isinstance(ticket, str) or not 1 <= len(ticket) <= 4096 or not user_id
                or type(value.get("expiresIn")) is not int or not 1 <= value["expiresIn"] <= 300):
            raise BrokerError("server", 502)
        return web.json_response({"hubUrl": value["hubUrl"], "token": ticket,
                                  "expiresIn": value["expiresIn"], "userId": user_id},
                                 headers={"Cache-Control": "no-store"})

    async def start_login(self, _request):
        async with self.login_lock:
            device_path = DEVICE
            async with self.upstream("POST", device_path) as response:
                if response.status in (404, 405) or (response.status == 200 and response.content_type != "application/json"):
                    device_path = COMPAT_DEVICE
                    data = None
                else:
                    await self.check_status(response)
                    data = await load_json(response.content, MAX_ACCOUNT)
            if data is None:
                data = await self.upstream_json("POST", device_path)
            code = data.get("deviceCode")
            user_code = display_text(data.get("userCode"), 32)
            expires = data.get("expiresIn")
            interval = data.get("interval")
            if (not isinstance(code, str) or not DEVICE_CODE.fullmatch(code) or not user_code
                    or type(expires) is not int or not 1 <= expires <= 900
                    or type(interval) is not int or not 1 <= interval <= 60):
                raise BrokerError("server", 502)
            verification = verification_url(data.get("verificationUrl"))
            self.login = {"code": code, "device_path": device_path, "deadline": time.monotonic() + expires, "interval": interval, "next": 0}
        return web.json_response({"deviceCode": code, "userCode": user_code, "verificationUrl": verification,
                                  "expiresIn": expires, "interval": interval}, headers={"Cache-Control": "no-store"})

    async def poll_login(self, request):
        try:
            async with asyncio.timeout(5):
                data = await load_json(request.content, 1024)
            code = data.get("deviceCode")
            if not isinstance(code, str) or not DEVICE_CODE.fullmatch(code):
                raise ValueError
        except ValueError as error:
            raise BrokerError("bad_request", 400) from error
        if not self.poll_task or self.poll_task.done():
            self.poll_task = asyncio.create_task(self._poll(code))
            self.poll_task.add_done_callback(finish_task)
        else:
            return web.json_response({"status": "pending"}, headers={"Cache-Control": "no-store"})
        # An approved poll consumes the login code upstream. Finish saving it even if the caller closes.
        result = await asyncio.shield(self.poll_task)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def _poll(self, code):
        async with self.login_lock:
            login = self.login
            now = time.monotonic()
            if not login or login["code"] != code or now >= login["deadline"]:
                return {"status": "expired"}
            if now < login["next"]:
                return {"status": "slow_down"}
            login["next"] = now + login["interval"]
            try:
                data = await self.upstream_json("GET", f"{login.get('device_path', DEVICE)}/{code}")
            except BrokerError as error:
                if error.code == "denied":
                    data = {"status": "denied"}
                elif error.code == "quota":
                    return {"status": "slow_down"}
                else:
                    raise
            status = data.get("status")
            if status in ("pending", "slow_down"):
                return {"status": status}
            self.login = None
            if status in ("denied", "expired"):
                return {"status": status}
            if status != "approved":
                raise BrokerError("server", 502)
            token = data.get("token")
            check_token(token)
            user = data.get("user")
            username = display_text(user.get("username"), 256) if isinstance(user, dict) else None
            await self.replace_session({"token": token, **({"username": username} if username else {})})
            return {"status": "approved", **({"username": username} if username else {})}

    async def replace_session(self, entry):
        # Under login_lock. Revoke before waiting for beta cleanup or a possibly
        # locked keyring, and fence new service requests throughout the change.
        self.changing_session = True
        self.cancel_account_requests()
        self.metadata = None
        try:
            await self.cancel_lookup()
            if self.beta:
                await self.beta.disconnect()
            if entry is None:
                await self.keyring.clear()
            else:
                await self.keyring.store(entry)
            self.rejected_token = None
        finally:
            self.changing_session = False

    async def cancel_lookup(self):
        if self.lookup_task and not self.lookup_task.done():
            self.lookup_task.cancel()
            await asyncio.gather(self.lookup_task, return_exceptions=True)

    async def logout(self, request):
        async with self.login_lock:
            expected = request.headers.get("X-Ming-Revision")
            if expected is not None:
                token, _ = await self.credentials()
                if expected != self.revision(token):
                    raise BrokerError("conflict", 409)
            self.login = None
            await self.replace_session(None)
        return web.json_response({"loggedIn": False}, headers={"Cache-Control": "no-store"})

    async def desktop_payload(self, token, payload, request_id):
        """Build only the reviewed text contract. Never include tools, images or wallet hints."""
        messages = []
        for item in payload["messages"]:
            if not isinstance(item, dict) or item.get("role") not in ("user", "assistant", "system"):
                raise BrokerError("text_only", 400)
            content = item.get("content")
            if isinstance(content, list) and all(
                    isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
                    for part in content):
                content = "\n".join(part["text"] for part in content)
            if not isinstance(content, str) or not content.strip() or item.get("tool_calls"):
                raise BrokerError("text_only", 400)
            messages.append({"role": item["role"], "content": content})
        if not messages:
            raise BrokerError("bad_request", 400)
        if len(messages) > 64 or len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()) > 131072:
            raise BrokerError("too_large", 413)
        limit = payload.get("max_tokens", payload.get("max_completion_tokens", 1024))
        if type(limit) is not int or limit < 1:
            raise BrokerError("bad_request", 400)
        usage = await self.upstream_json("GET", MODEL_API + "/usage", token=token, timeout=6)
        mode = usage.get("mode")
        if mode == "free":
            if usage.get("exhausted") is True:
                raise BrokerError("quota", 429)
            model = "free"
        elif mode == "paid":
            model = "auto"
        elif mode == "payg":
            raise BrokerError("billing_blocked", 403)
        else:
            raise BrokerError("server", 502)
        return {"model": model, "messages": messages, "stream": payload.get("stream", False),
                "max_tokens": min(limit, 4096), "metadata": {"request_id": request_id}}

    async def desktop_status(self, response, token, model, request_id):
        if response.status == 502:
            raise BrokerError("server", 502)
        if response.status == 404:
            raise BrokerError("chat_unavailable", 404)
        if response.status == 409:
            # Never resend content. Fetch only the new entitlement and invalidate
            # old UI metadata even when the refresh itself is unavailable.
            self.metadata = None
            try:
                await self.upstream_json("GET", MODEL_API + "/usage", token=token, timeout=6)
            except (BrokerError, aiohttp.ClientError, OSError, asyncio.TimeoutError):
                pass
            raise BrokerError("conflict", 409)
        if response.status == 402:
            raise BrokerError("quota", 402)
        if response.status == 403 and not response.headers.get("WWW-Authenticate"):
            try:
                data = await load_json(response.content, MAX_ACCOUNT)
                if isinstance(data.get("error"), dict) and data["error"].get("code") == "payg_not_allowed":
                    raise BrokerError("billing_blocked", 403)
            except ValueError:
                pass
        await self.check_status(response, token)
        accepted = ("free",) if model == "free" else ("included_auto", "package")
        billing = response.headers.get("X-Scallion-Billing-Source")
        if response.headers.get("X-Request-ID") != request_id or billing not in accepted:
            raise BrokerError("server", 502)
        return billing

    async def chat(self, request):
        if self.active_models >= MAX_MODELS:
            return error_response(BrokerError("busy", 503))
        self.active_models += 1
        request_id = uuid.uuid4().hex
        try:
            try:
                async with asyncio.timeout(8):
                    payload = await load_json(request.content, MAX_REQUEST)
                if (not isinstance(payload.get("model"), str) or not payload["model"]
                        or not isinstance(payload.get("messages"), list)
                        or type(payload.get("stream", False)) is not bool
                        or not isinstance(payload.get("metadata", {}), dict)):
                    raise ValueError
                payload.setdefault("metadata", {})["request_id"] = request_id
            except (ValueError, RecursionError) as error:
                raise BrokerError("bad_request", 400) from error

            token, _ = await self.credentials(request)
            if self.desktop:
                route = DESKTOP_CHAT
                payload = await self.desktop_payload(token, payload, request_id)
            else:
                route = MODEL_API + "/chat/completions"
                cached = self.metadata[1] if self.metadata and self.metadata[0] == token else {}
                mode = cached.get("mode") or cached.get("plan", {}).get("key")
                if payload["model"] == "auto" and mode == "free":
                    payload["model"] = "free"
                if payload["model"] == "free":
                    payload.pop("auto_preference", None)
            stream = payload.get("stream", False)
            self.metadata_until = 0
            headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
            async with self.upstream("POST", route, token=token, payload=payload,
                                     request_id=request_id, stream=stream, timeout=CHAT_TIMEOUT) as response:
                if self.desktop:
                    headers["X-Scallion-Billing-Source"] = await self.desktop_status(
                        response, token, payload["model"], request_id)
                else:
                    await self.check_status(response, token)
                if stream:
                    if response.content_type != "text/event-stream":
                        raise BrokerError("server", 502)
                    headers["Content-Type"] = "text/event-stream; charset=utf-8"
                    return await self.relay_stream(request, response, headers)
                value = await load_json(response.content, MAX_RESPONSE)
                if not isinstance(value.get("choices"), list):
                    raise BrokerError("server", 502)
                return web.json_response(value, headers=headers)
        except BrokerError as error:
            return error_response(error, request_id)
        except asyncio.TimeoutError:
            return error_response(BrokerError("timeout", 504), request_id)
        except (aiohttp.ClientConnectionError, OSError):
            return error_response(BrokerError("offline", 503), request_id)
        except (aiohttp.ClientError, ValueError, RecursionError):
            return error_response(BrokerError("server", 502), request_id)
        finally:
            self.active_models -= 1
            self.metadata_until = 0

    async def relay_stream(self, request, upstream, headers):
        response = web.StreamResponse(headers=headers)
        response.force_close()
        transport = request.transport
        await response.prepare(request)
        size = 0
        # SSE records can span chunks and individual tool argument lines can exceed
        # aiohttp's readline limit. Stop at the final event even if the socket stays open.
        pending = bytearray()
        complete = False
        try:
            async for raw in upstream.content.iter_chunked(64 * 1024):
                size += len(raw)
                if size > MAX_RESPONSE:
                    break
                await response.write(raw)
                lines = raw.split(b"\n")
                pending.extend(lines[0])
                if len(lines) == 1:
                    continue
                lines[0] = pending
                pending = bytearray(lines.pop())
                for line in lines:
                    if complete and not line.strip():
                        await response.write_eof()
                        return response
                    if line.strip() == b"data: [DONE]":
                        complete = True
            if size <= MAX_RESPONSE and (complete or pending.strip() == b"data: [DONE]"):
                await response.write_eof()
                return response
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ValueError):
            pass
        # A truncated stream must remain a transport failure after partial output.
        if transport is not None:
            transport.abort()
        return response


class ScaService:
    """Bridge the existing GLib service lifecycle to the broker's asyncio loop."""

    def __init__(self):
        self.loop = None
        self.thread = None
        self.broker = None

    def initialize(self):
        if self.broker is not None:
            return
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if not runtime:
            raise BrokerError("broker_unavailable", 503)
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
            self.thread.start()

        async def start():
            broker = ScaBroker(runtime, desktop=True, preferences_dir=Path.home() / ".config" / "ming-account")
            await broker.start()
            self.broker = broker

        self.submit(start(), timeout=3)

    def submit(self, coro, timeout):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise

    def stop_if_idle(self):
        if self.broker is None:
            return True
        return self.submit(self.broker.stop_if_idle(), timeout=1)

    def close(self):
        if self.loop is not None:
            try:
                if self.broker is not None:
                    self.submit(self.broker.close(), timeout=2)
            finally:
                self.loop.call_soon_threadsafe(self.loop.stop)
                self.thread.join(2)
                if not self.thread.is_alive():
                    self.loop.close()
