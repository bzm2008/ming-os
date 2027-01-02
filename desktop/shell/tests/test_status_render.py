# 职责：顶栏状态区（panel.py）与 ShowDesktop 能力探测（app_gtk.py）的**接线自检**
#       —— 用假 gi 模块 import，验证"控件建没建、路由对不对、降级有没有崩"。
#       **不需要真 GTK、不需要 X、不需要 Linux**（macOS 上直接跑）。
# 契约：docs/design/ming-desktop-dbus-api.md §0.5（token）、§1.4（ShowDesktop）、
#       §2.1-§2.5（五个动作）
#       docs/design/ming-desktop-ewmh-matrix.md §2.9:234（全屏 → Busy）
#       docs/design/ming-desktop-config-schema.md §5（零字面色值）
# 状态：M3 第 3 步
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_status_render.py' -v
#
# ⚠ 这不是 GUI 验收，而是把"调用序列"钉死：
#   · 有人把三个状态槽位删成占位标签 → 这里红
#   · 有人把采集失败改成抛异常 → 这里红
#   · 有人把菜单项直接调 Session1 而不走确认/token → 这里红
#   · 有人把 Session1 不可达时的置灰去掉 → 这里红
# 真窗口/真图标主题/真 NetworkManager/PipeWire/电池必须在真 Linux + 真 X 上验
# （见交付说明的"未验证"清单）。
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import status_collect as collect_mod   # noqa: E402
from ming_shell import status_model as model           # noqa: E402


