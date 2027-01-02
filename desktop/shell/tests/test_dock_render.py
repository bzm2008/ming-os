# 职责：dock 呈现层（ming_shell/dock.py）的**静态自检** —— 用假 gi 模块 import
#       dock.py，验证"接线对不对"：OR 窗口创建顺序、图标缺失占位、角标渲染、
#       decide_click 的四路分发落到 x11 的哪个函数、PropertyNotify 订阅。
#       **不需要真 GTK、不需要 X server、不需要 Linux**（macOS 上直接跑）。
# 契约：docs/design/ming-desktop-config-schema.md §1.4 dock.* / §5 令牌（零字面色值）
#       docs/design/ming-desktop-ewmh-matrix.md §2.2/§2.4/§5.3
# 状态：M3 第 2 步（dock 呈现层）。策略层由 test_dock.py 覆盖（245 条）。
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_dock_render.py' -v
#
# ⚠ 这不是 GUI 验收，而是把"调用序列"的回归钉死：
#   · 有人把 set_override_redirect 挪到 present() 之后 → OR 会失效（X11 只在
#     map 时读该位），这里会红。
#   · 有人把 ACTION_ACTIVATE 接到启动逻辑、或把 ACTION_NONE 也去发激活 →
#     这里会红。
#   · 有人把颜色写成字面色值 → 这里也会红（build_stylesheet 的断言）。
# 真窗口/真点击/真 hover/真自动隐藏/真 PropertyNotify 刷新必须在真 X + GTK 上验
# （见交付说明的"未验证"清单）。
import os
import sys
import types
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)


# ---------------------------------------------------------------------------
# 假 gi：只提供 dock.py 实际 import 到的东西，全部记录调用
# ---------------------------------------------------------------------------
class _FakeTokens:
    """最小令牌视图：颜色返回 var() 引用，尺寸返回 int（与 tokens.Tokens 同形）。"""

    def __init__(self, sizes=None, raws=None, uses_vars=True):
        self.sizes = sizes or {}
        self.raws = raws or {}
        self.uses_vars = uses_vars

    def color(self, name):
        if self.uses_vars:
            return "var(--ming-%s)" % name
        return "@--ming-%s" % name

    def get_size(self, name, fallback=None):
        if name in self.sizes:
            return self.sizes[name]
        return fallback if fallback is not None else 0

    def get_raw(self, name, fallback=None):
        return self.raws.get(name, fallback)


def _install_fake_gi(calls):
    """把假 gi 塞进 sys.modules，返回 (saved, widget_registry)。

    所有 GTK 控件的每个方法调用都记进 `calls`（(名字, 参数)），控件自己记进
    `widgets`，这样测试可以断言"建了几个按钮/几个 Label"。
    """
    widgets = []

    class Rec:
        """通用控件替身：任何属性调用都记录并返回一个 Rec。"""

        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs
            self.children = []
            self.css_classes = []
            self.tooltip = None
            widgets.append(self)

        def __getattr__(self, name):
            if name.startswith("_"):
                raise AttributeError(name)

            def method(*args, **kwargs):
                calls.append((name, args))
                return None
            return method

        # 需要真实返回值/真实状态的少数几个
        def add_css_class(self, name):
            self.css_classes.append(name)
            calls.append(("add_css_class", (name,)))

        def set_tooltip_text(self, text):
            self.tooltip = text
            calls.append(("set_tooltip_text", (text,)))

        def append(self, child):
            self.children.append(child)
            calls.append(("append", (child,)))

        def add_overlay(self, child):
            self.children.append(child)
            calls.append(("add_overlay", (child,)))

        def set_child(self, child):
            self.child = child
            calls.append(("set_child", (child,)))

        def get_first_child(self):
            return self.children[0] if self.children else None

        def remove(self, child):
            if child in self.children:
                self.children.remove(child)
            calls.append(("remove", (child,)))

        def connect(self, signal, handler=None, *args):
            calls.append(("connect", (signal,)))
            return 1

        def get_surface(self):
            return None

        def realize(self):
            calls.append(("realize", ()))

        def present(self):
            calls.append(("present", ()))

    class Label(Rec):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.text = kwargs.get("label")
            calls.append(("Label", (self.text,)))

        def set_text(self, text):
            self.text = text
            calls.append(("set_text", (text,)))

    class Image(Rec):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.icon_name = None
            self.icon_file = None
            self.pixel_size = None
            calls.append(("Image", ()))

        @classmethod
        def new_from_icon_name(cls, name):
            image = cls()
            image.icon_name = name
            calls.append(("new_from_icon_name", (name,)))
            return image

        @classmethod
        def new_from_file(cls, path):
            image = cls()
            image.icon_file = path
            calls.append(("new_from_file", (path,)))
            return image

        def set_pixel_size(self, size):
            self.pixel_size = size
            calls.append(("set_pixel_size", (size,)))

    class CssProvider(Rec):
        def load_from_data(self, data, length):
            self.css = data
            calls.append(("load_from_data", (len(data),)))

    class StyleContext:
        @staticmethod
        def add_provider_for_display(display, provider, priority):
            calls.append(("add_provider_for_display", (priority,)))

    class Monitor:
        def is_primary(self):
            return True

        def get_geometry(self):
            return types.SimpleNamespace(x=0, y=0, width=1920, height=1080)

    class MonitorList:
        def get_n_items(self):
            return 1

        def get_item(self, index):
            return Monitor()

    class Display:
        @staticmethod
        def get_default():
            return Display()

        def get_monitors(self):
            return MonitorList()

        def get_primary_monitor(self):
            # GTK4 移除了 Gdk.Monitor.is_primary()（实测 4.4.1 不存在），
            # 生产代码改用 Gdk.Display.get_primary_monitor()。
            monitors = self.get_monitors()
            for i in range(monitors.get_n_items()):
                m = monitors.get_item(i)
                if getattr(m, "is_primary", lambda: False)():
                    return m
            return monitors.get_item(0) if monitors.get_n_items() else None

    class Menu(Rec):
        """Gio.Menu 替身：append 接受 (标签, 动作) 两个参数。"""

        def append(self, label, action):
            calls.append(("menu_append", (label, action)))

    class AppInfo:
        @staticmethod
        def create_from_commandline(commandline, name, flags):
            calls.append(("create_from_commandline", (commandline,)))
            return AppInfo()

        def launch(self, files, context):
            calls.append(("appinfo_launch", ()))

    class Window(Rec):
        pass

    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda *a: calls.append(("require_version", a))
    repo = types.ModuleType("gi.repository")
    class _Gesture(Rec):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)

    class _Popover(Rec):
        @staticmethod
        def new_from_model(model):
            calls.append(("popover_from_model", ()))
            return _Popover()

    repo.Gtk = types.SimpleNamespace(
        Window=Window, Box=Rec, Button=Rec, Label=Label, Image=Image,
        Overlay=Rec, CssProvider=CssProvider, StyleContext=StyleContext,
        PopoverMenu=_Popover, DragSource=Rec, DropTarget=Rec,
        GestureClick=_Gesture,
        Orientation=types.SimpleNamespace(HORIZONTAL=0, VERTICAL=1),
        Align=types.SimpleNamespace(FILL=0, CENTER=1, START=2, END=3),
        STYLE_PROVIDER_PRIORITY_APPLICATION=600,
    )
    repo.Gdk = types.SimpleNamespace(
        Display=Display,
        BUTTON_SECONDARY=3,
        DragAction=types.SimpleNamespace(MOVE=1),
        Rectangle=Rec,
        ContentProvider=types.SimpleNamespace(
            new_for_value=lambda v: ("content", v)),
    )
    repo.GLib = types.SimpleNamespace(
        PRIORITY_DEFAULT=0,
        IOCondition=types.SimpleNamespace(IN=1, HUP=2),
        SOURCE_CONTINUE=True, SOURCE_REMOVE=False,
        io_add_watch=lambda *a: 1,
        idle_add=lambda cb: 1,
        source_remove=lambda s: None,
    )
    repo.Gio = types.SimpleNamespace(
        AppInfo=AppInfo,
        AppInfoCreateFlags=types.SimpleNamespace(NONE=0),
        Menu=Menu,
    )
    fake_gi.repository = repo

    saved = {}
    for name in ("gi", "gi.repository", "ming_shell.dock"):
        saved[name] = sys.modules.pop(name, None)
    sys.modules["gi"] = fake_gi
    sys.modules["gi.repository"] = repo
    return saved, widgets


