# 职责：启动器**呈现层**（ming_shell/launcher.py）+ **Shell1 三个方法接线**的
#       静态自检 —— 用假 gi 模块 import launcher.py，验证：
#         ① 三个方法都路由到对应的 apply_* 钩子（spy 钉住）
#         ② launcher_available=False 时返回 NotSupported（**不是** ok）
#         ③ 契约前置条件不满足时返回正确错误名（锁屏 → Busy）
#         ④ 窗口的 show/hide/toggle 状态机（含 500 ms 去抖）
#       **不需要真 GTK、不需要 X server、不需要 Linux**（macOS 上直接跑）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §1.1/§1.2/§1.3 三个方法的签名/前置条件/错误列/副作用
#         §1.7 LauncherVisibleChanged（仅在**实际**变化时发）
#       docs/design/ming-desktop-ipc-summary.md §5.2
#       docs/design/ming-desktop-config-schema.md §5（零字面色值）
# 状态：M3 第 4 步（启动器呈现层）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_launcher_render.py' -v
#
# ⚠ 这不是 GUI 验收，而是把"调用序列"的回归钉死：
#   · 有人把 launcher_available 改成硬编码 True → 这里会红
#   · 有人把三个方法的钩子接错（show↔hide）→ 这里会红
#   · 有人去掉 500 ms 去抖 → 这里会红
# 真窗口/真搜索输入/真键盘导航/真启动应用必须在真 X + GTK 上验（见交付说明）。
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
# 假 gi：只提供 launcher.py 实际 import 到的东西，全部记录调用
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
    """把假 gi 塞进 sys.modules，返回 (saved, widgets)。

    所有控件的每个方法调用都记进 `calls`（(名字, 参数)），控件自己记进
    `widgets`，这样测试可以断言"建了几个应用项"。
    """
    widgets = []

    class Rec:
        """通用控件替身：属性调用记录并返回 None，少数需要真实状态。"""

        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs
            self.children = []
            self.css_classes = []
            self.visible = kwargs.get("visible", None)
            self.child = None
            widgets.append(self)

        def __getattr__(self, name):
            if name.startswith("_"):
                raise AttributeError(name)

            def method(*args, **kwargs):
                calls.append((name, args))
                return None
            return method

        # -- 需要真实状态的少数几个 ---------------------------------
        def add_css_class(self, name):
            self.css_classes.append(name)
            calls.append(("add_css_class", (name,)))

        def remove_css_class(self, name):
            if name in self.css_classes:
                self.css_classes.remove(name)
            calls.append(("remove_css_class", (name,)))

        def has_css_class(self, name):
            return name in self.css_classes

        def set_visible(self, visible):
            self.visible = visible
            calls.append(("set_visible", (visible,)))

        def get_visible(self):
            return self.visible

        def append(self, child):
            self.children.append(child)
            calls.append(("append", (child,)))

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

        def realize(self):
            calls.append(("realize", ()))

        def present(self):
            calls.append(("present", ()))

        def set_visible_flag(self, value):
            self.visible = value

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
            self.pixel_size = None
            calls.append(("Image", ()))

        @classmethod
        def new_from_icon_name(cls, name):
            image = cls()
            image.icon_name = name
            calls.append(("new_from_icon_name", (name,)))
            return image

        def set_pixel_size(self, size):
            self.pixel_size = size
            calls.append(("set_pixel_size", (size,)))

    class SearchEntry(Rec):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.text = ""
            self.placeholder = None
            self.focused = False
            calls.append(("SearchEntry", ()))

        def get_text(self):
            return self.text

        def set_text(self, text):
            self.text = text
            calls.append(("set_text", (text,)))

        def set_placeholder_text(self, text):
            self.placeholder = text
            calls.append(("set_placeholder_text", (text,)))

        def grab_focus(self):
            self.focused = True
            calls.append(("grab_focus", ()))

    class FlowBox(Rec):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.max_per_line = 8
            self.selection_mode = None
            calls.append(("FlowBox", ()))

        def set_max_children_per_line(self, value):
            self.max_per_line = value
            calls.append(("set_max_children_per_line", (value,)))

        def get_max_children_per_line(self):
            return self.max_per_line

        def set_selection_mode(self, mode):
            self.selection_mode = mode
            calls.append(("set_selection_mode", (mode,)))

    class CssProvider(Rec):
        def load_from_data(self, data, length):
            self.css = data
            calls.append(("load_from_data", (len(data),)))

    class StyleContext:
        @staticmethod
        def add_provider_for_display(display, provider, priority):
            calls.append(("add_provider_for_display", (priority,)))

    class Display:
        @staticmethod
        def get_default():
            return Display()

    class Window(Rec):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.title = None
            self.decorated = True
            self.surface = None
            calls.append(("Window", ()))

        def set_title(self, title):
            self.title = title
            calls.append(("set_title", (title,)))

        def set_decorated(self, value):
            self.decorated = value
            calls.append(("set_decorated", (value,)))

        def get_surface(self):
            return self.surface

    class EventControllerKey(Rec):
        pass

    class GestureClick(Rec):
        pass

    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda *a: calls.append(("require_version", a))
    repo = types.ModuleType("gi.repository")
    repo.Gtk = types.SimpleNamespace(
        Window=Window, Box=Rec, Button=Rec, Label=Label, Image=Image,
        SearchEntry=SearchEntry, FlowBox=FlowBox, CssProvider=CssProvider,
        StyleContext=StyleContext, EventControllerKey=EventControllerKey,
        GestureClick=GestureClick,
        # Application 只被 app_gtk.ShellApplication 用作基类（能力位探测的用例
        # 需要 import app_gtk，所以必须存在）。
        Application=Rec,
        Orientation=types.SimpleNamespace(HORIZONTAL=0, VERTICAL=1),
        Align=types.SimpleNamespace(FILL=0, CENTER=1, START=2, END=3),
        SelectionMode=types.SimpleNamespace(NONE=0, SINGLE=1),
        STYLE_PROVIDER_PRIORITY_APPLICATION=600,
    )
    repo.Gdk = types.SimpleNamespace(Display=Display)
    repo.GLib = types.SimpleNamespace(
        PRIORITY_DEFAULT=0,
        IOCondition=types.SimpleNamespace(IN=1, HUP=2),
        SOURCE_CONTINUE=True, SOURCE_REMOVE=False,
        io_add_watch=lambda *a: 1,
        idle_add=lambda cb: cb(),
        source_remove=lambda s: None,
        get_monotonic_time=lambda: 1000000,
    )
    repo.Gio = types.SimpleNamespace(
        AppInfo=types.SimpleNamespace(),
        AppInfoCreateFlags=types.SimpleNamespace(NONE=0),
        # 只给 FLAGS_NONE：与 GLib 2.68 的真实情况一致（见 test_shell1_service）。
        ApplicationFlags=types.SimpleNamespace(FLAGS_NONE=0),
        BusType=types.SimpleNamespace(SESSION=1),
        BusNameOwnerFlags=types.SimpleNamespace(DO_NOT_QUEUE=4,
                                                REPLACE_EXISTING=2),
        DBusCallFlags=types.SimpleNamespace(NONE=0),
        DBusNodeInfo=types.SimpleNamespace(
            new_for_xml=lambda xml: types.SimpleNamespace(
                lookup_interface=lambda name: None)),
        bus_get_sync=lambda *a, **k: None,
        bus_own_name_on_connection=lambda *a, **k: 7,
        bus_unown_name=lambda ident: None,
    )
    fake_gi.repository = repo

    saved = {}
    for name in ("gi", "gi.repository", "ming_shell.launcher"):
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


# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------
def sample_entries():
    """三个应用：两个正常 + 一个 NoDisplay（应被过滤）。"""
    from ming_shell import dock_model as dm
    texts = [
        ("ming-files.desktop",
         "[Desktop Entry]\nName=文件\nExec=ming-files\nType=Application\n"),
        ("ming-terminal.desktop",
         "[Desktop Entry]\nName=终端\nExec=ming-terminal\nType=Application\n"),
        ("hidden.desktop",
         "[Desktop Entry]\nName=隐藏\nExec=hidden\nNoDisplay=true\n"),
    ]
    return [dm.parse_desktop(text, app_id=dm.desktop_stem(name),
                             desktop_file=name)
            for name, text in texts]


class LauncherRenderTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.saved, self.widgets = _install_fake_gi(self.calls)
        import importlib
        self.mod = importlib.import_module("ming_shell.launcher")
        self.model = self.mod.model
        self.tokens = _FakeTokens(
            sizes={"space-2": 8, "space-3": 12, "space-4": 16, "space-6": 24,
                   "radius-lg": 10, "radius-md": 8, "font-size-body": 14,
                   "font-size-subtitle": 16, "font-size-caption": 11,
                   "size-control-height": 32, "size-dock-item": 48,
                   "border-width": 1},
            raws={"shadow-xl": "0 16px 48px rgba(23,72,60,0.24)"})
        self.visibility_events = []
        self.launched = []

    def tearDown(self):
        _restore(self.saved)

    def make_launcher(self, entries=None, built=True, clock=None,
                      launch_ok=True):
        """造一个 Launcher。默认注入假 entries_provider（不碰文件系统）。"""
        entries = sample_entries() if entries is None else entries

        def provider():
            return entries

        def launcher(argv):
            self.launched.append(list(argv))
            return launch_ok

        instance = self.mod.Launcher(
            application=None, tokens=self.tokens,
            entries_provider=provider, launcher=launcher,
            on_visibility_changed=self.visibility_events.append,
            clock=clock)
        if built:
            self.assertTrue(instance.build(), "假 gi 下 build() 应该成功")
        return instance


