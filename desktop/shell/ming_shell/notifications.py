# 职责：`org.freedesktop.Notifications` 的 **D-Bus 服务** + **GTK 呈现**。
#       所有策略判断都委托给 ming_shell/notify_model.py；本文件只做三件事：
#         ① 把 D-Bus 方法调用翻译成 notify_model 的调用（解包 a{sv}、转类型）
#         ② 把 notify_model 的 Decision 翻译成 GTK 窗口与 D-Bus 信号
#         ③ 把 GTK 的点击/超时事件翻译回 notify_model
#       通知中心通过 notify_center27 共享同一守护和状态。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §0.1（总线名/路径/接口）、§6.1 方法表、§6.2 行为细则、
#         §6.3 hints、§6.4 DND/全屏/锁屏交互
#       docs/design/ming-desktop-ewmh-matrix.md §4.11（NOTIFICATION 窗口边界）
#       docs/design/ming-desktop-config-schema.md §1.7 notifications.*
# 状态：M3 第 5 步（通知守护）
# 负责人：ming-shell（桌面外壳）
#
# --- 进程内嵌，不单起进程 ---
# 契约 §6 明确：通知守护内嵌在 SHELL 里，不单独起进程（省一个 GTK 进程约
# 25 MB RSS，对 2 GB 内存地板有意义）。所以本类由 app_gtk.py 在 do_startup()
# 里实例化并 export()，和顶栏共享同一个 Gtk.Application / GLib 主循环。
#
# --- 为什么通知窗口必须 override-redirect ---
# 契约 §6.2："不得因为通知而改变焦点、_NET_ACTIVE_WINDOW 或工作区"。
# 受管窗口（panel.py 的顶栏那样）一定会走 ming-wm 的 manage 路径 ——
# 会被 focus 策略、栈序、工作区、任务栏处理，任何一条都可能夺走焦点。
# WM 侧 wm.c:770 对 override_redirect 窗口直接 return（不 manage），
# composite.c:433/710 又会把未 manage 的 root 子窗口画出来（P0-1 已修），
# 所以 OR 是唯一同时满足"WM 不管"与"画得出来"的形态。
# ⚠ GTK4 的 Python 绑定**没有**暴露 override_redirect（Gdk.Surface 无此属性），
#   只能直发 Xlib（ming_shell/x11.py:set_override_redirect）。
#   时序必须是 realize → 设 OR → 设窗口类型 → present，因为 X11 只在 map 时读 OR。
#
# --- 信号发射为什么用 GLib 主循环而不是直接 emit ---
# 契约 §6.2："关闭时发 NotificationClosed"。但**不能**在 Notify 方法里同步
# 发 NotificationClosed —— 客户端往往在 Notify 返回前还没订阅信号，
# 且 dbus 规范建议信号异步。这里统一走 Gio.DBusConnection.emit_signal，
# 并在 notify_model 返回 evicted 时立刻发（同一主循环迭代内，客户端已连接）。
import os
import re
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, Gio, GLib, Gtk   # noqa: E402

from . import notify_contract as contract      # noqa: E402
from . import notify_model as model            # noqa: E402
from . import sounds27
from .dbus_util import get_bus_name_owner_flags  # noqa: E402
from .session27 import NativeSessionClient    # noqa: E402
from . import x11 as x11_mod                   # noqa: E402

# 通知气泡的尺寸（像素）。宽度固定，高度由内容决定但堆叠计算要用一个估值。
BUBBLE_WIDTH = 360
BUBBLE_MIN_HEIGHT = 72
# 堆叠间距与屏幕边距（26.4.x 的 notify-location=3 只是"右上"，具体数值由 SHELL 定）。
STACK_GAP = 8
SCREEN_MARGIN = 12
# 顶栏高度兜底（正常路径取令牌 size-topbar）。
FALLBACK_TOPBAR_HEIGHT = 32

# 契约 §6.2：最多渲染 2 个按钮，更多进"更多"。
MAX_BUTTONS = 2

# 主循环节拍：扫一遍到期通知。250 ms 足够（最小可设停留 2000 ms）。
TICK_MS = 250
# 历史落盘节流：避免每条通知都 fsync。
SAVE_DEBOUNCE_MS = 1500


def _log(message):
    import sys
    sys.stderr.write("ming-shell[notifications]: %s\n" % message)
    sys.stderr.flush()


