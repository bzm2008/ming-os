# 职责：GTK 侧的装配 —— Gtk.Application、令牌加载、顶栏创建、通知守护、
#       GLib 主循环接线（就绪 IPC 的 fd 也挂在这个循环上）。
#       **所有 GTK import 都在这里**，app.py 保持无 GTK 依赖，便于在 macOS /
#       CI 上单测纯逻辑。
# 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序）
#       docs/design/ming-desktop-config-schema.md（§5 设计令牌）
#       docs/design/ming-desktop-dbus-api.md（§6 org.freedesktop.Notifications）
# 状态：M3 第 5 步（顶栏骨架 + 通知守护）。dock/桌面/OSD 第 2–4 步接进来。
# 负责人：ming-shell（桌面外壳）
#
# --- 通知守护为什么在 do_startup 里注册而不是 do_activate ---
# 通知守护必须**早于**任何窗口存在：session 拉起 shell 之后，其它组件
# （ming-settings / ming-store / OTA）可能立刻发 notify-send。do_startup 是
# Gtk.Application 最早能拿到 session bus 的时机，且此时顶栏还没建，不会出现
# "通知先弹、顶栏后出"的错序。失败不致命：没有 session bus 时 export() 返回
# False，外壳照常运行（顶栏在，只是 notify-send 仍然无处可去）。
#
# TODO(M3 第 6 步)：六个 os.ming.Shell1 方法（ShowOSD / ShowPanel /
#   ToggleDesktop / …）。当前是简化 IPC（socket）方案；M6 换真 D-Bus 时
#   在这里挂 Gio.DBusConnection 并注册对象路径 /os/ming/Shell。
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, Gio, GLib, Gtk   # noqa: E402

from . import tokens as tokens_mod             # noqa: E402
from .app import APP_ID, APP_NAME, _log        # noqa: E402
from .panel import TopBar                      # noqa: E402