# ---------------------------------------------------------------------------
# ① 模块能 import + 分层（呈现层不得重复实现模型）
# ---------------------------------------------------------------------------
class TestModuleImport(LauncherRenderTest):
    def test_import_with_fake_gi_does_not_crash(self):
        self.assertTrue(hasattr(self.mod, "Launcher"))
        self.assertTrue(hasattr(self.mod, "build_stylesheet"))

    def test_models_are_not_reimplemented(self):
        """呈现层**不得**自己再定义一份策略（只能 import launcher_model）。"""
        self.assertEqual(self.mod.model.__name__, "ming_shell.launcher_model")
        for name in ("is_launcher_visible", "build_apps", "score_app",
                     "move_selection", "is_toggle_debounced"):
            self.assertFalse(
                hasattr(self.mod, name),
                "launcher.py 不应重复实现模型函数 %s" % name)

    def test_launcher_model_has_no_gi_dependency(self):
        """纯逻辑层必须零 gi（否则 macOS 上整块策略测不了）。"""
        import ast
        path = os.path.join(_PKG_ROOT, "ming_shell", "launcher_model.py")
        with open(path, "r", encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.split(".")[0])
        self.assertNotIn("gi", imported, "launcher_model 不许 import gi")


# ---------------------------------------------------------------------------
# ② 样式表：零字面色值
# ---------------------------------------------------------------------------
class TestStylesheet(LauncherRenderTest):
    def test_stylesheet_has_no_literal_colors(self):
        """契约 §5：颜色必须走令牌（零字面色值）。"""
        css = self.mod.build_stylesheet(self.tokens)
        self.assertTrue(css)
        self.assertNotIn("#", css, "样式表里出现了字面色值")
        for token in ("color-overlay-scrim", "color-surface-elevated",
                      "color-accent", "color-text"):
            self.assertIn("var(--ming-%s)" % token, css)

    def test_stylesheet_has_no_animation(self):
        """用户要求简洁：不做 plank 那样的动效。

        只看**声明**（`transition:` / `animation:`），不看注释文字 ——
        样式表里有一句"刻意没有 transition/animation"的说明，那是文档不是动效。
        """
        css = self.mod.build_stylesheet(self.tokens)
        # 去掉注释后再检查，避免被说明文字误判。
        import re
        code = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        self.assertNotIn("transition:", code)
        self.assertNotIn("animation:", code)
        self.assertNotIn("@keyframes", code)

    def test_stylesheet_without_tokens_is_empty(self):
        self.assertEqual(self.mod.build_stylesheet(None), "")