def unpack_hints(hints):
    """把 D-Bus 送来的 a{sv}（GLib.Variant 或 dict）解成 python dict。

    Gio 给的是 `GLib.Variant`（类型 a{sv}），也可能已经是 dict（单测直接喂）。
    值统一用 `.unpack()` 解包；byte 型 urgency 会变成 int。
    未知键原样保留（notify_model 负责忽略）。
    """
    if hints is None:
        return {}
    if isinstance(hints, GLib.Variant):
        try:
            hints = hints.unpack()
        except Exception:                    # noqa: BLE001
            return {}
    if not isinstance(hints, dict):
        return {}
    result = {}
    for key, value in hints.items():
        if isinstance(value, GLib.Variant):
            try:
                value = value.unpack()
            except Exception:                # noqa: BLE001
                continue
        result[str(key)] = value
    return result


def _resolve_app_name(app_name):
    """契约 §6.2：app_name 为空时反查；仍失败显示"系统"。

    v1 的反查能力有限（不查 _NET_WM_PID，那需要跟 WM 对话且我们拿不到
    调用方的窗口），所以这里只做"空白 → 系统"的兜底，并把限制写清楚。
    """
    if app_name is None:
        return "系统"
    if isinstance(app_name, bytes):
        app_name = app_name.decode("utf-8", "replace")
    text = str(app_name).strip()
    return text or "系统"


