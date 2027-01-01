# 职责：GTK 侧的装配 —— Gtk.Application、令牌加载、顶栏创建、通知守护、
#       Shell1 服务导出与效果钩子、GLib 主循环接线（就绪 IPC 的 fd 也挂在这个循环上）。
#       **所有 GTK import 都在这里**，app.py 保持无 GTK 依赖，便于在 macOS /
#       CI 上单测纯逻辑。
# 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序）
#       docs/design/ming-desktop-config-schema.md（§5 设计令牌）
#       docs/design/ming-desktop-dbus-api.md（§1 Shell1 六个方法、§6 Notifications）
# 状态：M3 第 4 步（启动器已实现：ShowLauncher/HideLauncher/ToggleLauncher 真做事；
#       OSD 仍返回 NotSupported）+ M3 第 3 步（顶栏状态区与关机菜单；
#       ShowDesktop 的能力位改为对 `_NET_SUPPORTED` 的运行时探测）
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
# 能力位的取值就是"不许假成功"的开关：launcher_available 由 _attach_launcher()
# 的**运行时探测**决定（启动器 UI 真的建成了才 True）；osd_available 在 OSD 落地
# 之前**必须**是 False，对应方法回 NotSupported。
# 想让它们变 True，得先真的把 UI 建出来 —— 光改这一行会在
# shell_service 的硬闸门（钩子必须 return True）上暴露成 Failed。
import os
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, Gio, GLib, Gtk   # noqa: E402

from . import components_model as components_mod  # noqa: E402
from . import crash as crash_mod
from . import dock_settings27, notification_settings27
from . import sounds27, sound_events27
from .shutdown_delay import ShutdownDelay
from .hotkeys27 import MediaKeys
from .levels27 import AudioRoutes
from . import shell_model as shell_model_mod   # noqa: E402
from . import shell_service as shell_service_mod  # noqa: E402
from . import tokens as tokens_mod             # noqa: E402
from . import x11 as x11_mod                   # noqa: E402
from . import oobe_launch as oobe_launch_mod  # noqa: E402
from .app import APP_ID, APP_NAME, _log, run_until_terminated  # noqa: E402
from .panel import TopBar                      # noqa: E402


def probe_wm_showing_desktop(reader=None):
    """运行时探测：WM 是否声明了 `_NET_SHOWING_DESKTOP` 能力。

    探测源**只有** `_NET_SUPPORTED`（EWMH 规定的能力声明），**不是** root 上
    `_NET_SHOWING_DESKTOP` 属性是否存在 —— 后者混淆"能力"与"状态"（WM 启动
    即写 0），且存在"写属性但不处理 ClientMessage"的 WM。理由见
    shell_model.wm_supports_showing_desktop 的注释。

    返回 (可用?, 说明)。任何读取失败 → (False, 原因)：探测不到就当作不可用，
    方法回 Unavailable，**绝不**猜"应该可以吧"。
    """
    reader = reader or x11_mod.read_supported_atoms
    try:
        names, detail = reader()
    except Exception as exc:                     # noqa: BLE001 - 探测失败不许崩
        return False, "读 %s 失败：%s" % (
            shell_model_mod.SUPPORTED_ATOMS_PROPERTY, exc)
    supported = shell_model_mod.wm_supports_showing_desktop(names)
    return supported, "%s（%s 声明 %s：%s）" % (
        detail,
        shell_model_mod.SUPPORTED_ATOMS_PROPERTY,
        shell_model_mod.SHOWING_DESKTOP_ATOM,
        "有" if supported else "没有")


#: WM 送来的按键请求文件名（与 desktop/wm/src/wm.c 的 `k_osd_request_name` 同一份约定）。
OSD_REQUEST_NAME = "osd-request"

#: WM 送来的**外壳动作**请求文件名（M7 补齐契约键位表时新增的第二条通道）。
#:
#: 为什么不复用 osd-request：`osd_model.parse_request` 只认五个音量/亮度动作，
#: **未知动作一律返回 None 并静默丢弃**（那是刻意的健壮性设计 —— WM 写坏一次
#: 不能让 shell 崩）。把 launch/show-desktop 塞进同一个文件会让它们被当成
#: "未知动作"丢掉，而改那个解析器会削弱那条健壮性。两条通道各管一类。
SHELL_REQUEST_NAME = "shell-request"

#: shell-request 认的动作名 → 处理器（`MingShell` 上的方法名）。
#:
#: **动作名是本文件与 `desktop/wm/src/wm.c` 的唯一约定**，改名必须两边一起改。
#: `tests/test_m7_keybindings.py` 会读两边的源码，断言这份表覆盖了 WM 写的
#: 每个名字 —— 少一条就是"用户按键后什么都没发生，而两边日志都说成功"。
SHELL_REQUEST_ACTIONS = {
    "launcher-toggle": "apply_toggle_launcher",
    "launcher-search": "open_search",
    "clipboard-history": "toggle_clipboard_history",
    "show-desktop": "apply_show_desktop",
    "toggle-dock": "_toggle_dock_from_key",
    "session-lock": "_session_action_from_key",
    "session-shutdown-dialog": "_session_action_from_key",
    "session-logout": "_session_action_from_key",
    "session-suspend": "_session_action_from_key",
}


def request_path(name):
    """`$XDG_RUNTIME_DIR/ming/<name>`；无 XDG 时退 `/tmp/ming-<uid>/<name>`。"""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return os.path.join(base, "ming", name)
    return os.path.join("/tmp", "ming-%d" % _current_uid(), name)


def osd_request_path():
    """`$XDG_RUNTIME_DIR/ming/osd-request`；无 XDG 时退 `/tmp/ming-<uid>/`。

    为什么用 XDG_RUNTIME_DIR：它与会话同生命周期（登出即清），
    不会在两次开机之间残留一条过期的按键请求。
    """
    return request_path(OSD_REQUEST_NAME)