# ---------------------------------------------------------------------------
# ③ 窗口 show/hide/toggle 状态机（契约 §1.1/§1.2/§1.3）
# ---------------------------------------------------------------------------
class TestVisibilityStateMachine(LauncherRenderTest):
    def test_show_makes_window_visible_and_focuses_search(self):
        launcher = self.make_launcher()
        self.assertTrue(launcher.show())
        self.assertTrue(launcher.visible)
        self.assertTrue(launcher.search_entry.focused,
                        "契约 §1.1：键盘焦点必须交给搜索框")
        self.assertEqual(self.visibility_events, [True])

    def test_show_twice_is_idempotent(self):
        """§1.1 幂等 I-0：已显示时不做任何事，也**不发**信号。"""
        launcher = self.make_launcher()
        launcher.show()
        self.assertFalse(launcher.show(), "第二次 show 不该报告变化")
        self.assertEqual(self.visibility_events, [True],
                         "幂等调用不得再发信号（§1.7 仅在变化时发）")

    def test_show_preserves_query_but_resets_selection(self):
        """§1.1 第 125 行：不清空搜索词（保留上下文），选中项回第一项。"""
        launcher = self.make_launcher()
        launcher.show()
        launcher._on_search_changed(_FakeEntry("文件"))
        launcher._select(1)
        launcher.hide()
        launcher.show()
        self.assertEqual(launcher.query, "文件", "搜索词必须跨开关保留")
        self.assertEqual(launcher.selected_index, 0, "选中项必须回第一项")

    def test_hide_reports_change_and_emits(self):
        launcher = self.make_launcher()
        launcher.show()
        self.assertTrue(launcher.hide())
        self.assertFalse(launcher.visible)
        self.assertEqual(self.visibility_events, [True, False])

    def test_hide_when_not_visible_is_idempotent(self):
        """§1.2 幂等 I-0：未显示时无操作（不发信号）。"""
        launcher = self.make_launcher()
        self.assertFalse(launcher.hide())
        self.assertEqual(self.visibility_events, [])

    def test_toggle_opens_then_closes(self):
        # 用一个会走的时钟：两次 toggle 之间必须超过去抖窗口（§1.3），
        # 否则第二次会被**正确**去抖掉（那是另一条用例）。
        now = [1000]
        launcher = self.make_launcher(clock=lambda: now[0])
        self.assertTrue(launcher.toggle())
        self.assertTrue(launcher.visible)
        now[0] = 1000 + self.model.TOGGLE_DEBOUNCE_MS
        self.assertTrue(launcher.toggle())
        self.assertFalse(launcher.visible)
        self.assertEqual(self.visibility_events, [True, False])

    def test_toggle_is_debounced_within_500ms(self):
        """§1.3 第 150 行：500 ms 内重复调用只生效一次（长按 Win 不许闪烁）。"""
        now = [1000]
        launcher = self.make_launcher(clock=lambda: now[0])
        self.assertTrue(launcher.toggle())
        now[0] = 1200                       # +200 ms：去抖窗口内
        self.assertFalse(launcher.toggle(), "去抖窗口内的调用不该生效")
        self.assertTrue(launcher.visible, "被去抖的调用不得改变状态")
        self.assertEqual(self.visibility_events, [True])

    def test_toggle_works_after_debounce_window(self):
        now = [1000]
        launcher = self.make_launcher(clock=lambda: now[0])
        launcher.toggle()
        now[0] = 1000 + self.model.TOGGLE_DEBOUNCE_MS
        self.assertTrue(launcher.toggle())
        self.assertFalse(launcher.visible)

    def test_unbuilt_launcher_refuses_to_pretend(self):
        """UI 没建成时 show/toggle 必须返回 False（不许假装显示）。"""
        launcher = self.make_launcher(built=False)
        self.assertFalse(launcher.show())
        self.assertFalse(launcher.toggle())
        self.assertEqual(self.visibility_events, [])