def _restore(saved):
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


class _FakeLib:
    """假 Xlib：记录调用，XGetWindowProperty 按预设表返回。"""

    def __init__(self, properties=None, event_queue=None):
        self.properties = properties or {}
        self.event_queue = list(event_queue or [])
        self.calls = []
        self._next_event = None

    # -- 原型设置时被读的属性 -----------------------------------------
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        # x11.py 的 _load_xlib() 会给这些函数设 restype/argtypes，
        # 也就是读/写函数对象的属性 —— 用一个可读写的占位值兜住。
        return None

    # -- 真实行为 -----------------------------------------------------
    def XOpenDisplay(self, name):
        self.calls.append(("XOpenDisplay", (name,)))
        return 0x1234                     # 非 0 = 有 display

    def XDefaultRootWindow(self, display):
        return 0x1

    def XInternAtom(self, display, name, only_if_exists):
        self.calls.append(("XInternAtom", (name,)))
        return abs(hash(name)) % 1000 + 1

    def XGetWindowProperty(self, display, xid, atom, offset, length,
                           delete, req_type, actual_type, actual_format,
                           nitems, bytes_after, data):
        # 预设表按 (xid, atom) 查不方便（atom 是 hash 出来的），改用
        # 调用顺序无关的"按 xid 返回同一份属性表"。
        self.calls.append(("XGetWindowProperty", (xid,)))
        return 1                          # 用预设的 _reply 覆盖

    def XFlush(self, display):
        self.calls.append(("XFlush", ()))

    def XCloseDisplay(self, display):
        self.calls.append(("XCloseDisplay", ()))

    def XSelectInput(self, display, xid, mask):
        self.calls.append(("XSelectInput", (xid, mask)))

    def XConnectionNumber(self, display):
        return 7

    def XPending(self, display):
        return len(self.event_queue)

    def XNextEvent(self, display, event_ptr):
        self.event_queue.pop(0)
        return 0

    def XSendEvent(self, display, xid, propagate, mask, event_ptr):
        self.calls.append(("XSendEvent", (xid,)))
        return 1

    def XFree(self, pointer):
        return 0


class _NullLib:
    """没有任何 X 函数的 Xlib（模拟 macOS / 无 X11）：x11._load_xlib 返回它，
    但 dock._xlib() 的 getattr 探测会失败 → 返回 None。"""


# ---------------------------------------------------------------------------
# 基类：每个用例装假 gi + import dock，用完还原
# ---------------------------------------------------------------------------
class DockRenderTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.saved, self.widgets = _install_fake_gi(self.calls)
        import importlib
        self.dock_mod = importlib.import_module("ming_shell.dock")
        self.model = self.dock_mod.model
        self.tokens = _FakeTokens(
            sizes={"size-dock-item": 48, "space-2": 8, "space-3": 12,
                   "radius-lg": 10, "font-size-caption": 11, "border-width": 1},
            raws={"shadow-dock": "0 -2px 12px rgba(23,72,60,0.16)"})

    def tearDown(self):
        _restore(self.saved)

    def make_dock(self, **kwargs):
        """造一个 Dock，但不 present（不碰 X）。"""
        return self.dock_mod.Dock(None, tokens=self.tokens, **kwargs)

    def item(self, count=0, xids=None, key="k", **kw):
        if xids is None:
            xids = list(range(1, count + 1))
        return self.model.DockItem(key, count=count, xids=xids, **kw)


