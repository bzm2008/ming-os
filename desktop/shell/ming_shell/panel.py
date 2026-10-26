# 职责：顶栏 —— 左侧 Ming 菜单、中间时钟、右侧状态区（网络 / 音量 / 电池 /
#       关机菜单）。
#       本文件只做**渲染与接线**：贴顶、铺满屏宽、高 = 令牌 size-topbar
#       （默认 32px）的 GTK4 窗口 + 三个区 + 一个每秒真走的时钟 + 状态区。
#       **不做任何判断**（图标语义/文案/颜色令牌/置灰原因全在 status_model.py，
#       数据采集全在 status_collect.py）。
#       不写 root 上的 _NET_* 属性（那是 ming-wm 的独占职责）。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 panel.* 键、
#       §2.2 topbar.right_items、§5 令牌）
#       docs/design/ming-desktop-dbus-api.md（§0.5 token、§2 Session1 五个动作）
#       docs/design/ming-desktop-ewmh-matrix.md（§1 边界）
#       docs/design/ming-desktop-ipc-summary.md（§3：shell 在 wm 之后启动）
# 状态：M3 第 3 步（顶栏状态区 + 关机菜单）。托盘（StatusNotifierItem）与
#       工作区名仍是后续步骤。
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么用「普通顶层窗口」而不是 override-redirect ---
# 任务书要求"必须能被 WM 正确管理"，所以走 Gtk.Window + set_decorated(False)，
# 让 ming-wm 走 manage 路径（受管窗口才能被 focus 策略/工作区/栈序正确对待）。
#
# ⚠ 已知的 WM 侧缺陷（**刻意不在本文件绕过**，见交付说明）：
#   ming-wm 仍会给本窗口建外框（日志 `manage 0x... frame=0x...`，
#   `_NET_FRAME_EXTENTS = 1,1,28,1`）。根因在 WM：
#   ewmh.c 用 XRAW 宏把 MOTIF_WM_HINTS / GTK_FRAME_EXTENTS intern 成了
#   **无下划线**的 "MOTIF_WM_HINTS"/"GTK_FRAME_EXTENTS"，而 GTK 实际设置的是
#   "_MOTIF_WM_HINTS"/"_GTK_FRAME_EXTENTS"（见 ming-wm.h 原子表的 XRAW 段），
#   于是 wm.c:client_is_csd() 的两个判定都读不到 → 误判成 SSD 并加框。
#   客户端本身仍落在 absolute (0,0) 且尺寸正确（实测），所以验收③可过；
#   但这是 WM 的 bug，应由 wm 侧修（把这两个原子改成 XN 或直接带下划线）。
#
# TODO(后续步骤)：
#   - 托盘：StatusNotifierItem 宿主（状态区现在是网络/音量/电池/电源四项）
#   - 工作区/窗口标题：读 _NET_CURRENT_DESKTOP / _NET_ACTIVE_WINDOW（左区占位）
#   - 网络/音量改用 D-Bus 信号推送（现在是最低频轮询，见 status_collect 文件头）
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, GLib, Gtk   # noqa: E402

from . import clock as clock_mod           # noqa: E402
from . import status_collect as collect_mod  # noqa: E402
from . import status_model as status_mod   # noqa: E402
from . import x11 as x11_mod               # noqa: E402
from .app import _log                      # noqa: E402

# 无显示器信息时的防御宽度。正常路径一定从 Gdk.Monitor 取到真实屏宽。
_FALLBACK_SCREEN_WIDTH = 1280
# 令牌缺失时的顶栏高度兜底（正常路径取 tokens 的 size-topbar）。
_FALLBACK_TOPBAR_HEIGHT = 32