class ShellApplication(Gtk.Application):
    """os.ming.Shell 的 Gtk.Application。

    application_id 提供**总线可用时**的单实例去重；总线不可用时由 app.py 的
    flock 兜底（见 app.py 顶部注释的实测结论）。
    """

    def __init__(self, server=None, **kwargs):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS, **kwargs)
        self._server = server
        self._topbar = None
        self._tokens = None
        self._tokens_detail = ""
        self._ipc_sources = []
        self._notifications = None
        self._dock = None

    # -- 生命周期 -----------------------------------------------------
    def do_startup(self):
        Gtk.Application.do_startup(self)
        # 令牌必须在建任何窗口之前装好：CSS 是全局 provider。
        self._tokens, self._tokens_detail = tokens_mod.install(Gtk, Gdk)
        _log("tokens: " + self._tokens_detail)
        self._attach_ipc()
        self._attach_notifications()
        self._attach_dock()

    def do_activate(self):
        if self._topbar is None:
            self._topbar = TopBar(self, tokens=self._tokens,
                                  tokens_detail=self._tokens_detail)
            self._topbar.present()
            self._topbar.start_clock()
            _log("topbar presented")
        else:
            # 再次激活（第二个实例 --activate，或 session 重连）：把顶栏提到前面。
            self._topbar.present()

    def do_shutdown(self):
        self._detach_ipc()
        if self._dock is not None:
            try:
                self._dock.stop()
            except Exception as exc:            # noqa: BLE001 - 退出路径不能抛
                _log("dock stop failed: %s" % exc)
            self._dock = None
        if self._notifications is not None:
            try:
                self._notifications.unexport()
            except Exception as exc:            # noqa: BLE001 - 退出路径不能抛
                _log("notifications unexport failed: %s" % exc)
            self._notifications = None
        if self._topbar is not None:
            self._topbar.stop_clock()
        Gtk.Application.do_shutdown(self)

    # -- 通知守护接线 ---------------------------------------------------
    def _attach_notifications(self):
        """在 session bus 上导出 org.freedesktop.Notifications。

        没有 session bus（容器/CI/单测）时返回 False 并记一行日志 —— 这是
        **预期**情形，不是错误（见 app.py 顶部关于无总线的实测结论）。
        """
        from .notifications import NotificationDaemon
        daemon = NotificationDaemon(application=self, tokens=self._tokens)
        ok, detail = daemon.export()
        _log("notifications: " + detail)
        if not ok:
            # 保留对象以便后续（总线晚到 / Settings1 热更新）重试，但不持有总线名。
            self._notifications = daemon
            return False
        self._notifications = daemon
        return True

    # -- dock 接线 ------------------------------------------------------
    def _attach_dock(self):
        """创建并显示 dock（契约 §1.4 dock.*；策略在 dock_model.py）。

        为什么在 do_startup 里：dock 与通知守护一样必须**早于**用户窗口出现 ——
        否则 session 拉起 shell 后先是"没有 dock"，几百毫秒后才补上，看起来
        像崩溃。此时令牌已装好（do_startup 第一件事），CSS 全局可用。

        失败不致命：dock 起不来时外壳照常运行（顶栏 + 通知仍然在），
        只记一行日志。所以这里把异常全接住，绝不往上抛。
        """
        from .dock import Dock
        try:
            dock = Dock(self, tokens=self._tokens,
                        tokens_detail=self._tokens_detail)
            dock.present()
        except Exception as exc:                # noqa: BLE001 - 外壳不能因此崩
            _log("dock failed: %s" % exc)
            self._dock = None
            return False
        self._dock = dock
        _log("dock presented (%s)" % (
            "override-redirect" if dock.override_redirect else "managed"))
        return True

    @property
    def dock(self):
        """供验收/排障读取（例如问"dock 起来了吗、是 OR 吗"）。"""
        return self._dock

    @property
    def notifications(self):
        """供验收/排障读取（例如从 IPC 或测试里问"通知守护起来了吗"）。"""
        return self._notifications

    # -- 就绪 IPC 接线 -------------------------------------------------
    def _attach_ipc(self):
        """把就绪 socket 的 fd 挂到 GLib 主循环。"""
        if self._server is None:
            return
        for fd in self._server.listen_fds():
            source = GLib.io_add_watch(
                fd,
                GLib.PRIORITY_DEFAULT,
                GLib.IOCondition.IN,
                self._on_ipc_listen,
            )
            self._ipc_sources.append(source)

    def _detach_ipc(self):
        for source in self._ipc_sources:
            try:
                GLib.source_remove(source)
            except Exception:                   # noqa: BLE001 - 源可能已销毁
                pass
        self._ipc_sources = []

    def _on_ipc_listen(self, fd, condition):
        """有新连接：accept 并把每个客户端挂上读 watch。"""
        if self._server is None:
            return GLib.SOURCE_REMOVE
        for client_fd in self._server.accept_from(fd):
            source = GLib.io_add_watch(
                client_fd,
                GLib.PRIORITY_DEFAULT,
                GLib.IOCondition.IN | GLib.IOCondition.HUP,
                self._on_ipc_client,
            )
            self._ipc_sources.append(source)
        return GLib.SOURCE_CONTINUE

    def _on_ipc_client(self, client_fd, condition):
        """客户端可读/挂断：让 server 读一次并应答。"""
        if self._server is None:
            return GLib.SOURCE_REMOVE
        keep = self._server.service(client_fd)
        return GLib.SOURCE_CONTINUE if keep else GLib.SOURCE_REMOVE


def run_application(argv=None, server=None):
    """创建并运行 Gtk.Application，返回退出码。"""
    app = ShellApplication(server=server)
    # Gtk.Application.run 需要 argv[0]（程序名）。这里补一个稳定的名字，
    # 避免把 python3 的路径透出去（影响 WM_CLASS / 单实例诊断）。
    args = [APP_NAME] + list(argv or [])
    return app.run(args)