# ---------------------------------------------------------------------------
# ① 模块能 import（假 gi 不崩）+ 结构
# ---------------------------------------------------------------------------
class TestModuleImport(DockRenderTest):
    def test_import_with_fake_gi_does_not_crash(self):
        """假 gi 下 import 必须成功 —— 说明模块顶层没有真 GTK 依赖。"""
        self.assertTrue(hasattr(self.dock_mod, "Dock"))
        self.assertTrue(hasattr(self.dock_mod, "send_active_window"))

    def test_import_declares_gtk_versions(self):
        required = [c[1] for c in self.calls if c[0] == "require_version"]
        self.assertIn(("Gtk", "4.0"), required)
        self.assertIn(("Gdk", "4.0"), required)

    def test_models_are_not_reimplemented(self):
        """呈现层**不得**自己再定义一份模型（只能 import dock_model）。"""
        self.assertEqual(self.dock_mod.model.__name__, "ming_shell.dock_model")
        for name in ("build_dock_items", "decide_click", "layout_items",
                     "dock_geometry", "badge_text", "dock_thickness"):
            self.assertFalse(
                hasattr(self.dock_mod, name) and name != "build_stylesheet",
                "dock.py 不应重复实现模型函数 %s" % name)


# ---------------------------------------------------------------------------
# ② OR 窗口创建：realize → set_override_redirect → set_window_type → present
# ---------------------------------------------------------------------------
class TestOverrideRedirect(DockRenderTest):
    def test_present_calls_override_redirect_before_map(self):
        """顺序必须是 realize → set_override_redirect → set_window_type → map。

        X11 协议规定 override_redirect 只在**该窗口 map 时**被读取，所以把
        set_override_redirect 挪到 present() 之后 = 完全没设（dock 会被 WM
        加框、抢焦点）。这条断言把这个顺序钉死。
        """
        dock = self.make_dock()
        # 把所有相关调用记进同一条时间线，才能比较先后。
        timeline = []

        def fake_or(xid):
            timeline.append("set_override_redirect")
            return True

        def fake_type(xid, type_name=None):
            timeline.append("set_window_type")
            return True

        real_window = dock.window

        def fake_realize():
            timeline.append("realize")

        def fake_present():
            timeline.append("present")

        with mock.patch.object(self.dock_mod.x11_mod, "set_override_redirect",
                               side_effect=fake_or), \
             mock.patch.object(self.dock_mod.x11_mod, "set_window_type",
                               side_effect=fake_type), \
             mock.patch.object(dock, "_lookup_xid", return_value=0x2A), \
             mock.patch.object(dock, "refresh", return_value=[]), \
             mock.patch.object(dock, "subscribe", return_value=True), \
             mock.patch.object(dock, "place", return_value=True), \
             mock.patch.object(real_window, "realize", side_effect=fake_realize), \
             mock.patch.object(real_window, "present", side_effect=fake_present):
            dock.present()

        self.assertEqual(
            timeline, ["realize", "set_override_redirect", "set_window_type",
                       "present"])
        # OR 与 window type 都必须在 map 之前
        self.assertLess(timeline.index("set_override_redirect"),
                        timeline.index("present"))
        self.assertLess(timeline.index("set_window_type"),
                        timeline.index("present"))
        self.assertTrue(dock.override_redirect)

    def test_override_redirect_failure_falls_back_to_undecorated(self):
        dock = self.make_dock()
        with mock.patch.object(self.dock_mod.x11_mod, "set_override_redirect",
                               return_value=False), \
             mock.patch.object(dock, "_lookup_xid", return_value=0x2A), \
             mock.patch.object(dock, "refresh", return_value=[]), \
             mock.patch.object(dock, "subscribe", return_value=True), \
             mock.patch.object(dock, "place", return_value=True), \
             mock.patch.object(dock, "_apply_strut", return_value=True) as strut:
            dock.present()
        self.assertFalse(dock.override_redirect)
        # 退化路径必须设无边框 + 写 strut（否则最大化窗口会盖住 dock）
        decorated = [c for c in self.calls if c[0] == "set_decorated"]
        self.assertTrue(decorated, "退化路径没有调用 set_decorated(False)")
        self.assertTrue(strut.called, "退化路径没有写 _NET_WM_STRUT_PARTIAL")

    def test_no_xid_still_presents_window(self):
        """拿不到 xid（非 X11）时 dock 仍要出现，且如实记为受管窗口。"""
        dock = self.make_dock()
        with mock.patch.object(dock, "_lookup_xid", return_value=0), \
             mock.patch.object(dock, "refresh", return_value=[]), \
             mock.patch.object(dock, "subscribe", return_value=True), \
             mock.patch.object(dock, "place", return_value=True):
            dock.present()
        self.assertFalse(dock.override_redirect)
        self.assertTrue([c for c in self.calls if c[0] == "present"])