# 图标语义（status_model 产出）→ 主题图标名。**只在这里映射**：换图标主题
# 不用改 status_model，也不用在逻辑层引入 GTK。
ICON_NAMES = {
    "net-wired": "network-wired-symbolic",
    "net-wireless-excellent": "network-wireless-signal-excellent-symbolic",
    "net-wireless-good": "network-wireless-signal-good-symbolic",
    "net-wireless-ok": "network-wireless-signal-ok-symbolic",
    "net-wireless-weak": "network-wireless-signal-weak-symbolic",
    "net-wireless-none": "network-wireless-signal-none-symbolic",
    "net-wireless-unknown": "network-wireless-symbolic",
    "net-offline": "network-offline-symbolic",
    "net-unknown": "dialog-question-symbolic",
    "vol-muted": "audio-volume-muted-symbolic",
    "vol-low": "audio-volume-low-symbolic",
    "vol-medium": "audio-volume-medium-symbolic",
    "vol-high": "audio-volume-high-symbolic",
    "vol-unknown": "audio-volume-muted-symbolic",
    "battery-charging": "battery-good-charging-symbolic",
    "battery-critical": "battery-caution-symbolic",
    "battery-low": "battery-low-symbolic",
    "battery-normal": "battery-good-symbolic",
    "battery-full": "battery-full-symbolic",
    "battery-unknown": "battery-missing-symbolic",
}

# 电源菜单的入口图标（"专用按钮"）。
POWER_ICON_NAME = "system-shutdown-symbolic"


