# 职责：GTK 侧的装配 —— Gtk.Application、令牌加载、顶栏创建、通知守护、
#       Shell1 服务导出与效果钩子、GLib 主循环接线（就绪 IPC 的 fd 也挂在这个循环上）。
#       **所有 GTK import 都在这里**，app.py 保持无 GTK 依赖，便于在 macOS /
#       CI 上单测纯逻辑。
# 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序）
#       docs/design/ming-desktop-config-schema.md（§5 设计令牌）
#       docs/design/ming-desktop-dbus-api.md（§1 Shell1 六个方法、§6 Notifications）
# 状态：M3 第 6 步（Shell1 六个方法已导出；启动器/OSD 仍返回 NotSupported）
# 负责人：ming-shell（桌面外壳）
#
# --- 通知守护为什么在 do_startup 里注册而不是 do_activate ---
# 通知守护必须**早于**任何窗口存在：session 拉起 shell 之后，其它组件
# （ming-settings / ming-store / OTA）可能立刻发 notify-send。do_startup 是
# Gtk.Application 最早能拿到 session bus 的时机，且此时顶栏还没建，不会出现
# "通知先弹、顶栏后出"的错序。失败不致命：没有 session bus 时 export() 返回
# False，外壳照常运行（顶栏在，只是 notify-send 仍然无处可去）。
#
# --- Shell1 的六个方法为什么也在这里装配（M3 第 6 步）---
# 契约 §1 说 Shell1 由 ming-shell 提供。**决策**全部在 shell_model.py（纯逻辑），
# **协议**全部在 shell_service.py（D-Bus 适配）。本文件只做两件事：
#   ① 把六个 apply_* 效果钩子挂到 self 上（真正动窗口的地方）
#   ② 把 ShellState 的能力位按**本构建的真实能力**填好
# 能力位的取值就是"不许假成功"的开关：launcher_available / osd_available 在
# 启动器（M3 第 4 步）与 OSD 落地之前**必须**是 False，对应方法回 NotSupported。
# 想让它们变 True，得先真的把 UI 建出来 —— 光改这一行会在
# shell_service 的硬闸门（钩子必须 return True）上暴露成 Failed。
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, Gio, GLib, Gtk   # noqa: E402

from . import shell_model as shell_model_mod   # noqa: E402
from . import shell_service as shell_service_mod  # noqa: E402
from . import tokens as tokens_mod             # noqa: E402
from .app import APP_ID, APP_NAME, _log        # noqa: E402
from .panel import TopBar                      # noqa: E402


def _current_pid():
    """本进程 pid（ShellState.self_pid 用；§0.5 的自检放行）。"""
    import os
    try:
        return os.getpid()
    except Exception:                            # noqa: BLE001
        return None


def _current_uid():
    """本进程 uid（会话 uid 的**兜底**取值；§0.5 的第一个条件）。

    ⚠ 严格按契约 §0.5，会话 uid 应由 ming-session 提供（它才知道谁是会话所有者）。
    ming-shell 与 session 同 uid 是常态，所以这里用 getuid() 作为**兜底**；
    真正的 allowed-peers 集合仍来自 $XDG_RUNTIME_DIR/ming/allowed-peers
    （见 _read_allowed_peers），两者缺一不可 —— 只看 uid 就是契约点名排除的
    弱校验。
    """
    try:
        import os
        return os.getuid()
    except (AttributeError, OSError):             # Windows / 受限环境
        return None


