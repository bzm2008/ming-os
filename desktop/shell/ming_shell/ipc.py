# 职责：ming-shell 的就绪 IPC 通道 —— 建 $XDG_RUNTIME_DIR/ming/<name>.sock 并
#       响应 ping。**这是 ming-session 判定 shell 就绪的唯一真实判据**
#       （session-probe.c: ming_probe_kind_for(COMP_SHELL) == MING_PROBE_KIND_IPC）。
# 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序）
#       desktop/session/src/session-ipc.h（帧格式：32 位小端长度 + payload）
#       desktop/session/src/session-probe-live.c（探测端实现，见下方"对端协议"）
# 状态：M3 第 1 步（只实现 ping；Shell1 方法面留给第 6 步）
# 负责人：ming-shell（桌面外壳）
#
# --- 对端协议（逐字读 session-probe-live.c / session-ipc.c 得到，非猜测）---
#
#   session-probe-live.c : ming_live_probe_ipc_ready()
#     ① 判据 A：stat() 路径必须存在（否则 "socket missing"，直接短路）
#     ② 判据 B：非阻塞 connect + poll(POLLOUT, 200ms) 建立连接
#     ③ 发一帧：ming_ipc_send_frame(fd, "{\"type\":\"ping\"}")
#     ④ poll(POLLIN, 200ms) 等回包；超时 → 判 not ready
#     ⑤ 读一帧：ming_ipc_recv_frame(fd)
#     ⑥ 判定：ming_probe_ipc_verdict() == strstr(resp, "\"result\":\"ok\"") != NULL
#
#   session-ipc.c : ming_ipc_send_frame() / ming_ipc_recv_frame()
#     帧 = 4 字节**小端** uint32 长度 + payload（payload 不含 NUL）
#     recv 侧拒绝 len == 0 或 len > 4MiB
#
#   session-probe.c : ming_probe_sock_path()
#     路径 = "%s/ming/%s.sock" % (XDG_RUNTIME_DIR, component_name)
#     → shell 组件名 "shell"（session-launch.c 的组件表）→ ming/shell.sock
#
# 因此本模块必须产出**恰好**：4 字节小端长度 + `{"type":"ping"}` 的请求能被
# 解开，并回一帧 payload 里含 `"result":"ok"` 的 JSON。注意 `json.dumps` 默认
# 会插入空格（`{"result": "ok"}`），那样 `strstr` 找不到 `"result":"ok"` ——
# 必须用 separators=(",", ":") 压掉空格。
import errno
import json
import os
import socket
import stat

# 帧上限与 session-ipc.c 保持一致（对端 recv 拒绝 > 4MiB 的帧）。
MAX_FRAME = 4 * 1024 * 1024
# 目录/套接字权限：与 session 的 ipc_prepare_dir / bind 同口径（0700 / 0600）。
DIR_MODE = 0o700
SOCK_MODE = 0o600

# 本进程对外提供就绪通道的组件名。session-launch.c 的组件表里
# COMP_SHELL 与 COMP_NOTIFICATIONS 的 binary 都是 "ming-shell"（同一进程），
# 两者都用 IPC 判据，所以两个 socket 都由本进程提供。
# ⚠ 这里"通道就绪"只表示 ming-shell 进程活着且 IPC 在应答；真正的
#   org.freedesktop.Notifications D-Bus 服务是第 5 步的事。
DEFAULT_COMPONENT_NAMES = ("shell", "notifications")

# 回包：必须与 session-probe.c 的 strstr("\"result\":\"ok\"") 逐字匹配。
OK_RESPONSE = json.dumps({"result": "ok"}, separators=(",", ":"))


def encode_frame(payload):
    """把 payload 编成对端期望的帧：4 字节小端长度 + payload。"""
    data = payload.encode("utf-8")
    return len(data).to_bytes(4, "little") + data