# ---------------------------------------------------------------------------
# ③ 几何与令牌：位置尺寸来自 dock_model，不自己算
# ---------------------------------------------------------------------------
class TestGeometry(DockRenderTest):
    def test_geometry_matches_model_functions(self):
        dock = self.make_dock()
        x, y, width, height = dock.geometry()
        thickness = self.model.dock_thickness(48, padding=12, border=1)
        # 胶囊外形：窗口只占内容那么长，居中，离底边留 space-3 的空隙。
        # 还没有项时按默认固定项数估算内容长度。
        extent = self.model.dock_content_extent(
            len(self.model.default_pinned()), 48, 8, margin=12)
        expected = self.model.dock_geometry(0, 0, 1920, 1080, "bottom",
                                            thickness, inset=12,
                                            content_extent=extent)
        self.assertEqual((x, y, width, height), expected)
        self.assertLess(width, 1920)          # 不再铺满整条边
        self.assertEqual(height, thickness)
        self.assertEqual(x, (1920 - width) // 2)   # 水平居中
        self.assertEqual(y, 1080 - thickness - 12)  # 离底边留空隙

    def test_icon_size_follows_settings_then_token(self):
        dock = self.make_dock(settings={"icon_size": 64})
        self.assertEqual(dock.icon_size(), 64)
        plain = self.make_dock()
        self.assertEqual(plain.icon_size(), 48)      # 令牌 size-dock-item

    def test_icon_size_is_clamped_by_model(self):
        """越界值必须被 normalize_settings 钳住，呈现层不再校验。"""
        dock = self.make_dock(settings={"icon_size": 9999})
        self.assertEqual(dock.icon_size(), self.model.ICON_SIZE_MAX)

    def test_window_size_request_uses_geometry(self):
        dock = self.make_dock()
        x, y, width, height = dock.geometry()
        size_calls = [c[1] for c in self.calls if c[0] == "set_size_request"]
        self.assertIn((width, height), size_calls)


# ---------------------------------------------------------------------------
# ④ 图标：缺失用 PLACEHOLDER_ICON，路径走 new_from_file
# ---------------------------------------------------------------------------
class TestIcon(DockRenderTest):
    def test_missing_icon_uses_placeholder(self):
        image = self.dock_mod.make_icon("", 48)
        self.assertEqual(image.icon_name, self.model.PLACEHOLDER_ICON)
        self.assertEqual(image.pixel_size, 48)

    def test_none_icon_uses_placeholder(self):
        image = self.dock_mod.make_icon(None, 32)
        self.assertEqual(image.icon_name, self.model.PLACEHOLDER_ICON)

    def test_named_icon_is_used_as_is(self):
        image = self.dock_mod.make_icon("firefox", 48)
        self.assertEqual(image.icon_name, "firefox")

    def test_existing_absolute_path_uses_new_from_file(self):
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".png") as handle:
            image = self.dock_mod.make_icon(handle.name, 48)
        self.assertEqual(image.icon_file, handle.name)

    def test_missing_absolute_path_falls_back_to_placeholder(self):
        image = self.dock_mod.make_icon("/nonexistent/nope.png", 48)
        self.assertEqual(image.icon_name, self.model.PLACEHOLDER_ICON)

    def test_invalid_desktop_item_still_renders_placeholder(self):
        """契约 §2.3：失效固定项保留并置灰 —— 图标必须是占位，不能空白。"""
        dock = self.make_dock()
        broken = self.item(0, xids=[], key="os.ming.app.gone", invalid=True,
                           exec_argv=[])
        button = dock._build_item(broken, self.model.ItemSlot(0, 0, 48))
        self.assertIn("ming-dock-item-invalid", button.css_classes)
        icons = [c[1][0] for c in self.calls if c[0] == "new_from_icon_name"]
        self.assertIn(self.model.PLACEHOLDER_ICON, icons)


# ---------------------------------------------------------------------------
# ⑤ 角标与指示点：badge_text 非空才建控件
# ---------------------------------------------------------------------------
class TestBadgeAndIndicator(DockRenderTest):
    def test_no_badge_for_zero_or_one_window(self):
        dock = self.make_dock()
        for count in (0, 1):
            item = self.item(count, running=count > 0)
            self.assertEqual(item.badge, "")
            self.assertIsNone(dock._build_badge(item.badge))

    def test_badge_label_for_multiple_windows(self):
        dock = self.make_dock()
        item = self.item(3)
        self.assertEqual(item.badge, "3")
        label = dock._build_badge(item.badge)
        self.assertIsNotNone(label)
        self.assertEqual(label.text, "3")
        self.assertIn("ming-dock-badge", label.css_classes)

    def test_badge_caps_at_99_plus(self):
        dock = self.make_dock()
        self.assertEqual(self.item(150).badge, "99+")
        self.assertEqual(dock._build_badge("99+").text, "99+")

    def test_running_item_gets_indicator_dot(self):
        dock = self.make_dock()
        running = self.item(1, running=True)
        self.assertEqual(running.indicator, "on")
        indicator = dock._build_indicator(running)
        self.assertIsNotNone(indicator)
        self.assertIn("ming-dock-indicator", indicator.css_classes)

    def test_not_running_item_has_no_indicator(self):
        dock = self.make_dock()
        idle = self.item(0)
        self.assertEqual(idle.indicator, "none")
        self.assertIsNone(dock._build_indicator(idle))

    def test_indicator_style_follows_settings(self):
        dock = self.make_dock(settings={"indicator_style": "bar"})
        indicator = dock._build_indicator(self.item(1, running=True))
        self.assertIn("ming-dock-indicator-bar", indicator.css_classes)
        off = self.make_dock(settings={"indicator_style": "none"})
        self.assertIsNone(off._build_indicator(self.item(1, running=True)))

    def test_active_item_is_highlighted(self):
        dock = self.make_dock()
        item = self.item(1, running=True, active=True)
        button = dock._build_item(item, self.model.ItemSlot(0, 0, 48))
        self.assertIn("ming-dock-item-active", button.css_classes)