def _read_allowed_peers():
    """读 $XDG_RUNTIME_DIR/ming/allowed-peers → (set[pid] 或 None, detail)。

    契约 §0.5：集合由 ming-session 维护，路径 /run/user/<uid>/ming/allowed-peers，
    模式 0600。读不到 / 权限不对 / 畸形 → 返回 (None, 原因)，
    调用方（shell_model.authorize_dock_visibility）按 **fail-closed** 拒绝一切
    SetDockVisible —— 与 session-peers.h 的"解析不出来 = 谁都不允许"同口径。
    """
    import os
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None, "无 XDG_RUNTIME_DIR，allowed-peers 不可用（fail-closed）"
    path = os.path.join(runtime, "ming", "allowed-peers")
    try:
        st = os.lstat(path)
    except OSError as exc:
        return None, "读不到 %s：%s（fail-closed）" % (path, exc)
    if not os.path.isfile(path) or os.path.islink(path):
        return None, "%s 不是普通文件（fail-closed）" % path
    # 契约 §0.5 的 0600：组/其他位必须为 0（否则别人能改这个集合）。
    if st.st_mode & 0o077:
        return None, "%s 权限 %o 过宽（要求 0600，fail-closed）" % (
            path, st.st_mode & 0o777)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        return None, "读 %s 失败：%s（fail-closed）" % (path, exc)
    from . import shell_model as _model
    pids, problems = _model.parse_allowed_peers(text)
    if problems:
        return None, "allowed-peers 畸形（%s，fail-closed）" % problems[0]
    return pids, "allowed-peers: %d 个 pid" % len(pids)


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
        # -- Shell1（M3 第 6 步）--------------------------------------
        # 两个可观察事实，供 shell_model.compute_ready() 判 Ready（§0.4）。
        self.startup_done = False
        self.activated = False
        # 能力位按**本构建的真实能力**填。改这些值等于声称功能已实现 ——
        # 对应方法会在 shell_service 的硬闸门上暴露成 Failed，见文件头。
        self._state = shell_model_mod.ShellState(
            launcher_available=False,    # 启动器：M3 第 4 步，未实现
            osd_available=False,         # OSD：osd.py 仍是骨架，未实现
            wm_showing_desktop=False,    # ming-wm 无切换入口（见 shell_model）
            dock_present=False,          # _attach_dock() 成功后置 True
            ready=False,
            oobe_complete=True,          # OOBE 属 ming-oobe，此处不做判定
            dock_visible=True,           # 契约 §1.4 dock.visible 默认 true
            dock_intent=True,
            fullscreen_count=0,
            session_uid=_current_uid(),
            self_pid=_current_pid(),
        )
        self._shell_service = None

    # -- 生命周期 -----------------------------------------------------
    def do_startup(self):
        Gtk.Application.do_startup(self)
        # 令牌必须在建任何窗口之前装好：CSS 是全局 provider。
        self._tokens, self._tokens_detail = tokens_mod.install(Gtk, Gdk)
        _log("tokens: " + self._tokens_detail)
        self._attach_ipc()
        self._attach_notifications()
        self._attach_dock()
        self._attach_shell1()
        self.startup_done = True
        self._refresh_ready()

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
        self.activated = True
        self._refresh_ready()

    def do_shutdown(self):
        self._detach_ipc()
        if self._shell_service is not None:
            try:
                self._shell_service.unexport()
            except Exception as exc:            # noqa: BLE001 - 退出路径不能抛
                _log("shell1 unexport failed: %s" % exc)
            self._shell_service = None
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
            self._state.dock_present = False
            return False
        self._dock = dock
        self._state.dock_present = True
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

    @property
    def shell_service(self):
        """os.ming.Shell1 的服务对象（排障：看 last_decision）。"""
        return self._shell_service

    @property
    def shell_state(self):
        """Shell1 的能力位 + 情境（排障：看哪个能力位是 False）。"""
        return self._state

    # -- Shell1 接线（M3 第 6 步）---------------------------------------
    def _attach_shell1(self):
        """导出 os.ming.Shell1。失败不致命（外壳照常运行，只是没有接口）。

        为什么在 do_startup 里：契约 ipc-summary §3 第 103 行说 ming-session 在
        "启动 ming-shell 之后等 Shell1.Ready（上限 5s）"。Ready 的判定包含
        "已导出"，所以导出必须发生在 startup 阶段，不能等到 do_activate。
        """
        # 契约 §0.5：SetDockVisible 的授权集合。读不到就是 None（fail-closed）。
        pids, peers_detail = _read_allowed_peers()
        self._state.dock_allowed_pids = pids
        _log("shell1 peers: " + peers_detail)
        service = shell_service_mod.ShellService(
            target=self, state=self._state,
            visibility=shell_model_mod.DockVisibility(
                visible=self._state.dock_visible,
                intent=self._state.dock_intent))
        ok, detail = service.export()
        _log("shell1: " + detail)
        self._shell_service = service
        if not ok:
            # 保留对象以便后续重试，但 Ready 保持 false（导出失败）。
            return False
        return True

    def _refresh_ready(self):
        """重算 §0.4 的 Ready 属性并写回 state。"""
        if self._shell_service is None:
            self._state.ready = False
            return False
        ready, reason = self._shell_service.refresh_ready()
        _log("shell1 ready: " + reason)
        return ready

    # -- Shell1 效果钩子 -------------------------------------------------
    # 六个钩子**必须显式 return True** 才算做成（shell_service._apply_effect
    # 的硬闸门）。本构建里前三个 + ShowDesktop + ShowOSD 永远走不到这里
    # （决策层已经回了 NotSupported / Unavailable），所以下面这几个函数是
    # "给将来用"的诚实占位：它们明确返回 False，让任何绕过决策层的调用
    # 也变成 Failed 而不是假成功。
    def apply_show_launcher(self):
        """§1.1 效果：显示启动器。**未实现**（M3 第 4 步）。"""
        _log("apply_show_launcher: 启动器尚未实现（M3 第 4 步）")
        return False

    def apply_hide_launcher(self):
        """§1.2 效果：隐藏启动器。**未实现**（M3 第 4 步）。"""
        _log("apply_hide_launcher: 启动器尚未实现（M3 第 4 步）")
        return False

    def apply_toggle_launcher(self):
        """§1.3 效果：切换启动器。**未实现**（M3 第 4 步）。"""
        _log("apply_toggle_launcher: 启动器尚未实现（M3 第 4 步）")
        return False

    def apply_show_desktop(self):
        """§1.4 效果：切换 _NET_SHOWING_DESKTOP。**无法实现**。

        契约 §1.4 规定由 ming-wm 写该属性（SHELL 不写 root 上的 _NET_*），
        而 ming-wm 当前没有任何切换入口（见 shell_model.decide_show_desktop）。
        这里返回 False 是**如实**：没有"假装发给 wm"的调用。
        """
        _log("apply_show_desktop: ming-wm 无切换入口（契约 §1.4）")
        return False

    def apply_set_dock_visible(self, visible):
        """§1.5 效果：map/unmap dock（这是本步骤**真的会做事**的方法之一）。

        顺序（契约 §1.5）：决策层已经过完全屏抑制判定，走到这里就是要真改。
        实际动作委托给 dock.set_visible()（它内部按"先清 strut → flush →
        再 unmap"的顺序做）。
        """
        dock = self._dock
        if dock is None:
            _log("apply_set_dock_visible: dock 不存在")
            return False
        try:
            ok = dock.set_visible(visible)
        except Exception as exc:                # noqa: BLE001 - 外壳不能崩
            _log("apply_set_dock_visible: dock.set_visible 抛异常 %s" % exc)
            return False
        if not ok:
            return False
        self._state.dock_visible = bool(visible)
        _log("apply_set_dock_visible: dock 可见性 -> %s" % bool(visible))
        return True

    def apply_show_osd(self, kind, value):
        """§1.6 效果：绘制 OSD。**未实现**（osd.py 仍是骨架注释）。"""
        _log("apply_show_osd: OSD 尚未实现（M3 第 4/5 步，kind=%r）" % (kind,))
        return False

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
