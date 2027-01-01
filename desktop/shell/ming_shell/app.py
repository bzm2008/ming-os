# 职责：ming-shell 的进程入口与生命周期 —— 单实例、就绪 IPC、参数解析。
#       真正的 GTK 装配在 app_gtk.py（拆开是为了让"没有 GTK 也能测"）。
# 契约：docs/design/ming-desktop-dbus-api.md（§1 Shell1、§6 Notifications、§7 锁屏）
#       docs/design/ming-desktop-ipc-summary.md（§3 启动顺序：shell 在 wm 之后）
#       desktop/session/src/session-probe-live.c（就绪探测的真实协议）
# 状态：M3 第 1 步 —— 能长期存活 + 顶栏骨架 + 真实就绪（shell.sock ping 通）
# 负责人：ming-shell（桌面外壳）
#
# --- 单实例为什么需要两层 ---
#
# 第一层：Gtk.Application 的 application_id（os.ming.Shell）去重。它靠
#   **session D-Bus** 上的名字实现。**实测**（gpuhome，无
#   DBUS_SESSION_BUS_ADDRESS）：第二个实例照样 register 成功、照样激活，两个
#   进程同时存在 —— 没有总线时这一层完全失效。session 的 main.c 也明确写了
#   "无 DBUS_SESSION_BUS_ADDRESS → simplified-IPC mode"，即容器/CI 本来就没总线。
#
# 第二层（因此必需）：$XDG_RUNTIME_DIR/ming/shell.lock 上的 flock 排他锁。
#   flock 随进程退出由内核释放，不会留下"死锁文件导致再也起不来"的坑。
#   拿不到锁 = 已有实例在跑 → 以 0 退出（幂等语义）。
#
# --- 进程名为什么要 prctl ---
#
# 验收要求 `pgrep -x ming-shell` = 1。但 ming-shell 是 **Python 脚本**，内核
# comm 是 "python3" —— **实测** `pgrep -x ming-shell` 返回 0。必须
# prctl(PR_SET_NAME, "ming-shell") 改 comm；实测设置后 pgrep -x = 1。
# （Linux only；其它平台静默跳过，不影响功能。）
import errno
import fcntl
import os
import signal
import sys

from . import ipc as ipc_mod

APP_ID = "os.ming.Shell"
APP_NAME = "ming-shell"
VERSION = "0.1.0"

LOCK_NAME = "shell.lock"

_PR_SET_NAME = 15


def set_process_name(name=APP_NAME):
    """把内核 comm 改成 name，让 `pgrep -x` / `ps -o comm` 看到 ming-shell。

    Linux only（prctl）。失败不致命：只是 pgrep -x 看不到而已。
    """
    try:
        import ctypes
        import ctypes.util
    except ImportError:
        return False
    libc_name = ctypes.util.find_library("c")
    if not libc_name:
        return False
    try:
        libc = ctypes.CDLL(libc_name, use_errno=True)
        result = libc.prctl(_PR_SET_NAME, ctypes.c_char_p(name.encode()), 0, 0, 0)
    except (OSError, AttributeError):
        return False
    return result == 0


def runtime_dir():
    """$XDG_RUNTIME_DIR；未设置返回 None（此时不建 socket，走降级日志）。"""
    value = os.environ.get("XDG_RUNTIME_DIR")
    return value if value else None


class InstanceLock:
    """flock 单实例锁。拿不到锁说明已有实例在跑。"""

    def __init__(self, directory, name=LOCK_NAME):
        self.directory = directory
        self.name = name
        self.path = None
        self.fd = -1

    def acquire(self):
        """尝试拿锁。返回 (acquired, detail)。

        拿不到锁是**正常情形**（第二个实例），不是错误。任何 IO 失败都退化为
        "无锁继续"——宁可少一层保护，也不能让外壳起不来。
        """
        if not self.directory:
            return True, "no XDG_RUNTIME_DIR; single-instance lock skipped"
        lock_dir = os.path.join(self.directory, "ming")
        try:
            os.makedirs(lock_dir, 0o700, exist_ok=True)
        except OSError as exc:
            return True, "cannot create %s: %s; lock skipped" % (lock_dir, exc)
        self.path = os.path.join(lock_dir, self.name)
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            return True, "cannot open %s: %s; lock skipped" % (self.path, exc)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                return False, "another instance holds %s" % self.path
            return True, "flock failed: %s; lock skipped" % exc
        self.fd = fd
        # 记下 pid 便于排障（判重只认 flock，不读这个文件）。
        try:
            os.ftruncate(fd, 0)
            os.write(fd, ("%d\n" % os.getpid()).encode())
        except OSError:
            pass
        return True, "locked %s" % self.path

    def release(self):
        if self.fd < 0:
            return
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = -1