class NotificationBubble:
    """一个通知气泡窗口（override-redirect、无边框、贴右上角）。

    生命周期：show() → （超时/点击/CloseNotification）→ close()。
    本类只管"一个窗口"，堆叠位置由 NotificationDaemon 统一算。
    """

    def __init__(self, daemon, item):
        self.daemon = daemon
        self.item = item
        self.revision = item.count
        self.window = None
        self._timeout_source = None
        self._xid = 0
        self._position = None
        self._built = False

    # -- 建窗口 --------------------------------------------------------
    def build(self):
        """创建 Gtk.Window（无边框、不进任务栏、不抢焦点）。"""
        window = Gtk.Window()
        window.set_decorated(False)
        window.set_resizable(False)
        window.set_can_focus(False)
        # 契约 §6.2：不得改变焦点。skip_taskbar/pager 是给"万一被 manage"兜底；
        # 真正的保证是 override-redirect（见 set_override_redirect）。
        # GTK4 删除了 set_skip_taskbar_hint / set_skip_pager_hint（GTK3-only）。
        # 本栈不需要：老 Xfce 的任务栏/翻页器已被 ming-wm + dock 取代，
        # 通知气泡仍靠下面的 set_override_redirect 达到"不被 manage"的效果。
        window.add_css_class("ming-notification")
        if self.item.is_critical():
            window.add_css_class("ming-notification-critical")
        window.set_title("Ming 通知")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.add_css_class("ming-notification-body")
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._icon = self._make_icon(self.item.app_icon)
        self._icon.set_pixel_size(24)
        header.append(self._icon)
        self._summary = Gtk.Label()
        self._summary.add_css_class("ming-notification-summary")
        self._summary.set_xalign(0.0)
        self._summary.set_wrap(True)
        self._summary.set_markup(_escape(self.item.summary))
        header.append(self._summary)
        self._close_button = Gtk.Button()
        self._close_button.add_css_class("ming-notification-close")
        self._close_button.set_child(
            Gtk.Image.new_from_icon_name("window-close-symbolic"))
        self._close_button.set_tooltip_text("关闭通知")
        self._close_button.connect("clicked", self._on_dismiss)
        header.append(self._close_button)
        box.append(header)

        self._body = Gtk.Label()
        self._body.add_css_class("ming-notification-text")
        self._body.set_xalign(0.0)
        self._body.set_wrap(True)
        # body 已经过 notify_model 的标签白名单清洗（b/i/u/a/span），
        # 这里再交给 Pango 渲染。Pango 不执行脚本，且白名单已剥掉 script。
        self._body.set_markup(self.item.body or "")
        box.append(self._body)

        # 契约 §6.2：actions 是交替的 (id, label)，最多渲染 2 个按钮；
        # `default` 动作由"点击通知本体"触发。
        self._action_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._action_row.add_css_class("ming-notification-actions")
        self._action_row.set_halign(Gtk.Align.END)
        box.append(self._action_row)
        self._populate_actions()

        window.set_child(box)
        window.set_size_request(BUBBLE_WIDTH, -1)

        # 点击通知本体 = 触发 default 动作（若存在）
        gesture = Gtk.GestureClick()
        gesture.connect("released", self._on_body_clicked)
        box.add_controller(gesture)

        self.window = window
        self._built = True
        return window

    def _populate_actions(self):
        # Model already converted the wire array to (key, label) pairs.
        row = self._action_row
        while row.get_first_child() is not None:
            row.remove(row.get_first_child())
        rendered = [pair for pair in self.item.actions if pair[0] != "default"]
        row.set_visible(bool(rendered))
        for key, label in rendered[:MAX_BUTTONS]:
            button = Gtk.Button(label=label or key)
            button.add_css_class("ming-notification-action")
            button.connect("clicked", self._on_action, key, self.revision)
            row.append(button)

    @staticmethod
    def _icon_name(app_icon):
        """app_icon 可能是图标名，也可能是绝对路径（契约 §6.2）。

        Gtk.Image.new_from_icon_name 只吃图标名；绝对路径必须走
        new_from_file。远程 URL 一律拒绝（契约 §6.2 安全要求）。
        """
        if not app_icon:
            return "dialog-information-symbolic"
        lowered = app_icon.lower()
        if lowered.startswith(("http://", "https://", "ftp://")):
            return "dialog-information-symbolic"     # 拒绝远程 URL
        if app_icon.startswith("/") and os.path.exists(app_icon):
            # 走文件名分支：调用方会用 new_from_file
            return app_icon
        return app_icon

    def _make_icon(self, app_icon):
        """按 _icon_name() 的判定结果选 new_from_file / new_from_icon_name。

        绝对路径必须走 new_from_file：图标名 API 会把它当主题名查，查不到
        就静默显示空白（契约 §6.2 要求"支持绝对路径 PNG"）。
        """
        name = self._icon_name(app_icon)
        if name.startswith("/") and os.path.exists(name):
            try:
                return Gtk.Image.new_from_file(name)
            except Exception:                # noqa: BLE001 - 坏图片不致命
                return Gtk.Image.new_from_icon_name(
                    "dialog-information-symbolic")
        return Gtk.Image.new_from_icon_name(name)

    # -- 展示 ----------------------------------------------------------
    def show(self, x, y):
        """先创建 X 窗口并设 override-redirect，再映射、定位。"""
        if not self._built:
            self.build()
        window = self.window
        window.set_default_size(BUBBLE_WIDTH, -1)
        window.realize()
        self._xid = self._lookup_xid()
        if self._xid:
            # x11_mod 另开连接，必须等服务端完成 GDK 的建窗请求。
            surface = window.get_surface()
            if surface is not None:
                surface.get_display().sync()
            if not x11_mod.set_override_redirect(self._xid):
                _log("warning: 无法设置 override-redirect（xid=%d）" % self._xid)
            x11_mod.set_window_type(self._xid)
        else:
            _log("warning: 拿不到 X11 xid；退化为受管窗口（可能影响焦点）")
        window.present()
        self.move_to(x, y)
        self._arm_timeout()
        return True

    def _lookup_xid(self):
        """从 GdkX11 表面取 X11 window id；失败返回 0。"""
        surface = self.window.get_surface()
        if surface is None:
            return 0
        try:
            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11
        except (ValueError, ImportError):
            return 0
        if not isinstance(surface, GdkX11.X11Surface):
            return 0
        try:
            return GdkX11.X11Surface.get_xid(surface) or 0
        except Exception:                    # noqa: BLE001
            return 0

    def move_to(self, x, y):
        """GTK4 的 X11Surface 无 move_resize，OR 窗口也不受 WM 管理。"""
        if not self._xid or self.window is None:
            return False
        surface = self.window.get_surface()
        if surface is None:
            return False
        scale = surface.get_scale_factor()
        position = (x * scale, y * scale)
        if position == self._position:
            return True
        # 等 GTK 完成首次尺寸协商。保留实际像素尺寸，避免把多行正文裁成固定高度。
        surface.get_display().sync()
        geometry = x11_mod.get_geometry(self._xid)
        if geometry is None:
            return False
        if geometry[:2] != position and not x11_mod.move_resize(
                self._xid, *position, *geometry[2:]):
            return False
        self._position = position
        return True

    def height(self):
        surface = self.window.get_surface() if self.window is not None else None
        return surface.get_height() if surface is not None else 0

    def update(self, item):
        """原地更新内容（replaces_id / 去重合并）：不重播入场、不换窗口。"""
        self.item = item
        self.revision = item.count
        if not self._built:
            return False
        self._summary.set_markup(_escape(item.summary))
        self._body.set_markup(item.body or "")
        self._populate_actions()
        self._arm_timeout()
        return True

    def _arm_timeout(self):
        """按 item.timeout_ms 起超时；0 = 永不超时（契约 §6.2/§6.3）。"""
        if self._timeout_source is not None:
            GLib.source_remove(self._timeout_source)
            self._timeout_source = None
        timeout = self.item.timeout_ms
        if timeout <= 0:
            return False
        self._timeout_source = GLib.timeout_add(timeout, self._on_timeout)
        return True

    def _on_timeout(self):
        self._timeout_source = None
        # 新版本等待会话核验时，旧版本的定时器不能提前关闭它。
        if self.revision == self.item.count:
            self.daemon.on_bubble_expired(self.item.id)
        return GLib.SOURCE_REMOVE

    def _on_dismiss(self, _button):
        if self.revision == self.item.count:
            self.daemon.on_bubble_dismissed(self.item.id)

    def _on_body_clicked(self, gesture, n_press, x, y):
        if self.revision != self.item.count:
            return
        if any(key == "default" for key, _ in self.item.actions):
            self.daemon.on_bubble_action(self.item.id, "default")
        else:
            self.daemon.on_bubble_dismissed(self.item.id)

    def _on_action(self, _button, key, revision):
        if revision == self.item.count:
            self.daemon.on_bubble_action(self.item.id, key)

    # -- 收尾 ----------------------------------------------------------
    def close(self, fade=True):
        """关掉窗口。fade 保留 26.4.x 的 do-fadeout 意图（呈现层细节）。

        GTK4 的窗口关闭是同步的；淡出动画需要把窗口留到动画结束，
        而 OR 窗口若在动画期间被销毁会闪一下。这里用
        set_opacity 的阶梯退化：先降不透明度，再在一个短定时器后销毁。
        """
        if self._timeout_source is not None:
            GLib.source_remove(self._timeout_source)
            self._timeout_source = None
        window = self.window
        if window is None:
            return
        self.window = None
        if fade:
            try:
                window.set_opacity(0.0)
            except Exception:                # noqa: BLE001
                pass
            GLib.timeout_add(model.DEFAULT_FADE_OUT_MS, self._destroy, window)
        else:
            self._destroy(window)

    @staticmethod
    def _destroy(window):
        try:
            window.destroy()
        except Exception:                    # noqa: BLE001
            pass
        return GLib.SOURCE_REMOVE


