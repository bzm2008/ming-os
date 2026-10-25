# 职责：顶栏 —— 左侧 Ming 菜单、中间时钟、右侧状态区。
#       本文件只做**骨架**：贴顶、铺满屏宽、高 = 令牌 size-topbar（默认 32px）
#       的 GTK4 窗口 + 三个区 + 一个每秒真走的时钟。
#       不写 root 上的 _NET_* 属性（那是 ming-wm 的独占职责）。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 panel.* 键）
#       docs/design/ming-desktop-ewmh-matrix.md（§1 边界）
#       docs/design/ming-desktop-ipc-summary.md（§3：shell 在 wm 之后启动）
# 状态：M3 第 1 步（顶栏骨架 + 时钟）。dock/桌面/OSD/托盘留给第 2–5 步。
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
# TODO(M3 第 2–5 步)：
#   - dock：独立窗口贴底，_NET_WM_WINDOW_TYPE_DOCK + _NET_WM_STRUT
#   - 桌面层：_NET_WM_WINDOW_TYPE_DESKTOP 窗口（壁纸/图标网格/右键菜单）
#   - 托盘：StatusNotifierItem 宿主（右区现在只是占位）
#   - 工作区/窗口标题：读 _NET_CURRENT_DESKTOP / _NET_ACTIVE_WINDOW（左区占位）
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, GLib, Gtk   # noqa: E402

from . import clock as clock_mod           # noqa: E402
from . import x11 as x11_mod               # noqa: E402

# 无显示器信息时的防御宽度。正常路径一定从 Gdk.Monitor 取到真实屏宽。
_FALLBACK_SCREEN_WIDTH = 1280
# 令牌缺失时的顶栏高度兜底（正常路径取 tokens 的 size-topbar）。
_FALLBACK_TOPBAR_HEIGHT = 32


class TopBar:
    """顶栏窗口。由 app_gtk.py 创建并持有；不自己 run 主循环。"""

    def __init__(self, application, tokens=None, tokens_detail=""):
        self.tokens = tokens
        self.tokens_detail = tokens_detail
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

        # 右：占位状态区（第 5 步接音量/网络/电池/StatusNotifier 托盘）
        right = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        right.add_css_class("ming-topbar-right")
        right.set_valign(Gtk.Align.CENTER)
        self._status_label = Gtk.Label(label="●")
        self._status_label.add_css_class("ming-topbar-status")
        self._status_label.set_tooltip_text("状态区占位（M3 第 5 步接入）")
        right.append(self._status_label)
        box.append(right)

        self.window.set_child(box)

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
