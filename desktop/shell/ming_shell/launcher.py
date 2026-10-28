# 职责：应用启动器的 **GTK 呈现层** —— 全屏遮罩窗口、搜索框、应用网格、
#       键盘处理（Esc/Enter/方向键/Home/End）、点击外部关闭、启动应用、刷新。
#       **本文件不做任何策略判断**：过滤/去重/排序/搜索/选中项/去抖全部在
#       launcher_model.py（纯逻辑、零 gi，macOS 上可单测）。这里只把模型结果
#       画出来，并把用户动作翻译成模型调用。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §1.1（第 116 行）语义："全屏遮罩 + 搜索框 + 应用网格"，键盘焦点交给
#              搜索框；（第 124 行）动画 ≤180 ms、关怀模式 ≤120 ms、动画期间
#              接受输入；（第 125 行）打开时不清空搜索词但选中项回第一项；
#              （第 126 行）`_NET_ACTIVE_WINDOW` **不变**；（第 127 行）首帧 ≤300 ms
#         §1.2（第 139-140 行）焦点还给之前的窗口；"点击启动项后自动关闭"时
#              关闭必须在应用窗口 map **之后**执行
#         §1.7（第 218 行）ESC / 点击外部 / 启动应用 也触发 LauncherVisibleChanged
#       docs/design/ming-desktop-ipc-summary.md §5.2（第 176-188 行）：
#              建/显示遮罩窗口（override_redirect）→ 抓键盘 → 本地搜索 → 回车启动
#       docs/design/ming-desktop-config-schema.md
#              §5.2 color-overlay-scrim（遮罩）§5.6 shadow-xl（启动器）
#              §5.8 z-launcher=300、§5.5 size-control-height（搜索框高度）
# 状态：M3 第 4 步（启动器呈现层）。策略层见 launcher_model.py。
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么是 override-redirect（与 dock 同理，但理由不同）---
# 契约 §1.1 第 126 行 + EWMH 2.4（matrix 第 140/149 行）硬要求：启动器打开时
# `_NET_ACTIVE_WINDOW` **不变**。受管窗口一旦被 map，ming-wm 会按 focus_new_windows
# 策略给它焦点并改写 _NET_ACTIVE_WINDOW —— 那就违约了。ipc-summary §5.2 第 181-182
# 行给的方案正是"override_redirect + 自己抓键盘（XGrabKeyboard，失败则依赖 WM 转发）"。
# 所以顺序与 dock.py 完全一致：realize → set_override_redirect → present，
# 因为 X11 只在 **map 时**读这个位。
# 退化路径：set_override_redirect 失败（无 Xlib / 非 X11）时仍然显示，只是变成
# 受管无边框窗口 —— 契约 §1.1 的降级列允许"作为普通窗口显示，ESC 关闭依赖 SHELL
# 自身 grab"。这里如实记一行日志，不假装成功。
#
# --- 为什么没有 plank 那样的动效 ---
# 用户明确要求简洁。契约 §1.1 第 124 行只要求"显示动画 ≤180 ms"是**上限**，
# 不是"必须有动画"。本实现**不做**动画（0 ms 满足 ≤180 ms），也不做
# hover 放大/淡入淡出：老机器上这些是卡顿源。唯一的时间行为是 GLib.idle_add
# 把"启动后关闭"推迟到下一轮主循环（契约 §1.2 第 140 行的顺序要求）。
#
# --- 颜色与尺寸 ---
# 全部走 tokens（零字面色值）：颜色用 tokens.color()，尺寸用 tokens.get_size()。
# build_stylesheet() 里没有任何 #RRGGBB / rgb() 字面值 —— 测试会断言这一点。
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, GLib, Gtk     # noqa: E402

from . import launcher_model as model        # noqa: E402
from .tokens import load_css            # noqa: E402

# 令牌缺失时的兜底（**不是设计值**，只是"没有令牌也不至于崩"）。
# 与 dock.py 的 _FALLBACK_TOKEN 同一性质。
_FALLBACK_TOKEN = {
    "space-2": 8,
    "space-3": 12,
    "space-4": 16,
    "space-6": 24,
    "radius-lg": 10,
    "radius-md": 8,
    "font-size-body": 14,
    "font-size-subtitle": 16,
    "font-size-caption": 11,
    "size-control-height": 32,
    "size-dock-item": 48,
    "border-width": 1,
}