# ---------------------------------------------------------------------------
# ⑥ decide_click 的四路分发 —— 这是本文件的核心断言
# ---------------------------------------------------------------------------
class TestClickDispatch(DockRenderTest):
    def test_launch_calls_launcher_with_exec_argv(self):
        dock = self.make_dock()
        decision = self.model.ClickDecision(
            self.model.ACTION_LAUNCH, item_key="k",
            exec_argv=["ming-files", "/home"])
        with mock.patch.object(self.dock_mod, "launch_argv") as launch, \
             mock.patch.object(self.dock_mod, "send_active_window") as activate:
            result = dock.dispatch(decision)
        self.assertEqual(result, self.model.ACTION_LAUNCH)
        launch.assert_called_once_with(["ming-files", "/home"])
        activate.assert_not_called()

    def test_activate_sends_net_active_window(self):
        dock = self.make_dock()
        decision = self.model.ClickDecision(
            self.model.ACTION_ACTIVATE, item_key="k", window=0x77,
            cycle_index=0, cycle_total=1)
        with mock.patch.object(self.dock_mod, "launch_argv") as launch, \
             mock.patch.object(self.dock_mod, "send_active_window") as activate:
            result = dock.dispatch(decision)
        self.assertEqual(result, self.model.ACTION_ACTIVATE)
        activate.assert_called_once()
        self.assertEqual(activate.call_args[0][0], 0x77)   # xid 传对了
        launch.assert_not_called()

    def test_cycle_sends_net_active_window_with_decision_window(self):
        dock = self.make_dock()
        decision = self.model.ClickDecision(
            self.model.ACTION_CYCLE, item_key="k", window=0x99,
            cycle_index=2, cycle_total=3)
        with mock.patch.object(self.dock_mod, "launch_argv") as launch, \
             mock.patch.object(self.dock_mod, "send_active_window") as activate:
            result = dock.dispatch(decision)
        self.assertEqual(result, self.model.ACTION_CYCLE)
        self.assertEqual(activate.call_args[0][0], 0x99)
        launch.assert_not_called()

    def test_none_does_nothing(self):
        dock = self.make_dock()
        decision = self.model.ClickDecision(self.model.ACTION_NONE,
                                            item_key="k", reason="no-item")
        with mock.patch.object(self.dock_mod, "launch_argv") as launch, \
             mock.patch.object(self.dock_mod, "send_active_window") as activate:
            result = dock.dispatch(decision)
        self.assertEqual(result, self.model.ACTION_NONE)
        launch.assert_not_called()
        activate.assert_not_called()

    def test_none_decision_object_is_safe(self):
        dock = self.make_dock()
        self.assertEqual(dock.dispatch(None), self.model.ACTION_NONE)

    def test_clicked_handler_uses_model_decision(self):
        """Gtk.Button clicked → 必须经过 decide_click（不能在呈现层判断）。"""
        dock = self.make_dock()
        item = self.item(1, xids=[0x11])
        with mock.patch.object(self.dock_mod.model, "decide_click",
                               return_value=self.model.ClickDecision(
                                   self.model.ACTION_ACTIVATE, window=0x11)) as decide, \
             mock.patch.object(self.dock_mod, "send_active_window") as activate:
            dock._on_item_clicked(None, item)
        self.assertTrue(decide.called)
        activate.assert_called_once()

    def test_cycle_remembers_index_for_next_click(self):
        """多窗口循环必须记住上次下标，否则每次点都停在同一个窗口。"""
        dock = self.make_dock()
        item = self.item(3, xids=[0x11, 0x22, 0x33])
        seen = []
        with mock.patch.object(self.dock_mod, "send_active_window") as activate:
            for _ in range(3):
                dock._on_item_clicked(None, item)
                seen.append(activate.call_args[0][0])
        # 三次点击必须切到三个**不同**窗口（并回绕）
        self.assertEqual(seen, [0x11, 0x22, 0x33])
        self.assertEqual(dock._last_index[item.key], 2)

    def test_invalid_item_dispatches_none(self):
        """失效固定项点击 = 忽略（decide_click 给 NONE），绝不能去启动。"""
        dock = self.make_dock()
        broken = self.item(0, xids=[], key="os.ming.app.gone", invalid=True)
        with mock.patch.object(self.dock_mod, "launch_argv") as launch, \
             mock.patch.object(self.dock_mod, "send_active_window") as activate:
            result = dock._on_item_clicked(None, broken)
        self.assertEqual(result, self.model.ACTION_NONE)
        launch.assert_not_called()
        activate.assert_not_called()

    def test_launch_argv_prefers_gio_then_subprocess(self):
        with mock.patch.object(self.dock_mod.Gio.AppInfo,
                               "create_from_commandline",
                               side_effect=RuntimeError("no gio")):
            with mock.patch.object(self.dock_mod.subprocess, "Popen") as popen:
                self.assertTrue(self.dock_mod.launch_argv(["ming-files"]))
        self.assertEqual(popen.call_args[0][0], ["ming-files"])
        self.assertTrue(popen.call_args[1]["start_new_session"])

    def test_launch_argv_empty_is_noop(self):
        self.assertFalse(self.dock_mod.launch_argv([]))


# ---------------------------------------------------------------------------
# ⑦ PropertyNotify 订阅与刷新
# ---------------------------------------------------------------------------
class TestPropertyNotify(DockRenderTest):
    def test_subscribe_selects_property_change_on_root(self):
        dock = self.make_dock()
        lib = _FakeLib()
        with mock.patch.object(self.dock_mod, "_xlib", return_value=lib), \
             mock.patch.object(self.dock_mod.GLib, "io_add_watch",
                               return_value=99) as watch:
            ok = dock.subscribe()
        self.assertTrue(ok)
        selects = [c for c in lib.calls if c[0] == "XSelectInput"]
        self.assertTrue(selects, "没有对 root 调 XSelectInput")
        # PropertyChangeMask = 1<<22
        self.assertEqual(selects[0][1], (0x1, 1 << 22))
        self.assertTrue(watch.called)
        self.assertEqual(dock._event_source, 99)

    def test_subscribe_subscribes_both_atoms(self):
        dock = self.make_dock()
        lib = _FakeLib()
        with mock.patch.object(self.dock_mod, "_xlib", return_value=lib), \
             mock.patch.object(self.dock_mod.GLib, "io_add_watch",
                               return_value=99):
            dock.subscribe()
        interned = [c[1][0] for c in lib.calls if c[0] == "XInternAtom"]
        self.assertIn(self.dock_mod.NET_CLIENT_LIST.encode(), interned)
        self.assertIn(self.dock_mod.NET_ACTIVE_WINDOW.encode(), interned)

    def test_subscribe_without_x_returns_false(self):
        dock = self.make_dock()
        with mock.patch.object(self.dock_mod, "_xlib", return_value=None):
            self.assertFalse(dock.subscribe())

    def test_property_notify_schedules_refresh(self):
        dock = self.make_dock()
        lib = _FakeLib()
        with mock.patch.object(self.dock_mod, "_xlib", return_value=lib), \
             mock.patch.object(self.dock_mod.GLib, "io_add_watch",
                               return_value=99):
            dock.subscribe()
        atom = list(dock._watched_atoms)[0]
        # 造一条 PropertyNotify
        event = types.SimpleNamespace(
            type=self.dock_mod._PROPERTY_NOTIFY, atom=atom)
        lib.event_queue = [event]
        with mock.patch.object(self.dock_mod.ctypes, "cast",
                               return_value=mock.MagicMock(
                                   contents=event)), \
             mock.patch.object(dock, "_schedule_refresh") as schedule:
            result = dock._on_x_events(7, None)
        self.assertEqual(result, self.dock_mod.GLib.SOURCE_CONTINUE)
        self.assertTrue(schedule.called)

    def test_unwatched_property_does_not_refresh(self):
        dock = self.make_dock()
        lib = _FakeLib()
        with mock.patch.object(self.dock_mod, "_xlib", return_value=lib), \
             mock.patch.object(self.dock_mod.GLib, "io_add_watch",
                               return_value=99):
            dock.subscribe()
        event = types.SimpleNamespace(
            type=self.dock_mod._PROPERTY_NOTIFY, atom=987654)
        lib.event_queue = [event]
        with mock.patch.object(self.dock_mod.ctypes, "cast",
                               return_value=mock.MagicMock(contents=event)), \
             mock.patch.object(dock, "_schedule_refresh") as schedule:
            dock._on_x_events(7, None)
        self.assertFalse(schedule.called)

    def test_schedule_refresh_coalesces(self):
        dock = self.make_dock()
        with mock.patch.object(self.dock_mod.GLib, "idle_add") as idle:
            self.assertTrue(dock._schedule_refresh())
            self.assertFalse(dock._schedule_refresh())   # 已排队，不重复
        self.assertEqual(idle.call_count, 1)


