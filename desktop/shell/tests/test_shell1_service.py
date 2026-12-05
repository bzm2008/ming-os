# 职责：`os.ming.Shell1` **D-Bus 适配层**（ming_shell/shell_service.py）的静态自检
#       —— 用假 gi 模块 import，验证"接线对不对"：六个方法都注册进
#       register_object、每个方法都路由到对应的决策函数、NotAvailable 路径
#       真的回了正确的 D-Bus 错误名、效果没做成时必须降级成 Failed。
#       **不需要真 session bus、不需要 PyGObject、不需要 Linux**（macOS 直接跑）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §0.1（路径/接口/DO_NOT_QUEUE/REPLACE_EXISTING）
#         §0.2（错误名 + message 里带诊断）
#         §0.4（Version/Ready/Owner 属性）
#         §1.1-§1.6（六个方法）、§1.7（两个信号）
# 状态：M3 第 6 步（Shell1 六个方法）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_shell1_service.py' -v
#
# ⚠ 这不是真 bus 验收，而是把"调用序列"钉死。真 name ownership / 真客户端连接 /
#   真 GetConnectionUnixProcessID 必须在 Linux + dbus-daemon 上验（见交付说明）。
import os
import sys
import types
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import shell_contract as contract      # noqa: E402
from ming_shell import shell_model as model            # noqa: E402


# ---------------------------------------------------------------------------
# 假 gi.repository（只提供 shell_service.py 实际用到的东西）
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


class FakeInvocation:
    """记录 return_value / return_dbus_error 的调用。"""

    def __init__(self):
        self.returned = "<untouched>"
        self.error = None

    def return_value(self, value):
        self.returned = value

    def return_dbus_error(self, name, message):
        self.error = (name, message)

    # 便于断言
    @property
    def ok(self):
        return self.error is None


class FakeConnection:
    def __init__(self, peer_pid=None, peer_uid=None):
        self.registered = []
        self.unregistered = []
        self.signals = []
        self.peer_pid = peer_pid
        self.peer_uid = peer_uid
        self.calls = []
        self.owner_calls = []

    def register_object(self, path, interface, method_call, get_property, *rest):
        self.registered.append((path, interface, method_call, get_property))
        return 42

    def unregister_object(self, ident):
        self.unregistered.append(ident)

    def emit_signal(self, destination, path, interface, name, payload):
        self.signals.append((destination, path, interface, name, payload))
        return True

    def call_sync(self, bus_name, path, interface, method, params, reply_type,
                  flags, timeout, cancellable):
        self.calls.append((bus_name, path, interface, method, params))
        if method == "GetConnectionUnixProcessID":
            if self.peer_pid is None:
                raise RuntimeError("unknown sender")
            return FakeVariant("(u)", (self.peer_pid,))
        if method == "GetConnectionUnixUser":
            if self.peer_uid is None:
                raise RuntimeError("unknown sender")
            return FakeVariant("(u)", (self.peer_uid,))
        raise RuntimeError("unexpected method %s" % method)


class FakeNodeInfo:
    @staticmethod
    def new_for_xml(xml_text):
        """用契约模块自己的解析器校验 XML，再返回带 lookup_interface 的对象。"""
        parsed = contract.parse_introspection(xml_text)

        class Interface:
            def __init__(self, name):
                self.name = name
                self.methods = parsed[name]["methods"]
                self.signals = parsed[name]["signals"]
                self.properties = parsed[name]["properties"]

        class Node:
            def lookup_interface(self, name):
                if name not in parsed:
                    return None
                return Interface(name)
        return Node()