# GDK 键值（X11 keysym 固定值，不是设计值）。
KEY_ESCAPE = 65307
KEY_RETURN = 65293
KEY_KP_ENTER = 65421
KEY_UP = 65362
KEY_DOWN = 65364
KEY_HOME = 65360
KEY_END = 65361

# 应用网格每项图标像素（取自令牌 size-icon-xl，兜底 48）。
_ICON_FALLBACK = 48


def _log(message):
    """诊断日志。走 stderr（session 会把子进程 stderr 收进会话日志）。"""
    import sys
    sys.stderr.write("ming-shell[launcher]: %s\n" % message)
    sys.stderr.flush()


def build_stylesheet(tokens):
    """启动器的样式表 —— **零字面色值**（所有颜色都是令牌引用）。

    与 dock.build_stylesheet 同款做法：
      · 颜色 → tokens.color(name)（>=4.16 是 var(--ming-*)，4.14 是 @--ming-color-*）
      · 尺寸 → tokens.get_size(name) 以 Python 值注入
      · 阴影 → tokens.get_raw("shadow-xl")（契约 §5.6：启动器用 shadow-xl）
    ⚠ 刻意没有 transition/animation（见文件头"为什么没有动效"）。
    """
    if tokens is None:
        return ""
    scrim = tokens.color("color-overlay-scrim")
    surface = tokens.color("color-surface")
    surface_elevated = tokens.color("color-surface-elevated")
    border = tokens.color("color-border")
    text = tokens.color("color-text")
    muted = tokens.color("color-text-muted")
    accent = tokens.color("color-accent")
    accent_soft = tokens.color("color-accent-soft")
    focus = tokens.color("color-focus")
    shadow = tokens.get_raw("shadow-xl", "none")

    radius_lg = tokens.get_size("radius-lg", _FALLBACK_TOKEN["radius-lg"])
    radius_md = tokens.get_size("radius-md", _FALLBACK_TOKEN["radius-md"])
    space_2 = tokens.get_size("space-2", _FALLBACK_TOKEN["space-2"])
    space_3 = tokens.get_size("space-3", _FALLBACK_TOKEN["space-3"])
    space_4 = tokens.get_size("space-4", _FALLBACK_TOKEN["space-4"])
    space_6 = tokens.get_size("space-6", _FALLBACK_TOKEN["space-6"])
    control_h = tokens.get_size("size-control-height",
                                _FALLBACK_TOKEN["size-control-height"])
    font_body = tokens.get_size("font-size-body",
                                _FALLBACK_TOKEN["font-size-body"])
    font_subtitle = tokens.get_size("font-size-subtitle",
                                    _FALLBACK_TOKEN["font-size-subtitle"])
    font_caption = tokens.get_size("font-size-caption",
                                   _FALLBACK_TOKEN["font-size-caption"])
    border_w = tokens.get_size("border-width", _FALLBACK_TOKEN["border-width"])

    return """
/* ming-shell launcher（M3 第 4 步）。**所有颜色都是令牌引用**。
 * ⚠ 刻意没有 transition/animation：用户要求简洁、老机器上动效卡（见文件头）。 */
window.ming-launcher {
  background-color: transparent;
}
/* 全屏遮罩（契约 §5.2 color-overlay-scrim：遮罩/启动器/对话框底） */
.ming-launcher-scrim {
  background-color: %(scrim)s;
}
/* 中间的启动器面板（契约 §5.6：启动器用 shadow-xl） */
.ming-launcher-panel {
  background-color: %(surface_elevated)s;
  border: %(border_w)dpx solid %(border)s;
  border-radius: %(radius_lg)dpx;
  box-shadow: %(shadow)s;
  padding: %(space_6)dpx;
}
.ming-launcher-search {
  background-color: %(surface)s;
  border: %(border_w)dpx solid %(border)s;
  border-radius: %(radius_md)dpx;
  color: %(text)s;
  font-size: %(font_subtitle)dpx;
  min-height: %(control_h)dpx;
  padding: 0 %(space_3)dpx;
}
.ming-launcher-search:focus-within {
  border-color: %(focus)s;
}
.ming-launcher-empty {
  color: %(muted)s;
  font-size: %(font_body)dpx;
  padding: %(space_4)dpx;
}
/* 应用网格里的一项 */
button.ming-launcher-item {
  background: none;
  background-image: none;
  border: none;
  box-shadow: none;
  border-radius: %(radius_md)dpx;
  padding: %(space_2)dpx;
  min-width: 0;
  min-height: 0;
}
button.ming-launcher-item:hover {
  background-color: %(accent_soft)s;
}
/* 选中项：用强调色柔和底 + 描边（键盘导航的可见反馈，契约无障碍要求） */
button.ming-launcher-item.ming-launcher-item-selected {
  background-color: %(accent_soft)s;
  box-shadow: inset 0 0 0 %(border_w)dpx %(accent)s;
}
.ming-launcher-item-label {
  color: %(text)s;
  font-size: %(font_caption)dpx;
}
.ming-launcher-item-generic {
  color: %(muted)s;
  font-size: %(font_caption)dpx;
}
""" % {
        "scrim": scrim,
        "surface": surface,
        "surface_elevated": surface_elevated,
        "border": border,
        "border_w": border_w,
        "text": text,
        "muted": muted,
        "accent": accent,
        "accent_soft": accent_soft,
        "focus": focus,
        "shadow": shadow,
        "radius_lg": radius_lg,
        "radius_md": radius_md,
        "space_2": space_2,
        "space_3": space_3,
        "space_4": space_4,
        "space_6": space_6,
        "control_h": control_h,
        "font_body": font_body,
        "font_subtitle": font_subtitle,
        "font_caption": font_caption,
    }


