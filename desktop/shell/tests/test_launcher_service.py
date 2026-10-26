# 职责：**三个启动器方法的接线自检** —— 从 D-Bus 方法名 → 决策 → 效果钩子 →
#       信号 的完整路径，用 spy 钉住每一步。这是 M3 第 4 步的"真接线"证明：
#       把 ShowLauncher/HideLauncher/ToggleLauncher 从 NotSupported 变成真功能。
#       **不需要真 session bus、不需要 PyGObject、不需要 Linux**（macOS 直接跑）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §1.1 ShowLauncher：签名 ""→""、幂等 I-0、前置条件 Ready + 无锁屏、
#              错误 Busy/Unavailable/Failed、副作用 LauncherVisibleChanged(true)
#         §1.2 HideLauncher：签名 ""→""、幂等 I-0、副作用 (false)
#         §1.3 ToggleLauncher：签名 ""→""、I-1、**500 ms 去抖**
#         §1.7 信号仅在**实际**变化时发
#       docs/design/ming-desktop-ipc-summary.md §5.2（Win 键 → ToggleLauncher）
# 状态：M3 第 4 步（启动器接线）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_launcher_service.py' -v
#
# ⚠ 复用 test_shell1_service.py 的假 gi / 假 connection / 假 target —— 不重造。
#   真 name ownership / 真客户端连接 / 真窗口必须在 Linux + X + dbus-daemon 上验。
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import shell_contract as contract      # noqa: E402
from ming_shell import shell_model as model            # noqa: E402

from test_shell1_service import (                      # noqa: E402
    FakeInvocation, FakeVariant, FakeTarget, build_state, install_fakes,
    restore_fakes)