# ---------------------------------------------------------------------------
# 假 gi：记录每个控件与每次方法调用
# ---------------------------------------------------------------------------
class _Harness:
    def __init__(self):
        self.calls = []
        self.widgets = []
        self.timeouts = []
        self.removed = []

    def install(self):
        calls, widgets, timeouts, removed = (
            self.calls, self.widgets, self.timeouts, self.removed)

        class Rec:
            def __init__(self, *args, **kwargs):
                self.css_classes = []
                self.children = []
                self.tooltip = None
                self.visible = True
                self.sensitive = True
                self.child = None
                self.text = kwargs.get("label")
                self.icon_name = None
                self.handlers = {}
                self.kind = type(self).__name__
                widgets.append(self)

            def __getattr__(self, name):
                if name.startswith("_"):
                    raise AttributeError(name)

                def method(*args, **kwargs):
                    calls.append((name, args))
                    return None
                return method

            # -- 需要真实状态的少数几个 ------------------------------
            def add_css_class(self, name):
                self.css_classes.append(name)
                calls.append(("add_css_class", (name,)))

            def set_css_classes(self, names):
                self.css_classes = list(names)

            def has_css_class(self, name):
                return name in self.css_classes

            def set_tooltip_text(self, text):
                self.tooltip = text

            def set_visible(self, value):
                self.visible = bool(value)

            def set_sensitive(self, value):
                self.sensitive = bool(value)

            def set_child(self, child):
                self.child = child

            def append(self, child):
                self.children.append(child)

            def set_text(self, text):
                self.text = text
                calls.append(("set_text", (text,)))

            def set_from_icon_name(self, name):
                self.icon_name = name

            def connect(self, signal, handler=None, *args):
                self.handlers[signal] = handler
                return 1

            def popup(self):
                self.popped = True
                return True

            def popdown(self):
                self.popped = False
                return True

            def present(self):
                return None

            def get_realized(self):
                return True

            def get_surface(self):
                return None

            # -- 测试用 ----------------------------------------------
            def click(self):
                handler = self.handlers.get("clicked")
                if handler is None:
                    raise AssertionError("控件没有 clicked 处理器")
                return handler(self)

        class Label(Rec):
            def __init__(self, *args, **kwargs):
                Rec.__init__(self, *args, **kwargs)

        class Image(Rec):
            @classmethod
            def new_from_icon_name(cls, name):
                image = cls()
                image.icon_name = name
                return image

        class Monitor:
            def is_primary(self):
                return True

            def get_geometry(self):
                return types.SimpleNamespace(width=1280, height=800)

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

        class CssProvider(Rec):
            def load_from_data(self, data, length):
                calls.append(("load_from_data", (len(data),)))

        class StyleContext(Rec):
            @staticmethod
            def add_provider_for_display(display, provider, priority):
                calls.append(("add_provider_for_display", (priority,)))

        def _timeout_add(ms, callback):
            timeouts.append((ms, callback))
            return len(timeouts)

        fake_gi = types.ModuleType("gi")
        fake_gi.require_version = lambda *a: None
        repo = types.ModuleType("gi.repository")
        repo.Gtk = types.SimpleNamespace(
            Application=Rec, ApplicationWindow=Rec, Window=Rec, Box=Rec,
            Button=Rec, MenuButton=Rec, Popover=Rec, Label=Label, Image=Image,
            CssProvider=CssProvider, StyleContext=StyleContext,
            Orientation=types.SimpleNamespace(HORIZONTAL=0, VERTICAL=1),
            Align=types.SimpleNamespace(FILL=0, CENTER=1, START=2, END=3),
            STYLE_PROVIDER_PRIORITY_APPLICATION=600,
            get_major_version=lambda: 4, get_minor_version=lambda: 14,
            get_micro_version=lambda: 5,
        )
        repo.Gdk = types.SimpleNamespace(Display=Display)
        repo.GLib = types.SimpleNamespace(
            timeout_add=_timeout_add,
            source_remove=lambda source: removed.append(source),
            get_monotonic_time=lambda: 1000000,
            io_add_watch=lambda *a: 1,
            PRIORITY_DEFAULT=0,
            IOCondition=types.SimpleNamespace(IN=1, HUP=2),
            SOURCE_CONTINUE=True, SOURCE_REMOVE=False,
        )
        repo.Gio = types.SimpleNamespace(
            # 只给 FLAGS_NONE：与 GLib 2.68 的真实情况一致（见 test_shell1_service）。
            ApplicationFlags=types.SimpleNamespace(FLAGS_NONE=0),
            DBusCallFlags=types.SimpleNamespace(NONE=0),
            BusType=types.SimpleNamespace(SESSION=1),
        )
        fake_gi.repository = repo

        # ⚠ 只从 sys.modules 里 pop 不够：`from ming_shell import panel` 会命中
        # 包对象上缓存的那个**旧**模块属性（上一轮假 gi 建出来的），于是控件被
        # 记到上一个 harness 的列表里、断言"没有带该类的控件"。两处都要清。
        import ming_shell
        self.saved = {}
        self.saved_attrs = {}
        for name in ("gi", "gi.repository", "ming_shell.panel",
                     "ming_shell.app_gtk", "ming_shell.shell_service",
                     "ming_shell.tokens", "ming_shell.x11"):
            self.saved[name] = sys.modules.pop(name, None)
            attr = name.split(".")[-1]
            if name.startswith("ming_shell."):
                self.saved_attrs[attr] = getattr(ming_shell, attr, None)
                if hasattr(ming_shell, attr):
                    delattr(ming_shell, attr)
        sys.modules["gi"] = fake_gi
        sys.modules["gi.repository"] = repo

    def restore(self):
        for name, module in self.saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        import ming_shell
        for attr, module in getattr(self, "saved_attrs", {}).items():
            if module is not None:
                setattr(ming_shell, attr, module)

    # -- 查询辅助 -----------------------------------------------------
    def by_class(self, css_class):
        return [w for w in self.widgets if css_class in w.css_classes]

    def one_by_class(self, css_class):
        found = self.by_class(css_class)
        if not found:
            raise AssertionError("没有带 %s 类的控件" % css_class)
        return found[0]


# ---------------------------------------------------------------------------
# 假采集器（把 status_collect.StatusCollector 换成可控的输入）
# ---------------------------------------------------------------------------
class SpySession:
    def __init__(self, reachable=True, methods=None):
        self.reachable = reachable
        self.methods = list(methods or model.CONTRACT_SESSION_METHODS)
        self.calls = []

    def probe(self):
        return {"reachable": self.reachable, "methods": self.methods,
                "reason": "" if self.reachable else "会话服务未运行"}

    def call(self, method, token=None):
        self.calls.append((method, token))
        return True, "ok"