def _log(message):
    """诊断日志。走 stderr（session 会把子进程 stderr 收进会话日志）。"""
    sys.stderr.write("%s: %s\n" % (APP_NAME, message))
    sys.stderr.flush()


def _parse_argv(argv):
    """解析属于 ming-shell 自己的开关，其余原样留给 Gtk.Application。"""
    opts = {"version": False, "help": False, "no_ipc": False, "rest": []}
    for arg in argv:
        if arg in ("--version", "-V"):
            opts["version"] = True
        elif arg in ("--help", "-h"):
            opts["help"] = True
        elif arg == "--no-ipc":
            # 排障用：不建就绪 socket（会让 session 判 not ready）。
            opts["no_ipc"] = True
        else:
            opts["rest"].append(arg)
    return opts


def help_text():
    return """用法: ming-shell [选项]

Ming OS 的桌面外壳（单实例单进程）：顶栏 +（后续）dock / 桌面 / OSD / 通知。

选项:
  -h, --help     显示本帮助并退出
  -V, --version  显示版本并退出
      --no-ipc   不建立就绪 socket（排障用；会让 ming-session 判 not ready）

就绪通道:
  $XDG_RUNTIME_DIR/ming/shell.sock
  帧 = 4 字节小端长度 + JSON；应答 {"type":"ping"} → {"result":"ok"}

环境:
  XDG_RUNTIME_DIR  必需（就绪 socket 与单实例锁的位置）
"""


def version_text():
    return "%s %s" % (APP_NAME, VERSION)


def run_until_terminated(app, args, glib):
    """Let the application finish its normal shutdown when the session sends TERM."""
    def request_quit():
        _log("received SIGTERM; requesting graceful shutdown")
        app.quit()
        # Keep the signal source installed until run() actually returns. A second
        # TERM during cleanup must not restore the default signal disposition.
        return glib.SOURCE_CONTINUE

    source = glib.unix_signal_add(glib.PRIORITY_HIGH, signal.SIGTERM, request_quit)
    try:
        return app.run(args)
    finally:
        glib.source_remove(source)


def main(argv=None):
    """进程入口。返回退出码。

    顺序很重要：
      1. 改 comm（让 pgrep -x 立刻可用，即使后面失败也能看出是谁）
      2. --version / --help（不碰 GTK：无显示环境也能用）
      3. 单实例锁（第二个实例在这里以 0 退出）
      4. 就绪 IPC（在 GTK 之前：session 探测可能早于窗口出现）
      5. 起 Gtk.Application
    """
    if argv is None:
        argv = sys.argv[1:]

    set_process_name(APP_NAME)

    opts = _parse_argv(argv)
    if opts["help"]:
        sys.stdout.write(help_text())
        sys.stdout.flush()
        return 0
    if opts["version"]:
        sys.stdout.write(version_text() + "\n")
        sys.stdout.flush()
        return 0

    lock = InstanceLock(runtime_dir())
    acquired, lock_detail = lock.acquire()
    if not acquired:
        # 第二个实例：不是错误，安静退出（幂等）。
        sys.stdout.write("%s: already running (%s); exiting\n"
                         % (APP_NAME, lock_detail))
        sys.stdout.flush()
        return 0
    if "skipped" in lock_detail or "failed" in lock_detail:
        _log("warning: " + lock_detail)

    # 就绪 IPC：必须在 app.run() 之前建好；失败不致命（顶栏照常出现）。
    server = None
    if opts["no_ipc"]:
        _log("readiness ipc disabled by --no-ipc")
    else:
        server = ipc_mod.ReadinessServer(runtime_dir())
        errors = server.bind()
        for error in errors:
            _log("readiness ipc: " + error)
        if not errors:
            paths = sorted(p for p in server.socket_paths().values() if p)
            _log("readiness ipc listening: " + ", ".join(paths))

    from .app_gtk import run_application
    try:
        return run_application(argv=opts["rest"], server=server)
    finally:
        if server is not None:
            server.close()
        lock.release()