def shell_request_path():
    """`$XDG_RUNTIME_DIR/ming/shell-request`（外壳动作通道）。"""
    return request_path(SHELL_REQUEST_NAME)


def _current_pid():
    """本进程 pid（ShellState.self_pid 用；§0.5 的自检放行）。"""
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
        # 用 FLAGS_NONE 而**不是** DEFAULT_FLAGS：两者是**同一个值 0** 的两个
        # 名字，但 DEFAULT_FLAGS 是 GLib **2.74** 才加的新名（FLAGS_NONE 从
        # GLib 2.0 起就有，2.74 只是把它标成 deprecated、**没有删除**）。
        # 写 DEFAULT_FLAGS 会让 GLib 2.6x（RHEL 8 / 验证机 2.68）直接崩在这行：
        #   AttributeError: type object 'ApplicationFlags' has no attribute
        #                   'DEFAULT_FLAGS'
        # FLAGS_NONE 在 2.68 与 2.84 上取值都是 0 → 行为完全相同、成本为零。
        # 依据与最低版本声明见 README.md。
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.FLAGS_NONE, **kwargs)
        self._server = server
        self._topbar = None
        self._tokens = None
        self._tokens_detail = ""
        self._ipc_sources = []
        self._notifications = None
        self._dock = None
        self.lightweight = False
        self._motion_override = False
        # -- Shell1（M3 第 6 步）--------------------------------------
        # 两个可观察事实，供 shell_model.compute_ready() 判 Ready（§0.4）。
        self.startup_done = False
        self.activated = False
        # 能力位按**本构建的真实能力**填。改这些值等于声称功能已实现 ——
        # 对应方法会在 shell_service 的硬闸门上暴露成 Failed，见文件头。
        # ⚠ launcher_available 在这里刻意是 False：它的**真实取值**由
        # _attach_launcher() 的运行时探测决定（UI 真的建成了才置 True）。
        self._state = shell_model_mod.ShellState(
            launcher_available=False,    # 运行时探测：见 _attach_launcher()
            osd_available=False,         # 运行时探测：见 _attach_osd()
            wm_showing_desktop=False,    # 运行时探测：见 _attach_wm_capabilities()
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
        self._launcher = None
        # OSD（M7）：_attach_osd() 成功后非 None；osd_request_path 是 WM 请求文件。
        self._osd = None
        self._osd_monitor = None
        self._osd_request_path = None
        self._media_keys = MediaKeys(lambda *args: GLib.idle_add(*args), self._show_control)
        self._storage_cues = sound_events27.StorageCueController(
            lambda: sound_events27.ExternalStorageCues(
                Gio.VolumeMonitor.get(), GLib.timeout_add, GLib.source_remove))
        self._routes = AudioRoutes(
            report=lambda state: GLib.idle_add(self._show_control, "volume", state),
            route_changed=lambda state: GLib.idle_add(self._refresh_control, "volume", state))

    # -- 生命周期 -----------------------------------------------------
    def do_startup(self):
        Gtk.Application.do_startup(self)
        # M7 崩溃兜底：**必须在一切之前**。若 tokens/GTK 初始化就崩了，
        # 这一步已经把 faulthandler 挂上，栈会留在 crash/ 目录里。
        # install() 内部全 try/except —— 写不了日志绝不能让桌面起不来。
        try:
            self._crash = crash_mod.install()
        except Exception as exc:                  # noqa: BLE001 - 最后一道防线
            self._crash = {}
            _log("crash: install failed: %s" % exc)
        else:
            _log("crash: faulthandler=%s log=%s pruned=%d crashed_before=%s"
                 % (self._crash.get("enabled"), self._crash.get("log"),
                    self._crash.get("pruned", 0),
                    self._crash.get("crashed_before")))
        # 令牌必须在建任何窗口之前装好：CSS 是全局 provider。
        self._tokens, self._tokens_detail = tokens_mod.install(Gtk, Gdk)
        _log("tokens: " + self._tokens_detail)
        self._attach_theme_watch()
        self._attach_wm_capabilities()
        self._attach_ipc()
        self._attach_notifications()
        self._attach_crash_notice()
        self._attach_dock()
        self._attach_launcher()
        # OSD（M7）：放在 shell1 之前 —— osd_available 是 ShowOSD 的硬闸门，
        # 若 D-Bus 先起来了而能力位还是 False，第一个 ShowOSD 会误报 NotSupported。
        self._attach_osd()
        self._routes.start()
        self._attach_shell_keys()
        self._attach_shell1()
        # 仅全新安装的拥有者可自动进入尚未完成的引导。
        # 放在最后：OOBE 是独立进程，且它要覆盖屏幕，不该和顶栏抢首帧。
        self._attach_oobe()
        if os.getuid() and os.path.isfile("/etc/ming-update/account-migration.json"):
            GLib.idle_add(self._restore_upgraded_wallpaper)
        self.startup_done = True
        self._refresh_ready()
        sounds27.play_async("login")
        # Existing session, single owner of storage feedback. Do not even
        # instantiate a volume monitor if this account has not opted in.
        self._storage_cues.configure(sounds27.read_preferences())

    def _restore_upgraded_wallpaper(self):
        # Never decode, wait on a detached disk, or import GTK/Pillow workers
        # on the hot login path. The settings directory monitor repaints.
        from pathlib import Path
        import subprocess
        import threading

        def restore():
            try:
                conf = Path(oobe_launch_mod.settings_path())
                data = oobe_launch_mod.read_settings()
                appearance = data.get("appearance", {})
                if not isinstance(appearance, dict):
                    return
                selected = data.get("appearance.wallpaper", appearance.get("wallpaper"))
                if not selected:
                    if not conf.with_name("appearance.json").is_file():
                        return
                elif (not isinstance(selected, str) or Path(selected).parent in (
                        Path("/usr/share/backgrounds/ming"), Path.home() / ".local/share/ming/wallpapers")):
                    return
                subprocess.run(["/usr/bin/python3", "-IB", "/usr/local/bin/ming-settings",
                                "--restore-upgraded-wallpaper"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass

        threading.Thread(target=restore, name="wallpaper-upgrade", daemon=True).start()
        return False

    def _apply_desktop_effects(self, settings):
        update_dock = getattr(getattr(self, "_dock", None), "apply_preferences", None)
        if update_dock:
            update_dock(settings)
        lightweight, reduced = shell_model_mod.desktop_effects(settings)
        if self.lightweight != lightweight:
            self.lightweight = lightweight
            overview = getattr(self._dock, "overview", None)
            if overview is not None:
                overview.refresh_previews()
        if reduced != self._motion_override:
            try:
                # 只影响本进程。解除覆盖后由 GTK 重新读取系统的辅助功能偏好。
                gtk_settings = Gtk.Settings.get_default()
                if reduced:
                    gtk_settings.set_property("gtk-enable-animations", False)
                else:
                    gtk_settings.reset_property("gtk-enable-animations")
                self._motion_override = reduced
            except Exception as exc:
                _log("桌面动效设置未应用: %s" % exc)

    def _attach_theme_watch(self):
        """主题热切换（M7）：监视 settings.json，改了立即生效，不用重启 shell。

        缺陷原形：`tokens.install()` 只在启动时调一次。用户在「设置 → 外观」
        里改成深色，界面纹丝不动 —— 他会以为设置坏了。这正是 C 角批评的
        "界面在对用户撒谎"的同一类问题。

        监视**目录**而不是文件：settings 由 `ming-settings` / 前端原子写
        （write + rename），rename 之后旧 inode 就失效了（osd 那边踩过同款）。
        """
        self._theme_monitor = None
        self._theme_gate = tokens_mod.DebounceGate(tokens_mod.DEBOUNCE_MS)
        path = tokens_mod.settings_path()
        watch_dir = os.path.dirname(path)
        try:
            os.makedirs(watch_dir, mode=0o700, exist_ok=True)
            gfile = Gio.File.new_for_path(watch_dir)
            self._theme_monitor = gfile.monitor_directory(
                Gio.FileMonitorFlags.NONE, None)
            self._theme_monitor.connect("changed", self._on_theme_dir_changed)
            _log("theme: 已监视 %s（改了立即生效）" % watch_dir)
        except Exception as exc:                 # noqa: BLE001
            self._theme_monitor = None
            _log("theme: 监视失败 %s: %s（改主题需重启 shell）"
                 % (type(exc).__name__, exc))

    def _on_theme_dir_changed(self, _monitor, gfile, _other, event):
        """settings.json 变了 → 防抖 → 热切换。"""
        try:
            if gfile is None:
                return
            if os.path.basename(gfile.get_path() or "") != "settings.json":
                return
            if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT,
                             Gio.FileMonitorEvent.CREATED,
                             Gio.FileMonitorEvent.MOVED_IN,
                             Gio.FileMonitorEvent.DELETED):
                return
            # 缩略图读取由低优先级 idle 回调执行，不等 CSS 防抖结束再取消。
            self._apply_desktop_effects(oobe_launch_mod.read_settings())
            self._storage_cues.configure(sounds27.read_preferences())
            now = int(time.monotonic() * 1000)
            if self._theme_gate.note_change(now):
                GLib.timeout_add(tokens_mod.DEBOUNCE_MS, self._fire_theme_swap)
        except Exception as exc:                 # noqa: BLE001
            _log("theme: 变更处理异常 %s: %s" % (type(exc).__name__, exc))

    def _fire_theme_swap(self):
        """防抖到期：真的换。失败保留旧样式。"""
        try:
            now = int(time.monotonic() * 1000)
            if not self._theme_gate.fire(now):
                # 连续写入只顺延截止时间，没有第二个定时器。
                return self._theme_gate.armed()
            notification_settings27.apply_dnd(self._notifications, oobe_launch_mod.read_settings())
            new_tokens, detail = tokens_mod.refresh(Gtk, Gdk)
            if new_tokens is None:
                # 换主题失败不该让整个界面失去样式 —— 旧 provider 还在。
                _log("theme: 热切换失败（保留旧样式）: %s" % detail)
                return False
            self._tokens = new_tokens
            self._tokens_detail = detail
            self._propagate_tokens(new_tokens)
            _log("theme: 已热切换 %s（provider 净挂 %d）"
                 % (detail, tokens_mod.LEDGER.net()))
        except Exception as exc:                 # noqa: BLE001
            _log("theme: 热切换异常 %s: %s（旧样式仍在）"
                 % (type(exc).__name__, exc))
        return False

    def _propagate_tokens(self, tokens):
        """把新 Tokens 推给缓存的组件并让它们**真的重排**；单个失败不影响其它。

        **为什么不能只赋 `comp.tokens = tokens`**（上一版就是这么写的）：
          颜色走 CSS 变量，全局 provider 一换就生效 —— 看起来"热切换成功了"。
          但**尺寸令牌是字面数字烘焙进组件自己的样式表**的
          （`font-size-caption` / `size-topbar` / `radius-*` / `padding`），
          只换 `tokens` 属性不会重建那份 CSS。
          ⇒ **关怀模式把字号 14px→18px，界面纹丝不动**，
            用户以为功能坏了（和"界面撒谎"同一类问题）。

        所以：有 `rebuild_for_tokens()` 的走它（重装样式表 + 重排尺寸），
        没有的退回只赋属性（如通知气泡，它的尺寸不随令牌变）。
        """
        for attr in ("_topbar", "_dock", "_launcher", "_notifications"):
            comp = getattr(self, attr, None)
            if comp is None or not hasattr(comp, "tokens"):
                continue
            rebuild = getattr(comp, "rebuild_for_tokens", None)
            try:
                if callable(rebuild):
                    rebuild(tokens)
                else:
                    comp.tokens = tokens
            except Exception as exc:             # noqa: BLE001
                _log("theme: 推送 tokens 到 %s 失败: %s" % (attr, exc))

    def _attach_wm_capabilities(self):
        """探测 WM 的能力声明（M3 第 3 步）—— `ShowDesktop` 的真开关。

        只在 do_startup 里探测一次：`_NET_SUPPORTED` 在 WM 生命周期内不变
        （换 WM 会重建整个 `_NET_SUPPORTING_WM_CHECK`，SHELL 也会被 session
        重启）。探测失败 = False = 方法回 Unavailable，不猜。
        """
        supported, detail = probe_wm_showing_desktop()
        self._state.wm_showing_desktop = supported
        _log("wm capability: _NET_SHOWING_DESKTOP=%s (%s)"
             % (supported, detail))
        return supported

    def _attach_oobe(self):
        """Welcome only the new local owner, including an interrupted first run."""
        settings = oobe_launch_mod.read_settings()
        if not shell_model_mod.should_launch_oobe(
                settings, fresh_pending=oobe_launch_mod.fresh_install_pending()):
            _log("oobe: no pending enrollment")
            self.oobe_launched = False
            return
        ok, detail = oobe_launch_mod.launch_oobe()
        self.oobe_launched = ok
        if ok:
            _log("oobe: launched (%s)" % detail)
        else:
            _log("oobe: launch failed (%s) - shell continues" % detail)
        return ok

    def do_activate(self):
        if self._topbar is None:
            self._topbar = getattr(self._dock, "status", None)
            if self._topbar is None:
                self._topbar = TopBar(self, tokens=self._tokens,
                                      tokens_detail=self._tokens_detail)
            self._topbar.present()
            self._topbar.start_clock()
            # 状态区采集（M3 第 3 步）：网络/音量 2 s、电池 30 s、会话 10 s。
            # 三个源在无服务环境里全部降级成"未知"，不会抛（见 status_collect）。
            self._topbar.start_status()
            _log("topbar presented")
        else:
            # 再次激活（第二个实例 --activate，或 session 重连）：把顶栏提到前面。
            self._topbar.present()
        self.activated = True
        self._refresh_ready()

    def do_shutdown(self):
        crash_mod.record_shutdown_event("started")
        self._media_keys.stop()
        self._routes.stop()
        self._storage_cues.stop()
        if self._osd_monitor is not None:
            self._osd_monitor.cancel()
        if self._osd is not None:
            self._osd.stop()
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
        if self._launcher is not None:
            try:
                self._launcher.stop()
            except Exception as exc:            # noqa: BLE001 - 退出路径不能抛
                _log("launcher stop failed: %s" % exc)
            self._launcher = None
        if self._notifications is not None:
            try:
                self._notifications.unexport()
            except Exception as exc:            # noqa: BLE001 - 退出路径不能抛
                _log("notifications unexport failed: %s" % exc)
            self._notifications = None
        if self._topbar is not None:
            self._topbar.stop_clock()
            self._topbar.stop_status()
        # M7：走到这里 = clean shutdown → 删 marker，下次启动就不会误报"上次崩了"。
        # 放最后：前面任何一步抛异常都不该让 marker 被提前删掉（那会掩盖真崩溃）。
        try:
            if getattr(self, "_crash", None):
                cleared = crash_mod.clear_marker(self._crash.get("marker"))
                crash_mod.record_shutdown_event("cleared" if cleared else "clear-failed")
        except Exception as exc:                  # noqa: BLE001 - 退出路径不能抛
            _log("crash: clear marker failed: %s" % exc)
        Gtk.Application.do_shutdown(self)

    # -- 通知守护接线 ---------------------------------------------------
    def _attach_notifications(self):
        """在 session bus 上导出 org.freedesktop.Notifications。

        没有 session bus（容器/CI/单测）时返回 False 并记一行日志 —— 这是
        **预期**情形，不是错误（见 app.py 顶部关于无总线的实测结论）。
        
        契约 `:431` components.notifications 开关：关闭后通知守护不导出，
        notify-send 无处可去。
        """
        settings = oobe_launch_mod.read_settings()
        if not components_mod.notifications_enabled(settings):
            _log("notifications: disabled by components.notifications=false")
            self._notifications = None
            dock_settings27.sync_dnd(None)
            return False
        from .notifications import NotificationDaemon
        daemon = NotificationDaemon(application=self, tokens=self._tokens)
        notification_settings27.apply_dnd(daemon, settings)
        ok, detail = daemon.export()
        _log("notifications: " + detail)
        if not ok:
            # 保留对象以便后续（总线晚到 / Settings1 热更新）重试，但不持有总线名。
            self._notifications = daemon
            return False
        self._notifications = daemon
        return True

    def _attach_crash_notice(self):
        """上一次非正常退出 → 发一条通知告诉用户（M7 崩溃兜底第 3 步）。

        **为什么不在崩溃发生时弹对话框**：崩溃那一刻 GTK/GDK 状态未知，
        再建窗口有很大概率二次崩溃，把真正的栈冲掉。改成"由重启后的
        shell 回报上一次" —— 此时进程是健康的，通知走的是既有通道。

        **为什么只发通知、不在顶栏加常驻图标**：常驻图标要改 status_model
        的状态机与渲染层，而崩溃提示是"一次性事件"，通知更贴切；
        用户读过就没了，不会在顶栏留一个永远消不掉的感叹号。

        **失败不影响任何东西** —— 通知发不出去只是少一条提示。
        """
        info = getattr(self, "_crash", None)
        if not info or not info.get("crashed_before"):
            return False
        if self._notifications is None:
            _log("crash: 上次非正常退出，但通知守护不可用，跳过提示")
            return False
        try:
            self._notifications.notify(
                "Ming 桌面", 0, "dialog-warning-symbolic",
                crash_mod.hint_text(info.get("log")),
                "如果反复出现，可以在「设置 → 关于」里上报问题。",
                "", {}, 0)
            _log("crash: 已提示用户上次非正常退出")
            return True
        except Exception as exc:                  # noqa: BLE001 - 提示失败不该影响启动
            _log("crash: 提示失败: %s" % exc)
            return False

    # -- dock 接线 ------------------------------------------------------
    def _attach_dock(self):
        """创建并显示 dock（契约 §1.4 dock.*；策略在 dock_model.py）。

        为什么在 do_startup 里：dock 与通知守护一样必须**早于**用户窗口出现 ——
        否则 session 拉起 shell 后先是"没有 dock"，几百毫秒后才补上，看起来
        像崩溃。此时令牌已装好（do_startup 第一件事），CSS 全局可用。

        失败不致命：dock 起不来时外壳照常运行（顶栏 + 通知仍然在），
        只记一行日志。所以这里把异常全接住，绝不往上抛。
        
        契约 `:433` components.dock 开关：关闭后 dock 不创建。
        """
        settings = oobe_launch_mod.read_settings()
        self._apply_desktop_effects(settings)
        if not components_mod.dock_enabled(settings):
            _log("dock: disabled by components.dock=false")
            self._dock = None
            self._state.dock_present = False
            return False
        from .dock import Dock
        config = settings.get("dock", {})
        config = config if isinstance(config, dict) else {}
        dock = None
        if (config.get("position", "bottom") == "bottom"
                and os.environ.get("MING_SHELL_LAYOUT") != "classic"
                and os.environ.get("DISPLAY")):
            try:
                from .taskbar27 import Taskbar
                dock = Taskbar(self, self._tokens, settings)
                dock.present()
                _log("Ming 27 taskbar: three surfaces ready")
            except Exception as exc:
                _log("Ming 27 taskbar failed, using classic layout: %r" % exc)
                if dock is not None:
                    dock.stop()
                dock = None
        try:
            if dock is None:
                dock = Dock(self, tokens=self._tokens, settings=config,
                            tokens_detail=self._tokens_detail)
                dock.present()
        except Exception as exc:                # noqa: BLE001 - 外壳不能因此崩
            _log("dock failed: %s" % exc)
            self._dock = None
            self._state.dock_present = False
            return False
        self._dock = dock
        self._state.dock_present = True
        if dock.settings.get("visible") is False and self.apply_set_dock_visible(False):
            self._state.dock_intent = False
        _log("dock presented (%s)" % (
            "override-redirect" if dock.override_redirect else "managed"))
        return True

    @property
    def dock(self):
        """供验收/排障读取（例如问"dock 起来了吗、是 OR 吗"）。"""
        return self._dock

    # -- 启动器接线（M3 第 4 步）-----------------------------------------
    def _attach_launcher(self):
        """创建启动器 UI，并把 launcher_available 置成**探测到的真实结果**。

        为什么在 do_startup 里：启动器必须能在第一帧就被 Win 键唤起（契约
        §1.1 第 127 行：首帧 ≤300 ms），而首次扫描 .desktop 是最慢的一步。
        在这里预建窗口 + 预扫一次，ShowLauncher 时只需重新扫描与渲染。

        ⚠ launcher_available **不是**硬编码 True：
          · UI 建成了（Launcher.build() 返回 True）→ True → 三个方法才可能返回 ok
          · 建不出来（无 GTK / 异常）→ False → 三个方法回 NotSupported
        这就是"能力位 = 运行时真实探测"的落点。变异测试
        tests/mutation_check_launcher.py 把它改成恒 True 会让用例变红。

        失败不致命：外壳照常运行（顶栏 + dock + 通知仍然在），只记一行日志。
        
        契约 `:429` components.launcher 开关：关闭后 Win 键无响应（企业模式）。
        """
        settings = oobe_launch_mod.read_settings()
        if not components_mod.launcher_enabled(settings):
            _log("launcher: disabled by components.launcher=false")
            self._launcher = None
            self._state.launcher_available = False
            return False
        from .launcher import Launcher
        if getattr(self._dock, "status", None) is not None:
            from .menus27 import StartMenu as Launcher
        try:
            launcher = Launcher(
                application=self, tokens=self._tokens,
                tokens_detail=self._tokens_detail,
                on_visibility_changed=self._on_launcher_visibility_changed)
            built = bool(launcher.build())
        except Exception as exc:                # noqa: BLE001 - 外壳不能因此崩
            _log("launcher failed: %s" % exc)
            self._launcher = None
            self._state.launcher_available = False
            return False
        self._launcher = launcher
        # 能力位 = **探测结果**（不是"我们写了这个类"）。
        self._state.launcher_available = built
        if not built:
            _log("launcher: UI 构建失败 → launcher_available=False"
                 "（三个方法将回 NotSupported）")
            return False
        # 预扫一次：让第一次 ShowLauncher 不必等文件系统。
        try:
            apps = launcher.refresh_apps()
            _log("launcher presented (%d 个可启动应用)" % len(apps))
        except Exception as exc:                # noqa: BLE001
            _log("launcher: 预扫 .desktop 失败（不影响能力位）：%s" % exc)
        return True

    def _on_launcher_visibility_changed(self, visible):
        """启动器可见性**实际**变化时的回调（契约 §1.7 第 218 行）。

        ESC / 点击外部 / 启动应用 这三种关闭路径**不经过 D-Bus 方法**，
        但它们也必须发出 `LauncherVisibleChanged(false)`（§1.7 明文列出）。
        所以启动器把变化回调到这里，由 service 发信号。

        注意：这里**不**重复发 ShowLauncher/HideLauncher 已经发过的信号 ——
        方法的信号由 shell_service.invoke() 发，本回调只处理"非方法路径"。
        两者互斥：方法路径走 apply_* 钩子，钩子里改 state 但**不**调本回调
        （见 apply_show_launcher 的说明）。
        """
        self._state.launcher_visible = bool(visible)
        # 打开时清掉去抖基准：下一次 toggle 必须立即生效（用户按 Win 就是要开）。
        # 关闭时记下时刻，让紧随其后的重复 Win 键被去抖掉（§1.3 第 150 行）。
        self._state.launcher_toggle_ms = (None if visible
                                         else self._monotonic_ms())
        service = self._shell_service
        if service is None:
            return False
        try:
            service.emit_visibility_signal("LauncherVisibleChanged", visible)
        except Exception as exc:                # noqa: BLE001 - 不能因此崩外壳
            _log("warning: 发 LauncherVisibleChanged(%s) 失败：%s"
                 % (visible, exc))
            return False
        return True

    @property
    def launcher(self):
        """启动器对象（排障：看 apps / visible / override_redirect）。"""
        return self._launcher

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
        """§1.1 效果：显示启动器（**M3 第 4 步已实现**）。

        硬闸门要求显式 `return True`：只有真的把窗口 map 出来才算做成。
        · launcher 对象不存在 / UI 没建成 → False（→ Failed，不是假成功）
        · 已经可见（幂等 I-0，决策层已判 effect=False，走不到这里）
        · 失败（GTK 异常）→ False

        ⚠ `launcher.show(notify=False)`：方法路径的信号由 shell_service.invoke()
        统一发。若这里也回调 _on_launcher_visibility_changed，同一变化会发
        **两次** LauncherVisibleChanged（契约 §1.7 要求"仅在状态实际变化时"发）。
        """
        launcher = self._launcher
        if launcher is None or not self._state.launcher_available:
            _log("apply_show_launcher: 启动器不可用（launcher_available=False）")
            return False
        try:
            changed = launcher.show(notify=False)
        except Exception as exc:                # noqa: BLE001 - 外壳不能崩
            _log("apply_show_launcher: launcher.show() 抛异常 %s" % exc)
            return False
        if not changed:
            # 决策层说"要显示"，呈现层说"已经是显示状态" → 状态不一致，
            # 按没做成处理（宁可回 Failed，也不要假成功）。
            _log("apply_show_launcher: 窗口未变化（状态不一致）")
            return False
        self._state.launcher_visible = True
        self._state.launcher_toggle_ms = None
        _log("apply_show_launcher: 启动器已显示")
        return True

    def apply_hide_launcher(self):
        """§1.2 效果：隐藏启动器。硬闸门要求显式 `return True`。"""
        launcher = self._launcher
        if launcher is None or not self._state.launcher_available:
            _log("apply_hide_launcher: 启动器不可用（launcher_available=False）")
            return False
        try:
            changed = launcher.hide(notify=False)
        except Exception as exc:                # noqa: BLE001
            _log("apply_hide_launcher: launcher.hide() 抛异常 %s" % exc)
            return False
        if not changed:
            _log("apply_hide_launcher: 窗口未变化（状态不一致）")
            return False
        self._state.launcher_visible = False
        _log("apply_hide_launcher: 启动器已隐藏")
        return True

    def apply_toggle_launcher(self):
        """§1.3 效果：切换启动器（Win 键）。硬闸门要求显式 `return True`。

        去抖已经在决策层判过（shell_model._toggle_is_debounced，委托
        launcher_model.is_toggle_debounced）。呈现层这里也调一次
        LauncherVisibility.toggle() —— 它用的是**同一份**去抖实现，
        但时钟来自启动器自己的单调时钟，所以两次判定是"同一规则的两个视角"：
        决策层看到的是 ShellState 里的时刻，呈现层看到的是真实时刻。
        呈现层被去抖吃掉时返回 False（→ Failed），这是**如实**的：
        状态确实没变。正常情况下决策层已经挡住，这里不会触发。
        """
        launcher = self._launcher
        if launcher is None or not self._state.launcher_available:
            _log("apply_toggle_launcher: 启动器不可用（launcher_available=False）")
            return False
        try:
            # debounce=False：去抖权威在决策层（见 launcher.toggle 的说明）。
            changed = launcher.toggle(notify=False, debounce=False)
        except Exception as exc:                # noqa: BLE001
            _log("apply_toggle_launcher: launcher.toggle() 抛异常 %s" % exc)
            return False
        if not changed:
            _log("apply_toggle_launcher: 状态未变化（去抖或状态不一致）")
            return False
        self._state.launcher_visible = launcher.visible
        # 记下这次 toggle **生效**的时刻，供下一次调用的决策层去抖比较
        # （契约 §1.3 第 150 行）。不写这一行，决策层的去抖永远是死代码。
        self._state.launcher_toggle_ms = self._monotonic_ms()
        _log("apply_toggle_launcher: 启动器可见性 -> %s" % launcher.visible)
        return True

    @staticmethod
    def _monotonic_ms():
        """单调毫秒时钟（§1.3 去抖比较用）。取不到返回 None（→ 不去抖）。"""
        try:
            return int(GLib.get_monotonic_time() // 1000)
        except Exception:                       # noqa: BLE001
            return None

    def apply_show_desktop(self):
        """§1.4 效果：向 ming-wm 发 `_NET_SHOWING_DESKTOP` 客户端消息（真做事）。

        顺序（每一步都按契约，不猜）：
          ① 能力位必须是探测来的 True（否则决策层已经回了 Unavailable，
             走到这里说明有人绕过了决策 —— 直接 False，不假装成功）。
          ② 读 root 的 `_NET_SHOWING_DESKTOP` 拿**当前状态**
             （契约 §1.4 第 159 行："状态以该属性为唯一真相"，且**不要**新增
             ShowDesktopChanged 信号 → SHELL 每次切换前自己读一次）。
          ③ 发 data.l[0] = 目标值（0/1 **显式设置**，不是取反）：ming-wm 的
             ming_showing_desktop_parse_request() 只认 0/1，显式设置才幂等。
          ④ 属性读不到（首次、WM 还没写过）→ 当作"当前未显示"→ 请求进入。

        SHELL **不**自己写 root 属性（契约 §1.4 副作用列 + ipc-summary 边界表
        "ming-wm 独占写所有 root 上的 _NET_*"），只发消息请求。
        返回 True = 消息已被 X server 接受（WM 仍可拒绝，例如它自己判定全屏）。
        """
        if not self._state.wm_showing_desktop:
            _log("apply_show_desktop: 能力位为 False（%s 未声明 %s）"
                 % (shell_model_mod.SUPPORTED_ATOMS_PROPERTY,
                    shell_model_mod.SHOWING_DESKTOP_ATOM))
            return False
        current, detail = x11_mod.read_root_cardinal(
            x11_mod.NET_SHOWING_DESKTOP)
        target = 0 if current == 1 else 1
        ok = x11_mod.send_showing_desktop(target)
        _log("apply_show_desktop: %s → 请求 _NET_SHOWING_DESKTOP=%d（%s）"
             % (detail, target, "已发出" if ok else "发送失败"))
        return bool(ok)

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
        """§1.6 效果：真的画 OSD。返回 True = 真的画了。

        **返回值的语义是"画出来了"，不是"消息发出去了"** —— 这正是本项目
        反复踩的坑（`apply_show_osd` 曾经恒 False，而日志说 ok；反过来更糟：
        返回 True 但屏幕上什么都没有）。
        """
        if self._osd is None:
            _log("apply_show_osd: OSD 未接线（_attach_osd 未成功），kind=%r"
                 % (kind,))
            return False
        ok = self._osd.show(kind, value)
        if ok:
            _log("apply_show_osd: 已显示 kind=%r value=%r" % (kind, value))
        else:
            _log("apply_show_osd: 显示失败 kind=%r value=%r" % (kind, value))
        return bool(ok)

    # -- OSD 接线 ------------------------------------------------------
    def _attach_osd(self):
        """建 OSD 浮层 + 监视 WM 送来的按键请求文件。失败不致命。

        **为什么走文件而不是 D-Bus**：WM 是纯 C，没有 D-Bus 客户端；
        为它引一条 D-Bus 依赖（而且要在开机早期就绪）代价远大于收益。
        文件 + Gio.FileMonitor 是单向、无握手、天然幂等的最小通道。

        请求文件路径 `$XDG_RUNTIME_DIR/ming/osd-request`，内容一行：
            <action>\\n
        action ∈ {volume-up, volume-down, volume-mute, brightness-up, brightness-down}
        
        契约 `:430` components.osd 开关：关闭后 OSD 不显示。
        """
        settings = oobe_launch_mod.read_settings()
        # Turning off the overlay must leave physical keys functional.
        if components_mod.osd_enabled(settings):
            try:
                from .osd import Osd
                self._osd = Osd(application=self, tokens=getattr(self, "_tokens", None))
                self._state.osd_available = True
            except Exception as exc:
                _log("osd: 无法创建提示 %s" % exc)

        try:
            self._osd_request_path = osd_request_path()
            watch_dir = os.path.dirname(self._osd_request_path)
            os.makedirs(watch_dir, mode=0o700, exist_ok=True)
            # 监视**目录**而不是文件：文件由 WM 每次原子替换（write+rename），
            # 监视文件本体在 rename 之后就失效了（inode 变了）。
            gfile = Gio.File.new_for_path(watch_dir)
            self._osd_monitor = gfile.monitor_directory(
                Gio.FileMonitorFlags.NONE, None)
            self._osd_monitor.connect("changed", self._on_osd_request_dir_changed)
            _log("osd: 已监视 %s" % watch_dir)
        except Exception as exc:               # noqa: BLE001
            self._osd_monitor = None
            _log("osd: 监视失败 %s: %s（键可显示但按键无反应）"
                 % (type(exc).__name__, exc))
        return True

    # ---- M7：外壳动作通道（契约键位表里 launcher/shell/session 那批）----
    def _attach_shell_keys(self):
        """监视 WM 送来的 shell-request，把动作转给已有的处理器。

        **为什么不直接在 WM 里执行**：launcher / 桌面显隐 / dock 显隐 /
        锁屏 / 关机对话框 全都是 shell 与 session 的职责 —— WM 只是个
        键盘中转站。WM 不链 GTK，也不知道这些组件存不存在。

        失败不致命：键可以按下，只是没人响应（日志会说明）。
        """
        try:
            self._shell_request_path = shell_request_path()
            watch_dir = os.path.dirname(self._shell_request_path)
            os.makedirs(watch_dir, mode=0o700, exist_ok=True)
            gfile = Gio.File.new_for_path(watch_dir)
            self._shell_monitor = gfile.monitor_directory(
                Gio.FileMonitorFlags.NONE, None)
            self._shell_monitor.connect(
                "changed", self._on_shell_request_dir_changed)
            _log("shell-keys: 已监视 %s" % watch_dir)
        except Exception as exc:               # noqa: BLE001
            self._shell_monitor = None
            _log("shell-keys: 监视失败 %s: %s（快捷键会按下无反应）"
                 % (type(exc).__name__, exc))
            return False
        return True

    def _on_shell_request_dir_changed(self, _monitor, gfile, _other, event):
        try:
            if gfile is None:
                return
            if os.path.basename(gfile.get_path() or "") != SHELL_REQUEST_NAME:
                return
            if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT,
                             Gio.FileMonitorEvent.CREATED,
                             Gio.FileMonitorEvent.MOVED_IN):
                return
            self._handle_shell_request()
        except Exception as exc:               # noqa: BLE001
            _log("shell-keys: 处理请求异常 %s: %s"
                 % (type(exc).__name__, exc))

    def _handle_shell_request(self):
        """读一行动作名 → 调对应的处理器。未知动作记日志，不崩。"""
        try:
            with open(self._shell_request_path, "r", encoding="utf-8") as fp:
                # WM 原子替换一次可能产生 CREATED 和 CHANGES_DONE_HINT 两个通知。
                # 每次替换只执行一次，避免一次 Super+H 刚显示又收起。
                info = os.fstat(fp.fileno())
                event = (info.st_dev, info.st_ino, info.st_mtime_ns)
                if getattr(self, "_last_shell_request", None) == event:
                    return
                text = fp.read(64)
                self._last_shell_request = event
        except OSError:
            return
        action = text.strip().splitlines()[0].strip() if text.strip() else ""
        if not action:
            return
        if action not in SHELL_REQUEST_ACTIONS:
            _log("shell-keys: 忽略未知动作 %r" % (action,))
            return
        self._dispatch_shell_request(action)

    def _dispatch_shell_request(self, action):
        """把动作名映射到处理器并调用。单独成函数是为了能在 Mac 上单测。"""
        if action == "show-desktop":
            self.apply_show_desktop()
            _log("shell-keys: show-desktop")
        elif action == "launcher-toggle":
            self.apply_toggle_launcher()
            _log("shell-keys: launcher-toggle")
        elif action == "launcher-search":
            self.open_search()
            _log("shell-keys: launcher-search")
        elif action == "clipboard-history":
            self.toggle_clipboard_history()
        elif action == "toggle-dock":
            self._toggle_dock_from_key()
        elif action.startswith("session-"):
            self._session_action_from_key(action)

    def toggle_clipboard_history(self):
        status = getattr(self._dock, "status", None)
        if status:
            status.toggle_clipboard()

    def open_search(self):
        from .dock import launch_argv
        path = "/usr/local/bin/ming-search"
        if self._state.locked:
            return False
        if not os.access(path, os.X_OK):
            return self.apply_show_launcher()

        def launch():
            if self._state.locked:
                return False
            return launch_argv([path]) or self.apply_show_launcher()

        def activated(connection, result, _data):
            try:
                connection.call_finish(result)
            except GLib.Error:
                # No owner, older package or a race with idle shutdown.
                launch()

        bus = self.get_dbus_connection()
        if bus is None:
            return launch()
        # No text, file paths or environment are forwarded. The bus must
        # never start a service on our behalf. Cold starts use the fixed path.
        bus.call("os.ming.Search", "/os/ming/Search", "org.freedesktop.Application",
                 "Activate", GLib.Variant("(a{sv})", ({},)), GLib.VariantType.new("()"),
                 Gio.DBusCallFlags.NO_AUTO_START, 1200, None, activated, None)
        return True

    def _toggle_dock_from_key(self):
        """全屏时只切换临时浮层，普通桌面才改变显示偏好。"""
        if self._state.locked:
            return
        toggle = getattr(self.dock, "toggle_fullscreen", None)
        if toggle and toggle():
            return
        state = self._state
        service = self.shell_service
        desired = not state.dock_visible
        if self.apply_set_dock_visible(desired):
            state.dock_intent = desired
            if service:
                service.visibility.intent = service.visibility.visible = desired
                service.emit_visibility_signal("DockVisibilityChanged", desired)

    def _session_action_from_key(self, action):
        """会话动作（锁屏/关机/注销/挂起）—— 转给 session 的 D-Bus 或本地钩子。

        **优先走已有钩子**：这几个动作在 `ming-session` 有对应接口，
        shell 侧不重复实现。拿不到就走本地降级（关机对话框在 shell 里）。
        """
        status = getattr(self._dock, "status", None)
        if status and action in ("session-shutdown-dialog", "session-logout",
                                  "session-suspend", "session-lock"):
            # 文件通道只打开电源面板或注销确认页，不直接执行会话终止。
            status.open_power({"session-logout": "logout", "session-lock": "lock"}.get(action))
            return
        hook = getattr(self, "_session_request", None)
        if callable(hook):
            try:
                hook(action)
                _log("shell-keys: %s -> session 钩子" % (action,))
                return
            except Exception as exc:           # noqa: BLE001
                _log("shell-keys: %s 调 session 钩子失败 %s: %s"
                     % (action, type(exc).__name__, exc))
        _log("shell-keys: %s 尚无 session 钩子（待接线）" % (action,))

    def _on_osd_request_dir_changed(self, _monitor, gfile, _other, event):
        """目录变化 → 若是我们的请求文件且写完，就处理。"""
        try:
            if gfile is None:
                return
            if os.path.basename(gfile.get_path() or "") != OSD_REQUEST_NAME:
                return
            # CHANGES_DONE_HINT / CREATED 都可能；MOVED_IN 是 rename 落位。
            if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT,
                             Gio.FileMonitorEvent.CREATED,
                             Gio.FileMonitorEvent.MOVED_IN):
                return
            self._handle_osd_request()
        except Exception as exc:               # noqa: BLE001
            _log("osd: 处理请求异常 %s: %s" % (type(exc).__name__, exc))

    def _handle_osd_request(self):
        self._media_keys.receive(self._osd_request_path)

    def _refresh_control(self, name, result):
        status = getattr(self._dock, "status", None)
        if status and status.center.get_visible():
            status._apply_reading(name, result)
        return False

    def _show_control(self, name, result):
        # 热键已读回真实设备状态，面板打开时复用同一结果，不再发第二次探测。
        self._refresh_control(name, result)
        if not result["ok"]:
            _log("osd: %s %s" % (name, result["reason"]))
            if self._osd:
                self._osd.show(name, result.get("level"), error=result["reason"])
        elif result["muted"]:
            self.apply_show_osd("volume-muted", True)
        elif self._osd:
            self._osd.show(name, result["level"], device=result["label"])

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
    delay = ShutdownDelay(app, Gio, GLib, _log, crash_mod.record_shutdown_event)
    delay.start()
    try:
        return run_until_terminated(app, args, GLib)
    finally:
        # The normal shutdown handler (including crash-marker cleanup) has
        # completed when app.run returns. Releasing the delay now lets logind
        # continue without an artificial wait. Fatal exits release it by kernel.
        delay.close()