class FakeCollector:
    """与 StatusCollector 同形的假采集器：输入由测试指定。"""

    def __init__(self, network=None, volume=None, battery=None,
                 session=None, token_directory=None, power=None):
        self.network_raw = network or {"kind": "wired", "iface": "enp3s0"}
        self.volume_raw = volume or {"available": True, "level": 50,
                                     "muted": False}
        self.battery_raw = battery or {"present": True, "percent": 60,
                                       "state": "discharging"}
        self.session = session or SpySession()
        self.token_directory = token_directory
        self.power_raw = power or {"can_suspend": "yes",
                                   "can_hibernate": "no", "reason": ""}
        self.probes = 0
        self.power_probes = 0

    def network(self):
        return self.network_raw

    def volume(self):
        return self.volume_raw

    def battery(self):
        return self.battery_raw

    def probe_session(self):
        self.probes += 1
        return self.session.probe()

    def session_state(self):
        return self.session.probe()

    def probe_power(self):
        self.power_probes += 1
        return self.power_raw

    def snapshot(self, battery_raw=None):
        if battery_raw is not None:
            self.battery_raw = battery_raw
        return model.build_snapshot(self.network(), self.volume(),
                                    self.battery_raw, self.session.probe(),
                                    power_raw=self.power_raw)

    def dispatch(self, key):
        method = None
        for item_key, _label, name, _destructive in model.MENU_ACTIONS:
            if item_key == key:
                method = name
        if method is None:
            return False, "未知的菜单动作"
        token = "tok-%s" % key if method in model.TOKEN_REQUIRED_METHODS else None
        return self.session.call(method, token)


# ---------------------------------------------------------------------------
# ① 状态区控件
# ---------------------------------------------------------------------------
class StatusAreaTest(unittest.TestCase):
    def setUp(self):
        self.harness = _Harness()
        self.harness.install()
        from ming_shell import panel as panel_mod
        self.panel_mod = panel_mod

    def tearDown(self):
        self.harness.restore()

    def make_bar(self, collector=None):
        return self.panel_mod.TopBar(None, tokens=None,
                                     collector=collector or FakeCollector())

    def test_three_status_slots_are_built(self):
        """网络 / 音量 / 电池 三个控件都建了（不是占位标签）。"""
        bar = self.make_bar()
        for css in ("ming-status-network", "ming-status-volume",
                    "ming-status-battery"):
            widget = self.harness.one_by_class(css)
            self.assertEqual(widget.kind, "Rec")   # Button 替身
            self.assertIsNotNone(widget.child, "%s 没有图标+文案容器" % css)
        self.assertIs(bar._network_button,
                      self.harness.one_by_class("ming-status-network"))

    def test_power_menu_has_six_items(self):
        self.make_bar()
        keys = ("shutdown", "reboot", "suspend", "hibernate", "logout", "lock")
        for key in keys:
            self.harness.one_by_class("ming-power-%s" % key)
        power = self.harness.one_by_class("ming-status-power")
        self.assertEqual(power.kind, "Rec")

    def test_collection_failure_shows_unknown_not_crash(self):
        """三条源全失败 → 显示"未知"，不抛异常（降级路径）。"""
        collector = FakeCollector(
            network={"kind": "unknown", "reason": "读 /sys/class/net 失败"},
            volume={"available": False, "reason": "pactl 不可用"},
            battery={"present": False, "reason": "读不到电源信息"},
            session=SpySession(reachable=False))
        bar = self.make_bar(collector)
        changed = bar.refresh_status(battery=True, session=True)
        self.assertIn("network", changed)
        self.assertEqual(bar._network_label.text, "未知")
        self.assertEqual(bar._volume_label.text, "未知")
        self.assertFalse(bar._battery_button.visible)

    def test_network_rendering_uses_icon_semantics(self):
        collector = FakeCollector(network={"kind": "disconnected"})
        bar = self.make_bar(collector)
        bar.refresh_status()
        self.assertEqual(bar._network_image.icon_name, "network-offline-symbolic")
        self.assertEqual(bar._network_label.text, "未连接")

    def test_battery_visible_with_battery_hidden_without(self):
        bar = self.make_bar(FakeCollector(
            battery={"present": True, "percent": 60, "state": "discharging"}))
        bar.refresh_status(battery=True)
        self.assertTrue(bar._battery_button.visible)
        self.assertEqual(bar._battery_label.text, "60%")

        bar2 = self.make_bar(FakeCollector(battery={"present": False}))
        bar2.refresh_status(battery=True)
        self.assertFalse(bar2._battery_button.visible)

    def test_low_battery_uses_warning_token_class(self):
        """颜色只走令牌类名（零字面色值）。"""
        bar = self.make_bar(FakeCollector(
            battery={"present": True, "percent": 10, "state": "discharging"}))
        bar.refresh_status(battery=True)
        self.assertIn("ming-token-color-warning", bar._battery_label.css_classes)
        self.assertFalse(any("#" in name for name
                             in bar._battery_label.css_classes))

    def test_clicking_status_slot_opens_menu(self):
        bar = self.make_bar()
        bar._network_button.click()
        self.assertTrue(bar._status_button.popped)

    def test_no_redraw_when_nothing_changed(self):
        """状态没变 → 第二次刷新一个控件都不碰（不重复发/不闪）。"""
        collector = FakeCollector()
        bar = self.make_bar(collector)
        first = bar.refresh_status(battery=True, session=True)
        self.assertTrue(first)
        text_calls_before = len([c for c in self.harness.calls
                                 if c[0] == "set_text"])
        second = bar.refresh_status(battery=True, session=True)
        self.assertEqual(second, [])
        text_calls_after = len([c for c in self.harness.calls
                                if c[0] == "set_text"])
        self.assertEqual(text_calls_before, text_calls_after)

    def test_refresh_reports_changed_slots(self):
        bar = self.make_bar()
        self.assertEqual(bar.refresh_status(battery=True, session=True),
                         ["network", "volume", "battery", "menu"])

    def test_poll_intervals_are_not_aggressive(self):
        """任务书：网络/音量 ≥2 s、电池 ≥30 s。"""
        bar = self.make_bar()
        bar.start_status()
        intervals = [ms for ms, _cb in self.harness.timeouts]
        self.assertIn(collect_mod.NETWORK_POLL_MS, intervals)
        self.assertIn(collect_mod.BATTERY_POLL_MS, intervals)
        self.assertGreaterEqual(min(intervals), 2000)
        self.assertGreaterEqual(collect_mod.BATTERY_POLL_MS, 30000)

    def test_start_status_is_idempotent_and_stop_removes_sources(self):
        bar = self.make_bar()
        bar.start_status()
        bar.start_status()
        self.assertEqual(len(self.harness.timeouts), 3)
        bar.stop_status()
        self.assertEqual(len(self.harness.removed), 3)