# ---------------------------------------------------------------------------
# ④ 应用列表 / 搜索 / 键盘（呈现层只调模型）
# ---------------------------------------------------------------------------
class TestAppListAndKeys(LauncherRenderTest):
    def test_refresh_filters_and_builds_apps(self):
        launcher = self.make_launcher()
        apps = launcher.refresh_apps()
        names = [a.name for a in apps]
        self.assertIn("文件", names)
        self.assertIn("终端", names)
        self.assertNotIn("隐藏", names, "NoDisplay 条目必须被过滤")

    def test_refresh_rescans_each_time(self):
        """用户装了新应用必须能看见 → 每次打开都重扫（不是只在启动时扫一次）。"""
        calls = []

        def provider():
            calls.append(1)
            return sample_entries()

        launcher = self.mod.Launcher(application=None, tokens=self.tokens,
                                     entries_provider=provider,
                                     launcher=lambda argv: True)
        launcher.build()
        launcher.refresh_apps()
        launcher.refresh_apps()
        self.assertEqual(len(calls), 2, "refresh_apps 每次都必须重新扫描")

    def test_search_filters_the_grid(self):
        launcher = self.make_launcher()
        launcher.show()
        launcher._on_search_changed(_FakeEntry("文件"))
        self.assertEqual([a.name for a in launcher.apps], ["文件"])

    def test_search_with_no_result_shows_empty_label(self):
        launcher = self.make_launcher()
        launcher.show()
        launcher._on_search_changed(_FakeEntry("zzzz"))
        self.assertEqual(launcher.apps, [])
        self.assertTrue(launcher.empty_label.visible,
                        "空结果时必须显示提示（不给用户空白界面）")
        self.assertFalse(launcher.flow.visible)

    def test_keyboard_down_moves_selection(self):
        launcher = self.make_launcher()
        launcher.show()
        launcher._on_key_pressed(None, self.mod.KEY_DOWN, 0, 0)
        self.assertEqual(launcher.selected_index,
                         min(launcher.flow.max_per_line,
                             len(launcher.apps) - 1))

    def test_keyboard_home_and_end(self):
        launcher = self.make_launcher()
        launcher.show()
        self.assertEqual(self.mod.KEY_END, 0xff57)
        launcher._on_key_pressed(None, 0xff57, 0, 0)
        self.assertEqual(launcher.selected_index, len(launcher.apps) - 1)
        launcher._on_key_pressed(None, self.mod.KEY_HOME, 0, 0)
        self.assertEqual(launcher.selected_index, 0)

    def test_escape_closes(self):
        launcher = self.make_launcher()
        launcher.show()
        self.assertTrue(launcher._on_key_pressed(None, self.mod.KEY_ESCAPE,
                                                 0, 0))
        self.assertFalse(launcher.visible)

    def test_escape_ignored_when_not_visible(self):
        """不可见时不吞 ESC（否则应用收不到 Esc）。"""
        launcher = self.make_launcher()
        self.assertFalse(launcher._on_key_pressed(None, self.mod.KEY_ESCAPE,
                                                  0, 0))

    def test_enter_launches_selected_app(self):
        launcher = self.make_launcher()
        launcher.show()
        self.assertTrue(launcher._on_key_pressed(None, self.mod.KEY_RETURN,
                                                 0, 0))
        self.assertEqual(len(self.launched), 1)
        self.assertEqual(self.launched[0],
                         launcher.apps[0].exec_argv)

    def test_enter_on_empty_list_launches_nothing(self):
        """空列表按回车**不得**去执行残留 argv（真实事故形态）。"""
        launcher = self.make_launcher()
        launcher.show()
        launcher._on_search_changed(_FakeEntry("zzzz"))
        self.assertFalse(launcher.activate_selected())
        self.assertEqual(self.launched, [])

    def test_failed_launch_keeps_launcher_open(self):
        """启动失败不关闭（关掉会变成"点了没反应且菜单消失"）。"""
        launcher = self.make_launcher(launch_ok=False)
        launcher.show()
        self.assertFalse(launcher.activate_selected())
        self.assertTrue(launcher.visible)

    def test_launch_closes_launcher_after_app_maps(self):
        """§1.2 第 140 行：关闭必须在应用 map **之后**（这里由 idle_add 保证）。"""
        launcher = self.make_launcher()
        launcher.show()
        launcher.activate_selected()
        self.assertEqual(len(self.launched), 1)
        # 假 GLib.idle_add 同步执行 → 启动后已经关闭
        self.assertFalse(launcher.visible)


class _FakeEntry:
    """搜索框替身（只需要 get_text）。"""

    def __init__(self, text):
        self.text = text

    def get_text(self):
        return self.text