# ---------------------------------------------------------------------------
# ⑧ 刷新与重绘：走 build_dock_items / layout_items
# ---------------------------------------------------------------------------
class TestRefreshAndRender(DockRenderTest):
    def test_papyrus_and_recorder_use_their_own_pins_not_python_script_names(self):
        apps = os.path.join(_PKG_ROOT, "..", "..", "apps")
        entries = self.dock_mod.read_desktop_entries(
            [os.path.join(apps, name) for name in ("papyrus", "ming-recorder")])
        pinned = [("os.ming.app.recorder", "ming-recorder.desktop"),
                  ("papyrus-workbench", "papyrus-workbench.desktop")]
        by_id = {entry.app_id: entry for entry in entries}
        for key, filename in pinned:
            self.assertEqual(by_id[key].startup_wm_class, self.model.desktop_stem(filename))
        windows = [self.model.WindowInfo(11, "papyrus-workbench", "Papyrus-workbench"),
                   self.model.WindowInfo(12, "ming-recorder", "Ming-recorder"),
                   self.model.WindowInfo(13, "main.py", "Main.py"),
                   self.model.WindowInfo(14, "__main__.py", "__main__.py")]
        items = self.model.build_dock_items(pinned, windows, entries, active_xid=12)
        self.assertEqual([item.key for item in items],
                         [key for key, _ in pinned] + ["wmclass:main.py", "wmclass:__main__.py"])
        self.assertEqual([item.icon for item in items[:2]], ["ming-recorder", "papyrus-workbench"])
        self.assertTrue(items[0].active)
        self.assertEqual([self.model.decide_click(item).window for item in items[:2]], [12, 11])

    def test_ruoheng_uses_its_pin_without_claiming_other_firefox_windows(self):
        from ming_shell import launcher_model

        directory = os.path.join(_PKG_ROOT, "..", "..", "apps", "ming-browser")
        browser, = self.dock_mod.read_desktop_entries([directory])
        firefox = self.model.parse_desktop(
            "[Desktop Entry]\nName=Firefox ESR\nExec=firefox-esr %u\n"
            "Icon=firefox-esr\nStartupWMClass=firefox-esr\n",
            app_id="firefox-esr", desktop_file="firefox-esr.desktop")
        pinned = [("os.ming.app.files", "ming-files.desktop"),
                  ("os.ming.app.browser", "ming-browser.desktop")]
        entries = [firefox, browser]
        windows = [self.model.WindowInfo(7, "Navigator", browser.startup_wm_class.lower())]
        items = self.model.build_dock_items(pinned, windows, entries, active_xid=7)
        self.assertEqual([item.key for item in items], [key for key, _ in pinned])
        self.assertTrue(items[1].active and items[1].running)
        self.assertEqual(items[1].icon, "ming-browser")
        self.assertEqual(self.model.decide_click(items[1]).window, 7)
        self.assertEqual(items[1].exec_argv, ["firefox-esr", "--class", "ming-browser"])
        self.assertEqual(launcher_model.app_from_entry(browser).exec_argv, items[1].exec_argv)

        windows.extend([self.model.WindowInfo(8, "Navigator", "firefox-esr"),
                        self.model.WindowInfo(9, "Navigator", "Ming-Browser"),
                        self.model.WindowInfo(10, "Navigator", "Firefox-plugin")])
        items = self.model.build_dock_items(pinned, windows, entries, active_xid=8)
        self.assertEqual([item.xids for item in items], [[], [7, 9], [8], [10]])
        self.assertEqual(self.model.decide_click(items[1], active_xid=7).window, 9)
        self.assertTrue(items[2].active)
        self.assertEqual(items[2].icon, "firefox-esr")

    def test_refresh_uses_build_dock_items_with_active_xid(self):
        dock = self.make_dock()
        windows = [self.model.WindowInfo(0x11, "firefox", "Firefox")]
        with mock.patch.object(dock, "_read_windows", return_value=windows), \
             mock.patch.object(dock, "_read_active", return_value=0x11), \
             mock.patch.object(self.dock_mod, "read_desktop_entries",
                               return_value=[]), \
             mock.patch.object(self.dock_mod.model, "build_dock_items",
                               return_value=[]) as build:
            dock.refresh()
        self.assertTrue(build.called)
        # 第 4 个位置参数是 active_xid
        self.assertEqual(build.call_args[0][3], 0x11)

    def test_render_creates_one_button_per_item(self):
        dock = self.make_dock()
        items = [self.item(1, xids=[0x11], key="a"),
                 self.item(2, xids=[0x22, 0x33], key="b")]
        buttons = dock._render(items)
        self.assertEqual(len(buttons), 2)
        self.assertEqual(len(dock.box.children), 2)

    def test_render_uses_layout_items_for_slots(self):
        dock = self.make_dock()
        items = [self.item(1, xids=[0x11], key="a")]
        with mock.patch.object(self.dock_mod.model, "layout_items",
                               return_value=([], 8, False)) as layout:
            dock._render(items)
        self.assertTrue(layout.called)
        # 第 2 个参数是图标尺寸（令牌/设置），不是写死的字面值
        self.assertEqual(layout.call_args[0][1], 48)

    def test_render_clears_previous_children(self):
        """刷新必须清空旧控件，否则每次 PropertyNotify 都会堆一层图标。"""
        dock = self.make_dock()
        dock._render([self.item(1, xids=[0x11], key="a")])
        self.assertEqual(len(dock.box.children), 1)
        dock._render([self.item(1, xids=[0x22], key="b"),
                      self.item(1, xids=[0x33], key="c")])
        self.assertEqual(len(dock.box.children), 2)

    def test_refresh_without_x_returns_pinned_items_only(self):
        dock = self.make_dock()
        with mock.patch.object(self.dock_mod, "_xlib", return_value=None), \
             mock.patch.object(self.dock_mod, "read_desktop_entries",
                               return_value=[]):
            items = dock.refresh()
        # 默认固定项 6 个（全部 invalid：没有 .desktop）+ 1 个回收站
        # （settings.show_trash 默认 True）→ 7 项，固定项**一个不少**。
        pinned = [i for i in items if i.pinned]
        self.assertEqual(len(pinned), len(self.model.DEFAULT_PINNED))
        self.assertTrue(all(item.invalid for item in pinned))
        self.assertIn(self.model.TRASH_KEY, [i.key for i in items])
        self.assertEqual(len(items), len(self.model.DEFAULT_PINNED) + 1)

    def test_first_refresh_opens_display_before_reading_active(self):
        """回归：_read_active 曾不主动开连接 → 首次刷新 active_xid 恒为 0
        （dock 起来了但当前应用不高亮，点别的窗口才高亮）。"""
        dock = self.make_dock()
        opened = []

        def fake_open():
            opened.append(True)
            dock._lib = object()
            dock._display = 0x1234
            return dock._display

        with mock.patch.object(dock, "_open_display", side_effect=fake_open), \
             mock.patch.object(dock, "_read_windows", return_value=[]), \
             mock.patch.object(self.dock_mod, "read_active_xid",
                               return_value=0x4242) as read_active, \
             mock.patch.object(self.dock_mod, "read_desktop_entries",
                               return_value=[]):
            dock.refresh()
        self.assertTrue(opened, "refresh 没有打开 X 连接")
        self.assertTrue(read_active.called, "没有读 _NET_ACTIVE_WINDOW")
        self.assertEqual(dock._active_xid, 0x4242)

    def test_desktop_entries_are_scanned_once_not_per_refresh(self):
        """扫盘不能挂在"每次切窗口"的路径上（XDG 目录可能有几百个文件）。"""
        dock = self.make_dock()
        with mock.patch.object(dock, "_read_windows", return_value=[]), \
             mock.patch.object(dock, "_read_active", return_value=0), \
             mock.patch.object(self.dock_mod, "read_desktop_entries",
                               return_value=[]) as scan:
            dock.refresh()
            dock.refresh()
            dock.refresh()
        self.assertEqual(scan.call_count, 1)
        # reload_entries() 是唯一的强制重扫入口
        with mock.patch.object(self.dock_mod, "read_desktop_entries",
                               return_value=[]):
            dock.reload_entries()
        self.assertFalse(dock._entries_loaded is False)

    def test_layout_overflow_warns_but_still_renders(self):
        dock = self.make_dock(settings={"icon_size": 96})
        items = [self.item(1, xids=[i + 1], key="k%d" % i) for i in range(20)]
        buttons = dock._render(items)
        self.assertEqual(len(buttons), 20)


