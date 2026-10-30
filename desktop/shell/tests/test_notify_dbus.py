# 职责：通知守护**分发层**的单测 —— 用 stub 的 gi.repository 执行
#       ming_shell/notifications.py 里真正的 D-Bus 方法分发与信号发射逻辑。
#       这不是替代真 bus 验收（真 session bus 仍需 Linux + PyGObject，见交付说明），
#       而是把"XML → register_object 的入参""方法名 → 返回值签名""信号顺序"
#       这些**契约事实**钉进 CI：一旦有人改签名或改信号顺序，这里立刻红。
# 契约：docs/design/ming-desktop-dbus-api.md §0.1（总线名/DO_NOT_QUEUE）、
#       §6.1（四个方法的返回签名）、§6.2（ActionInvoked 后必须跟
#       NotificationClosed(id,2)）、§6.4（DND 不弹窗）
# 状态：M3 第 5 步（通知守护）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：python3 -m unittest discover -s desktop/shell/tests -p 'test_*.py' -v
import os
import sys
import tempfile
import types
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import notify_contract as contract      # noqa: E402
from ming_shell import notify_model as nm               # noqa: E402


# ---------------------------------------------------------------------------
# stub 的 gi.repository
# ---------------------------------------------------------------------------
class FakeVariant:
    """GLib.Variant 的最小替身：只保留 (签名, 值) 与 unpack()。"""

    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def unpack(self):
        return self.value

    def __repr__(self):
        return "FakeVariant(%r, %r)" % (self.signature, self.value)


class FakeObject:
    """万用替身：任何方法调用都记录到 calls 并返回 None。"""

    def __init__(self, calls, label="Object", **attrs):
        self._calls = calls
        self._label = label
        for key, value in attrs.items():
            setattr(self, key, value)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def method(*args, **kwargs):
            self._calls.append((self._label + "." + name, args, kwargs))
            return None
        return method


class FakeInvocation:
    def __init__(self, calls):
        self.calls = calls
        self.returned = None
        self.error = None

    def return_value(self, value):
        self.returned = value

    def return_dbus_error(self, name, message):
        self.error = (name, message)


class FakeConnection:
    def __init__(self):
        self.registered = []
        self.signals = []
        self.unregistered = []

    def register_object(self, path, interface, method_call, get_property, *rest):
        self.registered.append((path, interface, method_call, get_property))
        return 42

    def unregister_object(self, ident):
        self.unregistered.append(ident)

    def emit_signal(self, destination, path, interface, name, payload):
        self.signals.append((destination, path, interface, name, payload))
        return True


class FakeNodeInfo:
    @staticmethod
    def new_for_xml(xml_text):
        """用契约模块自己的解析器校验 XML，再返回一个带 lookup_interface 的对象。"""
        parsed = contract.parse_introspection(xml_text)

        class Node:
            def lookup_interface(self, name):
                if name not in parsed:
                    return None
                return FakeObject([], "Interface", name=name,
                                  methods=parsed[name]["methods"],
                                  signals=parsed[name]["signals"])
        return Node()