def decode_frames(buf):
    """从累积缓冲区里切出所有完整帧。

    返回 (frames, rest)：frames 是已解出的 payload 列表，rest 是剩余的不完整
    字节（调用方留到下次读）。与 session-ipc.c 同规则：len==0 或超限的帧
    视为协议错误，直接丢弃整段缓冲（对端不会发这种帧）。
    """
    frames = []
    view = buf
    while len(view) >= 4:
        length = int.from_bytes(view[:4], "little")
        if length == 0 or length > MAX_FRAME:
            # 协议错误：对端不可信，丢掉缓冲，避免越界等待。
            return frames, b""
        if len(view) < 4 + length:
            break
        payload = view[4:4 + length]
        frames.append(payload.decode("utf-8", "replace"))
        view = view[4 + length:]
    return frames, view


def response_for(request_json):
    """把一条请求 JSON 映射成回包 payload；不认识的请求返回 None（不应答）。

    M3 第 1 步只支持 ping。第 6 步在这里加 Shell1 的六个方法
    （ShowOSD / ShowPanel / ToggleDesktop / ...）。
    """
    try:
        obj = json.loads(request_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    # TODO(M3 第 6 步)：os.ming.Shell1 方法面走这里分发。
    if obj.get("type") == "ping":
        return OK_RESPONSE
    return None


def socket_path(runtime_dir, name):
    """与 session-probe.c:ming_probe_sock_path() 完全一致的路径拼接。"""
    if not runtime_dir or not name:
        return None
    return os.path.join(runtime_dir, "ming", "%s.sock" % name)


def _prepare_dir(path):
    """建目录并校验权限/属主：必须是本用户的真目录且 0700。

    与 session 的 ipc_prepare_dir 同口径 —— 不假设 /run/user/<uid> 已经存在。
    """
    try:
        os.makedirs(path, DIR_MODE, exist_ok=True)
    except OSError as exc:
        if exc.errno != errno.EEXIST:
            return "cannot create runtime dir %s: %s" % (path, exc)
    try:
        st = os.lstat(path)
    except OSError as exc:
        return "cannot stat runtime dir %s: %s" % (path, exc)
    if not stat.S_ISDIR(st.st_mode):
        return "runtime dir %s is not a directory" % path
    if st.st_uid != os.getuid():
        return "runtime dir %s not owned by current user" % path
    if (st.st_mode & 0o7777) != DIR_MODE:
        try:
            os.chmod(path, DIR_MODE)
        except OSError as exc:
            return "cannot chmod runtime dir 0700: %s" % exc
    return None


def _unlink_stale(path):
    """bind 前清掉旧节点。只允许"不存在"或"属于自己的普通 socket"。

    与 session 的 ipc_listen 同样的防 symlink / TOCTOU 口径：符号链接一律拒绝
    （否则 unlink 会跟随攻击者指定的目标），非 socket 也拒绝。
    """
    try:
        st = os.lstat(path)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return None
        return "cannot lstat %s: %s" % (path, exc)
    if stat.S_ISLNK(st.st_mode):
        return "existing path %s is a symlink; refusing" % path
    if not stat.S_ISSOCK(st.st_mode):
        return "existing path %s is not a socket; refusing" % path
    if st.st_uid != os.getuid():
        return "stale socket %s owned by another user; refusing" % path
    try:
        os.unlink(path)
    except OSError as exc:
        return "cannot remove stale socket %s: %s" % (path, exc)
    return None


class ReadinessServer:
    """就绪 IPC 服务端。**不依赖 GLib/GTK**，便于在无显示环境单测。

    用法（app.py 里接 GLib 主循环）：
        server = ReadinessServer(runtime_dir, names)
        errors = server.bind()                  # 失败也只记录，不致命
        for fd in server.listen_fds():
            GLib.io_add_watch(fd, GLib.IO_IN, on_listen)
    """

    def __init__(self, runtime_dir, names=DEFAULT_COMPONENT_NAMES):
        self.runtime_dir = runtime_dir
        self.names = tuple(names)
        self.listeners = {}     # fd -> (name, socket object)
        self.clients = {}       # fd -> bytearray（累积未成帧的字节）
        self.errors = []

    # -- 建立 ---------------------------------------------------------
    def bind(self):
        """建立所有监听 socket。返回错误列表（空 = 全成功）。"""
        if not self.runtime_dir:
            self.errors.append("XDG_RUNTIME_DIR unset; readiness socket disabled")
            return list(self.errors)
        dir_error = _prepare_dir(os.path.join(self.runtime_dir, "ming"))
        if dir_error is not None:
            self.errors.append(dir_error)
            return list(self.errors)

        for name in self.names:
            path = socket_path(self.runtime_dir, name)
            stale = _unlink_stale(path)
            if stale is not None:
                self.errors.append(stale)
                continue
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            # bind 的瞬间就把节点权限收到 0600：umask 0177 让内核建节点时直接
            # 是 0600，避免"bind 后 chmod 前"出现世界可执行的窗口。
            old_mask = os.umask(0o177)
            try:
                sock.bind(path)
            except OSError as exc:
                self.errors.append("bind %s: %s" % (path, exc))
                sock.close()
                continue
            finally:
                os.umask(old_mask)
            try:
                os.chmod(path, SOCK_MODE)
            except OSError as exc:
                self.errors.append("chmod %s: %s" % (path, exc))
            try:
                sock.listen(16)
            except OSError as exc:
                self.errors.append("listen %s: %s" % (path, exc))
                sock.close()
                continue
            sock.setblocking(False)
            self.listeners[sock.fileno()] = (name, sock)
        return list(self.errors)

    def listen_fds(self):
        return list(self.listeners.keys())

    def socket_paths(self):
        return {name: socket_path(self.runtime_dir, name)
                for name in self.names}

    # -- 服务 ---------------------------------------------------------
    def accept_from(self, listen_fd):
        """在监听 fd 上 accept 所有待处理连接，返回新客户端 fd 列表。"""
        entry = self.listeners.get(listen_fd)
        if entry is None:
            return []
        _, sock = entry
        accepted = []
        while True:
            try:
                conn, _ = sock.accept()
            except BlockingIOError:
                break
            except OSError:
                break
            conn.setblocking(False)
            fd = conn.fileno()
            self.clients[fd] = bytearray()
            accepted.append(fd)
            # 连接对象必须保活，否则 fd 被 GC 关掉。
            self._conns = getattr(self, "_conns", {})
            self._conns[fd] = conn
        return accepted

    def service(self, client_fd):
        """读一次并尽可能应答。返回 True = 保持监听，False = 已关闭。"""
        conn = getattr(self, "_conns", {}).get(client_fd)
        if conn is None:
            return False
        try:
            chunk = conn.recv(65536)
        except BlockingIOError:
            return True             # 还没数据，等下次可读
        except OSError:
            self._close_client(client_fd)
            return False
        if not chunk:
            self._close_client(client_fd)
            return False
        buf = self.clients.get(client_fd)
        if buf is None:
            return False
        buf.extend(chunk)
        frames, rest = decode_frames(bytes(buf))
        self.clients[client_fd] = bytearray(rest)
        for request in frames:
            reply = response_for(request)
            if reply is None:
                # 不认识的请求：不应答，等对端超时（与 session 的 IPC 语义一致）。
                continue
            try:
                conn.sendall(encode_frame(reply))
            except OSError:
                self._close_client(client_fd)
                return False
        return True

    def _close_client(self, client_fd):
        conn = getattr(self, "_conns", {}).pop(client_fd, None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        self.clients.pop(client_fd, None)

    # -- 收尾 ---------------------------------------------------------
    def close(self):
        """关闭全部连接与监听 socket，并 unlink 自己建的节点（不留残骸）。"""
        for fd in list(getattr(self, "_conns", {}).keys()):
            self._close_client(fd)
        paths = self.socket_paths()
        for fd, (_name, sock) in list(self.listeners.items()):
            try:
                sock.close()
            except OSError:
                pass
            self.listeners.pop(fd, None)
        for path in paths.values():
            if path is None:
                continue
            try:
                st = os.lstat(path)
            except OSError:
                continue
            # 只删自己建的 socket（属主校验），避免误删别人的节点。
            if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid():
                try:
                    os.unlink(path)
                except OSError:
                    pass