# ---------------------------------------------------------------------------
# ② 关机菜单：置灰 + 路由到 Session1
# ---------------------------------------------------------------------------
class PowerMenuTest(unittest.TestCase):
    def setUp(self):
        self.harness = _Harness()
        self.harness.install()
        from ming_shell import panel as panel_mod
        self.panel_mod = panel_mod

    def tearDown(self):
        self.harness.restore()

    def make_bar(self, collector=None):
        return self.panel_mod.TopBar(None, tokens=None,
                                     collector=collector or FakeCollector())

    def test_unreachable_session_greys_out_everything_with_reason(self):
        """Session1 不可达 → 六项全灰 + 一行可见原因（不能点了没反应）。"""
        bar = self.make_bar(FakeCollector(session=SpySession(reachable=False)))
        bar.refresh_status(battery=True, session=True)
        for key in ("shutdown", "reboot", "suspend", "hibernate", "logout",
                    "lock"):
            button = bar._menu_buttons[key]
            self.assertFalse(button.sensitive, "%s 应该置灰" % key)
            self.assertIn("会话服务未运行", button.tooltip)
        self.assertTrue(bar._reason_label.visible)
        self.assertIn("会话服务未运行", bar._reason_label.text)

    def test_disabled_item_click_shows_reason_and_does_not_call(self):
        session = SpySession(reachable=False)
        bar = self.make_bar(FakeCollector(session=session))
        bar.refresh_status(battery=True, session=True)
        bar._menu_buttons["shutdown"].click()
        self.assertEqual(session.calls, [])
        self.assertTrue(bar._reason_label.visible)

    def test_suspend_routes_to_session_suspend(self):
        session = SpySession()
        bar = self.make_bar(FakeCollector(session=session))
        bar.refresh_status(battery=True, session=True)
        bar._menu_buttons["suspend"].click()
        self.assertEqual(session.calls, [("Suspend", None)])

    def test_lock_routes_to_session_lock(self):
        session = SpySession()
        bar = self.make_bar(FakeCollector(session=session))
        bar.refresh_status(battery=True, session=True)
        bar._menu_buttons["lock"].click()
        self.assertEqual(session.calls, [("Lock", None)])

    def test_shutdown_requires_confirmation_then_routes(self):
        """契约 §0.5：Logout/Reboot/Shutdown 必须经确认对话框 + 带 token。"""
        session = SpySession()
        bar = self.make_bar(FakeCollector(session=session))
        bar.refresh_status(battery=True, session=True)
        bar._menu_buttons["shutdown"].click()
        self.assertEqual(session.calls, [], "确认前不许调 Session1")
        self.assertTrue(bar._confirm_box.visible)
        self.assertIn("关机", bar._confirm_label.text)
        bar._confirm_ok_button.click()
        self.assertEqual(session.calls, [("Shutdown", "tok-shutdown")])

    def test_reboot_and_logout_route_after_confirmation(self):
        session = SpySession()
        bar = self.make_bar(FakeCollector(session=session))
        bar.refresh_status(battery=True, session=True)
        for key, method in (("reboot", "Reboot"), ("logout", "Logout")):
            bar._menu_buttons[key].click()
            bar._confirm_ok_button.click()
            self.assertEqual(session.calls[-1], (method, "tok-%s" % key))

    def test_native_power_waits_off_main_thread_and_dispatches_only_once(self):
        bar = self.make_bar()
        bar.refresh_status(battery=True, session=True)
        bar.collector.session = collect_mod.NativeSessionClient()
        bar.collector.dispatch = Mock(return_value=(False, "请求被拒绝"))
        with patch.object(self.panel_mod.threading, "Thread") as worker, \
                patch.object(self.panel_mod.GLib, "idle_add", create=True) as idle:
            bar._menu_buttons["reboot"].click()
            worker.assert_not_called()
            bar._confirm_ok_button.click()
            bar._confirm_ok_button.click()
            bar._menu_buttons["shutdown"].click()
            worker.return_value.start.assert_called_once_with()
            self.assertFalse(bar._menu_box.sensitive)
            bar.collector.dispatch.assert_not_called()
            params = worker.call_args.kwargs
            params["target"](*params["args"])
            bar.collector.dispatch.assert_called_once_with("reboot")
            self.assertFalse(bar._menu_box.sensitive)
            callback, *args = idle.call_args.args
            self.assertFalse(callback(*args))
            self.assertTrue(bar._menu_box.sensitive)
            self.assertEqual(bar._reason_label.text, "请求被拒绝")

    def test_confirm_cancel_does_not_call(self):
        session = SpySession()
        bar = self.make_bar(FakeCollector(session=session))
        bar.refresh_status(battery=True, session=True)
        bar._menu_buttons["reboot"].click()
        bar._confirm_box.children[1].click()      # 取消按钮
        self.assertEqual(session.calls, [])
        self.assertFalse(bar._confirm_box.visible)

    def test_hibernate_greyed_without_battery(self):
        session = SpySession(methods=list(model.CONTRACT_SESSION_METHODS)
                             + ["Hibernate"])
        bar = self.make_bar(FakeCollector(
            session=session, battery={"present": False},
            power={"can_suspend": "yes", "can_hibernate": "yes"}))
        bar.refresh_status(battery=True, session=True)
        self.assertFalse(bar._menu_buttons["hibernate"].sensitive)
        self.assertIn("没有电池", bar._menu_buttons["hibernate"].tooltip)

    def test_hibernate_greyed_at_low_battery(self):
        session = SpySession(methods=list(model.CONTRACT_SESSION_METHODS)
                             + ["Hibernate"])
        bar = self.make_bar(FakeCollector(
            session=session,
            battery={"present": True, "percent": 10, "state": "discharging"},
            power={"can_suspend": "yes", "can_hibernate": "yes"}))
        bar.refresh_status(battery=True, session=True)
        self.assertFalse(bar._menu_buttons["hibernate"].sensitive)
        self.assertIn("电量过低", bar._menu_buttons["hibernate"].tooltip)

    def test_hibernate_routes_when_supported_and_battery_ok(self):
        """六项都验证一遍路由：休眠在服务声明了它且电量够时走 Session1.Hibernate。"""
        session = SpySession(methods=list(model.CONTRACT_SESSION_METHODS)
                             + ["Hibernate"])
        bar = self.make_bar(FakeCollector(
            session=session,
            battery={"present": True, "percent": 60, "state": "discharging"},
            power={"can_suspend": "yes", "can_hibernate": "yes"}))
        bar.refresh_status(battery=True, session=True)
        bar._menu_buttons["hibernate"].click()
        self.assertEqual(session.calls, [("Hibernate", None)])

    def test_logind_no_greys_out_suspend(self):
        """契约 §7.2：CanSuspend() == "no" → 挂起置灰并给出原因。"""
        bar = self.make_bar(FakeCollector(power={"can_suspend": "no",
                                                "can_hibernate": "no"}))
        bar.refresh_status(battery=True, session=True)
        self.assertFalse(bar._menu_buttons["suspend"].sensitive)
        self.assertIn("不支持挂起", bar._menu_buttons["suspend"].tooltip)

    def test_logind_unknown_keeps_suspend_clickable(self):
        bar = self.make_bar(FakeCollector(power={"can_suspend": None,
                                                "can_hibernate": None}))
        bar.refresh_status(battery=True, session=True)
        self.assertTrue(bar._menu_buttons["suspend"].sensitive)

    def test_dispatch_failure_shows_reason(self):
        class FailingCollector(FakeCollector):
            def dispatch(self, key):
                return False, "会话服务拒绝了这个动作"

        bar = self.make_bar(FailingCollector())
        bar.refresh_status(battery=True, session=True)
        bar._menu_buttons["suspend"].click()
        self.assertTrue(bar._reason_label.visible)
        self.assertIn("拒绝", bar._reason_label.text)