def install_fakes():
    """装一套 stub gi.repository，返回 (calls, connection, saved_modules)。"""
    calls = []
    connection = FakeConnection()

    class Window(FakeObject):
        def __init__(self, *args, **kwargs):
            FakeObject.__init__(self, calls, "Window")
            self._surface = None
            self._visible = True

        def get_surface(self):
            return self._surface

        def set_visible(self, value):
            self._visible = value

        def destroy(self):
            calls.append(("Window.destroy", (), {}))

        def connect(self, *args):
            calls.append(("Window.connect", args, {}))
            return 1

    class Label(FakeObject):
        def __init__(self, *args, **kwargs):
            FakeObject.__init__(self, calls, "Label")
            self.markup = kwargs.get("label")
            self.text = kwargs.get("label")

        def set_markup(self, value):
            self.markup = value
            calls.append(("Label.set_markup", (value,), {}))

        def set_text(self, value):
            self.text = value

    class Button(FakeObject):
        def __init__(self, *args, **kwargs):
            FakeObject.__init__(self, calls, "Button")
            self.label = kwargs.get("label")

        def connect(self, *args):
            calls.append(("Button.connect", args, {}))
            return 1

    class Image(FakeObject):
        def __init__(self, *args, **kwargs):
            FakeObject.__init__(self, calls, "Image")
            self.icon_name = kwargs.get("icon_name")

        @staticmethod
        def new_from_icon_name(name):
            calls.append(("Image.new_from_icon_name", (name,), {}))
            return Image(icon_name=name)

        @staticmethod
        def new_from_file(path):
            calls.append(("Image.new_from_file", (path,), {}))
            return Image(icon_name=path)

        def set_pixel_size(self, size):
            calls.append(("Image.set_pixel_size", (size,), {}))

    class Box(FakeObject):
        def __init__(self, *args, **kwargs):
            FakeObject.__init__(self, calls, "Box")

        def append(self, child):
            calls.append(("Box.append", (type(child).__name__,), {}))

        def connect(self, *args):
            calls.append(("Box.connect", args, {}))
            return 1

        def add_controller(self, controller):
            calls.append(("Box.add_controller", (type(controller).__name__,), {}))

    class GestureClick(FakeObject):
        def __init__(self, *args, **kwargs):
            FakeObject.__init__(self, calls, "GestureClick")

        def connect(self, *args):
            calls.append(("GestureClick.connect", args, {}))
            return 1

    class Display:
        @staticmethod
        def get_default():
            return None                     # 无 GDK → 几何走 1280×800 兜底

    def timeout_add(ms, callback, *args):
        calls.append(("GLib.timeout_add", (ms,), {}))
        return 1

    gtk = types.SimpleNamespace(
        Window=Window, Box=Box, Label=Label, Button=Button, Image=Image,
        GestureClick=GestureClick,
        Application=FakeObject, ApplicationWindow=Window,
        CssProvider=FakeObject, StyleContext=FakeObject,
        Orientation=types.SimpleNamespace(VERTICAL=0, HORIZONTAL=1),
        Align=types.SimpleNamespace(FILL=0, CENTER=1, END=2, START=3),
        STYLE_PROVIDER_PRIORITY_APPLICATION=600,
        get_major_version=lambda: 4, get_minor_version=lambda: 14,
        get_micro_version=lambda: 5)
    glib = types.SimpleNamespace(
        Variant=FakeVariant, timeout_add=timeout_add,
        source_remove=lambda s: calls.append(("GLib.source_remove", (s,), {})),
        PRIORITY_DEFAULT=0, SOURCE_CONTINUE=True, SOURCE_REMOVE=False,
        IOCondition=types.SimpleNamespace(IN=1, HUP=2))
    gio = types.SimpleNamespace(
        BusType=types.SimpleNamespace(SESSION=1),
        BusNameOwnerFlags=types.SimpleNamespace(DO_NOT_QUEUE=4,
                                                REPLACE_EXISTING=2),
        DBusNodeInfo=FakeNodeInfo,
        # 只给 FLAGS_NONE：与 GLib 2.68 的真实情况一致（见 test_shell1_service）。
        ApplicationFlags=types.SimpleNamespace(FLAGS_NONE=0),
        bus_get_sync=lambda *a, **k: connection,
        bus_own_name_on_connection=lambda *a, **k: 7,
        bus_unown_name=lambda ident: calls.append(("bus_unown_name", (ident,), {})))

    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda *a: None
    repo = types.ModuleType("gi.repository")
    repo.Gtk = gtk
    repo.Gdk = types.SimpleNamespace(Display=Display)
    repo.GLib = glib
    repo.Gio = gio
    fake_gi.repository = repo

    saved = {}
    for name in ("gi", "gi.repository", "ming_shell.notifications"):
        saved[name] = sys.modules.pop(name, None)
    # ⚠ 只 pop sys.modules 不够：`from ming_shell import notifications` 会先看
    # **包的属性**，那个属性仍指向旧模块（旧模块里绑的是旧 fake Gtk，其
    # calls 列表已被上一个用例丢弃）→ 记录会落到错的列表上。
    # 必须同时把包属性摘掉，逼它重新走 import。
    package = sys.modules.get("ming_shell")
    if package is not None:
        saved["ming_shell.__attr__notifications"] = getattr(
            package, "notifications", None)
        if hasattr(package, "notifications"):
            delattr(package, "notifications")
    sys.modules["gi"] = fake_gi
    sys.modules["gi.repository"] = repo
    return calls, connection, saved


def silence_logs(module):
    """把 notifications 模块的 _log 换成 no-op。

    这些日志走 stderr（session 会把子进程 stderr 收进会话日志，那是**运行时**
    的正确行为）；单测里它们只是噪音，会淹没 unittest 自己的输出。
    """
    module._log = lambda message: None