# ---------------------------------------------------------------------------
# ⑨ 样式表：零字面色值 + 引用令牌
# ---------------------------------------------------------------------------
class TestStylesheet(DockRenderTest):
    @staticmethod
    def _strip_comments(css):
        """去掉 /* ... */ 注释再断言。

        注释里出现 "transition"/"var(--ming-*)" 是在**解释为什么不做**，
        不是生效的 CSS —— 断言必须只看生效部分，否则注释一改就误报。
        """
        import re as _re
        return _re.sub(r"/\*.*?\*/", "", css, flags=_re.S)

    def test_stylesheet_has_no_literal_hex_colors(self):
        css = self._strip_comments(self.dock_mod.build_stylesheet(self.tokens))
        self.assertNotRegex(css, r"#[0-9a-fA-F]{3,8}\b")

    def test_stylesheet_references_tokens(self):
        css = self._strip_comments(self.dock_mod.build_stylesheet(self.tokens))
        self.assertIn("var(--ming-color-dock-bg)", css)
        self.assertIn("var(--ming-color-accent)", css)

    def test_stylesheet_uses_gtk414_form_when_no_css_vars(self):
        legacy = _FakeTokens(uses_vars=False)
        css = self._strip_comments(self.dock_mod.build_stylesheet(legacy))
        self.assertIn("@--ming-color-dock-bg", css)
        self.assertNotIn("var(--ming-", css)

    def test_stylesheet_without_tokens_is_empty_not_crash(self):
        self.assertEqual(self.dock_mod.build_stylesheet(None), "")

    def test_stylesheet_has_no_zoom_animation(self):
        """不做 plank 那种鼠标划过放大（老机器卡）。

        唯一允许的动效是背景色淡变：hover 高亮从"瞬间跳变"变成 100ms 过渡，
        只改颜色、不改位置和尺寸，软件渲染下开销可以忽略。位移、缩放、
        关键帧动画仍然禁止。
        """
        css = self._strip_comments(self.dock_mod.build_stylesheet(self.tokens))
        for banned in ("animation", "scale", "transform"):
            self.assertNotIn(banned, css,
                             "dock 样式里不该有动效属性 %r" % banned)
        # transition 只允许作用在 background-color 上。
        import re as _re
        for line in css.splitlines():
            if "transition" in line:
                self.assertIn("background-color", line,
                              "只允许背景色过渡，不允许 %r" % line.strip())

    def test_no_motion_code_in_module(self):
        """呈现层不得有任何 hover 放大逻辑（zoom 键保留但本层不读）。"""
        with open(self.dock_mod.__file__, "r", encoding="utf-8") as handle:
            source = handle.read()
        for banned in ("zoom_max", "magnification", "GestureZoom",
                       "enter-notify", "motion-notify"):
            self.assertNotIn(banned, source)