def _escape(text):
    """Pango 的 < > & 必须转义（summary 是纯文本，不走 markup 白名单）。"""
    if not text:
        return ""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


class NotificationDaemon:
    """通知守护：D-Bus 服务 + 气泡堆叠。

    用法（app_gtk.py）：
        daemon = NotificationDaemon(application, tokens)
        daemon.export()          # 注册 org.freedesktop.Notifications
    """

    def __init__(self, application=None, tokens=None, connection=None,
                 model_obj=None, history_path=None):
        self.application = application
        self.tokens = tokens
        self._connection = connection
        self._registration_id = None
        self._name_owner = None
        self.model = model_obj or model.NotificationModel()
        self.history_path = history_path or model.default_history_path()
        self.bubbles = {}                # id -> NotificationBubble
        self._tick_source = None
        self._save_source = None
        self._dirty = False
        self._capabilities = contract.capabilities()
        self._server_info = contract.server_information()
        # notifications.position（契约 §1.7）。来自 settings.json，不是令牌。
        self.position = "top-right"
        # show_on_lock / show_on_fullscreen 默认 false（隐私 / 不打扰，契约 §1.7）
        self.show_on_lock = False
        self.show_on_fullscreen = False
        self._locked = False
        self._fullscreen = False
        # 独立测试实例没有 ming-session 父进程。生产实例只使用已验证的会话通道。
        self._session = NativeSessionClient() if application is not None else None
        self._checking = None
        self._checked_at = 0.0
        self.center = None
        self._peer_watch = None

    # -- D-Bus 注册 ----------------------------------------------------
    def export(self, connection=None):
        """在 session bus 上注册对象并请求总线名。返回 (ok, detail)。

        契约 §0.1：必须用 RequestName 的 DO_NOT_QUEUE 标志，冲突时**退出**
        而不是排队；同时支持 --replace（REPLACE_EXISTING）。
        """
        if connection is not None:
            self._connection = connection
        if self._connection is None:
            try:
                self._connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except Exception as exc:             # noqa: BLE001
                return False, "no session bus: %s" % exc
        if self._connection is None:
            return False, "no session bus connection"

        node_info = Gio.DBusNodeInfo.new_for_xml(contract.INTROSPECTION_XML)
        interface = node_info.lookup_interface(contract.INTERFACE)
        if interface is None:
            return False, "introspection XML 里找不到接口 %s" % contract.INTERFACE
        try:
            self._registration_id = self._connection.register_object(
                contract.OBJECT_PATH, interface, self._on_method_call,
                self._on_get_property, None)
        except Exception as exc:                 # noqa: BLE001
            return False, "register_object failed: %s" % exc

        # GTK 4.4 / PyGObject 3.40.1 兼容：REPLACE_EXISTING 不存在，改用标准的 REPLACE
        # GLib 标准 flags：ALLOW_REPLACEMENT, REPLACE, DO_NOT_QUEUE
        # 契约要求：DO_NOT_QUEUE（冲突时退出而不排队）+ REPLACE（支持 --replace）
        flags = get_bus_name_owner_flags(Gio, log_func=_log)
        try:
            self._name_owner = Gio.bus_own_name_on_connection(
                self._connection, contract.BUS_NAME, flags, None, None)
        except Exception as exc:                 # noqa: BLE001
            return False, "cannot own %s: %s" % (contract.BUS_NAME, exc)

        if hasattr(Gio, "DBusSignalFlags") and hasattr(self._connection, "signal_subscribe"):
            self._peer_watch = self._connection.signal_subscribe(
                "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE, self._peer_changed)
        self._start_tick()
        count, detail = self.model.load(self.history_path)
        if count > len(self.model.history):
            self._mark_dirty()
        _log("history: " + detail)
        return True, "exported %s at %s (restored %d)" % (
            contract.BUS_NAME, contract.OBJECT_PATH, count)

    def unexport(self):
        self._stop_tick()
        self._checking = None
        if self.center:
            self.center.stop()
        if self._peer_watch is not None:
            self._connection.signal_unsubscribe(self._peer_watch)
            self._peer_watch = None
        if self._save_source is not None:
            GLib.source_remove(self._save_source)
            self._save_source = None
        self.flush_history()
        for bubble in list(self.bubbles.values()):
            bubble.close(fade=False)
        self.bubbles.clear()
        if self._connection is not None and self._registration_id is not None:
            try:
                self._connection.unregister_object(self._registration_id)
            except Exception:                    # noqa: BLE001
                pass
        self._registration_id = None
        if self._name_owner is not None:
            try:
                Gio.bus_unown_name(self._name_owner)
            except Exception:                    # noqa: BLE001
                pass
            self._name_owner = None

    # -- 方法分发 ------------------------------------------------------
    def _on_method_call(self, connection, sender, object_path, interface_name,
                        method_name, parameters, invocation):
        """所有 org.freedesktop.Notifications 方法都走这里。

        任何异常都必须被吃掉并回 D-Bus 错误 —— 一个坏客户端不能让外壳崩。
        """
        try:
            if method_name == "Notify":
                self._handle_notify(parameters, invocation, sender)
            elif method_name == "CloseNotification":
                self._handle_close(parameters, invocation)
            elif method_name == "GetCapabilities":
                invocation.return_value(GLib.Variant("(as)", (self._capabilities,)))
            elif method_name == "GetServerInformation":
                invocation.return_value(
                    GLib.Variant("(ssss)", self._server_info))
            else:
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.UnknownMethod",
                    "未知方法：%s" % method_name)
        except Exception as exc:                 # noqa: BLE001 - 外壳不能崩
            _log("method %s failed: %s" % (method_name, exc))
            try:
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.Failed", str(exc))
            except Exception:                    # noqa: BLE001
                pass

    def _peer_changed(self, connection, sender, path, interface, signal, parameters):
        name, previous, owner = parameters.unpack()
        if owner or not name.startswith(":"):
            return
        for item in list(self.model._by_id.values()):
            if item.sender == name and item.actions and item.state != model.STATE_CLOSED:
                self.close_notification(item.id, contract.REASON_EXPIRED)

    def _handle_notify(self, parameters, invocation, sender):
        """Notify(susssasa{sv}i) → u。参数顺序与契约 §6.1 逐字一致。"""
        (app_name, replaces_id, app_icon, summary, body,
         actions, hints, expire_timeout) = parameters.unpack()
        ident = self.notify(app_name, replaces_id, app_icon, summary, body,
                            actions, hints, expire_timeout, sender=sender)
        invocation.return_value(GLib.Variant("(u)", (ident,)))

    def _handle_close(self, parameters, invocation):
        """CloseNotification(u) → ""。不存在的 id **静默成功**（契约 §6.1）。"""
        (ident,) = parameters.unpack()
        self.close_notification(int(ident))
        invocation.return_value(None)

    def _on_get_property(self, connection, sender, object_path, interface_name,
                         property_name):
        """契约 §0.1：每个对象还要实现 Properties —— 本接口没有属性，返回 None。"""
        return None

    # -- 对外行为（也是单测入口，不需要真 bus）-------------------------
    def notify(self, app_name, replaces_id, app_icon, summary, body, actions,
               hints, expire_timeout, now=None, sender=None):
        """Notify 的完整行为。返回 uint32 id（0 = 被丢弃）。"""
        hints = unpack_hints(hints)
        desktop_entry = hints.get("desktop-entry")
        if (not app_name or not app_icon) and isinstance(desktop_entry, str):
            if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,180}", desktop_entry):
                try:
                    desktop_id = desktop_entry
                    if not desktop_id.endswith(".desktop"):
                        desktop_id += ".desktop"
                    entry = Gio.DesktopAppInfo.new(desktop_id)
                    if entry:
                        app_name = app_name or entry.get_display_name()
                        app_icon = app_icon or entry.get_string("Icon")
                except (AttributeError, GLib.Error, TypeError):
                    pass
        decision = self.model.notify(
            _resolve_app_name(app_name), replaces_id, app_icon, summary, body,
            actions, hints, expire_timeout, now=now)
        # _refresh 原地改写对象。临时通知替换历史项时也不能把新正文写入历史。
        item = decision.notification
        if item:
            item.sender = sender
        if item and "transient" in hints and model.parse_hints(hints)["transient"]:
            item.transient = True
            if item in self.model.history:
                self.model.history.remove(item)
        self._apply(decision)
        cue = sounds27.cue_for_notification(decision, hints)
        if cue and not self.model.is_dnd_active(now):
            sounds27.play_async(cue)
        return decision.id

    def close_notification(self, ident, reason=contract.REASON_CLOSED_BY_CALL,
                           now=None):
        """CloseNotification 的完整行为。"""
        result = self.model.close(ident, reason, now=now)
        if not result.closed:
            return False
        self._tear_down_bubble(ident)
        self._emit_closed(ident, reason)
        self._relayout()
        self._mark_dirty()
        return True

    def on_bubble_expired(self, ident):
        """气泡超时（reason=1）。"""
        return self.close_notification(ident, contract.REASON_EXPIRED)

    def on_bubble_dismissed(self, ident):
        """用户点关闭（reason=2）。"""
        return self.close_notification(ident, contract.REASON_DISMISSED)

    def on_bubble_action(self, ident, action_key):
        """点击动作按钮：先发 ActionInvoked，再发 NotificationClosed(id, 2)。

        契约 §6.2 明确这个顺序（ActionInvoked 之后必须跟 NotificationClosed
        reason=2）。resident=true 的通知只隐藏不销毁，也不发 NotificationClosed。
        """
        item = self.model.get(ident)
        if (item is None or item.state == model.STATE_CLOSED or self._locked
                or not any(key == action_key for key, _ in item.actions)):
            return False
        if not self._emit_action(ident, action_key, item.sender):
            return False
        if item.resident:
            for ids in (self.model.active, self.model.queue):
                if ident in ids:
                    ids.remove(ident)
            item.state = model.STATE_QUEUED
            item.unread = False
            self._tear_down_bubble(ident)
            self.model._promote()
            self._relayout()
            self._mark_dirty()
            return True
        self.on_bubble_dismissed(ident)
        return True

    def history_command(self, ident, revision, command, key=None):
        """Called after native session verification. Ignore replaced or stale rows."""
        if self._locked:
            return False
        if command == "read-all":
            for item in self.model.history:
                item.unread = False
        else:
            item = self.model.get(ident)
            if item is None or item.transient or item.count != revision:
                return False
            if command == "remove":
                self.on_bubble_dismissed(ident)
                if not self.model.remove_history(ident):
                    return False
            elif command == "action":
                return self.on_bubble_action(ident, key)
            elif command != "read":
                return False
            item.unread = False
        self._mark_dirty()
        return True

    # -- 应用决策 ------------------------------------------------------
    def _apply(self, decision):
        """把 Decision 落到 GTK + D-Bus 信号上。"""
        for ident, reason in decision.evicted:
            self._tear_down_bubble(ident)
            self._emit_closed(ident, reason)

        self._relayout()
        self._mark_dirty()

    def _tear_down_bubble(self, ident, fade=True):
        bubble = self.bubbles.pop(ident, None)
        if bubble is not None:
            bubble.close(fade=fade)

    def _check_session(self):
        """只读 get_status。在后台合并并发请求，主循环只接收布尔值。"""
        if self._checking is not None:
            return
        versions = {item.id: item.count for item in self.model.active_notifications()}
        self._checking = versions
        started = time.monotonic()

        def probe():
            try:
                unlocked = self._session.probe().get("reachable") is True
            except Exception:                  # 不记录会话响应或通知内容
                unlocked = False
            GLib.idle_add(self._session_checked, versions, started, unlocked)

        try:
            threading.Thread(target=probe, daemon=True).start()
        except RuntimeError:
            self._session_checked(versions, started, False)

    def _session_checked(self, versions, started, unlocked):
        if self._checking is not versions:      # unexport 后的迟到回调
            return GLib.SOURCE_REMOVE
        self._checking = None
        self._checked_at = time.monotonic()
        # 主循环阻塞期间会话状态可能已经变化，过时的放行结果不可复用。
        allowed = unlocked and not self._locked and self._checked_at - started <= 1.0
        if not allowed:
            self._relayout(denied=True)
        else:
            self._expire_due()
            self._relayout(approved=versions)
        if self.center:
            self.center.checked(started, allowed)
        return GLib.SOURCE_REMOVE

    def _relayout(self, approved=None, denied=False):
        """让可见窗口与模型一致，包括超时补位和勿扰、全屏、锁屏切换。"""
        if not (self.model.active or self.model.queue or self.bubbles):
            return
        # 设置可在两次 Notify 之间变化。沿用模型的抑制策略，把不应显示的
        # 通知留在历史里，移出显示队列，避免解锁或退出全屏后补弹。
        for ids in (self.model.active, self.model.queue):
            for ident in list(ids):
                item = self.model.get(ident)
                if item is not None and (denied or self.model._display_block_reason(item.urgency)):
                    ids.remove(ident)
                    item.state = model.STATE_QUEUED
        self.model._promote()
        for ident in list(self.bubbles):
            if ident not in self.model.active:
                self._tear_down_bubble(ident, fade=False)
        if not self.model.active:
            return
        positions = self._layout()
        need_check = False
        for ident, position in zip(self.model.active, positions):
            item = self.model.get(ident)
            bubble = self.bubbles.get(ident)
            # 同一 id 在核验期间可能被替换，旧回应不得放行新内容。
            changed = bubble is None or bubble.revision != item.count
            if changed and self._session and (approved or {}).get(ident) != item.count:
                need_check = True
                continue
            if bubble is None:
                bubble = NotificationBubble(self, item)
                bubble.show(*position)
                self.bubbles[ident] = bubble
            else:
                if changed:
                    bubble.update(item)
                bubble.move_to(*position)
        # 仅在有可见通知时复核锁屏转换。桌面空闲时不轮询会话。
        if self._session and (need_check or time.monotonic() - self._checked_at >= 1.0):
            self._check_session()

    # -- 几何 ----------------------------------------------------------
    def _screen_geometry(self):
        """主显示器的 (x, y, width, height)。取不到就给 1280×800 兜底。"""
        display = Gdk.Display.get_default()
        if display is None:
            return 0, 0, 1280, 800
        monitors = display.get_monitors()
        if monitors is None or monitors.get_n_items() == 0:
            return 0, 0, 1280, 800
        # get_primary_monitor 仅部分 GDK 后端提供。
        primary = getattr(display, "get_primary_monitor", None)
        chosen = primary() if primary else None
        if chosen is None:
            chosen = monitors.get_item(0)
        if chosen is None:
            return 0, 0, 1280, 800
        geometry = chosen.get_geometry()
        return geometry.x, geometry.y, geometry.width, geometry.height

    def _topbar_height(self):
        if self.tokens is None:
            return FALLBACK_TOPBAR_HEIGHT
        return self.tokens.get_size("size-topbar", FALLBACK_TOPBAR_HEIGHT)

    def _layout(self):
        """当前 active 通知的 (x, y) 列表（纯计算在 notify_model.layout_positions）。"""
        return self._layout_for_count(len(self.model.active))

    def _layout_for_count(self, count):
        """算 count 个气泡的位置。拆出来便于单测（不用真塞 4 条通知）。"""
        screen_x, screen_y, width, height = self._screen_geometry()
        positions = model.layout_positions(
            count, width, height,
            item_height=max([BUBBLE_MIN_HEIGHT] + [b.height() for b in self.bubbles.values()]),
            gap=STACK_GAP, margin=SCREEN_MARGIN,
            top_offset=self._topbar_height(), width=BUBBLE_WIDTH,
            anchor=self._anchor())
        return [(x + screen_x, y + screen_y) for x, y in positions]

    def _anchor(self):
        """气泡锚点（契约 §1.7 `notifications.position`，默认 top-right）。

        ⚠ 这个键在 **settings.json**，不在 tokens.json（tokens 只有设计令牌）。
        所以走 `self.position` 字段，由 apply_settings() 从 Settings1 热更新；
        没有设置时用契约默认值 top-right（= 26.4.x 的 notify-location=3）。
        """
        return self.position

    # -- 信号 ----------------------------------------------------------
    def _emit_closed(self, ident, reason):
        self._emit("NotificationClosed",
                   GLib.Variant("(uu)", (int(ident), int(reason))))

    def _emit_action(self, ident, action_key, sender):
        return self._emit("ActionInvoked",
                          GLib.Variant("(us)", (ident, str(action_key))), sender)

    def _emit(self, signal_name, payload, destination=None):
        if self._connection is None:
            return False
        try:
            self._connection.emit_signal(
                destination, contract.OBJECT_PATH, contract.INTERFACE, signal_name,
                payload)
            return True
        except Exception as exc:                 # noqa: BLE001
            _log("emit %s failed: %s" % (signal_name, exc))
            return False

    # -- 定时与持久化 --------------------------------------------------
    def _start_tick(self):
        if self._tick_source is not None:
            return
        self._tick_source = GLib.timeout_add(TICK_MS, self._on_tick)

    def _stop_tick(self):
        if self._tick_source is not None:
            GLib.source_remove(self._tick_source)
            self._tick_source = None

    def _expire_due(self):
        for ident, reason in self.model.expire_due():
            self._tear_down_bubble(ident)
            self._emit_closed(ident, reason)
            self._mark_dirty()

    def _on_tick(self):
        self._expire_due()
        self._relayout()
        if self.center and self.center.visible and time.monotonic() - self._checked_at >= 1:
            self._check_session()
        return GLib.SOURCE_CONTINUE

    def _mark_dirty(self):
        self._dirty = True
        if self.center:
            self.center.changed()
        if self._save_source is None:
            self._save_source = GLib.timeout_add(SAVE_DEBOUNCE_MS,
                                                 self._on_save_tick)

    def _on_save_tick(self):
        self._save_source = None
        if self._dirty:
            self.flush_history()
        return GLib.SOURCE_REMOVE

    def flush_history(self):
        if not self._dirty:
            return False
        self._dirty = False
        ok, detail = self.model.save(self.history_path)
        if not ok:
            _log("history save failed: " + detail)
        return ok

    # -- 设置热更新（Settings1 接进来时用）------------------------------
    def apply_settings(self, settings):
        """settings 是 notifications.* 的扁平 dict（下划线键）。

        契约 §1.7 的键与模型字段的映射：
          dnd                 → model.dnd
          dnd_schedule        → model.dnd_schedule
          history_size        → model.history_size（10–200 钳制）
          timeout             → model.default_timeout_ms
          blocked_apps        → model.blocked_apps
          position            → self.position（几何，模型不管）
          show_on_lock        → self.show_on_lock（默认 False：隐私）
          show_on_fullscreen  → self.show_on_fullscreen（默认 False：不打扰）
        """
        if not isinstance(settings, dict):
            return
        mapping = {
            "dnd": "dnd",
            "dnd_schedule": "dnd_schedule",
            "history_size": "history_size",
            "timeout": "default_timeout_ms",
            "blocked_apps": "blocked_apps",
        }
        kwargs = {}
        for source, target in mapping.items():
            if source in settings:
                kwargs[target] = settings[source]
        before = len(self.model.history)
        for ident, reason in self.model.configure(**kwargs):
            self._tear_down_bubble(ident)
            self._emit_closed(ident, reason)
        if len(self.model.history) != before:
            self._mark_dirty()

        if "position" in settings:
            value = settings["position"]
            if value in ("top-right", "top-center", "bottom-right"):
                self.position = value
            else:
                _log("忽略非法 notifications.position: %r" % (value,))

        if "show_on_lock" in settings:
            self.show_on_lock = bool(settings["show_on_lock"])
            self.set_locked(self._locked)
        if "show_on_fullscreen" in settings:
            self.show_on_fullscreen = bool(settings["show_on_fullscreen"])
            self.set_fullscreen(self._fullscreen)
        self._relayout()

    # -- 会话状态（锁屏 / 全屏）：契约 §6.4 ------------------------------
    def set_locked(self, locked):
        """锁屏状态变化。默认**不显示**通知（隐私），除非 show_on_lock=true。

        注意：契约 §6.4 说锁屏下**连 critical 也不显示**。所以 show_on_lock
        为真时是把"锁屏"这个抑制整体关掉，而不是放行 critical ——
        notify_model 的 locked 分支不看 urgency。
        """
        self._locked = bool(locked)
        if self._locked and self.center:
            self.center.reset()
        self.model.set_locked(self._locked and not self.show_on_lock)
        self._relayout()

    def set_fullscreen(self, fullscreen):
        """全屏状态变化。默认不弹（不打扰），critical 例外（模型内处理）。"""
        self._fullscreen = bool(fullscreen)
        self.model.set_fullscreen(self._fullscreen and not self.show_on_fullscreen)
        self._relayout()