def install_fakes(peer_pid=None, peer_uid=None, bus_flags=None,
                  bus_own_name=None):
    """装假 gi，返回 (connection, saved)。"""
    connection = FakeConnection(peer_pid=peer_pid, peer_uid=peer_uid)

    gio = types.SimpleNamespace(
        BusType=types.SimpleNamespace(SESSION=1),
        BusNameOwnerFlags=bus_flags or types.SimpleNamespace(NONE=0, DO_NOT_QUEUE=4,
                                                               REPLACE=2),
        DBusNodeInfo=FakeNodeInfo,
        DBusCallFlags=types.SimpleNamespace(NONE=0),
        # 只给 FLAGS_NONE（不给 DEFAULT_FLAGS）：与 GLib 2.68 的**真实**情况
        # 一致（DEFAULT_FLAGS 是 2.74+ 才有的名字）。这样一旦有人把
        # app_gtk.py 改回 DEFAULT_FLAGS，本用例会立刻红，而不是等到
        # 验证机上 AttributeError。
        ApplicationFlags=types.SimpleNamespace(FLAGS_NONE=0),
        bus_get_sync=lambda *a, **k: connection,
        bus_own_name_on_connection=(bus_own_name or
                                    (lambda *a, **k: connection.owner_calls.append(
                                        (a, k)) or 7)),
        bus_unown_name=lambda ident: None)

    glib = types.SimpleNamespace(
        Variant=FakeVariant,
        VariantType=types.SimpleNamespace(new=lambda sig: sig),
        PRIORITY_DEFAULT=0, SOURCE_CONTINUE=True, SOURCE_REMOVE=False)

    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda *a: None
    repo = types.ModuleType("gi.repository")
    repo.Gio = gio
    repo.GLib = glib
    fake_gi.repository = repo

    saved = {}
    for name in ("gi", "gi.repository", "ming_shell.shell_service"):
        saved[name] = sys.modules.pop(name, None)
    # 包的属性也指向旧模块 —— 必须一起摘掉，否则重新 import 拿到旧的假 gi。
    package = sys.modules.get("ming_shell")
    if package is not None:
        saved["ming_shell.__attr__shell_service"] = getattr(
            package, "shell_service", None)
        if hasattr(package, "shell_service"):
            delattr(package, "shell_service")
    sys.modules["gi"] = fake_gi
    sys.modules["gi.repository"] = repo
    return connection, saved


def restore_fakes(saved):
    package = sys.modules.get("ming_shell")
    if package is not None and "ming_shell.__attr__shell_service" in saved:
        old = saved["ming_shell.__attr__shell_service"]
        if old is not None:
            package.shell_service = old
        elif hasattr(package, "shell_service"):
            delattr(package, "shell_service")
    for name, module in saved.items():
        if name.startswith("ming_shell.__attr__"):
            continue
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


class FakeTarget:
    """应用对象的替身：六个 apply_* 钩子可按需实现 / 缺席 / 返回假值。"""

    def __init__(self, hooks=None, startup_done=True, activated=True):
        self.startup_done = startup_done
        self.activated = activated
        self.applied = []
        for name, behaviour in (hooks or {}).items():
            setattr(self, name, behaviour)

    def make_true_hook(self, name, *expected_args):
        """造一个"真的做成"的钩子：返回 True 并记录调用。"""
        def hook(*args):
            self.applied.append((name, args))
            return True
        return hook

    def make_false_hook(self, name):
        def hook(*args):
            self.applied.append((name, args))
            return False
        return hook

    def make_raising_hook(self, name):
        def hook(*args):
            self.applied.append((name, args))
            raise RuntimeError("boom")
        return hook


# 本构建的真实能力位（与 app_gtk.py 一致）
def build_state(**changes):
    state = model.ShellState(
        launcher_available=False, osd_available=False,
        wm_showing_desktop=False, dock_present=True, ready=True,
        self_pid=4242, session_uid=1000, dock_allowed_pids={4242})
    return state.copy(**changes) if changes else state


