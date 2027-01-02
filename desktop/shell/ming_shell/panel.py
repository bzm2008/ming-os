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
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, GLib, Gtk   # noqa: E402

from . import clock as clock_mod           # noqa: E402
from . import status_collect as collect_mod  # noqa: E402
from . import status_model as status_mod   # noqa: E402
from . import topbar_model as topbar_mod
   # noqa: E402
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
                 collector=None, settings=None):
        self.tokens = tokens
        self.tokens_detail = tokens_detail
        # 顶栏布局来源（契约 `topbar.*`）。可注入以便单测；None = 读真实文件。
        # **只读一次**：顶栏是常驻表面，设置变更由 shell 重启或后续
        # reload_settings() 触发 —— 每秒重读 settings.json 是浪费。
        if settings is None:
            from .oobe_launch import read_settings
            settings = read_settings()
        self.settings = settings if isinstance(settings, dict) else {}
        self.layout = topbar_mod.resolve_layout(self.settings)
        # 采集器可注入（单测注入假 fs/假 runner/假 Session1 客户端）。
        self.collector = collector or collect_mod.default_collector()
        self.window = Gtk.ApplicationWindow(application=application)
        self.window.set_decorated(False)
        self.window.add_css_class("ming-topbar")
        # 顶栏不该进任务栏（GTK 映射到 _NET_WM_STATE_SKIP_TASKBAR）。
        # 仍然走 WM 的 manage 路径 —— 不是 override-redirect。
        # GTK4 删除了 Gtk.Window.set_skip_taskbar_hint()（GTK3-only）。本栈里也不需要：老 Xfce 的任务栏/翻页器
        # 已被 ming-wm + dock 取代，而 dock 就是本系统的任务栏 —— 跳过自己没有意义。
        # 真要设，等价物是 x11 的 _NET_WM_STATE_SKIP_TASKBAR（见 x11.py 的 write_cardinal_array）。
        # pass
        self.window.set_resizable(False)
        self.window.set_title("Ming 顶栏")

        self._clock_label = None
        self._ampm_label = None
        self._date_label = None
        self._workspace_label = None
        self._workspace_text = topbar_mod.workspace_text(None)
        # 工作区名表（`_NET_DESKTOP_NAMES`）。只在首次成功时读一次，
        # 之后缓存 —— 它只在 WM 改工作区数时才变，没必要每秒读。
        self._desktop_names = None
        self._status_center_button = None
        self._user_button = None
        self._clock_timer = None
        self._last_text = None
        self._moved = False
        # 契约 `:374`/`:375` 的状态。`_content` 在 _build_content 里被赋值，
        # 这里先置 None 是为了 _apply_autohide 在任何调用顺序下都不炸。
        self._content = None
        self._autohide_on = False
        self._autohide_band = topbar_mod.AUTOHIDE_BAND_DEFAULT
        self._autohide_hidden = False
        # 顶栏自己的 X11 window id。在 `_place_at_origin` 里拿到后缓存 ——
        # `_apply_strut` / `_clear_strut` 需要它，而 autohide 的 motion 回调里
        # 拿不到 surface（那里只有坐标）。
        self._xid = None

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
        self._power_busy = False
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
        # 契约 `:375` 的 transparent 与 `:374` 的 autohide —— 两者都必须在
        # 内容建好之后才能应用（一个改 CSS class，一个改窗口尺寸 + 藏内容）。
        self._apply_transparency()
        self._setup_autohide()

    # -- 内容 ---------------------------------------------------------
    def _on_close_request(self, _window):
        """顶栏不接受关闭：返回 True 阻止销毁（外壳常驻）。"""
        return True

    def _build_content(self):
        """按契约 `topbar.left_items` / `center_items` / `right_items` 建三段。

        **顺序与内容全由 `topbar_model.resolve_layout()` 决定** —— 本方法只做
        "组件名 → 控件"的映射，不再硬编码"左菜单中时钟右状态"。

        三段恒存在（即使 center 为空）：center 带 `hexpand`，负责把 left 顶到
        最左、right 顶到最右。删掉空段会让左区漂到中间。
        """
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        box.set_hexpand(True)
        box.set_valign(Gtk.Align.FILL)
        # 收起时要把它整块藏掉 —— 只缩窗口高度会让 24–56px 的内容被压成 2px
        # 的一条彩线（比不显示更难看）。留引用是为了 _apply_autohide 能切。
        self._content = box

        left = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        left.add_css_class("ming-topbar-left")
        left.set_valign(Gtk.Align.CENTER)
        box.append(left)

        center = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        center.set_hexpand(True)
        center.set_halign(Gtk.Align.CENTER)
        center.set_valign(Gtk.Align.CENTER)
        box.append(center)

        right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        right.add_css_class("ming-topbar-right")
        right.set_valign(Gtk.Align.CENTER)
        box.append(right)

        for zone, container in (("left", left),
                                ("center", center),
                                ("right", right)):
            for name in self.layout.get(zone, ()):
                self._build_item(name, container)

        # 关机菜单按钮**不属于** `*_items` —— 契约 `:388` 的冻结组件名里没有
        # `power`，而契约 §2.5 的六个会话动作必须可达。所以它恒在右区末尾：
        # 这是"布局可配"与"动作恒可达"的折中，已在交付说明里写明。
        self._build_power_menu(right)

        self.window.set_child(box)

    # -- 组件名 → 控件 -------------------------------------------------
    def _build_item(self, name, parent):
        """把一个组件名渲染进 `parent`。

        未知名字直接跳过 —— `topbar_model.normalize_items` 已过滤过一遍，
        这里是第二道防线（防止将来有人绕过 model 直接调本方法）。
        """
        builder = {
            "launcher": self._build_launcher,
            "workspace-name": self._build_workspace_name,
            "clock": self._build_clock,
            "network": self._build_network,
            "volume": self._build_volume,
            "battery": self._build_battery,
            "status": self._build_status_center,
            "user": self._build_user,
            "spacer": self._build_spacer,
            "separator": self._build_separator,
        }.get(name)
        if builder is None:
            _log("topbar: no builder for %r (ignored)" % (name,))
            return
        builder(parent)

    def _build_launcher(self, parent):
        """Ming 菜单 / 应用抽屉入口。"""
        self._menu_button = Gtk.Button()
        self._menu_button.add_css_class("ming-topbar-button")
        self._menu_button.set_tooltip_text("Ming 菜单（M3 第 2 步接入）")
        # 图标走主题图标名，不内嵌位图（避免硬编码资源路径）。
        self._menu_button.set_child(
            Gtk.Image.new_from_icon_name("view-app-grid-symbolic"))
        # TODO(M3 第 2 步)：点击 → 应用抽屉（替代 assets/ming-app-drawer.py）。
        parent.append(self._menu_button)

    def _build_workspace_name(self, parent):
        """当前工作区名（契约 `:387` 默认左区的第二项）。

        **M7 已接真值**：每秒随时钟读一次 `_NET_CURRENT_DESKTOP`（root 上的
        CARDINAL），变了才更新 —— 没变就不碰 label，避免每秒重排。
        `_NET_DESKTOP_NAMES` 读不到时退到「工作区 N」（见 topbar_model.workspace_text）。
        """
        # M7：不再写死「工作区 1」—— 真值读 `_NET_CURRENT_DESKTOP`。
        # 初值用 workspace_text(None)：读不到时也显示「工作区 1」，
        # 顶栏左区**永远**不能是空的（突然少一块最吓人）。
        self._workspace_label = Gtk.Label(
            label=topbar_mod.workspace_text(None))
        self._workspace_label.add_css_class("ming-topbar-workspace")
        self._workspace_label.set_tooltip_text(
            "当前工作区（工作区名与切换在后续步骤接入）")
        parent.append(self._workspace_label)

    def _build_clock(self, parent):
        """时钟（真走，每秒更新；格式由 `topbar.clock_format` 决定）。"""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        box.set_valign(Gtk.Align.CENTER)
        self._clock_label = Gtk.Label()
        self._clock_label.add_css_class("ming-topbar-clock")
        box.append(self._clock_label)
        self._ampm_label = Gtk.Label()
        self._ampm_label.add_css_class("ming-topbar-clock-ampm")
        box.append(self._ampm_label)
        self._date_label = Gtk.Label()
        self._date_label.add_css_class("ming-topbar-date")
        box.append(self._date_label)
        parent.append(box)

    def _build_network(self, parent):
        self._network_button, self._network_image, self._network_label = (
            self._build_status_slot(parent, "network", "网络状态"))

    def _build_volume(self, parent):
        self._volume_button, self._volume_image, self._volume_label = (
            self._build_status_slot(parent, "volume", "音量"))

    def _build_battery(self, parent):
        self._battery_button, self._battery_image, self._battery_label = (
            self._build_status_slot(parent, "battery", "电池"))

    def _build_status_center(self, parent):
        """状态中心入口（契约 `:384`，通知数角标）。

        M3 阶段是占位按钮：通知计数由 `notify_model` 提供，但它的宿主
        （通知气泡）在后续步骤接入。**先给用户一个能点的东西，而不是
        "配置里看着有、界面上没有"。**
        """
        button = Gtk.Button()
        button.add_css_class("ming-topbar-button")
        button.add_css_class("ming-status-center")
        button.set_tooltip_text("状态中心（通知数角标在后续步骤接入）")
        button.set_child(
            Gtk.Image.new_from_icon_name("dialog-information-symbolic"))
        button.connect("clicked", self._on_status_clicked)
        parent.append(button)
        self._status_center_button = button

    def _build_user(self, parent):
        """账户入口（契约 `:388` 冻结名里有，M3 阶段占位）。"""
        button = Gtk.Button()
        button.add_css_class("ming-topbar-button")
        button.set_tooltip_text("账户（在后续步骤接入）")
        button.set_child(
            Gtk.Image.new_from_icon_name("avatar-default-symbolic"))
        parent.append(button)
        self._user_button = button

    def _build_spacer(self, parent):
        """弹性空白（契约 `:388`）—— 把后面的项推到另一端。"""
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        parent.append(spacer)

    def _build_separator(self, parent):
        """竖向分隔线（契约 `:388`）。"""
        line = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        line.add_css_class("ming-topbar-separator")
        line.set_margin_top(4)
        line.set_margin_bottom(4)
        parent.append(line)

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
        # GTK4 的 Gtk.MenuButton 没有 set_child()（实测 4.4.1）——
        # 它继承 Gtk.Widget，不是 Gtk.Button。图标走 set_icon_name()。
        button.set_icon_name(POWER_ICON_NAME)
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
        if self._power_busy:
            return False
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
        if self._power_busy:
            return False
        if (key in ("reboot", "shutdown") and
                isinstance(getattr(self.collector, "session", None), collect_mod.NativeSessionClient)):
            # 只把原生 socket 请求移出 GTK 线程。发出后不重试，所有界面更新回主线程。
            self._set_power_busy(True)
            self.show_reason("正在等待系统确认，请稍候…")
            try:
                threading.Thread(target=self._send_power, args=(key,), daemon=True).start()
            except RuntimeError:
                self._power_finished(key, False, "无法提交请求。")
            return False  # 仅收到成功回执后才关闭面板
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

    def _set_power_busy(self, busy):
        self._power_busy = busy
        self._menu_box.set_sensitive(not busy)

    def _send_power(self, key):
        try:
            ok, detail = self.collector.dispatch(key)
        except Exception:                       # 异常可能发生在请求发出后
            ok, detail = False, "操作结果未知，请先检查系统状态，避免重复操作。"
        GLib.idle_add(self._power_finished, key, ok, detail)

    def _power_finished(self, key, ok, detail):
        _log("power-menu: %s -> %s" % (key, "ok" if ok else "failed"))
        if getattr(self, "stopped", False):
            return False
        self._set_power_busy(False)
        self.show_reason("" if ok else detail or "执行失败")
        if ok and self._popover is not None:
            self._popover.popdown()
        return False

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
        if disabled and self._snapshot is not None and not self._power_busy:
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
        if not self._power_busy:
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
        """把令牌样式表装到本窗口。tokens 为 None 时用 GTK 默认样式（不崩）。

        **热切换要能重复调**：`build_stylesheet()` 把尺寸令牌（font-size /
        padding / radius / size-topbar）以**字面数字**注入 CSS —— 颜色走
        CSS 变量能跟着全局 provider 换，**尺寸不能**。所以顶栏自己这份必须在
        换令牌时重装。

        重装走 `tokens.attach_window_css()`：它**先装载成功再摘旧的**，
        所以换失败时旧样式还在（不会突然变成无样式）。
        """
        if self.tokens is None:
            return False
        from . import tokens as tokens_mod
        provider = Gtk.CssProvider()
        ok, _detail = tokens_mod.attach_window_css(
            "topbar", Gtk, Gdk, provider,
            tokens_mod.build_stylesheet(self.tokens))
        return ok

    def rebuild_for_tokens(self, tokens):
        """换令牌并重排（热切换入口）。

        顺序：先换 tokens → 重装样式表 → 按新 `size-topbar` 重新 re-fit。
        **不销毁窗口**（会闪、会丢状态），只改尺寸请求并发 strut。
        失败时保留旧值 —— 换个主题失败不该让顶栏消失。
        """
        self.tokens = tokens
        applied = False
        try:
            applied = self._apply_tokens()
        except Exception as exc:                    # noqa: BLE001
            _log("topbar: 重装样式表失败 %s: %s（旧样式保留）"
                 % (type(exc).__name__, exc))
        # 高度可能变了（size-topbar）—— 重算并刷新 strut。
        try:
            self._fit_to_screen()
            self._apply_strut()
        except Exception as exc:                    # noqa: BLE001
            _log("topbar: 重排失败 %s: %s（保持旧尺寸）"
                 % (type(exc).__name__, exc))
        return applied

    def topbar_height(self):
        """顶栏高度。

        优先级：**`topbar.height`（契约 `:373`，用户可改，钳制 24–56）**
        → 令牌 `size-topbar` → 兜底 32。

        为什么设置优先于令牌：令牌是**主题产物**（跟随关怀倍率与预设），
        而 `topbar.height` 是用户的显式选择 —— 契约 `:373` 标注它是
        "px，未乘关怀倍率"，说明它就是要绕过令牌倍率的。用户在设置里
        拖到 48 却被令牌压回 32 属于"改了不生效"。
        """
        configured = topbar_mod.topbar_height(self.settings)
        if self.settings.get("topbar", {}).get("height") is not None:
            return configured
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
        # GTK4 移除了 Gdk.Monitor.is_primary()（实测 4.4.1 不存在）——
        # 改成 Gdk.Display.get_primary_monitor()。原来遍历 monitors 找
        # is_primary() 的那条路在 GTK4 下会直接 AttributeError。
        chosen = display.get_primary_monitor()
        if chosen is None:
            chosen = monitors.get_item(0)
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

    # -- 契约 `:375` transparent --------------------------------------
    #: 不透明顶栏的 CSS class（规则在 `tokens.py`，用 `color-surface`）。
    OPAQUE_CLASS = "ming-topbar-opaque"

    def _apply_transparency(self):
        """`topbar.transparent`（契约 `:375`，默认 `true`）。

        **为什么用 CSS class 而不是 `set_opacity()`**：`set_opacity` 会把
        **子控件一起**变透明（连文字和图标），那是"整体淡化"，不是"背景透明"。
        契约要的是背景半透明、前景照旧 —— 只有换背景色能做到。

        **为什么 class 而不是重装样式表**：顶栏是常驻表面，改透明不该触发
        整个 CssProvider 重载（会闪一下）。一个 class 的增删是局部的。
        """
        transparent = topbar_mod.topbar_transparent(self.settings)
        if transparent:
            if self.window.has_css_class(self.OPAQUE_CLASS):
                self.window.remove_css_class(self.OPAQUE_CLASS)
        else:
            self.window.add_css_class(self.OPAQUE_CLASS)
        return transparent

    # -- 契约 `:374` autohide -----------------------------------------
    def _setup_autohide(self):
        """`topbar.autohide`（契约 `:374`，默认 `false`）。

        **机制**：收起时把窗口高度压到 `autohide_band` 像素（一条"唤出条"），
        并把内容藏起来；指针进入这条带 → 展开；指针往下离开 → 收起。

        **为什么必须留一条带**：完全隐藏（高度 0）后指针进不到窗口里，
        motion 事件永远不会来 —— 顶栏就再也唤不回来了。这是这套机制的
        前提条件，不是"顺手留的余量"。

        **为什么不用 `hide()`**：`hide()` 会让窗口 unmap，WM 随之撤掉
        它记录的窗口几何，再 `show()` 时还会有 map 动画、重新走一遍 manage /
        focus 策略。改尺寸不 unmap，窗口身份与栈序都不变。

        **strut 的处理**：窗口高度变化必须同步 `_NET_WM_STRUT_PARTIAL`，
        否则收起后工作区仍按 32px 缩进，屏幕顶上留一条抓不到的空白。
        顺序照契约 §1.5：**先清 strut → 让 ming-wm 重算 → 再改尺寸**。
        见 `_apply_strut` / `_clear_strut`。
        """
        self._autohide_on = topbar_mod.topbar_autohide(self.settings)
        if not self._autohide_on:
            # autohide 关闭：什么都不装，顶栏恒显。
            return False
        self._autohide_band = topbar_mod.autohide_band()
        self._autohide_hidden = False
        controller = Gtk.EventControllerMotion()
        controller.connect("motion", self._on_topbar_motion)
        controller.connect("leave", self._on_topbar_leave)
        self.window.add_controller(controller)
        return True

    def _on_topbar_motion(self, _controller, _x, y):
        """指针在顶栏上移动 → 按 `should_autohide` 决定展开/收起。"""
        hidden = topbar_mod.should_autohide(
            self.settings, y, self.topbar_height(), self._autohide_band)
        return self._apply_autohide(hidden)

    def _on_topbar_leave(self, _controller):
        """指针离开顶栏 → 收起（`should_autohide` 的 pointer_y=None 分支）。"""
        hidden = topbar_mod.should_autohide(
            self.settings, None, self.topbar_height(), self._autohide_band)
        return self._apply_autohide(hidden)

    def _apply_autohide(self, hidden):
        """把"收起/展开"落到窗口尺寸与内容可见性。幂等。

        返回**是否发生了变化** —— 幂等很重要：motion 每秒能来几十次，
        每次都 `set_size_request` 会触发无谓的 realloc 与重绘。
        """
        hidden = bool(hidden)
        if getattr(self, "_autohide_hidden", False) == hidden:
            return False
        self._autohide_hidden = hidden
        width = self._screen_width()
        # 契约 §1.5 的顺序：**先清 strut → 等 ming-wm 重算 → 再改窗口**。
        # 先 clear 再 set_size_request，WM 收到 PropertyNotify 时窗口还是旧尺寸，
        # 算出的 workarea 与随后到来的 ConfigureNotify 一致；反过来会有一帧
        # "工作区按新尺寸、strut 按旧值"的错位。
        self._clear_strut()
        if hidden:
            self.window.set_size_request(width, self._autohide_band)
            if self._content is not None:
                self._content.set_visible(False)
        else:
            self.window.set_size_request(width, self.topbar_height())
            if self._content is not None:
                self._content.set_visible(True)
        # 展开后重新发布真实厚度（收起时保持全 0：那 2px 带不该占工作区）。
        if not hidden:
            self._apply_strut()
        return True

    # -- 契约 §1.4 / §1.5：_NET_WM_STRUT_PARTIAL ----------------------
    def _apply_strut(self):
        """写 `_NET_WM_STRUT_PARTIAL`，让 `ming-wm` 把顶栏高度从工作区里扣掉。

        **为什么必须发**：顶栏是受管窗口、占 32px，但不发布 strut 时 WM 算不出
        "这块边被占了" —— `_NET_WORKAREA` 仍是全屏，最大化窗口会盖住顶栏
        （PM 早先实测 `_NET_WORKAREA = 0,0,1280,0` 就是这个现象）。
        WM 的**读**侧早先已修（`4dc0f84`），本方法是**写**侧，此前从未实现。

        收起（autohide hidden）时写全 0：2px 的唤出条不该占工作区，
        否则屏幕上会有一条抓不到东西的空白。

        任何一步失败只记日志，不抛 —— 写不上 strut 的后果是"窗口可能被盖住"，
        远好过外壳崩掉。
        """
        xid = getattr(self, "_xid", None)
        if not xid:
            # 还没 realize / 拿不到 xid：这里不是错误，present 之后再走一次。
            return False
        values = topbar_mod.strut_values_top(
            self.settings, self._screen_width(),
            collapsed=bool(getattr(self, "_autohide_hidden", False)))
        ok = x11_mod.write_cardinal_array(
            xid, topbar_mod.STRUT_ATOM, values)
        if not ok:
            _log("topbar: _NET_WM_STRUT_PARTIAL 写入失败（窗口可能被最大化窗口盖住）")
        return ok

    def _clear_strut(self):
        """把 `_NET_WM_STRUT_PARTIAL` 清零（契约 §1.5 隐藏顺序的第一步）。

        与同文件的 `_apply_strut` 分开，是因为**顺序有语义**：
        必须先清 strut 再改窗口尺寸，否则中间会有一帧工作区与 strut 错位。
        """
        xid = getattr(self, "_xid", None)
        if not xid:
            return True                 # 没有 xid ⇒ 没有可清的属性 ⇒ 已满足
        return x11_mod.write_cardinal_array(
            xid, topbar_mod.STRUT_ATOM, [0] * topbar_mod.STRUT_LENGTH)

    # -- 时钟 ---------------------------------------------------------
    def start_clock(self):
        """启动每秒时钟（幂等）。"""
        if self._clock_timer is not None:
            return True
        self._refresh_clock()
        self._refresh_workspace()
        self._clock_timer = GLib.timeout_add(clock_mod.TICK_MS, self._on_tick)
        return True

    def stop_clock(self):
        if self._clock_timer is not None:
            GLib.source_remove(self._clock_timer)
            self._clock_timer = None

    def _on_tick(self):
        self._refresh_clock()
        self._refresh_workspace()
        return True                 # GLib.SOURCE_CONTINUE

    def _refresh_workspace(self):
        """读 `_NET_CURRENT_DESKTOP` 并更新工作区标签。**变了才更新。**

        为什么挂在时钟的每秒 tick 上而不是订阅 PropertyNotify：
          · PropertyNotify 要装 GdkX11 事件过滤器，与 GTK4 主循环抢事件源，
            是本项目已经踩过的那类"看起来订阅了实际收不到"的坑；
          · 一次 `read_root_cardinal` 就是打开连接 → 读一个 32 位属性 → 关连接，
            开销与时钟本来就在做的 strftime 同一量级；
          · 不更新时**完全不碰 label**，所以没有每秒重排。
        """
        if self._workspace_label is None:
            return False
        if self._desktop_names is None:
            names, _ndetail = x11_mod.read_root_utf8_list("_NET_DESKTOP_NAMES")
            if names:
                self._desktop_names = names
        value, _detail = x11_mod.read_root_cardinal("_NET_CURRENT_DESKTOP")
        text = topbar_mod.workspace_text(value, self._desktop_names)
        if text == self._workspace_text:
            return False
        self._workspace_text = text
        self._workspace_label.set_label(text)
        return True

    def _refresh_clock(self):
        """按 `topbar.clock_format` / `show_date` 刷新时钟。

        **为什么不再调 `clock_mod.tick_text()`**：那个函数走 `%X`（跟随
        locale），而契约 `:379` 给了显式枚举 `12h|24h|custom`。用户在设置里
        选 24h 却被 locale 覆盖成 12h 是明显的 bug。格式判定全部交给
        `topbar_model.clock_text()`（纯逻辑，38 条单测覆盖）。
        """
        now = time.localtime()
        text, date = topbar_mod.clock_text(now, self.settings)
        changed = text != self._last_text
        self._last_text = text
        if self._clock_label is not None:
            self._clock_label.set_text(text)
            # show_clock=false 时整块不渲染（契约 `:378`）
            self._clock_label.set_visible(bool(text))
        if self._ampm_label is not None:
            marker = topbar_mod.ampm_marker(now, self.settings)
            self._ampm_label.set_text(marker)
            self._ampm_label.set_visible(bool(marker))
        if self._date_label is not None:
            self._date_label.set_text(date)
            self._date_label.set_visible(bool(date))
        return changed

    def clock_text(self):
        """当前时钟文本（供验收/排障读取，避免去猜控件状态）。"""
        return self._last_text

    # -- 展示 ---------------------------------------------------------
    def present(self):
        # 契约 `:371`：`topbar.enabled == false` → 整条不显示。
        # **不是销毁**：销毁会让 Gtk.Application 在"最后一个窗口关闭"时退出，
        # 整个外壳跟着死。只 present 之外的分支返回，窗口保持未映射。
        if not topbar_mod.topbar_visible(self.settings):
            _log("topbar: disabled by topbar.enabled=false")
            return False
        self.window.present()
        if self.window.get_realized():
            self._place_at_origin()
        else:
            self.window.connect("realize", lambda _w: self._place_at_origin())
        return True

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
        # 缓存 xid：autohide 的 motion 回调里拿不到 surface，但必须能改 strut。
        self._xid = xid
        # 只请求位置；宽高由 set_size_request 定死，不交给 WM 覆盖。
        #
        # 契约 `:372`：`topbar.position` ∈ {top, bottom}。`bottom` 时 y 取
        # 「屏高 − 栏高」。**dock 的联动（契约要求 bottom 时 dock 改 left/right
        # 并提示用户）本步未做** —— 那是 dock 侧的职责，见交付说明。
        y = 0
        if topbar_mod.topbar_position(self.settings) == "bottom":
            _width, screen_h = self._screen_size()
            y = max(0, screen_h - self.topbar_height())
        self._moved = x11_mod.send_moveresize(xid, 0, y)
        if self._moved:
            # ⚠ **必须读回校验**：`_NET_MOVERESIZE_WINDOW` 只是"请求"，
            # WM 可以拒绝或延后。不校验的话 `_moved=True` 只代表"消息发出去了"，
            # 而调用方会把它当成"已经到位" —— 这正是 dock 侧踩过的静默失败
            # （PM 在真 ming-wm 会话里实测到 place() 返回 True 但窗口没动）。
            #
            # 注意：顶栏是**受管窗口**，`get_geometry()` 返回的是**相对 frame**
            # 的坐标（通常是 (0,0) 或边框偏移），不能直接与屏幕坐标 (0, y) 比。
            # 所以这里只校验"能读回几何"（证明窗口还活着且可查询），
            # 真正的到位证据是调用方（验收脚本）用 `xwininfo` 读绝对坐标。
            got = x11_mod.get_geometry(xid)
            if got is None:
                _log("topbar: moveresize 已发出但读不回几何，无法确认位置")
        else:
            _log("topbar: moveresize 失败，退回 WM 默认放置")
        # 位置定了就发 strut。**顺序**：先 moveresize 再写属性 ——
        # 反过来 WM 会按"新 strut + 旧几何"算一次 workarea，再被 ConfigureNotify
        # 纠正，用户能看到工作区跳一下。
        self._apply_strut()
        return self._moved

    def _screen_size(self):
        """返回 `(宽, 高)`。取不到高度时用兜底 800（不当成 0，否则底栏贴顶）。"""
        display = Gdk.Display.get_default()
        if display is not None:
            monitors = display.get_monitors()
            if monitors is not None and monitors.get_n_items() > 0:
                geometry = monitors.get_item(0).get_geometry()
                if geometry.width > 0 and geometry.height > 0:
                    return geometry.width, geometry.height
        return self._screen_width(), 800