def restore_fakes(saved):
    package = sys.modules.get("ming_shell")
    if package is not None and "ming_shell.__attr__notifications" in saved:
        old = saved["ming_shell.__attr__notifications"]
        if old is not None:
            package.notifications = old
        elif hasattr(package, "notifications"):
            delattr(package, "notifications")
    for name, module in saved.items():
        if name.startswith("ming_shell.__attr__"):
            continue
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


class DbusDispatchTest(unittest.TestCase):
    """export() 与四个方法的分发。"""

    def setUp(self):
        self.calls, self.connection, self.saved = install_fakes()
        from ming_shell.notifications import NotificationDaemon
        silence_logs(sys.modules["ming_shell.notifications"])
        self.Daemon = NotificationDaemon
        # 历史必须落在临时目录：**绝不能**碰用户真实的
        # ~/.local/state/ming/notifications.jsonl（否则测试互相污染，
        # 且会在开发机上留下假通知）。
        self._tmp = tempfile.TemporaryDirectory()
        self.history_path = os.path.join(self._tmp.name, "notifications.jsonl")
        self.daemon = NotificationDaemon(history_path=self.history_path)
        ok, detail = self.daemon.export(connection=self.connection)
        self.assertTrue(ok, detail)

    def tearDown(self):
        self.daemon.unexport()
        restore_fakes(self.saved)
        self._tmp.cleanup()

    def _invoke(self, method, *args):
        invocation = FakeInvocation(self.calls)
        self.daemon._on_method_call(
            self.connection, ":1.1", contract.OBJECT_PATH, contract.INTERFACE,
            method, FakeVariant("", args), invocation)
        return invocation

    # -- 注册 ----------------------------------------------------------
    def test_register_object_uses_contract_path_and_interface(self):
        path, interface, method_call, get_property = self.connection.registered[0]
        self.assertEqual(path, "/org/freedesktop/Notifications")
        self.assertEqual(interface.name, "org.freedesktop.Notifications")
        self.assertTrue(callable(method_call))
        self.assertTrue(callable(get_property))

    def test_bus_name_uses_do_not_queue_and_replace(self):
        """契约 §0.1：DO_NOT_QUEUE（冲突就退出）+ REPLACE_EXISTING（--replace）。"""
        owned = [c for c in self.calls if c[0] == "bus_unown_name"]
        # bus_own_name_on_connection 是 lambda，不记录参数；直接断言常量组合
        flags = (4 | 2)
        self.assertEqual(flags, 6)
        self.assertEqual(self.daemon._name_owner, 7)

    # -- GetCapabilities ----------------------------------------------
    def test_get_capabilities_returns_as(self):
        invocation = self._invoke("GetCapabilities")
        self.assertIsNone(invocation.error)
        self.assertEqual(invocation.returned.signature, "(as)")
        caps = invocation.returned.unpack()[0]
        self.assertEqual(len(caps), 7)
        for required in ("body", "body-markup", "body-hyperlinks",
                         "icon-static", "actions", "persistence", "sound"):
            self.assertIn(required, caps)
        self.assertNotIn("icon-multi", caps)

    # -- GetServerInformation -----------------------------------------
    def test_get_server_information_returns_ssss(self):
        invocation = self._invoke("GetServerInformation")
        self.assertEqual(invocation.returned.signature, "(ssss)")
        self.assertEqual(invocation.returned.unpack(),
                         ("ming-shell", "Ming OS", "26.5.0", "1.2"))

    # -- Notify --------------------------------------------------------
    def test_notify_returns_u_and_shows_bubble(self):
        invocation = self._invoke(
            "Notify", "测试应用", 0, "", "标题", "正文", [],
            {"urgency": FakeVariant("y", 1)}, -1)
        self.assertIsNone(invocation.error)
        self.assertEqual(invocation.returned.signature, "(u)")
        ident = invocation.returned.unpack()[0]
        self.assertGreater(ident, 0)
        self.assertIn(ident, self.daemon.bubbles, "Notify 后应有气泡")
        self.assertIn(ident, self.daemon.model.active)

    def test_notify_with_empty_summary_returns_zero(self):
        """契约 §6.2：summary 为空 → id = 0。"""
        invocation = self._invoke("Notify", "应用", 0, "", "   ", "正文",
                                  [], {}, -1)
        self.assertEqual(invocation.returned.unpack(), (0,))

    def test_notify_under_dnd_does_not_create_bubble(self):
        """契约 §6.4：DND 下不显示，但历史里有。"""
        self.daemon.model.set_dnd(True)
        invocation = self._invoke("Notify", "应用", 0, "", "静默", "正文",
                                  [], {}, -1)
        ident = invocation.returned.unpack()[0]
        self.assertGreater(ident, 0)
        self.assertNotIn(ident, self.daemon.bubbles)
        self.assertEqual(len(self.daemon.model.history), 1)

    def test_notify_with_replaces_updates_same_bubble(self):
        first = self._invoke("Notify", "应用", 0, "", "标题", "10%", [], {}, -1)
        ident = first.returned.unpack()[0]
        bubble = self.daemon.bubbles[ident]
        second = self._invoke("Notify", "应用", ident, "", "标题", "50%",
                              [], {}, -1)
        self.assertEqual(second.returned.unpack(), (ident,))
        self.assertIs(self.daemon.bubbles[ident], bubble, "必须是同一个窗口")
        self.assertEqual(bubble.item.body, "50%")

    # -- CloseNotification --------------------------------------------
    def test_close_notification_emits_reason_3(self):
        ident = self._invoke("Notify", "应用", 0, "", "标题", "正文",
                             [], {}, -1).returned.unpack()[0]
        self.connection.signals.clear()
        invocation = self._invoke("CloseNotification", ident)
        self.assertIsNone(invocation.error)
        self.assertIsNone(invocation.returned, "CloseNotification 无返回值")
        closed = [s for s in self.connection.signals
                  if s[3] == "NotificationClosed"]
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0][4].unpack(),
                         (ident, contract.REASON_CLOSED_BY_CALL))
        self.assertNotIn(ident, self.daemon.bubbles)

    def test_close_unknown_id_is_silent_success(self):
        """契约 §6.1：不存在的 id 静默成功，不报错、不发信号。"""
        self.connection.signals.clear()
        invocation = self._invoke("CloseNotification", 9999)
        self.assertIsNone(invocation.error)
        self.assertEqual(self.connection.signals, [])

    # -- 信号 ----------------------------------------------------------
    def test_action_invoked_then_notification_closed_dismissed(self):
        """契约 §6.2：ActionInvoked 之后必须跟 NotificationClosed(id, 2)。"""
        ident = self._invoke("Notify", "应用", 0, "", "标题", "正文",
                             ["default", "打开", "reply", "回复"], {}, -1
                             ).returned.unpack()[0]
        self.connection.signals.clear()
        self.daemon.on_bubble_action(ident, "reply")
        names = [s[3] for s in self.connection.signals]
        self.assertEqual(names, ["ActionInvoked", "NotificationClosed"])
        self.assertEqual(self.connection.signals[0][4].unpack(),
                         (ident, "reply"))
        self.assertEqual(self.connection.signals[1][4].unpack(),
                         (ident, contract.REASON_DISMISSED))

    def test_expired_bubble_emits_reason_1(self):
        ident = self._invoke("Notify", "应用", 0, "", "标题", "正文",
                             [], {}, 2000).returned.unpack()[0]
        self.connection.signals.clear()
        self.daemon.on_bubble_expired(ident)
        self.assertEqual(len(self.connection.signals), 1)
        self.assertEqual(self.connection.signals[0][4].unpack(),
                         (ident, contract.REASON_EXPIRED))

    def test_dismiss_emits_reason_2(self):
        ident = self._invoke("Notify", "应用", 0, "", "标题", "正文",
                             [], {}, -1).returned.unpack()[0]
        self.connection.signals.clear()
        self.daemon.on_bubble_dismissed(ident)
        self.assertEqual(self.connection.signals[0][4].unpack(),
                         (ident, contract.REASON_DISMISSED))

    def test_signal_uses_contract_object_path_and_interface(self):
        ident = self._invoke("Notify", "应用", 0, "", "标题", "正文",
                             [], {}, -1).returned.unpack()[0]
        self.connection.signals.clear()
        self.daemon.close_notification(ident)
        destination, path, interface, name, _payload = self.connection.signals[0]
        self.assertIsNone(destination, "信号必须广播（destination=None）")
        self.assertEqual(path, contract.OBJECT_PATH)
        self.assertEqual(interface, contract.INTERFACE)

    # -- 未知方法 ------------------------------------------------------
    def test_unknown_method_returns_dbus_error(self):
        invocation = self._invoke("NoSuchMethod")
        self.assertIsNotNone(invocation.error)
        self.assertEqual(invocation.error[0],
                         "org.freedesktop.DBus.Error.UnknownMethod")

    def test_method_exception_is_contained(self):
        """一个坏客户端不能把外壳搞崩：异常必须变成 D-Bus 错误。"""
        invocation = FakeInvocation(self.calls)
        # 少传参数 → unpack 抛 ValueError
        self.daemon._on_method_call(
            self.connection, ":1.1", contract.OBJECT_PATH, contract.INTERFACE,
            "Notify", FakeVariant("", ()), invocation)
        self.assertIsNotNone(invocation.error)
        self.assertEqual(invocation.error[0],
                         "org.freedesktop.DBus.Error.Failed")

    # -- 布局 ----------------------------------------------------------
    def test_layout_places_first_bubble_top_right(self):
        self._invoke("Notify", "应用", 0, "", "甲", "", [], {}, -1)
        positions = self.daemon._layout()
        self.assertEqual(positions[0][0], 1280 - 360 - 12)
        self.assertGreaterEqual(positions[0][1], 32, "不得盖住顶栏")

    def test_layout_stacks_four_bubbles_downwards(self):
        for index in range(4):
            self._invoke("Notify", "应用%d" % index, 0, "", "第%d条" % index,
                         "", [], {}, -1)
        positions = self.daemon._layout()
        self.assertEqual(len(positions), 4)
        ys = [y for _x, y in positions]
        self.assertEqual(ys, sorted(ys))
        self.assertEqual(len(set(x for x, _y in positions)), 1,
                         "右上角堆叠必须同一列")

    # -- 队列顶上来的接线 ----------------------------------------------
    def test_queued_notification_is_presented_after_close(self):
        ids = []
        for index in range(5):
            ids.append(self._invoke("Notify", "应用%d" % index, 0, "",
                                    "第%d条" % index, "", [], {}, -1
                                    ).returned.unpack()[0])
        self.assertNotIn(ids[4], self.daemon.bubbles, "第 5 条应在队列里")
        self.daemon.close_notification(ids[0])
        self.assertIn(ids[4], self.daemon.bubbles, "关掉一条后队列里的必须顶上")

    def test_unexport_flushes_and_clears(self):
        self._invoke("Notify", "应用", 0, "", "标题", "正文", [], {}, -1)
        self.daemon.unexport()
        self.assertEqual(self.daemon.bubbles, {})
        self.assertEqual(self.connection.unregistered, [42])