# ---------------------------------------------------------------------------
# ③ ShowDesktop：能力探测（`_NET_SUPPORTED`）+ 全屏 Busy
# ---------------------------------------------------------------------------
class ShowDesktopCapabilityTest(unittest.TestCase):
    def setUp(self):
        self.harness = _Harness()
        self.harness.install()
        from ming_shell import app_gtk as app_gtk_mod
        from ming_shell import shell_model as shell_model_mod
        from ming_shell import x11 as x11_mod
        self.app_gtk = app_gtk_mod
        self.model = shell_model_mod
        self.x11 = x11_mod

    def tearDown(self):
        self.harness.restore()

    def test_capability_true_when_atom_is_declared(self):
        supported, detail = self.app_gtk.probe_wm_showing_desktop(
            reader=lambda: (["_NET_SUPPORTED", "_NET_SHOWING_DESKTOP"], "ok"))
        self.assertTrue(supported)
        self.assertIn("_NET_SHOWING_DESKTOP", detail)

    def test_capability_false_when_atom_is_absent(self):
        """属性存在不算能力：`_NET_SUPPORTED` 里没有就是没有。"""
        supported, detail = self.app_gtk.probe_wm_showing_desktop(
            reader=lambda: (["_NET_SUPPORTED", "_NET_WM_NAME"], "ok"))
        self.assertFalse(supported)
        self.assertIn("没有", detail)

    def test_capability_false_when_reader_raises(self):
        def boom():
            raise OSError("no display")

        supported, detail = self.app_gtk.probe_wm_showing_desktop(reader=boom)
        self.assertFalse(supported)
        self.assertIn("失败", detail)

    def test_wm_supports_showing_desktop_pure_helper(self):
        self.assertTrue(self.model.wm_supports_showing_desktop(
            ["_NET_SHOWING_DESKTOP"]))
        self.assertTrue(self.model.wm_supports_showing_desktop(
            [b"_NET_SHOWING_DESKTOP"]))
        self.assertFalse(self.model.wm_supports_showing_desktop(None))
        self.assertFalse(self.model.wm_supports_showing_desktop([]))
        self.assertFalse(self.model.wm_supports_showing_desktop(
            ["_NET_SHOWING_DESKTOP_X"]))

    def test_fullscreen_returns_busy(self):
        """EWMH §2.9:234 + 契约 §1.4：有全屏窗口 → Busy（不是 Unavailable）。"""
        state = self.model.ShellState(wm_showing_desktop=True,
                                      fullscreen_count=1)
        decision = self.model.decide_show_desktop(state)
        self.assertFalse(decision.ok)
        self.assertEqual(decision.error, "os.ming.Error.Busy")

    def test_fullscreen_busy_takes_precedence_over_capability(self):
        """前置条件先于能力判定：能力位 False 时也先报 Busy（可行动的原因）。"""
        state = self.model.ShellState(wm_showing_desktop=False,
                                      fullscreen_count=2)
        self.assertEqual(self.model.decide_show_desktop(state).error,
                         "os.ming.Error.Busy")

    def test_ok_when_capability_present_and_no_fullscreen(self):
        state = self.model.ShellState(wm_showing_desktop=True,
                                      fullscreen_count=0)
        self.assertTrue(self.model.decide_show_desktop(state).ok)

    def test_unavailable_when_capability_missing(self):
        state = self.model.ShellState(wm_showing_desktop=False,
                                      fullscreen_count=0)
        decision = self.model.decide_show_desktop(state)
        self.assertEqual(decision.error, "os.ming.Error.Unavailable")
        self.assertIn("_NET_SUPPORTED", decision.detail)

    def test_apply_show_desktop_returns_false_without_capability(self):
        app = self.app_gtk.ShellApplication()
        app._state.wm_showing_desktop = False
        self.assertFalse(app.apply_show_desktop())

    def test_media_keys_reuse_readback_only_in_an_open_center(self):
        app = self.app_gtk.ShellApplication()
        app._dock, app._osd = Mock(), Mock()
        status = app._dock.status
        status.center.get_visible.return_value = False
        result = dict(ok=True, level=62, label="内屏", target="display", muted=False)
        app._show_control("brightness", result)
        status._apply_reading.assert_not_called()
        status.center.get_visible.return_value = True
        app._show_control("brightness", result)
        status._apply_reading.assert_called_once_with("brightness", result)
        app._osd.show.assert_called_with("brightness", 62, device="内屏")
        app._dock = None
        app._show_control("volume", dict(result, label="耳机", target="headset"))
        app._osd.show.assert_called_with("volume", 62, device="耳机")

    def test_apply_show_desktop_sends_explicit_target_state(self):
        """切换 = 读当前状态 → 发**显式**目标值（0/1，不是取反）。"""
        app = self.app_gtk.ShellApplication()
        app._state.wm_showing_desktop = True
        sent = []
        original_read = self.x11.read_root_cardinal
        original_send = self.x11.send_showing_desktop
        try:
            self.x11.read_root_cardinal = lambda name: (0, "=0")
            self.x11.send_showing_desktop = lambda target: sent.append(target) or True
            self.assertTrue(app.apply_show_desktop())
            self.assertEqual(sent, [1])
            self.x11.read_root_cardinal = lambda name: (1, "=1")
            self.assertTrue(app.apply_show_desktop())
            self.assertEqual(sent, [1, 0])
        finally:
            self.x11.read_root_cardinal = original_read
            self.x11.send_showing_desktop = original_send

    def test_apply_show_desktop_unknown_state_requests_enter(self):
        app = self.app_gtk.ShellApplication()
        app._state.wm_showing_desktop = True
        sent = []
        original_read = self.x11.read_root_cardinal
        original_send = self.x11.send_showing_desktop
        try:
            self.x11.read_root_cardinal = lambda name: (None, "读不到")
            self.x11.send_showing_desktop = lambda target: sent.append(target) or True
            app.apply_show_desktop()
            self.assertEqual(sent, [1])
        finally:
            self.x11.read_root_cardinal = original_read
            self.x11.send_showing_desktop = original_send


if __name__ == "__main__":
    unittest.main(verbosity=2)