class TopBar:
    """顶栏窗口。由 app_gtk.py 创建并持有；不自己 run 主循环。"""

    def __init__(self, application, tokens=None, tokens_detail="",
                 collector=None):
        self.tokens = tokens
        self.tokens_detail = tokens_detail
        # 采集器可注入（单测注入假 fs/假 runner/假 Session1 客户端）。
        self.collector = collector or collect_mod.default_collector()
        self.window = Gtk.ApplicationWindow(application=application)
        self.window.set_decorated(False)
        self.window.add_css_class("ming-topbar")
        # 顶栏不该进任务栏（GTK 映射到 _NET_WM_STATE_SKIP_TASKBAR）。
        # 仍然走 WM 的 manage 路径 —— 不是 override-redirect。
        self.window.set_skip_taskbar_hint(True)
        self.window.set_resizable(False)
        self.window.set_title("Ming 顶栏")

        self._clock_label = None
        self._ampm_label = None
        self._clock_timer = None
        self._last_text = None
        self._moved = False

        # -- 状态区（M3 第 3 步）--------------------------------------
        # 三个槽位：网络 / 音量 / 电池（无电池时隐藏）。
        self._network_button = None
        self._network_image = None
        self._network_label = None
        self._volume_button = None
        self._volume_image = None
        self._volume_label = None
        self._battery_button = None
        self._battery_image = None
        self._battery_label = None
        # 关机菜单：一个 MenuButton（专用按钮）+ Popover 里六项。
        self._status_button = None
        self._popover = None
        self._menu_box = None
        self._confirm_box = None
        self._confirm_label = None
        self._reason_label = None
        self._menu_buttons = {}
        self._pending_item = None
        # 采集节奏（互不相同的三个定时器，见 status_collect 的频率常量）。
        self._status_timers = []
        # 上一次快照：**只在变化时**才碰控件（status_model.changed_slots）。
        self._snapshot = None

        # 顶栏是常驻表面：**不许被关掉**。Gtk.Application 在"最后一个窗口
        # 关闭"时会退出，所以这里必须拦住 close-request，否则一次误触（或
        # WM 发的 WM_DELETE_WINDOW）就会让整个外壳退出、session 判 shell 崩溃。
        # 返回 True = 阻止关闭（GLib 语义）。
        self.window.connect("close-request", self._on_close_request)

        self._build_content()
        self._apply_tokens()
        self._fit_to_screen()

    # -- 内容 ---------------------------------------------------------
    def _on_close_request(self, _window):
        """顶栏不接受关闭：返回 True 阻止销毁（外壳常驻）。"""
        return True

    def _build_content(self):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        box.set_hexpand(True)
        box.set_valign(Gtk.Align.FILL)

        # 左：占位图标按钮（第 2 步接 Ming 菜单 / 应用抽屉）
        left = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        left.add_css_class("ming-topbar-left")
        left.set_valign(Gtk.Align.CENTER)
        self._menu_button = Gtk.Button()
        self._menu_button.add_css_class("ming-topbar-button")
        self._menu_button.set_tooltip_text("Ming 菜单（M3 第 2 步接入）")
        # 图标走主题图标名，不内嵌位图（避免硬编码资源路径）。
        self._menu_button.set_child(
            Gtk.Image.new_from_icon_name("view-app-grid-symbolic"))
        # TODO(M3 第 2 步)：点击 → 应用抽屉（替代 assets/ming-app-drawer.py）。
        left.append(self._menu_button)
        box.append(left)

        # 中：时钟（真走，每秒更新，格式跟随 locale）
        center = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        center.set_hexpand(True)
        center.set_halign(Gtk.Align.CENTER)
        center.set_valign(Gtk.Align.CENTER)
        self._clock_label = Gtk.Label()
        self._clock_label.add_css_class("ming-topbar-clock")
        center.append(self._clock_label)
        self._ampm_label = Gtk.Label()
        self._ampm_label.add_css_class("ming-topbar-clock-ampm")
        center.append(self._ampm_label)
        box.append(center)

        # 右：状态区（M3 第 3 步）—— 网络 / 音量 / 电池 + 关机菜单。
        right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        right.add_css_class("ming-topbar-right")
        right.set_valign(Gtk.Align.CENTER)
        self._network_button, self._network_image, self._network_label = (
            self._build_status_slot(right, "network", "网络状态"))
        self._volume_button, self._volume_image, self._volume_label = (
            self._build_status_slot(right, "volume", "音量"))
        self._battery_button, self._battery_image, self._battery_label = (
            self._build_status_slot(right, "battery", "电池"))
        self._build_power_menu(right)
        box.append(right)

        self.window.set_child(box)

    # -- 状态区：槽位控件 ---------------------------------------------
    def _build_status_slot(self, parent, slot, tooltip):
        """建一个状态槽位：按钮（可点开菜单）> 图标 + 文案。

        为什么槽位是**按钮**：任务书要求"点状态区或专用按钮 → 弹出菜单"。
        用 Button 而不是 Box + GestureClick，是因为 Button 自带键盘可达性
        （Tab 聚焦 + Enter 激活）与 hover 样式，实现一行、无障碍免费。
        """
        button = Gtk.Button()
        button.add_css_class("ming-status-button")
        button.add_css_class("ming-status-%s" % slot)
        button.set_tooltip_text(tooltip)
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        content.set_valign(Gtk.Align.CENTER)
        image = Gtk.Image.new_from_icon_name("dialog-question-symbolic")
        content.append(image)
        label = Gtk.Label()
        label.add_css_class("ming-status-text")
        content.append(label)
        button.set_child(content)
        button.connect("clicked", self._on_status_clicked)
        parent.append(button)
        return button, image, label

    def _build_power_menu(self, parent):
        """建关机菜单：MenuButton + Popover（六项 + 确认页 + 原因行）。

        为什么不用 Gtk.PopoverMenu + Gio.Menu：那需要把动作注册成 app action
        （`app.shutdown` 之类），而本外壳的"动作"其实是 D-Bus 调用；用
        Gtk.Popover + 普通 Button，**置灰与原因都直接落在控件上**
        （set_sensitive(False) + tooltip + 一行可见的原因文字），不需要额外
        的 action 状态同步。任务书要求"不能点了没反应"，可见原因行是关键。
        """
        button = Gtk.MenuButton()
        button.add_css_class("ming-topbar-button")
        button.add_css_class("ming-status-power")
        button.set_tooltip_text("关机、重启、挂起、休眠、注销、锁屏")
        button.set_child(Gtk.Image.new_from_icon_name(POWER_ICON_NAME))
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("ming-power-menu")
        # 原因行：置灰时显示"为什么不能点"（平时隐藏）。
        self._reason_label = Gtk.Label()
        self._reason_label.add_css_class("ming-power-reason")
        self._reason_label.set_visible(False)
        box.append(self._reason_label)
        # 菜单页：六项。
        menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        for key, label, _method, destructive in status_mod.MENU_ACTIONS:
            item_button = Gtk.Button()
            item_button.add_css_class("ming-power-item")
            item_button.add_css_class("ming-power-%s" % key)
            if destructive:
                item_button.add_css_class("ming-power-destructive")
            item_button.set_child(Gtk.Label(label=label))
            item_button.connect(
                "clicked", lambda _b, k=key: self._on_menu_clicked(k))
            self._menu_buttons[key] = item_button
            menu_box.append(item_button)
        box.append(menu_box)
        # 确认页：关机/重启/注销必须先确认（契约 §0.5：必须由 shell 的
        # 确认对话框发起，token 与"用户按了确定"是同一事件）。
        confirm_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        confirm_box.add_css_class("ming-power-confirm")
        self._confirm_label = Gtk.Label()
        confirm_box.append(self._confirm_label)
        cancel = Gtk.Button()
        cancel.add_css_class("ming-power-cancel")
        cancel.set_child(Gtk.Label(label="取消"))
        cancel.connect("clicked", self._on_confirm_cancel)
        confirm_box.append(cancel)
        okay = Gtk.Button()
        okay.add_css_class("ming-power-ok")
        okay.add_css_class("ming-power-destructive")
        okay.set_child(Gtk.Label(label="确定"))
        okay.connect("clicked", self._on_confirm_ok)
        confirm_box.append(okay)
        confirm_box.set_visible(False)
        box.append(confirm_box)
        popover.set_child(box)
        button.set_popover(popover)
        parent.append(button)

        self._status_button = button
        self._popover = popover
        self._menu_box = menu_box
        self._confirm_box = confirm_box
        self._confirm_ok_button = okay

    # -- 状态区：渲染 -------------------------------------------------
    def _on_status_clicked(self, _button):
        """点任一状态槽位 → 打开同一个关机菜单（任务书"点状态区…"）。"""
        return self.open_menu()

    def open_menu(self):
        """打开关机菜单（幂等：已经开着就什么都不做）。"""
        if self._status_button is None:
            return False
        self._show_confirm(None)
        self._status_button.popup()
        return True

    def _show_confirm(self, item):
        """切换 Popover 到"确认页"或"菜单页"。item=None → 回到菜单页。"""
        self._pending_item = item
        if self._menu_box is not None:
            self._menu_box.set_visible(item is None)
        if self._confirm_box is not None:
            self._confirm_box.set_visible(item is not None)
        if item is not None and self._confirm_label is not None:
            self._confirm_label.set_text(
                "确定要%s吗？" % item.label if item.destructive
                else "%s？" % item.label)

    def _on_confirm_cancel(self, _button):
        self._show_confirm(None)
        return True

    def _on_confirm_ok(self, _button):
        item = self._pending_item
        if item is None:
            return False
        self._show_confirm(None)
        return self.dispatch_menu(item.key)

    def _on_menu_clicked(self, key):
        """点菜单项：置灰 → 只显示原因；需确认 → 进确认页；否则直接执行。"""
        item = status_mod.menu_item(self._snapshot.menu
                                    if self._snapshot else (), key)
        if item is None:
            self.show_reason("菜单还没准备好")
            return False
        if not item.enabled:
            # **绝不**"点了没反应"：把原因显示出来。
            self.show_reason(item.reason or "现在不能执行这个动作")
            return False
        if item.needs_confirm:
            self._show_confirm(item)
            return False
        return self.dispatch_menu(key)

    def dispatch_menu(self, key):
        """真正执行一项（路由到 Session1）。返回成功与否。"""
        try:
            ok, detail = self.collector.dispatch(key)
        except Exception as exc:                 # noqa: BLE001 - 外壳不能崩
            ok, detail = False, "执行异常：%s" % exc
        _log("power-menu: %s -> %s（%s）"
             % (key, "ok" if ok else "failed", detail))
        if ok:
            self.show_reason("")
            if self._popover is not None:
                self._popover.popdown()
        else:
            self.show_reason(detail or "执行失败")
        return bool(ok)

    def show_reason(self, text):
        """在菜单顶部显示一行原因（空字符串 = 隐藏）。返回是否显示。"""
        if self._reason_label is None:
            return False
        text = (text or "").strip()
        self._reason_label.set_text(text)
        self._reason_label.set_visible(bool(text))
        return bool(text)

    def _apply_view(self, button, image, label, view):
        """把一个 StatusView 贴到槽位控件上。**颜色只走令牌类名**。"""
        if button is None:
            return False
        if not view.visible:
            button.set_visible(False)
            return False
        button.set_visible(True)
        icon_name = ICON_NAMES.get(view.icon, "dialog-question-symbolic")
        if image is not None:
            image.set_from_icon_name(icon_name)
            image.set_visible(True)
        if label is not None:
            label.set_text(view.text)
            label.set_visible(bool(view.text))
            # 颜色令牌名 → CSS 类名；色值在 tokens.build_stylesheet 里定义。
            label.set_css_classes(["ming-status-text",
                                   "ming-token-%s" % view.color_token])
        tooltip = view.tooltip
        if view.detail and view.detail not in tooltip:
            tooltip = "%s（%s）" % (tooltip, view.detail) if tooltip else view.detail
        button.set_tooltip_text(tooltip)
        return True

    def apply_menu(self, items):
        """按 menu_view 的结果更新六个菜单项的启用/置灰/原因。"""
        for item in items or ():
            button = self._menu_buttons.get(item.key)
            if button is None:
                continue
            button.set_sensitive(bool(item.enabled))
            tip = item.label if item.enabled else "%s（%s）" % (
                item.label, item.reason or "现在不能执行")
            button.set_tooltip_text(tip)
        disabled = [item for item in items or () if not item.enabled]
        if disabled and self._snapshot is not None:
            # 六项全灰时把原因顶到菜单上方（例如 Session1 不可达）。
            # 只有一项灰时不打扰用户：tooltip 已经说清楚了。
            if len(disabled) == len(tuple(items or ())):
                self.show_reason(disabled[0].reason or "现在不能执行任何动作")
            else:
                self.show_reason("")
        return True

    # -- 状态区：采集循环 ---------------------------------------------
    def start_status(self):
        """启动状态采集（幂等）。三个定时器节奏不同，见 status_collect。"""
        if self._status_timers:
            return True
        self.refresh_status(battery=True, session=True)
        self._status_timers.append(GLib.timeout_add(
            collect_mod.NETWORK_POLL_MS, self._on_status_tick))
        self._status_timers.append(GLib.timeout_add(
            collect_mod.BATTERY_POLL_MS, self._on_battery_tick))
        self._status_timers.append(GLib.timeout_add(
            collect_mod.SESSION_POLL_MS, self._on_session_tick))
        return True

    def stop_status(self):
        for source in self._status_timers:
            try:
                GLib.source_remove(source)
            except Exception:                    # noqa: BLE001
                pass
        self._status_timers = []

    def _on_status_tick(self):
        self.refresh_status()
        return True                              # GLib.SOURCE_CONTINUE

    def _on_battery_tick(self):
        self.refresh_status(battery=True)
        return True

    def _on_session_tick(self):
        self.refresh_status(session=True)
        return True

    def refresh_status(self, battery=False, session=False):
        """采一次并**只在变化时**刷新控件。返回变化的槽位名列表。

        任务书要求"状态变化时才发信号（不重复）"：这里用
        status_model.changed_slots 做判定，没变化时**一个控件都不碰**
        （不 set_text、不 add_css_class → 不触发重排/重绘，也不发通知）。
        """
        if session:
            self.collector.probe_session()
            # 契约 §7.2：CanSuspend/CanHibernate 决定"挂起/休眠"是否置灰。
            # 与 Session1 探测同频（10 s），两者都是总线往返。
            try:
                self.collector.probe_power()
            except AttributeError:
                pass                             # 注入的假采集器可以没有这一项
        battery_raw = self.collector.battery() if battery else None
        try:
            snapshot = self.collector.snapshot(battery_raw)
        except Exception as exc:                 # noqa: BLE001 - 采集炸了也不许崩
            _log("status: 采集失败（%s），保持上一次显示" % exc)
            return []
        changed = status_mod.changed_slots(self._snapshot, snapshot)
        self._snapshot = snapshot
        if not changed:
            return []
        if "network" in changed:
            self._apply_view(self._network_button, self._network_image,
                             self._network_label, snapshot.network)
        if "volume" in changed:
            self._apply_view(self._volume_button, self._volume_image,
                             self._volume_label, snapshot.volume)
        if "battery" in changed:
            self._apply_view(self._battery_button, self._battery_image,
                             self._battery_label, snapshot.battery)
        if "menu" in changed:
            self.apply_menu(snapshot.menu)
        return changed

    def status_snapshot(self):
        """当前快照（供验收/排障读取，避免去猜控件状态）。"""
        return self._snapshot

    # -- 令牌 ---------------------------------------------------------
    def _apply_tokens(self):
        """把令牌样式表装到本窗口。tokens 为 None 时用 GTK 默认样式（不崩）。"""
        if self.tokens is None:
            return False
        from .tokens import build_stylesheet
        provider = Gtk.CssProvider()
        try:
            provider.load_from_data(build_stylesheet(self.tokens).encode("utf-8"), -1)
        except Exception:                       # noqa: BLE001 - GTK 抛 GLib.Error
            return False
        display = Gdk.Display.get_default()
        if display is None:
            return False
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        return True

    def topbar_height(self):
        """顶栏高度（来自令牌 size-topbar）。"""
        if self.tokens is None:
            return _FALLBACK_TOPBAR_HEIGHT
        return self.tokens.get_size("size-topbar", _FALLBACK_TOPBAR_HEIGHT)

    # -- 几何 ---------------------------------------------------------
    def _screen_width(self):
        """取主显示器宽度（不是 root 宽：多屏下 root 可能横跨所有屏）。"""
        display = Gdk.Display.get_default()
        if display is None:
            return _FALLBACK_SCREEN_WIDTH
        monitors = display.get_monitors()
        if monitors is None or monitors.get_n_items() == 0:
            return _FALLBACK_SCREEN_WIDTH
        chosen = None
        for index in range(monitors.get_n_items()):
            candidate = monitors.get_item(index)
            if candidate is not None and candidate.is_primary():
                chosen = candidate
                break
        if chosen is None:
            chosen = monitors.get_item(0)
        if chosen is None:
            return _FALLBACK_SCREEN_WIDTH
        width = chosen.get_geometry().width
        return width if width > 0 else _FALLBACK_SCREEN_WIDTH

    def _fit_to_screen(self):
        """铺满屏宽 + 固定高度。返回 (width, height)。"""
        width = self._screen_width()
        height = self.topbar_height()
        self.window.set_default_size(width, height)
        self.window.set_size_request(width, height)
        return width, height

    # -- 时钟 ---------------------------------------------------------
    def start_clock(self):
        """启动每秒时钟（幂等）。"""
        if self._clock_timer is not None:
            return True
        self._refresh_clock()
        self._clock_timer = GLib.timeout_add(clock_mod.TICK_MS, self._on_tick)
        return True

    def stop_clock(self):
        if self._clock_timer is not None:
            GLib.source_remove(self._clock_timer)
            self._clock_timer = None

    def _on_tick(self):
        self._refresh_clock()
        return True                 # GLib.SOURCE_CONTINUE

    def _refresh_clock(self):
        text, changed = clock_mod.tick_text(self._last_text)
        self._last_text = text
        if self._clock_label is not None:
            self._clock_label.set_text(text)
        if self._ampm_label is not None:
            self._ampm_label.set_text(clock_mod.ampm_marker())
        return changed

    def clock_text(self):
        """当前时钟文本（供验收/排障读取，避免去猜控件状态）。"""
        return self._last_text

    # -- 展示 ---------------------------------------------------------
    def present(self):
        self.window.present()
        if self.window.get_realized():
            self._place_at_origin()
        else:
            self.window.connect("realize", lambda _w: self._place_at_origin())

    def _place_at_origin(self):
        """请求把顶栏放到屏幕左上角 (0,0)。

        GTK4 删掉了 Gtk.Window.set_position()，X11 下的正规做法是发
        _NET_MOVERESIZE_WINDOW 给 root（wmctrl / xdotool 用的也是这个）。
        ming-wm 实现了该方法（见 wm.c 的 MING_ATOM_NET_MOVERESIZE_WINDOW 分支）。
        任何一步失败都只是"依赖 WM 默认放置"，不影响窗口存在。
        """
        if self._moved:
            return False
        surface = self.window.get_surface()
        if surface is None:
            return False
        try:
            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11
        except (ValueError, ImportError):
            return False
        if not isinstance(surface, GdkX11.X11Surface):
            return False
        try:
            xid = GdkX11.X11Surface.get_xid(surface)
        except Exception:                       # noqa: BLE001
            return False
        if not xid:
            return False
        # 只请求位置；宽高由 set_size_request 定死，不交给 WM 覆盖。
        self._moved = x11_mod.send_moveresize(xid, 0, 0)
        return self._moved