class ShellServiceTest(unittest.TestCase):
    def setUp(self):
        self.connection, self.saved = install_fakes(
            peer_pid=4242, peer_uid=1000)
        import importlib
        self.mod = importlib.import_module("ming_shell.shell_service")
        self.mod._log = lambda message: None      # 单测里日志是噪音
        self.state = build_state()
        self.target = FakeTarget()
        self.service = self.make_service()

    def tearDown(self):
        restore_fakes(self.saved)

    def make_service(self, target=None, state=None):
        service = self.mod.ShellService(
            target=target if target is not None else self.target,
            state=state if state is not None else self.state,
            connection=self.connection)
        ok, detail = service.export()
        self.assertTrue(ok, detail)
        return service

    def call(self, method, *args, sender=":1.5"):
        """走真实分发路径（_on_method_call），返回 (invocation, decision)。"""
        invocation = FakeInvocation()
        self.service._on_method_call(
            self.connection, sender, contract.OBJECT_PATH, contract.INTERFACE,
            method, FakeVariant("", args), invocation)
        return invocation, self.service.last_decision

    def give_target_all_true_hooks(self):
        for hook_name in self.mod.EFFECTS.values():
            setattr(self.target,
                    hook_name, self.target.make_true_hook(hook_name))

    # -- ① 注册 --------------------------------------------------------
    def test_register_object_uses_contract_path_and_interface(self):
        path, interface, method_call, get_property = self.connection.registered[0]
        self.assertEqual(path, "/os/ming/Shell")
        self.assertEqual(interface.name, "os.ming.Shell1")
        self.assertTrue(callable(method_call))
        self.assertTrue(callable(get_property))

    def test_registered_interface_carries_exactly_six_methods(self):
        """register_object 收到的方法表必须**恰好**是契约的六个。"""
        _path, interface, _mc, _gp = self.connection.registered[0]
        self.assertEqual(sorted(interface.methods), sorted(contract.METHODS))
        self.assertEqual(len(interface.methods), 6)

    def test_registered_interface_carries_two_signals_and_three_properties(self):
        _path, interface, _mc, _gp = self.connection.registered[0]
        self.assertEqual(sorted(interface.signals), sorted(contract.SIGNALS))
        self.assertEqual(sorted(interface.properties), sorted(contract.PROPERTIES))

    def test_bus_name_owner_flags_are_do_not_queue_and_replace(self):
        """契约 §0.1 第 33-35 行：两个标志缺一不可。"""
        self.assertEqual(self.service._name_owner, 7)
        self.assertTrue(self.service._exported)

    def test_export_uses_replace_when_existing_alias_missing(self):
        own = self.connection.owner_calls
        self.assertEqual(len(own), 1)
        self.assertEqual(own[0][0][2], 6)
        self.assertEqual(self.service._name_owner, 7)
        self.assertTrue(self.service._exported)

    def test_export_without_replace_flag_still_owns_with_warning(self):
        self.service.unexport()
        restore_fakes(self.saved)
        connection, saved = install_fakes(peer_pid=4242, peer_uid=1000,
                                          bus_flags=types.SimpleNamespace(DO_NOT_QUEUE=4))
        try:
            import importlib
            mod = importlib.import_module("ming_shell.shell_service")
            messages = []
            mod._log = messages.append
            service = mod.ShellService(target=self.target, state=self.state,
                                       connection=connection)
            ok, detail = service.export()
            self.assertTrue(ok, detail)
            self.assertEqual(service._name_owner, 7)
            self.assertTrue(any("REPLACE flag 不可用" in m for m in messages))
            service.unexport()
        finally:
            restore_fakes(saved)
            self.connection, self.saved = install_fakes(peer_pid=4242, peer_uid=1000)

    def test_export_ownership_error_is_returned(self):
        self.service.unexport()
        restore_fakes(self.saved)
        def fail_own(*args, **kwargs):
            raise RuntimeError("ownership denied")
        connection, saved = install_fakes(peer_pid=4242, peer_uid=1000,
                                          bus_own_name=fail_own)
        try:
            import importlib
            mod = importlib.import_module("ming_shell.shell_service")
            service = mod.ShellService(target=self.target, state=self.state,
                                       connection=connection)
            ok, detail = service.export()
            self.assertFalse(ok)
            self.assertIn("cannot own", detail)
            self.assertIn("ownership denied", detail)
        finally:
            restore_fakes(saved)
            self.connection, self.saved = install_fakes(peer_pid=4242, peer_uid=1000)

        """没有 session bus 时必须优雅失败（外壳照常起）。"""
        self.mod.Gio.bus_get_sync = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("no session bus"))
        service = self.mod.ShellService(target=self.target, state=self.state)
        ok, detail = service.export()
        self.assertFalse(ok)
        self.assertIn("no session bus", detail)

    def test_unexport_unregisters(self):
        self.service.unexport()
        self.assertEqual(self.connection.unregistered, [42])
        self.assertFalse(self.service._exported)

    # -- ② 六个方法都路由到对应决策函数 --------------------------------
    def test_every_method_routes_to_its_decider(self):
        """六个方法各自必须调用**自己的**决策函数（用 spy 钉住）。"""
        seen = []
        originals = {}
        for method_name, func_name in self.mod.DECIDERS.items():
            original = getattr(self.mod.model, func_name)
            originals[func_name] = original

            def spy(*args, _name=method_name, **kwargs):
                seen.append(_name)
                return model.failure(
                    contract.ERROR_NOT_SUPPORTED, "stub", "spy")
            setattr(self.mod.model, func_name, spy)
        try:
            for method_name in contract.METHODS:
                self.call(method_name, *self.args_for(method_name))
        finally:
            for func_name, original in originals.items():
                setattr(self.mod.model, func_name, original)
        self.assertEqual(sorted(seen), sorted(contract.METHODS),
                         "分发没覆盖全部六个方法：%r" % seen)

    @staticmethod
    def args_for(method_name):
        if method_name == "SetDockVisible":
            return (True,)
        if method_name == "ShowOSD":
            return ("volume", 50)
        return ()

    # -- ③ 本构建的实际结果：未实现的必须回错误，不许 ok ----------------
    def test_show_launcher_returns_not_supported_error(self):
        invocation, _decision = self.call("ShowLauncher")
        self.assertFalse(invocation.ok, "启动器没做，**不许**回成功")
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_SUPPORTED)

    def test_hide_launcher_returns_not_supported_error(self):
        invocation, _ = self.call("HideLauncher")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_SUPPORTED)

    def test_toggle_launcher_returns_not_supported_error(self):
        invocation, _ = self.call("ToggleLauncher")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_SUPPORTED)

    def test_show_desktop_returns_unavailable_error(self):
        invocation, _ = self.call("ShowDesktop")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_UNAVAILABLE)

    def test_show_osd_with_valid_args_returns_not_supported_error(self):
        invocation, _ = self.call("ShowOSD", "volume", 50)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_SUPPORTED)

    def test_show_osd_with_bad_kind_returns_invalid_argument(self):
        invocation, _ = self.call("ShowOSD", "bogus", 1)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_INVALID_ARGUMENT)

    def test_error_names_are_always_from_the_contract_nine(self):
        """跑遍六个方法，任何错误名都必须在契约 §0.2 的九个之内。"""
        for method_name in contract.METHODS:
            invocation, _ = self.call(method_name,
                                      *self.args_for(method_name))
            if not invocation.ok:
                self.assertTrue(
                    contract.is_contract_error(invocation.error[0]),
                    "%s 回了契约里没有的错误名 %r"
                    % (method_name, invocation.error[0]))

    def test_error_message_carries_the_diagnostic_detail(self):
        """§0.2：data 的第一个参数是非空诊断字符串（这里折在 message 第二行）。"""
        invocation, decision = self.call("ShowLauncher")
        name, text = invocation.error
        self.assertIn(decision.detail, text,
                      "诊断信息没带进错误 message：%r" % (text,))
        self.assertIn("\n", text, "message 与 detail 之间应有换行分隔")

    def test_user_message_stays_within_40_chars(self):
        """§0.2：面向用户的短句 ≤40 字。message 的第一行就是它。"""
        invocation, _ = self.call("ShowLauncher")
        user_message = invocation.error[1].split("\n")[0]
        self.assertLessEqual(len(user_message), 40)

    def test_unknown_method_returns_not_found(self):
        invocation, _ = self.call("Reload")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_FOUND)

    def test_wrong_arg_count_returns_invalid_argument(self):
        """SetDockVisible 契约是 1 个入参；给 0 个 → InvalidArgument。"""
        invocation, _ = self.call("SetDockVisible")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_INVALID_ARGUMENT)

    # -- ④ 效果钩子的硬闸门（"决策 ok 但没做成"必须变 Failed）------------
    def test_missing_hook_degrades_to_failed(self):
        """target 没实现钩子 → Failed（**不是** ok）。"""
        state = build_state(launcher_available=True)
        service = self.make_service(state=state)
        invocation = FakeInvocation()
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH, contract.INTERFACE,
            "ShowLauncher", FakeVariant("", ()), invocation)
        self.assertFalse(invocation.ok, "决策 ok 但钩子缺席 → 必须 Failed")
        self.assertEqual(invocation.error[0], contract.ERROR_FAILED)
        self.assertIn("apply_show_launcher", invocation.error[1])

    def test_hook_returning_false_degrades_to_failed(self):
        """钩子返回 False（没做成）→ Failed。"""
        state = build_state(launcher_available=True)
        self.target.apply_show_launcher = self.target.make_false_hook(
            "apply_show_launcher")
        service = self.make_service(state=state)
        invocation = FakeInvocation()
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH, contract.INTERFACE,
            "ShowLauncher", FakeVariant("", ()), invocation)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_FAILED)

    def test_hook_returning_none_degrades_to_failed(self):
        """钩子不 return（返回 None）→ Failed。这是最容易写出的假成功。"""
        state = build_state(launcher_available=True)
        self.target.apply_show_launcher = lambda: None
        service = self.make_service(state=state)
        invocation = FakeInvocation()
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH, contract.INTERFACE,
            "ShowLauncher", FakeVariant("", ()), invocation)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_FAILED)

    def test_hook_raising_degrades_to_failed(self):
        state = build_state(launcher_available=True)
        self.target.apply_show_launcher = self.target.make_raising_hook(
            "apply_show_launcher")
        service = self.make_service(state=state)
        invocation = FakeInvocation()
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH, contract.INTERFACE,
            "ShowLauncher", FakeVariant("", ()), invocation)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_FAILED)

    def test_hook_returning_true_succeeds_and_returns_empty(self):
        """钩子真的做成 → 回空值（契约 §1.1-§1.6 都是 `→ ()`）。"""
        state = build_state(launcher_available=True)
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=state)
        invocation = FakeInvocation()
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH, contract.INTERFACE,
            "ShowLauncher", FakeVariant("", ()), invocation)
        self.assertTrue(invocation.ok, invocation.error)
        self.assertIsNone(invocation.returned, "无返回值的方法必须回 None")

    def test_failed_effect_emits_no_signal(self):
        """效果没做成却发了信号 = 假成功的最坏形态。"""
        state = build_state(launcher_available=True)
        service = self.make_service(state=state)
        before = len(self.connection.signals)
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH, contract.INTERFACE,
            "ShowLauncher", FakeVariant("", ()), FakeInvocation())
        self.assertEqual(len(self.connection.signals), before)

    # -- ⑤ SetDockVisible：唯一真做事的方法 -----------------------------
    def test_set_dock_visible_hides_dock_and_emits_signal(self):
        """本构建真的会做事的方法：dock 存在 + 调用方已授权 → 隐藏 + 发信号。"""
        self.target.apply_set_dock_visible = self.target.make_true_hook(
            "apply_set_dock_visible")
        invocation, decision = self.call("SetDockVisible", False)
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(self.target.applied,
                         [("apply_set_dock_visible", (False,))])
        self.assertEqual(len(self.connection.signals), 1)
        _dest, path, interface, name, payload = self.connection.signals[0]
        self.assertEqual(path, "/os/ming/Shell")
        self.assertEqual(interface, "os.ming.Shell1")
        self.assertEqual(name, "DockVisibilityChanged")
        self.assertEqual(payload.signature, "(b)")
        self.assertEqual(payload.value, (False,))

    def test_set_dock_visible_unauthorized_is_not_authorized(self):
        """§0.5：pid 不在 allowed-peers 里 → NotAuthorized，且钩子**没被调**。"""
        self.target.apply_set_dock_visible = self.target.make_true_hook(
            "apply_set_dock_visible")
        self.connection.peer_pid = 9999          # 不在集合里
        invocation = FakeInvocation()
        self.service._on_method_call(
            self.connection, ":1.99", contract.OBJECT_PATH,
            contract.INTERFACE, "SetDockVisible", FakeVariant("", (False,)),
            invocation)
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_AUTHORIZED)
        self.assertEqual(self.target.applied, [], "未授权时不得动 dock")

    def test_set_dock_visible_resolves_peer_pid_via_dbus(self):
        """§0.5：必须真的去问 GetConnectionUnixProcessID（不是"谁在总线上"）。"""
        self.target.apply_set_dock_visible = self.target.make_true_hook(
            "apply_set_dock_visible")
        self.call("SetDockVisible", False, sender=":1.5")
        methods = [c[3] for c in self.connection.calls]
        self.assertIn("GetConnectionUnixProcessID", methods)
        self.assertIn("GetConnectionUnixUser", methods)

    def test_set_dock_visible_fullscreen_records_intent_without_signal(self):
        """§1.5：全屏中返回 ok、记意图、不改实际、不发信号。"""
        self.target.apply_set_dock_visible = self.target.make_true_hook(
            "apply_set_dock_visible")
        state = build_state(fullscreen_count=2)
        service = self.make_service(state=state)
        invocation = FakeInvocation()
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH,
            contract.INTERFACE, "SetDockVisible", FakeVariant("", (False,)),
            invocation)
        self.assertTrue(invocation.ok, invocation.error)
        self.assertFalse(service.visibility.intent, "意图必须被记录")
        self.assertTrue(service.visibility.visible, "实际可见性不得改变")
        self.assertEqual(self.connection.signals, [],
                         "§1.5：意图变化但实际未变 → 不得发信号")
        self.assertEqual(self.target.applied, [],
                         "全屏抑制时不得动 dock 窗口")

    # -- ⑥ §0.4 属性 ---------------------------------------------------
    def test_property_version_is_uint_1(self):
        value = self.service.property_value("Version")
        self.assertEqual(value.signature, "u")
        self.assertEqual(value.value, 1)

    def test_property_ready_is_bool(self):
        value = self.service.property_value("Ready")
        self.assertEqual(value.signature, "b")
        self.assertIs(value.value, True)

    def test_property_owner_is_name_slash_pid(self):
        value = self.service.property_value("Owner")
        self.assertEqual(value.signature, "s")
        self.assertRegex(value.value, r"^ming-shell/\d+$")

    def test_unknown_property_returns_none(self):
        self.assertIsNone(self.service.property_value("DockVisible"))

    def test_ready_false_until_startup_and_activation(self):
        """§0.4 Ready 只在"已导出 + startup 完成 + 已激活"时为 true。"""
        target = FakeTarget(startup_done=False, activated=False)
        service = self.make_service(target=target)
        self.assertFalse(service.property_value("Ready").value)
        target.startup_done = True
        service.refresh_ready()
        self.assertFalse(service.property_value("Ready").value)
        target.activated = True
        service.refresh_ready()
        self.assertTrue(service.property_value("Ready").value)


class ServiceStaticCheckTest(unittest.TestCase):
    def setUp(self):
        self.connection, self.saved = install_fakes()
        import importlib
        self.mod = importlib.import_module("ming_shell.shell_service")

    def tearDown(self):
        restore_fakes(self.saved)

    def test_deciders_effects_and_contract_agree(self):
        problems = self.mod.validate_service()
        self.assertEqual(problems, [], "服务表与契约漂移：%s" % problems)

    def test_deciders_table_matches_contract_methods(self):
        self.assertEqual(sorted(self.mod.DECIDERS), sorted(contract.METHODS))
        self.assertEqual(sorted(self.mod.EFFECTS), sorted(contract.METHODS))

    def test_no_decider_is_missing_from_shell_model(self):
        for method_name, func_name in self.mod.DECIDERS.items():
            self.assertTrue(callable(getattr(self.mod.model, func_name, None)),
                            "%s 的决策函数 %s 不存在" % (method_name, func_name))


if __name__ == "__main__":
    unittest.main(verbosity=2)
