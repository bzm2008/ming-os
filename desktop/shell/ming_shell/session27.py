"""Client for the native ming-session parent. Never invoke power helpers."""

import json
import os
import socket
import stat
import struct
import time

from . import status_model


_FRAME = struct.Struct("=I")  # session-ipc.c uses uint32_t in native byte order
_CREDENTIALS = struct.Struct("=iII")
_MAX_REPLY = 16 * 1024
_METHODS = {name: name.lower() for _, _, name, _ in status_model.MENU_ACTIONS}
_UNAVAILABLE = "无法连接当前桌面会话，请检查会话状态。"
_UNCERTAIN = "未收到会话确认，操作结果未知。请先检查当前状态，避免重复操作。"


def _endpoint():
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    uid = os.getuid()
    if (uid == 0 or uid != os.geteuid() or not os.path.isabs(runtime)
            or os.path.realpath(runtime) != runtime or not hasattr(socket, "SO_PEERCRED")):
        raise PermissionError()
    directory = os.path.join(runtime, "ming")
    address = os.path.join(directory, "session.sock")
    for path, kind, mode in ((runtime, stat.S_ISDIR, 0o700), (directory, stat.S_ISDIR, 0o700),
                             (address, stat.S_ISSOCK, 0o600)):
        entry = os.lstat(path)
        if not kind(entry.st_mode) or entry.st_uid != uid or stat.S_IMODE(entry.st_mode) != mode:
            raise PermissionError()
    return address


def _validate_peer(client):
    peer = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size)
    pid, uid, _ = _CREDENTIALS.unpack(peer)
    if uid != os.getuid() or pid <= 1 or pid != os.getppid():
        raise PermissionError()
    # The shell is exec'd as a direct child. Trust only the installed binary,
    # not a command line, environment-supplied path or user-written marker.
    binary = os.stat("/proc/%d/exe" % pid)
    if binary.st_uid != 0 or not stat.S_ISREG(binary.st_mode) or binary.st_mode & 0o022:
        raise PermissionError()
    for path in ("/usr/bin/ming-session", "/usr/local/bin/ming-session"):
        try:
            if os.path.samestat(binary, os.stat(path)):
                return
        except FileNotFoundError:
            continue
    raise PermissionError()


def _read_exact(client, count, deadline):
    data = bytearray()
    while len(data) < count:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        client.settimeout(remaining)
        piece = client.recv(count - len(data))
        if not piece:
            raise ConnectionError()
        data.extend(piece)
    return bytes(data)


def _exchange(request, timeout):
    address = _endpoint()
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(address)
        _validate_peer(client)
        data = json.dumps(request, separators=(",", ":")).encode("utf-8")
        client.sendall(_FRAME.pack(len(data)) + data)
        length, = _FRAME.unpack(_read_exact(client, _FRAME.size, deadline))
        if not 0 < length <= _MAX_REPLY:
            raise ValueError()
        reply = json.loads(_read_exact(client, length, deadline).decode("utf-8"))
        if not isinstance(reply, dict) or reply.get("result") not in ("ok", "error"):
            raise ValueError()
        return reply


class NativeSessionClient:
    """The server checks peer UID and registered component PID even for get_status."""

    def probe(self):
        try:
            reply = _exchange({"type": "get_status"}, .8)
            status = reply.get("status")
            if (reply.get("result") != "ok" or not isinstance(status, dict)
                    or status.get("phase") not in ("running", "degraded")
                    or status.get("locked") is not False):
                raise ValueError()
        except (OSError, ValueError, struct.error, RecursionError):
            return {"reachable": False, "methods": [], "reason": _UNAVAILABLE}
        methods = [name for name in _METHODS if name not in status_model.TOKEN_REQUIRED_METHODS
                   or status.get("confirmed_power_v1") is True]
        return {"reachable": True, "methods": methods, "reason": ""}

    def dispatch(self, method, issue_token):
        # Re-check after the user has confirmed. Never trust a stale menu,
        # retry a timed-out request, or switch transports after a denial.
        if method not in _METHODS:
            return False, "当前会话不支持此操作。"
        state = self.probe()
        if not state["reachable"] or method not in state["methods"]:
            return False, state["reason"] or "当前会话不支持此操作。"
        request = {"type": _METHODS[method]}
        if method in status_model.TOKEN_REQUIRED_METHODS:
            token, _ = issue_token()
            if not token:
                return False, "无法生成确认凭证，操作已取消。"
            request["token"] = token
        try:
            # logind has a 4 s reply budget. Allow time for the session's
            # snapshot and IPC tick before classifying the result as unknown.
            reply = _exchange(request, 6.0 if method in ("Reboot", "Shutdown") else 1.5)
        except (OSError, ValueError, struct.error, RecursionError):
            return False, _UNCERTAIN
        if reply == {"result": "ok"}:
            return True, "会话已接受请求。"
        if reply.get("error") == "os.ming.Error.NotAuthorized":
            return False, "会话未授权此操作，请重新确认。"
        return False, "会话未能执行此操作，请检查权限和正在运行的程序。"