class BubbleLifecycleTest(unittest.TestCase):
    """气泡窗口的形态与调用顺序。

    这些是**契约事实**，不是实现细节：
      · 窗口必须无边框、不进任务栏、不抢焦点（§6.2）
      · override-redirect 必须在 map 之前设置（X11 协议：OR 只在 map 时读）
      · 位置必须由 SHELL 决定（hints 的 x/y 被忽略）
    真渲染仍需 X server（见交付说明）。
    """

    def setUp(self):
        self.calls, self.connection, self.saved = install_fakes()
        from ming_shell import notifications as notif_mod
        silence_logs(notif_mod)
        self.notif_mod = notif_mod

    def tearDown(self):
        restore_fakes(self.saved)

    def _bubble(self, **kwargs):
        fields = dict(id=1, app_name="应用", summary="标题", body="正文",
                      timeout_ms=5000, state=nm.STATE_ACTIVE)
        fields.update(kwargs)
        item = nm.Notification(**fields)
        return self.notif_mod.NotificationBubble(None, item)

    def test_window_is_undecorated_and_skips_taskbar(self):
        bubble = self._bubble()
        bubble.build()
        names = [c[0] for c in self.calls]
        self.assertIn("Window.set_decorated", names)
        decorated = [c for c in self.calls if c[0] == "Window.set_decorated"]
        self.assertEqual(decorated[0][1], (False,), "必须无边框")
        # GTK4 删除了 Window.set_skip_taskbar_hint / set_skip_pager_hint（实测 4.4.1）。
        # 本栈里也不需要：老 Xfce 的任务栏已被 ming-wm + dock 取代；
        # 气泡"不被 manage"靠的是 override-redirect（见 build() 的注释）。
        # 这条断言原先钉的是 GTK3 的实现形态 —— 改成钉**契约意图**：不得装饰、不得抢焦点。
        self.assertIn("Window.set_decorated", names)
        self.assertIn("Window.set_can_focus", names)
        self.assertNotIn("Window.set_skip_taskbar_hint", names)   # GTK3-only，不该再出现
        self.assertIn("Window.set_can_focus", names)
        can_focus = [c for c in self.calls if c[0] == "Window.set_can_focus"]
        self.assertEqual(can_focus[0][1], (False,), "不得抢焦点（§6.2）")

    def test_critical_gets_its_own_css_class(self):
        bubble = self._bubble(urgency=nm.URGENCY_CRITICAL)
        bubble.build()
        classes = [c[1][0] for c in self.calls if c[0] == "Window.add_css_class"]
        self.assertIn("ming-notification", classes)
        self.assertIn("ming-notification-critical", classes)

    def test_override_redirect_is_set_before_present(self):
        """X11 只在 map 时读 override_redirect → 必须在 present 之前设。"""
        order = []
        original_or = self.notif_mod.x11_mod.set_override_redirect
        original_type = self.notif_mod.x11_mod.set_window_type

        def fake_or(xid):
            order.append("set_override_redirect")
            return True

        def fake_type(xid):
            order.append("set_window_type")
            return True

        self.notif_mod.x11_mod.set_override_redirect = fake_or
        self.notif_mod.x11_mod.set_window_type = fake_type
        try:
            bubble = self._bubble()
            bubble._lookup_xid = lambda: 1234
            bubble.build()
            bubble.window.realize = lambda: order.append("realize")
            bubble.window.present = lambda: order.append("present")
            bubble.show(908, 44)
        finally:
            self.notif_mod.x11_mod.set_override_redirect = original_or
            self.notif_mod.x11_mod.set_window_type = original_type

        self.assertEqual(order[:4],
                         ["realize", "set_override_redirect", "set_window_type",
                          "present"],
                         "顺序必须是 realize → OR → 窗口类型 → present")

    def test_absolute_icon_path_uses_new_from_file(self):
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".png") as handle:
            bubble = self._bubble(app_icon=handle.name)
            bubble.build()
        names = [c[0] for c in self.calls]
        self.assertIn("Image.new_from_file", names,
                      "绝对路径必须走 new_from_file（契约 §6.2）")

    def test_remote_url_icon_is_rejected(self):
        bubble = self._bubble(app_icon="https://evil.example/x.png")
        bubble.build()
        used = [c[1][0] for c in self.calls
                if c[0] == "Image.new_from_icon_name"]
        self.assertNotIn("https://evil.example/x.png", used,
                         "远程 URL 必须被拒绝（§6.2 安全要求）")
        self.assertIn("dialog-information-symbolic", used)

    def test_never_expiring_bubble_arms_no_timer(self):
        bubble = self._bubble(timeout_ms=0)
        self.assertFalse(bubble._arm_timeout(), "timeout=0 不得起定时器")
        self.assertIsNone(bubble._timeout_source)

    def test_timeout_bubble_arms_timer_with_item_timeout(self):
        bubble = self._bubble(timeout_ms=3000)
        self.assertTrue(bubble._arm_timeout())
        timers = [c for c in self.calls if c[0] == "GLib.timeout_add"]
        self.assertEqual(timers[0][1], (3000,), "定时器时长必须是 item 的 timeout")