# ---------------------------------------------------------------------------
# ⑩ X 属性读取 / 客户端消息（纯 ctypes 层，用假 lib 断言协议字段）
# ---------------------------------------------------------------------------
class TestSetVisible(DockRenderTest):
    """Shell1.SetDockVisible 的效果施加点（契约 §1.5 的隐藏顺序硬规则）。

    契约 §1.5 第 180-181 行："隐藏必须同时把 strut 清零（0,0,0,0），且顺序为：
    先清 strut → 等 ming-wm 重算 → 再 unmap 窗口。反过来会留下 64 px 空白
    （真实 bug）。" 这里把**顺序**钉死 —— 只断言"清了 strut 也 unmap 了"
    是不够的，顺序反了照样是那个 bug。
    """

    def make_presented_dock(self):
        """造一个"已 present 过"的 dock：有 xid、有假 X 连接、受管（非 OR）。"""
        dock = self.make_dock()
        dock._xid = 0x2A
        dock._override_redirect = False
        dock._lib = _FakeLib()
        dock._display = 0x1234
        return dock

    def test_hide_clears_strut_before_unmapping(self):
        dock = self.make_presented_dock()
        timeline = []
        real_window = dock.window
        with mock.patch.object(self.dock_mod, "set_cardinal_array",
                               side_effect=lambda *a: timeline.append(
                                   ("strut", a[4])) or True), \
             mock.patch.object(dock._lib, "XFlush",
                               side_effect=lambda d: timeline.append(
                                   ("flush", None))), \
             mock.patch.object(real_window, "set_visible",
                               side_effect=lambda v: timeline.append(
                                   ("visible", v))):
            self.assertTrue(dock.set_visible(False))

        kinds = [entry[0] for entry in timeline]
        self.assertEqual(kinds, ["strut", "flush", "visible"],
                         "顺序必须是 清 strut → flush → unmap，实际：%r"
                         % (timeline,))
        self.assertEqual(timeline[0][1], [0, 0, 0, 0], "strut 必须清零")
        self.assertIs(timeline[-1][1], False, "最后才是 unmap")

    def test_show_maps_before_writing_strut(self):
        """显示是反向：先 map，再 place，再写 strut（避免未映射时收缩 workarea）。"""
        dock = self.make_presented_dock()
        timeline = []
        real_window = dock.window
        with mock.patch.object(self.dock_mod, "set_cardinal_array",
                               side_effect=lambda *a: timeline.append(
                                   "strut") or True), \
             mock.patch.object(dock, "place",
                               side_effect=lambda: timeline.append("place")), \
             mock.patch.object(real_window, "set_visible",
                               side_effect=lambda v: timeline.append("visible")):
            self.assertTrue(dock.set_visible(True))
        self.assertEqual(timeline, ["visible", "place", "strut"])

    def test_override_redirect_dock_skips_strut_writes(self):
        """OR 窗口的 strut 会被 WM 忽略（不 manage）→ 不该写。"""
        dock = self.make_presented_dock()
        dock._override_redirect = True
        with mock.patch.object(self.dock_mod, "set_cardinal_array") as strut, \
             mock.patch.object(dock.window, "set_visible", return_value=None):
            self.assertTrue(dock.set_visible(False))
            strut.assert_not_called()
            self.assertTrue(dock.set_visible(True))
            strut.assert_not_called()

    def test_no_x_connection_does_not_crash(self):
        """没有 X 连接（macOS / 无 X 会话）时也不能抛。"""
        dock = self.make_dock()
        dock._xid = 0
        dock._display = None
        dock._lib = None
        with mock.patch.object(dock.window, "set_visible", return_value=None):
            self.assertTrue(dock.set_visible(False))

    def test_set_visible_false_when_window_raises(self):
        """窗口操作抛异常 → 返回 False（让上层降级成 Failed，不许假成功）。"""
        dock = self.make_presented_dock()

        def boom(value):
            raise RuntimeError("no display")
        with mock.patch.object(dock.window, "set_visible", side_effect=boom):
            self.assertFalse(dock.set_visible(False))


class TestXProtocol(DockRenderTest):
    def test_send_active_window_uses_pager_source(self):
        """source 必须是 pager(2)：application(1) 会被 WM 的防焦点窃取拒绝。"""
        lib = _FakeLib()
        sent = {}

        def fake_send(display, root, propagate, mask, event_ptr):
            event = self.dock_mod.ctypes.cast(
                event_ptr, self.dock_mod.ctypes.POINTER(
                    self.dock_mod.x11_mod.XEvent)).contents
            sent["l0"] = event.xclient.l0
            sent["l1"] = event.xclient.l1
            sent["window"] = event.xclient.window
            sent["format"] = event.xclient.format
            sent["type"] = event.xclient.type
            return 1

        lib.XSendEvent = fake_send
        ok = self.dock_mod.send_active_window(0x55, display=0x1234, lib=lib)
        self.assertTrue(ok)
        self.assertEqual(sent["l1"], self.dock_mod.x11_mod.SOURCE_PAGER)
        self.assertEqual(sent["window"], 0x55)
        self.assertEqual(sent["format"], 32)
        self.assertEqual(sent["type"], self.dock_mod.x11_mod.CLIENT_MESSAGE)

    def test_send_active_window_without_display_returns_false(self):
        with mock.patch.object(self.dock_mod, "_xlib", return_value=None):
            self.assertFalse(self.dock_mod.send_active_window(0x55))

    def test_send_active_window_zero_xid_is_noop(self):
        self.assertFalse(self.dock_mod.send_active_window(0))

    def test_derive_app_id_maps_ming_desktop_to_app_id(self):
        """`ming-files.desktop` 与 pinned 的 `os.ming.app.files` 必须对上，
        否则每个固定项都会被判成 invalid（置灰 + 点不动）。"""
        self.assertEqual(self.dock_mod.derive_app_id("ming-files"),
                         "os.ming.app.files")
        self.assertEqual(self.dock_mod.derive_app_id("ming-terminal"),
                         "os.ming.app.terminal")
        # 第三方 / Flatpak：文件名即 app id
        self.assertEqual(self.dock_mod.derive_app_id("org.gnome.Calculator"),
                         "org.gnome.Calculator")
        self.assertEqual(self.dock_mod.derive_app_id(""), "")

    def test_derive_app_id_round_trips_default_pinned(self):
        """DEFAULT_PINNED 的每一对都必须能被 derive_app_id 还原成 app_id。"""
        for app_id, desktop_file in self.model.DEFAULT_PINNED:
            stem = self.model.desktop_stem(desktop_file)
            self.assertEqual(self.dock_mod.derive_app_id(stem), app_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