class LauncherServiceTest(unittest.TestCase):
    def setUp(self):
        self.connection, self.saved = install_fakes(
            peer_pid=4242, peer_uid=1000)
        import importlib
        self.mod = importlib.import_module("ming_shell.shell_service")
        self.mod._log = lambda message: None      # 单测里日志是噪音
        self.target = FakeTarget()

    def tearDown(self):
        restore_fakes(self.saved)

    def make_service(self, target=None, state=None, clock=None):
        return self.mod.ShellService(
            target=target if target is not None else self.target,
            state=state if state is not None else build_state(),
            connection=self.connection, clock=clock)

    def call(self, service, method_name, *args):
        invocation = FakeInvocation()
        service._on_method_call(
            self.connection, ":1.5", contract.OBJECT_PATH, contract.INTERFACE,
            method_name, FakeVariant("", args), invocation)
        return invocation, service.last_decision

    # -- ① 能力位为 False（UI 没建成）→ NotSupported，**不是** ok -------
    def test_show_launcher_without_capability_is_not_supported(self):
        """launcher_available=False → NotSupported（**不是** ok）。

        这是"不许假成功"的核心断言：UI 没建成时回 ok，就是
        "日志说成功、屏幕上什么都没有"。
        """
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(launcher_available=False))
        invocation, decision = self.call(service, "ShowLauncher")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_SUPPORTED)
        self.assertFalse(decision.ok)
        self.assertEqual(self.target.applied, [],
                         "能力位为 False 时**不得**调效果钩子")

    def test_hide_launcher_without_capability_is_not_supported(self):
        self.target.apply_hide_launcher = self.target.make_true_hook(
            "apply_hide_launcher")
        service = self.make_service(state=build_state(launcher_available=False))
        invocation, _ = self.call(service, "HideLauncher")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_SUPPORTED)

    def test_toggle_launcher_without_capability_is_not_supported(self):
        self.target.apply_toggle_launcher = self.target.make_true_hook(
            "apply_toggle_launcher")
        service = self.make_service(state=build_state(launcher_available=False))
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_NOT_SUPPORTED)

    # -- ② 能力位为 True → 路由到**对应的**钩子（spy 钉住）-------------
    def test_show_launcher_routes_to_apply_show_launcher(self):
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(launcher_available=True))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(self.target.applied, [("apply_show_launcher", ())])

    def test_hide_launcher_routes_to_apply_hide_launcher(self):
        self.target.apply_hide_launcher = self.target.make_true_hook(
            "apply_hide_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, launcher_visible=True))
        invocation, _ = self.call(service, "HideLauncher")
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(self.target.applied, [("apply_hide_launcher", ())])

    def test_toggle_launcher_routes_to_apply_toggle_launcher(self):
        self.target.apply_toggle_launcher = self.target.make_true_hook(
            "apply_toggle_launcher")
        service = self.make_service(state=build_state(launcher_available=True))
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(self.target.applied,
                         [("apply_toggle_launcher", ())])

    def test_each_method_calls_only_its_own_hook(self):
        """三个方法不得互相串线（show↔hide 接反是最容易犯的错）。

        每个方法用**能真正生效**的状态：HideLauncher 在"未显示"时是幂等
        I-0（不动窗口，见 §1.2），那样测不出串线，所以给它 launcher_visible=True。
        """
        for name in ("apply_show_launcher", "apply_hide_launcher",
                     "apply_toggle_launcher"):
            setattr(self.target, name, self.target.make_true_hook(name))
        for method_name, expected, visible in (
                ("ShowLauncher", "apply_show_launcher", False),
                ("HideLauncher", "apply_hide_launcher", True),
                ("ToggleLauncher", "apply_toggle_launcher", False)):
            self.target.applied = []
            state = build_state(launcher_available=True,
                                launcher_visible=visible)
            service = self.make_service(state=state)
            self.call(service, method_name)
            self.assertEqual([call[0] for call in self.target.applied],
                             [expected],
                             "%s 没路由到 %s" % (method_name, expected))

    # -- ③ 契约前置条件（§1.1：Ready + 无锁屏 + 非关机确认 + OOBE 完成）--
    def test_locked_returns_busy(self):
        """契约 §1.1 第 118 行：锁屏时返回 Busy。"""
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, locked=True))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_BUSY)
        self.assertEqual(self.target.applied, [], "锁屏时不得显示启动器")

    def test_not_ready_returns_busy(self):
        """契约 §1.1 第 118 行：Ready == true 是前置条件。"""
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, ready=False))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertEqual(invocation.error[0], contract.ERROR_BUSY)

    def test_shutdown_dialog_returns_busy(self):
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, shutdown_dialog=True))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertEqual(invocation.error[0], contract.ERROR_BUSY)

    def test_oobe_incomplete_returns_busy(self):
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, oobe_complete=False))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertEqual(invocation.error[0], contract.ERROR_BUSY)

    def test_toggle_checks_preconditions_too(self):
        """契约 §1.3 第 149 行："错误 同 1.1"。"""
        self.target.apply_toggle_launcher = self.target.make_true_hook(
            "apply_toggle_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, locked=True))
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertEqual(invocation.error[0], contract.ERROR_BUSY)

    # -- ④ 硬闸门：钩子没做成 → Failed（不是 ok）------------------------
    def test_hook_missing_degrades_to_failed(self):
        """钩子缺席 → Failed。这条保证"只改能力位不写实现"立刻暴露。"""
        service = self.make_service(state=build_state(launcher_available=True))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertFalse(invocation.ok)
        self.assertEqual(invocation.error[0], contract.ERROR_FAILED)
        self.assertIn("apply_show_launcher", invocation.error[1])

    def test_hook_returning_none_degrades_to_failed(self):
        self.target.apply_show_launcher = lambda: None
        service = self.make_service(state=build_state(launcher_available=True))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertEqual(invocation.error[0], contract.ERROR_FAILED)

    def test_hook_returning_false_degrades_to_failed(self):
        self.target.apply_toggle_launcher = self.target.make_false_hook(
            "apply_toggle_launcher")
        service = self.make_service(state=build_state(launcher_available=True))
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertEqual(invocation.error[0], contract.ERROR_FAILED)

    def test_failed_effect_emits_no_signal(self):
        """效果没做成却发了信号 = 假成功的最坏形态（客户端会以为 UI 出现了）。"""
        service = self.make_service(state=build_state(launcher_available=True))
        before = len(self.connection.signals)
        self.call(service, "ShowLauncher")
        self.assertEqual(len(self.connection.signals), before)

    # -- ⑤ 信号（§1.7）--------------------------------------------------
    def test_show_launcher_emits_visible_true(self):
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(launcher_available=True))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(len(self.connection.signals), 1)
        _dest, path, interface, name, payload = self.connection.signals[0]
        self.assertEqual(path, "/os/ming/Shell")
        self.assertEqual(interface, "os.ming.Shell1")
        self.assertEqual(name, "LauncherVisibleChanged")
        self.assertEqual(payload.signature, "(b)")
        self.assertEqual(payload.value, (True,))

    def test_hide_launcher_emits_visible_false(self):
        self.target.apply_hide_launcher = self.target.make_true_hook(
            "apply_hide_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, launcher_visible=True))
        self.call(service, "HideLauncher")
        payload = self.connection.signals[0][4]
        self.assertEqual(payload.value, (False,))

    def test_already_visible_show_is_idempotent_without_signal(self):
        """§1.1 幂等 I-0 + §1.7"仅在状态实际变化时"→ 不发信号、不动窗口。"""
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, launcher_visible=True))
        invocation, _ = self.call(service, "ShowLauncher")
        self.assertTrue(invocation.ok, "幂等调用对调用方是成功")
        self.assertEqual(self.connection.signals, [])
        self.assertEqual(self.target.applied, [], "已显示时不必再动窗口")

    def test_hidden_hide_is_idempotent_without_signal(self):
        """§1.2 幂等 I-0。"""
        self.target.apply_hide_launcher = self.target.make_true_hook(
            "apply_hide_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, launcher_visible=False))
        invocation, _ = self.call(service, "HideLauncher")
        self.assertTrue(invocation.ok)
        self.assertEqual(self.connection.signals, [])

    # -- ⑥ §1.3 去抖（500 ms 内重复 toggle 只生效一次）-------------------
    def test_toggle_is_debounced_within_window(self):
        """契约 §1.3 第 150 行：长按 Win 不许疯狂闪烁。"""
        self.target.apply_toggle_launcher = self.target.make_true_hook(
            "apply_toggle_launcher")
        service = self.make_service(
            state=build_state(launcher_available=True,
                              launcher_toggle_ms=1000),
            clock=lambda: 1200)
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertTrue(invocation.ok,
                        "被去抖不是错误（wm 不该记失败日志）")
        self.assertEqual(self.connection.signals, [], "状态没变就不发信号")
        self.assertEqual(self.target.applied, [], "去抖时不得动窗口")

    def test_toggle_works_after_window(self):
        self.target.apply_toggle_launcher = self.target.make_true_hook(
            "apply_toggle_launcher")
        service = self.make_service(
            state=build_state(launcher_available=True,
                              launcher_toggle_ms=1000),
            clock=lambda: 1000 + model.LAUNCHER_TOGGLE_DEBOUNCE_MS)
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(len(self.connection.signals), 1)

    def test_toggle_without_clock_does_not_debounce(self):
        """时钟未知时不去抖 —— 宁可多切一次，也不要让 Win 键永久失灵。"""
        self.target.apply_toggle_launcher = self.target.make_true_hook(
            "apply_toggle_launcher")
        service = self.make_service(state=build_state(launcher_available=True))
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(len(self.connection.signals), 1)

    # -- ⑦ ESC/点击外部/启动应用 也要发信号（§1.7 第 218 行）------------
    def test_emit_visibility_signal_is_reusable_outside_methods(self):
        """非方法路径（ESC / 点击外部 / 启动应用）也要能发同一个信号。"""
        service = self.make_service()
        self.assertTrue(service.emit_visibility_signal(
            "LauncherVisibleChanged", False))
        _dest, _path, _interface, name, payload = self.connection.signals[-1]
        self.assertEqual(name, "LauncherVisibleChanged")
        self.assertEqual(payload.value, (False,))

    # -- ⑧ 回归：两个在接线时才暴露的真实 bug --------------------------
    def test_toggle_on_visible_launcher_hides_and_succeeds(self):
        """回归：`debounce=False` 分支曾把"翻转到隐藏"当成"没变化"。

        表现：启动器可见时 ToggleLauncher → apply_toggle_launcher 返回 False
        → shell_service 降级成 **Failed**，而契约 §1.3 的语义是成功。
        """
        self.target.apply_toggle_launcher = self.target.make_true_hook(
            "apply_toggle_launcher")
        service = self.make_service(state=build_state(
            launcher_available=True, launcher_visible=True))
        invocation, _ = self.call(service, "ToggleLauncher")
        self.assertTrue(invocation.ok, invocation.error)
        self.assertEqual(len(self.connection.signals), 1)
        self.assertEqual(self.connection.signals[0][4].value, (False,))

    def test_visibility_signal_is_emitted_exactly_once(self):
        """回归：方法路径曾同时由钩子回调和 invoke() 发信号 → 发两次。

        契约 §1.7 要求"仅在状态实际变化时"发，客户端看到 true,true 会误判。
        """
        self.target.apply_show_launcher = self.target.make_true_hook(
            "apply_show_launcher")
        service = self.make_service(state=build_state(launcher_available=True))
        self.call(service, "ShowLauncher")
        self.assertEqual(len(self.connection.signals), 1,
                         "同一个变化只许发一次信号")

    def test_error_names_stay_within_contract(self):
        """跑遍三个方法（各种状态），错误名必须在契约 §0.2 的九个之内。"""
        for locked in (False, True):
            for available in (False, True):
                state = build_state(launcher_available=available,
                                    locked=locked)
                service = self.make_service(state=state)
                for method_name in ("ShowLauncher", "HideLauncher",
                                    "ToggleLauncher"):
                    invocation, _ = self.call(service, method_name)
                    if not invocation.ok:
                        self.assertTrue(
                            contract.is_contract_error(invocation.error[0]),
                            "%s 回了契约外错误名 %r"
                            % (method_name, invocation.error[0]))

    def test_signatures_are_empty_in_empty_out(self):
        """契约 §1.1/§1.2/§1.3 的签名都是 `"" → ""`。"""
        for method_name in ("ShowLauncher", "HideLauncher",
                            "ToggleLauncher"):
            self.assertEqual(contract.METHODS[method_name], ("", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