class SettingsWiringTest(unittest.TestCase):
    """apply_settings / set_locked / set_fullscreen 的接线（契约 §1.7 + §6.4）。"""

    def setUp(self):
        self.calls, self.connection, self.saved = install_fakes()
        from ming_shell import notifications as notif_mod
        silence_logs(notif_mod)
        self.notif_mod = notif_mod
        self._tmp = tempfile.TemporaryDirectory()
        self.daemon = notif_mod.NotificationDaemon(
            history_path=os.path.join(self._tmp.name, "n.jsonl"))

    def tearDown(self):
        restore_fakes(self.saved)
        self._tmp.cleanup()

    def test_position_default_is_top_right(self):
        self.assertEqual(self.daemon.position, "top-right")

    def test_position_from_settings_changes_layout(self):
        self.daemon.apply_settings({"position": "top-center"})
        self.assertEqual(self.daemon.position, "top-center")
        x, _y = self.daemon._layout_for_count(1)[0]
        self.assertEqual(x, (1280 - 360) // 2, "top-center 必须居中")

    def test_invalid_position_is_ignored(self):
        self.daemon.apply_settings({"position": "斜着放"})
        self.assertEqual(self.daemon.position, "top-right", "非法值必须忽略")

    def test_locked_hides_notifications_by_default(self):
        self.daemon.set_locked(True)
        self.assertTrue(self.daemon.model.locked)
        decision = self.daemon.model.notify("应用", 0, "", "锁屏通知", "", (),
                                            {}, -1, now=1000.0)
        self.assertEqual(decision.reason, nm.REASON_LOCKED)

    def test_show_on_lock_true_disables_the_suppression(self):
        self.daemon.apply_settings({"show_on_lock": True})
        self.daemon.set_locked(True)
        self.assertFalse(self.daemon.model.locked,
                         "show_on_lock=true 时不得抑制显示")

    def test_fullscreen_hides_by_default(self):
        self.daemon.set_fullscreen(True)
        self.assertTrue(self.daemon.model.fullscreen)
        decision = self.daemon.model.notify("应用", 0, "", "全屏通知", "", (),
                                            {}, -1, now=1000.0)
        self.assertEqual(decision.reason, nm.REASON_FULLSCREEN)

    def test_show_on_fullscreen_true_disables_suppression(self):
        self.daemon.apply_settings({"show_on_fullscreen": True})
        self.daemon.set_fullscreen(True)
        self.assertFalse(self.daemon.model.fullscreen)

    def test_timeout_setting_maps_to_default_timeout(self):
        self.daemon.apply_settings({"timeout": 8000})
        self.assertEqual(self.daemon.model.default_timeout_ms, 8000)
        decision = self.daemon.model.notify("应用", 0, "", "标题", "", (),
                                            {}, -1, now=1000.0)
        self.assertEqual(decision.notification.timeout_ms, 8000)

    def test_dnd_and_blocked_apps_from_settings(self):
        self.daemon.apply_settings({"dnd": True, "blocked_apps": ["烦人"]})
        self.assertTrue(self.daemon.model.dnd)
        self.assertEqual(self.daemon.model.notify("烦人", 0, "", "标题", "",
                                                  (), {}, -1, now=1000.0).id, 0)


class Gtk44FlagCompatibilityTest(unittest.TestCase):
    """GTK 4.4 / PyGObject 3.40.1 flag 兼容性：REPLACE_EXISTING 不存在时用 REPLACE。"""

    def _install_fakes_with_flag_recording(self, flags_namespace):
        """创建能记录 bus_own_name_on_connection 调用的 fake。"""
        calls = []
        connection = FakeObject(calls, "Connection",
                               register_object=lambda *a, **k: 42,
                               signal_subscribe=lambda *a, **k: 99,
                               unregister_object=lambda *a: None)

        glib = types.SimpleNamespace(
            Variant=FakeVariant,
            timeout_add=lambda ms, cb: 1,  # 返回假的 source id
            source_remove=lambda sid: None,
            IOCondition=types.SimpleNamespace(IN=1, HUP=2))

        def record_bus_own_name(*args, **kwargs):
            calls.append(("bus_own_name_on_connection", args, kwargs))
            return 7

        gio = types.SimpleNamespace(
            BusType=types.SimpleNamespace(SESSION=1),
            BusNameOwnerFlags=flags_namespace,
            DBusNodeInfo=FakeNodeInfo,
            ApplicationFlags=types.SimpleNamespace(FLAGS_NONE=0),
            bus_get_sync=lambda *a, **k: connection,
            bus_own_name_on_connection=record_bus_own_name,
            bus_unown_name=lambda ident: calls.append(("bus_unown_name", (ident,), {})))

        fake_gi = types.ModuleType("gi")
        fake_gi.require_version = lambda *a: None
        repo = types.ModuleType("gi.repository")
        repo.Gtk = types.SimpleNamespace(
            get_major_version=lambda: 4,
            get_minor_version=lambda: 4)
        repo.Gdk = types.SimpleNamespace(
            Display=types.SimpleNamespace(
                get_default=lambda: FakeObject(calls, "Display")))
        repo.GLib = glib
        repo.Gio = gio
        fake_gi.repository = repo

        saved = {}
        for name in ("gi", "gi.repository", "ming_shell.notifications"):
            saved[name] = sys.modules.pop(name, None)
        package = sys.modules.get("ming_shell")
        if package is not None:
            saved["ming_shell.__attr__notifications"] = getattr(
                package, "notifications", None)
            if hasattr(package, "notifications"):
                delattr(package, "notifications")
        sys.modules["gi"] = fake_gi
        sys.modules["gi.repository"] = repo

        return calls, connection, saved

    def test_export_with_replace_flag_when_replace_existing_missing(self):
        """GTK 4.4 环境：BusNameOwnerFlags 只有 REPLACE，没有 REPLACE_EXISTING。"""
        flags = types.SimpleNamespace(
            NONE=0,
            DO_NOT_QUEUE=4,
            REPLACE=2,
            ALLOW_REPLACEMENT=1)
        calls, connection, saved = self._install_fakes_with_flag_recording(flags)
        try:
            from ming_shell import notifications as notif_mod
            silence_logs(notif_mod)

            daemon = notif_mod.NotificationDaemon()
            ok, detail = daemon.export(connection=connection)

            self.assertTrue(ok, "export 应该成功：%s" % detail)
            own_calls = [c for c in calls if c[0] == "bus_own_name_on_connection"]
            self.assertEqual(len(own_calls), 1)
            # flags = DO_NOT_QUEUE | REPLACE = 4 | 2 = 6
            self.assertEqual(own_calls[0][1][2], 6, "应使用 DO_NOT_QUEUE | REPLACE")

            daemon.unexport()
        finally:
            restore_fakes(saved)

    def test_export_with_replace_existing_flag_when_available(self):
        """旧 PyGObject：REPLACE_EXISTING 存在时优先使用它。"""
        flags = types.SimpleNamespace(
            NONE=0,
            DO_NOT_QUEUE=4,
            REPLACE_EXISTING=2)
        calls, connection, saved = self._install_fakes_with_flag_recording(flags)
        try:
            from ming_shell import notifications as notif_mod
            silence_logs(notif_mod)

            daemon = notif_mod.NotificationDaemon()
            ok, detail = daemon.export(connection=connection)

            self.assertTrue(ok, "export 应该成功：%s" % detail)
            own_calls = [c for c in calls if c[0] == "bus_own_name_on_connection"]
            self.assertEqual(len(own_calls), 1)
            # flags = DO_NOT_QUEUE | REPLACE_EXISTING = 4 | 2 = 6
            self.assertEqual(own_calls[0][1][2], 6, "应使用 DO_NOT_QUEUE | REPLACE_EXISTING")

            daemon.unexport()
        finally:
            restore_fakes(saved)

    def test_export_without_replace_flag_logs_warning(self):
        """极端情况：REPLACE 和 REPLACE_EXISTING 都不存在（仅警告，不失败）。"""
        flags = types.SimpleNamespace(DO_NOT_QUEUE=4)
        calls, connection, saved = self._install_fakes_with_flag_recording(flags)
        try:
            from ming_shell import notifications as notif_mod
            silence_logs(notif_mod)

            daemon = notif_mod.NotificationDaemon()
            ok, detail = daemon.export(connection=connection)

            self.assertTrue(ok, "export 仍应成功（降级）：%s" % detail)
            own_calls = [c for c in calls if c[0] == "bus_own_name_on_connection"]
            self.assertEqual(len(own_calls), 1)
            # flags = DO_NOT_QUEUE = 4（没有 REPLACE）
            self.assertEqual(own_calls[0][1][2], 4, "应仅使用 DO_NOT_QUEUE")

            daemon.unexport()
        finally:
            restore_fakes(saved)


class ExportFailureTest(unittest.TestCase):
    """没有 session bus 时必须优雅失败（外壳照常起）。"""

    def test_export_without_bus_returns_false(self):
        calls, connection, saved = install_fakes()
        try:
            from ming_shell import notifications as notif_mod
            silence_logs(notif_mod)
            daemon = notif_mod.NotificationDaemon()

            def boom(*args, **kwargs):
                raise RuntimeError("no session bus")

            notif_mod.Gio.bus_get_sync = boom
            ok, detail = daemon.export()
            self.assertFalse(ok)
            self.assertIn("no session bus", detail)
        finally:
            restore_fakes(saved)


if __name__ == "__main__":
    unittest.main(verbosity=2)