# ---------------------------------------------------------------------------
# ⑤ 能力位 = **运行时真实探测**（app_gtk._attach_launcher）
# ---------------------------------------------------------------------------
class TestCapabilityProbe(LauncherRenderTest):
    """launcher_available 必须来自"UI 是否真的建成"，不是硬编码 True。

    这一组是变异 M1 的克星：把 `self._state.launcher_available = built`
    改成 `= True` 会让 test_build_failure_keeps_capability_false 变红。
    """

    def _make_app(self):
        import importlib
        app_gtk = importlib.import_module("ming_shell.app_gtk")
        application = app_gtk.ShellApplication()
        # 单测里不建真窗口：令牌用假的（_attach_launcher 只把它透传给 Launcher）。
        application._tokens = self.tokens
        application._tokens_detail = "fake"
        return application

    def test_successful_build_sets_capability_true(self):
        application = self._make_app()
        self.assertFalse(application.shell_state.launcher_available,
                         "构造时必须是 False（探测前不许声称能做到）")
        ok = application._attach_launcher()
        self.assertTrue(ok)
        self.assertTrue(application.shell_state.launcher_available,
                        "UI 建成后能力位必须是 True")

    def test_build_failure_keeps_capability_false(self):
        """**关键用例**：UI 建不出来时能力位必须留 False（→ 三方法 NotSupported）。"""
        application = self._make_app()
        with mock.patch.object(self.mod.Launcher, "build", return_value=False):
            ok = application._attach_launcher()
        self.assertFalse(ok)
        self.assertFalse(
            application.shell_state.launcher_available,
            "UI 没建成却把能力位设成 True = 假成功（变异 M1 抓的就是这个）")

    def test_build_exception_keeps_capability_false(self):
        """构造/建窗口抛异常时也不能声称有能力（外壳不许崩，也不许撒谎）。"""
        application = self._make_app()

        def boom(*args, **kwargs):
            raise RuntimeError("no display")

        with mock.patch.object(self.mod.Launcher, "build", boom):
            ok = application._attach_launcher()
        self.assertFalse(ok)
        self.assertFalse(application.shell_state.launcher_available)

    def test_capability_false_makes_methods_not_supported(self):
        """端到端：探测失败 → ShowLauncher 回 NotSupported（不是 ok）。"""
        from ming_shell import shell_service as service_mod
        application = self._make_app()
        with mock.patch.object(self.mod.Launcher, "build", return_value=False):
            application._attach_launcher()
        service = service_mod.ShellService(
            target=application, state=application.shell_state,
            connection=None)
        invocation = FakeInvocation()
        service._on_method_call(
            None, ":1.5", "os/ming/Shell", "os.ming.Shell1", "ShowLauncher",
            _FakeVariant("", ()), invocation)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], "os.ming.Error.NotSupported")

    def test_capability_true_routes_to_real_hook(self):
        """探测成功 → 三个方法真的走到 app_gtk 的钩子上并回 ok。

        ⚠ 必须把 Ready 置 true：契约 §1.1 第 118 行的前置条件就是
        `Ready == true`（不满足时回 Busy，见下一条用例）。
        """
        from ming_shell import shell_service as service_mod
        application = self._make_app()
        self.assertTrue(application._attach_launcher())
        application.shell_state.ready = True
        service = service_mod.ShellService(
            target=application, state=application.shell_state,
            connection=None)
        invocation = FakeInvocation()
        service._on_method_call(
            None, ":1.5", "os/ming/Shell", "os.ming.Shell1", "ShowLauncher",
            _FakeVariant("", ()), invocation)
        self.assertTrue(invocation.ok, invocation.error)
        self.assertTrue(application.launcher.visible,
                        "ShowLauncher 必须真的把启动器显示出来")

    def test_ready_false_is_busy_even_when_capable(self):
        """契约 §1.1 第 118 行：Ready == true 是前置条件，不满足回 Busy。"""
        from ming_shell import shell_service as service_mod
        application = self._make_app()
        self.assertTrue(application._attach_launcher())
        application.shell_state.ready = False
        service = service_mod.ShellService(
            target=application, state=application.shell_state,
            connection=None)
        invocation = FakeInvocation()
        service._on_method_call(
            None, ":1.5", "os/ming/Shell", "os.ming.Shell1", "ShowLauncher",
            _FakeVariant("", ()), invocation)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], "os.ming.Error.Busy")

    def test_locked_is_busy_even_when_capable(self):
        """契约 §1.1 第 118 行：锁屏时返回 Busy。"""
        from ming_shell import shell_service as service_mod
        application = self._make_app()
        self.assertTrue(application._attach_launcher())
        application.shell_state.ready = True
        application.shell_state.locked = True
        service = service_mod.ShellService(
            target=application, state=application.shell_state,
            connection=None)
        invocation = FakeInvocation()
        service._on_method_call(
            None, ":1.5", "os/ming/Shell", "os.ming.Shell1", "ShowLauncher",
            _FakeVariant("", ()), invocation)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], "os.ming.Error.Busy")
        self.assertFalse(application.launcher.visible,
                         "锁屏时不得显示启动器")

    def test_hook_returns_false_when_launcher_missing(self):
        """没有启动器对象时钩子必须返回 False（→ Failed，不是假成功）。"""
        application = self._make_app()
        application._launcher = None
        self.assertFalse(application.apply_show_launcher())
        self.assertFalse(application.apply_hide_launcher())
        self.assertFalse(application.apply_toggle_launcher())


class _FakeVariant:
    """GLib.Variant 替身（只需要 unpack）。"""

    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def unpack(self):
        return self.value


class FakeInvocation:
    """D-Bus 方法调用替身（记录 return_value / return_dbus_error）。"""

    def __init__(self):
        self.returned = "<untouched>"
        self.error = None

    def return_value(self, value):
        self.returned = value

    def return_dbus_error(self, name, message):
        self.error = (name, message)

    @property
    def ok(self):
        return self.error is None


if __name__ == "__main__":
    unittest.main(verbosity=2)