class Launcher:
    """启动器窗口。由 app_gtk.py 创建并持有；不自己 run 主循环。

    参数：
      application  —— Gtk.Application（用于 Gtk.ApplicationWindow 语义/生命周期）
      tokens       —— tokens.Tokens（颜色与尺寸的唯一来源）
      entries_provider —— 可注入的"扫 .desktop"函数（返回 DesktopEntry 列表）。
                      默认 launcher_model.scan_entries。单测注入假数据，
                      这样呈现层不需要真实文件系统。
      launcher     —— 可注入的"启动应用"函数（argv -> bool）。默认 dock.launch_argv
                      （Gio.AppInfo 优先，subprocess 兜底 —— 与 dock 完全同一套）。
      on_visibility_changed —— 可见性**实际**变化时的回调（bool）。app_gtk 用它
                      更新 ShellState 并让 shell_service 发 LauncherVisibleChanged
                      （契约 §1.7 第 218 行：ESC/点击外部/启动应用 也要发信号）。
      clock        —— 可注入的毫秒时钟（去抖用）。默认 GLib.get_monotonic_time//1000。
    """

    def __init__(self, application=None, tokens=None, tokens_detail="",
                 entries_provider=None, launcher=None,
                 on_visibility_changed=None, clock=None):
        self.application = application
        self.tokens = tokens
        self.tokens_detail = tokens_detail
        self._entries_provider = entries_provider
        self._launcher = launcher
        self._on_visibility_changed = on_visibility_changed
        self._clock = clock

        # 可见性状态机（契约 §1.1/§1.2/§1.3 + 500 ms 去抖）在纯逻辑层。
        self.visibility = model.LauncherVisibility()

        # 搜索词**跨开关保留**（§1.1 第 125 行），所以存在对象上而不是每次重建。
        self._query = ""
        self._apps = []
        self._selected = -1
        self._rows = []
        self._entries = []
        self._override_redirect = False
        self._built = False
        self._warned_no_x = False

        self.window = None
        self.search_entry = None
        self.flow = None
        self.panel = None
        self.scrim = None
        self.empty_label = None

    # -- 令牌 ---------------------------------------------------------
    def _token(self, name):
        fallback = _FALLBACK_TOKEN.get(name, 0)
        if self.tokens is None:
            return fallback
        return self.tokens.get_size(name, fallback)

    def _apply_tokens(self):
        """把启动器样式表装到 display。tokens 为 None 时用 GTK 默认样式（不崩）。

        **热切换要能重复调**：尺寸令牌是字面数字烘焙进 CSS 的，颜色才走变量。
        重装走 `tokens.attach_window_css()` —— 先装载成功再摘旧的。
        """
        if self.tokens is None:
            return False
        from . import tokens as tokens_mod
        css = build_stylesheet(self.tokens)
        if not css:
            _log("warning: 启动器样式表为空，保留旧样式")
            return False
        ok, _detail = tokens_mod.attach_window_css(
            "launcher", Gtk, Gdk, Gtk.CssProvider(), css)
        return ok

    def rebuild_for_tokens(self, tokens):
        """换令牌并重装样式表（热切换入口）。启动器是隐藏时也在的，重装不闪。"""
        self.tokens = tokens
        try:
            return self._apply_tokens()
        except Exception as exc:             # noqa: BLE001
            _log("launcher: 重装样式表失败 %s: %s（旧样式保留）"
                 % (type(exc).__name__, exc))
            return False

    # -- 构建 ---------------------------------------------------------
    def build(self):
        """建窗口与控件。返回 True 表示 UI **真的建成了**。

        ⚠ 这个返回值就是 ShellState.launcher_available 的取值来源（"运行时
        真实探测"，不是硬编码 true）：建不出窗口 → False → 三个方法回
        NotSupported，而不是"说成功了但屏幕上什么都没有"。
        任何异常都吃掉并返回 False（外壳不能因为启动器建不出来而崩）。
        """
        if self._built:
            return True
        try:
            self._build_window()
            self._build_content()
            self._apply_tokens()
            self._built = True
            return True
        except Exception as exc:             # noqa: BLE001 - 外壳不能因此崩
            _log("启动器构建失败：%s" % exc)
            self.window = None
            self._built = False
            return False

    def _build_window(self):
        """建遮罩窗口。用 Gtk.Window 而不是 ApplicationWindow：启动器不是
        用户窗口，不该参与"最后一个窗口关闭即退出"的计数（与 dock 同理）。"""
        self.window = Gtk.Window()
        self.window.set_decorated(False)
        self.window.add_css_class("ming-launcher")
        self.window.set_title("Ming 应用启动器")
        # 全屏遮罩（契约 §1.1 第 116 行）。用 fullscreen 让 GTK 铺满当前显示器。
        self.window.fullscreen()
        # 启动器打开时 _NET_ACTIVE_WINDOW 不变 → 不抢任务栏/分页器。
        # GTK4 删除了 set_skip_taskbar_hint / set_skip_pager_hint()（GTK3-only）。本栈里也不需要：老 Xfce 的任务栏/翻页器
        # 已被 ming-wm + dock 取代，而 dock 就是本系统的任务栏 —— 跳过自己没有意义。
        # 真要设，等价物是 x11 的 _NET_WM_STATE_SKIP_TASKBAR（见 x11.py 的 write_cardinal_array）。
        # pass
        # 默认隐藏：只有 ShowLauncher 才 map（契约 §1.1）。
        self.window.set_visible(False)
        self.window.connect("close-request", self._on_close_request)

    def _build_content(self):
        """遮罩 + 面板 + 搜索框 + 应用网格。

        点击遮罩关闭（契约 §1.7 第 218 行"点击外部"），点击面板不关闭。
        """
        # 遮罩：最外层，铺满整屏。
        self.scrim = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.scrim.add_css_class("ming-launcher-scrim")
        self.scrim.set_hexpand(True)
        self.scrim.set_vexpand(True)

        # 面板：居中，装搜索框与网格。
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                             spacing=self._token("space_4"))
        self.panel.add_css_class("ming-launcher-panel")
        self.panel.set_halign(Gtk.Align.CENTER)
        self.panel.set_valign(Gtk.Align.CENTER)
        self.panel.set_hexpand(False)

        # 搜索框（契约 §1.1：键盘焦点交给启动器的搜索框）。
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.add_css_class("ming-launcher-search")
        # GTK 4.4 的 Gtk.SearchEntry **不再继承 Gtk.Entry**（实测父类是 Widget），
        # 所以没有 set_placeholder_text() —— 那个 API 是 GTK 4.8 才加回 SearchEntry 的。
        # Debian trixie 的 GTK 4.18 有；阿里云验证机的 4.4.1 没有。用 hasattr 兼容两边，
        # 退化成 tooltip（信息不丢，只是显示位置不同）。
        if hasattr(self.search_entry, "set_placeholder_text"):
            self.search_entry.set_placeholder_text("搜索应用")
        else:
            self.search_entry.set_tooltip_text("搜索应用")
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.panel.append(self.search_entry)

        # 应用网格（契约 §1.1 "应用网格"）。
        self.flow = Gtk.FlowBox()
        self.flow.add_css_class("ming-launcher-flow")
        self.flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.flow.set_max_children_per_line(8)
        self.flow.set_row_spacing(self._token("space_2"))
        self.flow.set_column_spacing(self._token("space_2"))
        self.panel.append(self.flow)

        # 空结果提示（契约 §1.1 的降级原则：不给用户空白界面）。
        self.empty_label = Gtk.Label(label="没有找到匹配的应用")
        self.empty_label.add_css_class("ming-launcher-empty")
        self.panel.append(self.empty_label)

        self.scrim.append(self.panel)
        self.window.set_child(self.scrim)

        # 键盘：Esc/Enter/方向键/Home/End（契约 §1.1/§1.2/§1.7）。
        controller = Gtk.EventControllerKey()
        controller.connect("key-pressed", self._on_key_pressed)
        self.window.add_controller(controller)

        # 点击遮罩关闭（面板上的点击不冒泡到这里 —— 用 GestureClick 命中判定）。
        click = Gtk.GestureClick()
        click.connect("pressed", self._on_scrim_pressed)
        self.scrim.add_controller(click)

    # -- 应用列表 -----------------------------------------------------
    def _provider(self):
        if self._entries_provider is not None:
            return self._entries_provider
        return model.scan_entries

    def refresh_apps(self):
        """**重新扫描** .desktop 并重建应用列表。返回 apps 列表。

        契约 §1.1 没有明文要求"每次打开都重扫"，但用户装了新应用必须能看见 ——
        只在启动时扫一次就是"新装的应用永远不出现"。所以 present() 每次都调它。
        扫描失败不致命：保留上一次的列表（比清空好：至少还能启动已知应用）。
        """
        try:
            self._entries = list(self._provider()())
        except Exception as exc:             # noqa: BLE001 - 扫描失败不能崩外壳
            _log("warning: 扫描 .desktop 失败，沿用上次列表：%s" % exc)
        self._apps = model.build_apps(self._entries, query=self._query)
        return self._apps

    @property
    def apps(self):
        """当前应用列表（排障/测试读它，不靠猜控件状态）。"""
        return self._apps

    @property
    def query(self):
        return self._query

    @property
    def selected_index(self):
        return self._selected

    @property
    def selected_app(self):
        return model.selected_app(self._apps, self._selected)

    # -- 渲染 ---------------------------------------------------------
    def _clear_flow(self):
        child = self.flow.get_first_child()
        while child is not None:
            self.flow.remove(child)
            child = self.flow.get_first_child()
        self._rows = []

    def _render(self):
        """按 self._apps 重建网格。选中项回第一项（§1.1 第 125 行）。"""
        self._clear_flow()
        for index, app in enumerate(self._apps):
            row = self._build_row(app, index)
            self._rows.append(row)
            # GTK4 的 Gtk.FlowBox **没有 append()**（实测 4.4.1，父类是 Widget 不是 Box）：
            # 它是 FlowBoxChild 容器，只有 insert(child, position)。-1 = 追加到末尾。
            self.flow.insert(row, -1)
        has_apps = bool(self._apps)
        self.flow.set_visible(has_apps)
        self.empty_label.set_visible(not has_apps)
        # §1.1 第 125 行："打开时选中项回到第一项"；搜索变化后同样回第一项。
        self._selected = model.default_selection_after_show(len(self._apps))
        self._highlight()

    def _build_row(self, app, index):
        """一个应用项：图标 + 名字（+ GenericName 作副标题）。

        用 Gtk.Button 而不是自定义控件：键盘/无障碍/hover 都是现成的，
        而且契约要求的"选中项"只是一个 CSS 类（不做动效）。
        """
        button = Gtk.Button()
        button.add_css_class("ming-launcher-item")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                      spacing=self._token("space_2"))
        image = Gtk.Image.new_from_icon_name(app.icon)
        image.set_pixel_size(self._token("size-dock-item") or _ICON_FALLBACK)
        box.append(image)
        label = Gtk.Label(label=app.name)
        label.add_css_class("ming-launcher-item-label")
        box.append(label)
        if app.generic_name:
            generic = Gtk.Label(label=app.generic_name)
            generic.add_css_class("ming-launcher-item-generic")
            box.append(generic)
        button.set_child(box)
        button.connect("clicked", self._on_row_clicked, index)
        return button

    def _highlight(self):
        """把选中项标记出来（只切 CSS 类，不做动画 —— 见文件头）。"""
        for index, row in enumerate(self._rows):
            selected = (index == self._selected)
            current = row.has_css_class("ming-launcher-item-selected") \
                if hasattr(row, "has_css_class") else None
            if selected and not current:
                row.add_css_class("ming-launcher-item-selected")
            elif not selected and current:
                row.remove_css_class("ming-launcher-item-selected")

    def _sync_selection(self):
        """选中项变化后刷新高亮（模型算下标，呈现层只画）。"""
        self._selected = model.clamp_selection(self._selected, len(self._apps))
        self._highlight()

    # -- 可见性（契约 §1.1/§1.2/§1.3）----------------------------------
    def show(self, notify=True):
        """显示启动器。返回 True 表示**实际发生变化**（→ 要发信号）。

        顺序：先重扫（用户可能刚装了应用）→ 渲染 → map → 聚焦搜索框。
        §1.1 第 125 行：**不清空**搜索词（保留上下文），选中项回第一项。

        `notify=False`：**方法路径**（ShowLauncher 经 apply_show_launcher 进来）。
        此时信号由 shell_service.invoke() 统一发 —— 契约 §1.7 要求"仅在状态
        实际变化时发"，两处都发就是**发两次**（客户端会看到 true,true）。
        ESC / 点击外部 / 启动应用 走默认 notify=True（它们不经 D-Bus 方法，
        契约 §1.7 第 218 行明确把这三条列为触发源）。
        """
        if not self._built:
            _log("show: UI 未建成，拒绝假装显示")
            return False
        changed = self.visibility.show()
        if not changed:
            # 幂等 I-0：已显示时不做任何事（不重置搜索词、不改选中项、不重播动画）。
            return False
        self.refresh_apps()
        self._render()
        self._present_window()
        self._focus_search()
        if notify:
            self._notify_visibility(True)
        return True

    def hide(self, notify=True):
        """隐藏启动器。返回 True 表示实际变化（→ 要发信号）。

        `notify=False` 同上：方法路径（HideLauncher）的信号由 service 发。

        契约 §1.2 第 139 行：焦点还给之前的窗口。GTK 侧的"还焦点"由
        unmap + ming-wm 的焦点策略完成（我们**不**改 _NET_ACTIVE_WINDOW，
        见 §1.1 第 126 行）；这里只负责 unmap。
        """
        if not self._built:
            return False
        changed = self.visibility.hide()
        if not changed:
            return False                      # §1.2 幂等 I-0
        self._unpresent_window()
        if notify:
            self._notify_visibility(False)
        return True

    def toggle(self, notify=True, debounce=True):
        """§1.3：可见则隐藏，否则显示。**含 500 ms 去抖**（契约第 150 行）。

        去抖在 launcher_model.LauncherVisibility 里（纯逻辑、可单测）。
        被去抖吃掉时返回 False（状态没变 → 不发信号）。

        `debounce=False`：**方法路径**（ToggleLauncher 经 apply_toggle_launcher）。
        去抖由决策层（shell_model.decide_toggle_launcher）负责，因为那里才能
        返回"ok 但不生效"（被去抖不是错误，不该让 wm 收到 Failed）。
        呈现层若再判一次，去抖时返回 False → shell_service 会降级成 Failed，
        与契约 §1.3 的"重复调用只生效一次"（成功语义）矛盾。
        所以每条路径**只有一个**去抖权威：D-Bus 方法 → 决策层；
        键盘/本地调用 → 呈现层。
        """
        if not self._built:
            return False
        now = self._now_ms()
        if not debounce:
            # 决策层已判过去抖：这里只翻转状态，不重复判定。
            # ⚠ changed 必须恒为 True（toggle 一定会改变可见性）；把它写成
            # `changed = not self.visibility.visible` 是错的 —— 那会把"翻转到
            # 隐藏"当成"没变化"，于是 apply_toggle_launcher 返回 False →
            # shell_service 降级成 Failed，而契约 §1.3 的语义是成功。
            self.visibility.visible = not self.visibility.visible
            self.visibility.last_toggle_ms = now
            changed = True
            debounced = False
        else:
            changed, debounced = self.visibility.toggle(now)
        if debounced:
            _log("toggle: %d ms 内重复调用，忽略（契约 §1.3 去抖）"
                 % model.TOGGLE_DEBOUNCE_MS)
            return False
        if not changed:
            return False
        if self.visibility.visible:
            self.refresh_apps()
            self._render()
            self._present_window()
            self._focus_search()
        else:
            self._unpresent_window()
        if notify:
            self._notify_visibility(self.visibility.visible)
        return True

    def _notify_visibility(self, visible):
        """把可见性变化通知给外部（非方法路径的唯一出口）。"""
        if self._on_visibility_changed is None:
            return False
        self._on_visibility_changed(visible)
        return True

    @property
    def visible(self):
        return bool(self.visibility.visible)

    @property
    def override_redirect(self):
        return self._override_redirect

    def _now_ms(self):
        if self._clock is not None:
            return int(self._clock())
        try:
            return int(GLib.get_monotonic_time() // 1000)
        except Exception:                    # noqa: BLE001
            return 0

    def _present_window(self):
        """realize → 设 OR → map → 聚焦。顺序不能变（X11 只在 map 时读 OR）。"""
        if self.window is None:
            return False
        try:
            self.window.realize()
            self._set_override_redirect()
            self.window.set_visible(True)
            self.window.present()
            return True
        except Exception as exc:             # noqa: BLE001
            _log("warning: 显示启动器失败：%s" % exc)
            return False

    def _unpresent_window(self):
        if self.window is None:
            return False
        try:
            self.window.set_visible(False)
            return True
        except Exception as exc:             # noqa: BLE001
            _log("warning: 隐藏启动器失败：%s" % exc)
            return False

    def _set_override_redirect(self):
        """把窗口设成 override-redirect（契约 §1.1 第 126 行 + ipc-summary §5.2）。

        失败不致命：契约 §1.1 的降级列允许"作为普通窗口显示"。
        延迟 import x11（macOS 上 import 本身没问题，但保持与 dock 一致的
        "只在真要 X 的时候碰 Xlib"）。
        """
        from . import x11 as x11_mod
        xid = self._lookup_xid()
        if not xid:
            if not self._warned_no_x:
                _log("warning: 拿不到 X11 xid；启动器退化为受管无边框窗口"
                     "（契约 §1.1 降级列允许）")
                self._warned_no_x = True
            return False
        try:
            ok = bool(x11_mod.set_override_redirect(xid))
        except Exception as exc:             # noqa: BLE001
            _log("warning: set_override_redirect 失败：%s" % exc)
            ok = False
        self._override_redirect = ok
        if not ok:
            _log("warning: override-redirect 失败（xid=%d），退化为受管窗口；"
                 "ESC 关闭依赖 SHELL 自身 grab（契约 §1.1 降级列）" % xid)
        return ok

    def _lookup_xid(self):
        """从 GTK 的表面拿 X11 xid（拿不到返回 0）。"""
        try:
            surface = self.window.get_surface()
            if surface is None:
                return 0
            return int(surface.get_xid())
        except Exception:                    # noqa: BLE001 - 非 X11 后端没有 xid
            return 0

    def _focus_search(self):
        """§1.1 第 116 行：把键盘焦点交给搜索框。失败不致命。"""
        if self.search_entry is None:
            return False
        try:
            self.search_entry.grab_focus()
            return True
        except Exception as exc:             # noqa: BLE001
            _log("warning: 聚焦搜索框失败：%s" % exc)
            return False

    # -- 用户动作 -----------------------------------------------------
    def _on_close_request(self, _window):
        """启动器可以被关（Esc/点击外部）：这里改成走 hide()，保证信号一致。

        返回 True 阻止 GTK 直接销毁窗口（我们要保留它下次复用）。
        """
        self.hide()
        return True

    def _on_scrim_pressed(self, gesture, n_press, x, y):
        """点击遮罩关闭（契约 §1.7 第 218 行"点击外部"）。

        命中判定交给模型：点在面板之外才算"外部"。面板内的点击由子控件处理，
        不在这里关（否则点搜索框就把启动器关掉了）。
        """
        if not self.visible:
            return False
        if self._point_inside_panel(x, y):
            return False
        self.hide()
        return True

    def _point_inside_panel(self, x, y):
        """(x, y) 是否落在面板矩形内。拿不到几何时**按"在里面"处理** ——
        宁可让用户再点一次，也不要在几何未知时误关（误关更烦人）。"""
        try:
            ok, rect = self.panel.compute_bounds(self.scrim)
            if not ok or rect is None:
                return True
            return (rect.get_x() <= x <= rect.get_x() + rect.get_width()
                    and rect.get_y() <= y <= rect.get_y() + rect.get_height())
        except Exception:                    # noqa: BLE001
            return True

    def _on_search_changed(self, entry):
        """搜索框内容变化 → 重新过滤 + 选中项回第一项。"""
        try:
            text = entry.get_text()
        except Exception:                    # noqa: BLE001
            text = ""
        self._query = text or ""
        self._apps = model.filter_apps(self._apps, self._query)
        self._render()

    def _on_key_pressed(self, controller, keyval, keycode, state):
        """键盘：Esc 关闭、Enter 启动、方向键/Home/End 移动（契约 §1.1/§1.2）。

        返回 True 表示事件已处理（不再传给其他控件）。
        注意：方向键在搜索框里也要**被启动器接管**（否则会被 SearchEntry 拿去
        移动光标，网格选中项不动 —— 用户会觉得方向键坏了）。
        """
        if not self.visible:
            return False
        if keyval == KEY_ESCAPE:
            if model.escape_should_close(self.visible):
                self.hide()
                return True
            return False
        if keyval in (KEY_RETURN, KEY_KP_ENTER):
            self.activate_selected()
            return True
        if keyval == KEY_UP:
            self._move(-1)
            return True
        if keyval == KEY_DOWN:
            self._move(1)
            return True
        if keyval == KEY_HOME:
            self._select(model.selection_home(len(self._apps)))
            return True
        if keyval == KEY_END:
            self._select(model.selection_end(len(self._apps)))
            return True
        return False

    def _move(self, delta):
        """方向键移动。网格是**多列**的，所以上下按列数跳（模型只算下标）。

        列数取 FlowBox 的 max_children_per_line（与渲染一致）。取不到就按 1 跳。
        """
        step = delta
        if abs(delta) == 1:
            step = delta * self._columns()
        self._select(model.move_selection(self._selected, len(self._apps), step))

    def _columns(self):
        try:
            return max(1, int(self.flow.get_max_children_per_line()))
        except Exception:                    # noqa: BLE001
            return 1

    def _select(self, index):
        self._selected = model.clamp_selection(index, len(self._apps))
        self._highlight()

    def _on_row_clicked(self, _button, index):
        """点某一项 → 选中它并启动（单击即启动，与"点应用图标"的预期一致）。"""
        self._select(index)
        self.activate_selected()

    def activate_selected(self):
        """启动当前选中项，并在**应用 map 之后**关闭启动器。

        契约 §1.2 第 140 行 / ipc-summary §5.2 第 185 行：关闭必须在应用窗口
        map **之后**，否则焦点会闪回桌面。做法：先启动，再用 GLib.idle_add
        把 hide() 推到下一轮主循环（此时应用已经 map）。
        返回 True 表示启动请求已发出。
        """
        app = self.selected_app
        if not model.should_close_after_launch(app):
            _log("activate_selected: 没有可启动的选中项，不动作")
            return False
        launcher = self._launcher
        if launcher is None:
            from .dock import launch_argv as launcher
        try:
            ok = bool(launcher(app.exec_argv))
        except Exception as exc:             # noqa: BLE001 - 启动失败不能崩外壳
            _log("启动 %r 失败：%s" % (app.exec_argv, exc))
            ok = False
        if not ok:
            # 启动失败**不关闭**（关掉会变成"点了没反应且菜单消失"，最坏观感）。
            return False
        try:
            GLib.idle_add(self._hide_after_launch)
        except Exception:                    # noqa: BLE001 - 没有主循环时直接关
            self._hide_after_launch()
        return True

    def _hide_after_launch(self):
        """idle 回调：应用已 map，现在关启动器（契约 §1.2 第 140 行的顺序）。"""
        self.hide()
        return False                         # GLib.SOURCE_REMOVE

    # -- 生命周期 -----------------------------------------------------
    def stop(self):
        """退出路径：不抛异常。窗口由 GTK 一起销毁。"""
        try:
            if self.window is not None:
                self.window.set_visible(False)
        except Exception:                    # noqa: BLE001
            pass
        return True
