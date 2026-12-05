# 职责：`os.ming.Shell1` **策略层**的单测 —— 不需要 GTK、不需要 D-Bus、不需要
#       Linux（macOS 上直接跑）。覆盖 shell_contract.py（契约常量 + 内省 XML
#       互校）与 shell_model.py（六个方法的决策、错误名、message 长度、
#       幂等、§0.5 授权、§1.5 全屏抑制状态机、§0.4 属性）。
# 契约：docs/design/ming-desktop-dbus-api.md §0.1/§0.2/§0.3/§0.4/§0.5/§1.1-§1.7
# 状态：M3 第 6 步（Shell1 六个方法）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_shell1_logic.py' -v
#
# ⚠ 本文件的核心断言只有一句话：**做不到的方法不许返回 ok**。
#   今晚反复出现的坏模式是"日志说成功、效果没达成"，所以这里把每个
#   "本构建没实现"的路径都单独钉一条用例（test_*_is_not_ok 系列）。
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import shell_contract as contract      # noqa: E402
from ming_shell import shell_model as model            # noqa: E402


def all_decisions(state, visibility=None):
    """把六个方法都在给定 state 上跑一遍 → {方法名: Decision}。"""
    visibility = visibility or model.DockVisibility(
        visible=state.dock_visible, intent=state.dock_intent)
    return {
        "ShowLauncher": model.decide_show_launcher(state),
        "HideLauncher": model.decide_hide_launcher(state),
        "ToggleLauncher": model.decide_toggle_launcher(state),
        "ShowDesktop": model.decide_show_desktop(state),
        "SetDockVisible": model.decide_set_dock_visible(
            state, visibility, True, peer_pid=state.self_pid,
            peer_uid=state.session_uid),
        "ShowOSD": model.decide_show_osd(state, "volume", 50),
    }


# ---------------------------------------------------------------------------
# ① 契约常量与内省 XML
# ---------------------------------------------------------------------------
class ContractConstantsTest(unittest.TestCase):
    def test_bus_name_path_interface_match_contract_section_0_1(self):
        """契约 §0.1 第 22 行：os.ming.Shell / /os/ming/Shell / os.ming.Shell1。"""
        self.assertEqual(contract.BUS_NAME, "os.ming.Shell")
        self.assertEqual(contract.OBJECT_PATH, "/os/ming/Shell")
        self.assertEqual(contract.INTERFACE, "os.ming.Shell1")

    def test_six_methods_are_exactly_the_contract_six(self):
        """契约 §1.1-§1.6 的六个方法名，逐字。"""
        self.assertEqual(sorted(contract.METHODS), [
            "HideLauncher", "SetDockVisible", "ShowDesktop", "ShowLauncher",
            "ShowOSD", "ToggleLauncher",
        ])
        self.assertEqual(len(contract.METHODS), 6)

    def test_ready_is_a_property_not_a_method(self):
        """PM 的描述里 Ready 是"方法"，契约 §0.4 里它是**只读属性**（第 79 行）。

        这条用例把这个区别钉死：一旦有人把 Ready 加进 METHODS，它就会红。
        """
        self.assertNotIn("Ready", contract.METHODS)
        self.assertIn("Ready", contract.PROPERTIES)
        self.assertEqual(contract.PROPERTIES["Ready"], ("b", "read"))

    def test_three_standard_properties_types(self):
        """契约 §0.4：Version(u) / Ready(b) / Owner(s)，全部只读。"""
        self.assertEqual(contract.PROPERTIES, {
            "Version": ("u", "read"),
            "Ready": ("b", "read"),
            "Owner": ("s", "read"),
        })

    def test_two_signals(self):
        """契约 §1.7：LauncherVisibleChanged / DockVisibilityChanged，都是 b。"""
        self.assertEqual(contract.SIGNALS, {
            "LauncherVisibleChanged": "b",
            "DockVisibilityChanged": "b",
        })

    def test_method_signatures_match_contract_text(self):
        """§1.1-§1.4 是 "" → ""；§1.5 是 b → ""；§1.6 是 sv → ""（第 187 行）。"""
        self.assertEqual(contract.METHODS["ShowLauncher"], ("", ""))
        self.assertEqual(contract.METHODS["HideLauncher"], ("", ""))
        self.assertEqual(contract.METHODS["ToggleLauncher"], ("", ""))
        self.assertEqual(contract.METHODS["ShowDesktop"], ("", ""))
        self.assertEqual(contract.METHODS["SetDockVisible"], ("b", ""))
        self.assertEqual(contract.METHODS["ShowOSD"], ("sv", ""))

    def test_no_phantom_methods_from_the_pm_description(self):
        """PM 描述里的 ShowDock/ToggleDock/ShowWindowSwitcher/Reload 契约里没有。"""
        for phantom in ("ShowDock", "ToggleDock", "ShowWindowSwitcher",
                        "ShowNotificationCenter", "Reload", "Ready"):
            self.assertNotIn(phantom, contract.METHODS,
                             "%s 不在契约 §1.1-§1.6 里" % phantom)

    def test_error_names_are_exactly_contract_section_0_2(self):
        """契约 §0.2 第 42-52 行：九个名字，一个不多一个不少。"""
        self.assertEqual(sorted(contract.ERROR_NAMES), [
            "os.ming.Error.Busy",
            "os.ming.Error.Cancelled",
            "os.ming.Error.Conflict",
            "os.ming.Error.Failed",
            "os.ming.Error.InvalidArgument",
            "os.ming.Error.NotAuthorized",
            "os.ming.Error.NotFound",
            "os.ming.Error.NotSupported",
            "os.ming.Error.Unavailable",
        ])

    def test_notavailable_is_not_a_contract_error_name(self):
        """PM 说的 `os.ming.Error.NotAvailable` **不存在**；正确的是 Unavailable。"""
        self.assertFalse(contract.is_contract_error("os.ming.Error.NotAvailable"))
        self.assertTrue(contract.is_contract_error("os.ming.Error.Unavailable"))

    def test_osd_kind_table_has_the_eleven_frozen_kinds(self):
        """契约 §1.6 第 194-207 行：11 种 kind 及其 value 类型（冻结）。"""
        self.assertEqual(contract.OSD_KINDS, {
            "volume": "u", "volume-muted": "b", "brightness": "u",
            "workspace": "u", "keyboard-layout": "s", "airplane": "b",
            "night-light": "b", "caps-lock": "b", "num-lock": "b",
            "screenshot": "s", "care-mode": "b",
        })
        self.assertEqual(len(contract.OSD_KINDS), 11)


class IntrospectionValidationTest(unittest.TestCase):
    def test_authoritative_xml_is_consistent(self):
        ok, problems = contract.validate_introspection()
        self.assertTrue(ok, "内省 XML 与常量表漂移：%s" % problems)

    def test_xml_parses_to_six_methods_two_signals_three_properties(self):
        parsed = contract.parse_introspection()[contract.INTERFACE]
        self.assertEqual(len(parsed["methods"]), 6)
        self.assertEqual(len(parsed["signals"]), 2)
        self.assertEqual(len(parsed["properties"]), 3)

    def test_set_dock_visible_arg_is_named_visible(self):
        """契约 §1.5 原文标题是 `SetDockVisible(b visible)` —— 参数名逐字。"""
        parsed = contract.parse_introspection()[contract.INTERFACE]
        self.assertEqual(parsed["methods"]["SetDockVisible"]["in"],
                         [("visible", "b")])

    def test_show_osd_args_are_kind_and_value(self):
        """契约 §1.6 原文标题是 `ShowOSD(s kind, v value)` —— 参数名逐字。"""
        parsed = contract.parse_introspection()[contract.INTERFACE]
        self.assertEqual(parsed["methods"]["ShowOSD"]["in"],
                         [("kind", "s"), ("value", "v")])

    # -- 反例（XML 漂移必须被发现）--------------------------------------
    def test_removing_a_method_from_xml_is_detected(self):
        """删掉 ShowLauncher 的 <method/> → 必须红。"""
        broken = contract.INTROSPECTION_XML.replace(
            '    <method name="ShowLauncher"/>\n', "")
        ok, problems = contract.validate_introspection(broken)
        self.assertFalse(ok)
        self.assertTrue(any("缺少方法 ShowLauncher" in p for p in problems),
                        problems)

    def test_adding_an_extra_method_to_xml_is_detected(self):
        broken = contract.INTROSPECTION_XML.replace(
            '    <method name="ShowDesktop"/>',
            '    <method name="ShowDesktop"/>\n'
            '    <method name="ShowDock"/>')
        ok, problems = contract.validate_introspection(broken)
        self.assertFalse(ok)
        self.assertTrue(any("多出方法 ShowDock" in p for p in problems),
                        problems)

    def test_wrong_in_signature_is_detected(self):
        """把 SetDockVisible 的 b 改成 s → 必须红（签名漂移）。"""
        broken = contract.INTROSPECTION_XML.replace(
            '<arg name="visible" type="b" direction="in"/>',
            '<arg name="visible" type="s" direction="in"/>')
        ok, problems = contract.validate_introspection(broken)
        self.assertFalse(ok)
        self.assertTrue(any("SetDockVisible 入参签名" in p for p in problems),
                        problems)

    def test_missing_property_is_detected(self):
        broken = contract.INTROSPECTION_XML.replace(
            '    <property name="Ready" type="b" access="read"/>\n', "")
        ok, problems = contract.validate_introspection(broken)
        self.assertFalse(ok)
        self.assertTrue(any("缺少属性 Ready" in p for p in problems), problems)

    def test_wrong_signal_payload_is_detected(self):
        broken = contract.INTROSPECTION_XML.replace(
            '<arg name="visible" type="b"/>\n    </signal>\n'
            '    <signal name="DockVisibilityChanged">',
            '<arg name="visible" type="u"/>\n    </signal>\n'
            '    <signal name="DockVisibilityChanged">')
        ok, problems = contract.validate_introspection(broken)
        self.assertFalse(ok)
        self.assertTrue(any("LauncherVisibleChanged" in p for p in problems),
                        problems)

    def test_unparseable_xml_is_detected(self):
        ok, problems = contract.validate_introspection("<node><broken>")
        self.assertFalse(ok)
        self.assertTrue(any("无法解析" in p for p in problems), problems)

    def test_wrong_interface_name_is_detected(self):
        broken = contract.INTROSPECTION_XML.replace(
            'interface name="os.ming.Shell1"', 'interface name="os.ming.Shell2"')
        ok, problems = contract.validate_introspection(broken)
        self.assertFalse(ok)
        self.assertTrue(any("缺少接口" in p for p in problems), problems)


# ---------------------------------------------------------------------------
# ② Decision 的自检器（§0.2 硬约束）
# ---------------------------------------------------------------------------
class DecisionValidatorTest(unittest.TestCase):
    def test_success_has_no_error(self):
        decision = model.success("detail")
        self.assertEqual(model.validate_decision(decision), [])

    def test_failure_with_contract_error_is_valid(self):
        decision = model.failure(contract.ERROR_NOT_SUPPORTED, "不支持", "detail")
        self.assertEqual(model.validate_decision(decision), [])

    def test_success_carrying_an_error_name_is_invalid(self):
        decision = model.Decision(True, error=contract.ERROR_FAILED,
                                  detail="d")
        self.assertTrue(any("不该带错误名" in p
                            for p in model.validate_decision(decision)))

    def test_failure_without_error_name_is_invalid(self):
        decision = model.Decision(False, message="x", detail="d")
        self.assertTrue(any("必须带错误名" in p
                            for p in model.validate_decision(decision)))

    def test_failure_with_invented_error_name_is_invalid(self):
        """`os.ming.Error.NotAvailable` 是编造的名字 → 必须被判非法。"""
        decision = model.Decision(False, error="os.ming.Error.NotAvailable",
                                  message="x", detail="d")
        self.assertTrue(any("不在契约" in p
                            for p in model.validate_decision(decision)))

    def test_message_longer_than_40_chars_is_invalid(self):
        decision = model.failure(contract.ERROR_FAILED, "太" * 41, "d")
        self.assertTrue(any("超过契约 §0.2" in p
                            for p in model.validate_decision(decision)))

    def test_empty_detail_is_invalid(self):
        decision = model.failure(contract.ERROR_FAILED, "失败", "")
        self.assertTrue(any("不得为空" in p
                            for p in model.validate_decision(decision)))

    def test_every_real_decision_satisfies_the_validator(self):
        """六个方法在"最坏情况"下的输出都必须过 §0.2 自检（含 message 长度）。"""
        states = [
            model.ShellState(),                                  # 全 False
            model.ShellState(ready=True, launcher_available=True,
                             osd_available=True, wm_showing_desktop=True,
                             dock_present=True),
            model.ShellState(ready=True, locked=True),
            model.ShellState(ready=True, shutdown_dialog=True),
            model.ShellState(ready=True, oobe_complete=False),
            model.ShellState(ready=True, fullscreen_count=3,
                             dock_present=True),
        ]
        for state in states:
            for name, decision in all_decisions(state).items():
                self.assertEqual(
                    model.validate_decision(decision), [],
                    "%s 在 %r 下产出非法 Decision：%r"
                    % (name, state.__dict__, decision))


# ---------------------------------------------------------------------------
# ③ 本构建的实际行为：**做不到的必须明确失败，不许 ok**
# ---------------------------------------------------------------------------
class NotImplementedMustNotFakeSuccessTest(unittest.TestCase):
    """本文件最重要的一组：每个未实现的方法都必须明确失败。"""

    def setUp(self):
        # 本构建的真实能力位（与 app_gtk.py 的取值一致）。
        # self_pid 给一个值：SetDockVisible 的授权是 fail-closed，没有调用方
        # 身份时**本来就不该**返回 ok（见 SetDockVisibleTest）。
        self.state = model.ShellState(
            launcher_available=False, osd_available=False,
            wm_showing_desktop=False, dock_present=True, ready=True,
            self_pid=4242, session_uid=1000,
            dock_allowed_pids={4242})

    def test_show_launcher_returns_not_supported_not_ok(self):
        decision = model.decide_show_launcher(self.state)
        self.assertFalse(decision.ok, "启动器没做，**不许**返回 ok")
        self.assertEqual(decision.error, contract.ERROR_NOT_SUPPORTED)
        self.assertIn("启动器", decision.detail)

    def test_hide_launcher_returns_not_supported_not_ok(self):
        decision = model.decide_hide_launcher(self.state)
        self.assertFalse(decision.ok)
        self.assertEqual(decision.error, contract.ERROR_NOT_SUPPORTED)

    def test_toggle_launcher_returns_not_supported_not_ok(self):
        decision = model.decide_toggle_launcher(self.state)
        self.assertFalse(decision.ok)
        self.assertEqual(decision.error, contract.ERROR_NOT_SUPPORTED)

    def test_show_desktop_returns_unavailable_not_ok(self):
        """ming-wm 没有切换入口 → 契约 §1.4 点名的 Unavailable。"""
        decision = model.decide_show_desktop(self.state)
        self.assertFalse(decision.ok, "wm 无入口，**不许**返回 ok")
        self.assertEqual(decision.error, contract.ERROR_UNAVAILABLE)
        self.assertIn("_NET_SHOWING_DESKTOP", decision.detail)

    def test_show_osd_with_valid_args_returns_not_supported_not_ok(self):
        """参数合法但 OSD 层没做 → NotSupported（**不是** ok，也不是 InvalidArgument）。"""
        decision = model.decide_show_osd(self.state, "volume", 50)
        self.assertFalse(decision.ok, "OSD 没做，**不许**返回 ok")
        self.assertEqual(decision.error, contract.ERROR_NOT_SUPPORTED)

    def test_every_unimplemented_method_has_a_nonempty_log(self):
        """决策必须同时产出日志 —— 防止"只改行为、日志说谎"。"""
        for name in ("ShowLauncher", "HideLauncher", "ToggleLauncher",
                     "ShowDesktop", "ShowOSD"):
            decision = all_decisions(self.state)[name]
            self.assertTrue(decision.log, "%s 没有写日志" % name)
            self.assertIn("->", decision.log)

    def test_no_unimplemented_method_emits_a_signal(self):
        """没做成却发信号 = 假成功的最坏形态（客户端会以为 UI 出现了）。"""
        for name, decision in all_decisions(self.state).items():
            if not decision.ok:
                self.assertIsNone(decision.signal,
                                  "%s 失败却带了信号 %r" % (name, decision.signal))

    def test_set_dock_visible_is_the_one_method_that_really_works(self):
        """dock 已实现（M3 第 2 步）→ SetDockVisible 是**唯一**返回 ok 的方法。"""
        decisions = all_decisions(self.state)
        oks = [name for name, d in decisions.items() if d.ok]
        self.assertEqual(oks, ["SetDockVisible"],
                         "本构建只应有 SetDockVisible 返回 ok，实际：%r" % oks)


# ---------------------------------------------------------------------------
# ④ ShowLauncher / ToggleLauncher 的前置条件（能力位打开后的分支）
# ---------------------------------------------------------------------------
class LauncherPreconditionTest(unittest.TestCase):
    def setUp(self):
        self.state = model.ShellState(launcher_available=True, ready=True,
                                      oobe_complete=True)

    def test_ready_false_is_busy(self):
        decision = model.decide_show_launcher(self.state.copy(ready=False))
        self.assertEqual(decision.error, contract.ERROR_BUSY)
        self.assertIn("Ready", decision.detail)

    def test_locked_is_busy(self):
        """契约 §1.1：锁屏时返回 Busy。"""
        decision = model.decide_show_launcher(self.state.copy(locked=True))
        self.assertEqual(decision.error, contract.ERROR_BUSY)
        self.assertIn("锁屏", decision.detail)

    def test_shutdown_dialog_is_busy(self):
        decision = model.decide_show_launcher(
            self.state.copy(shutdown_dialog=True))
        self.assertEqual(decision.error, contract.ERROR_BUSY)
        self.assertIn("关机确认", decision.detail)

    def test_oobe_incomplete_is_busy(self):
        decision = model.decide_show_launcher(
            self.state.copy(oobe_complete=False))
        self.assertEqual(decision.error, contract.ERROR_BUSY)
        self.assertIn("OOBE", decision.detail)

    def test_show_launcher_ok_emits_true_signal(self):
        decision = model.decide_show_launcher(self.state)
        self.assertTrue(decision.ok)
        self.assertEqual(decision.signal, ("LauncherVisibleChanged", True))

    def test_show_launcher_when_already_visible_is_idempotent_no_signal(self):
        """契约 §1.1 幂等 I-0 + §1.7"仅在状态实际变化时"发信号。"""
        decision = model.decide_show_launcher(
            self.state.copy(launcher_visible=True))
        self.assertTrue(decision.ok)
        self.assertIsNone(decision.signal, "已显示时不得再发信号")

    def test_hide_launcher_when_not_visible_is_idempotent_no_signal(self):
        decision = model.decide_hide_launcher(
            self.state.copy(launcher_visible=False))
        self.assertTrue(decision.ok)
        self.assertIsNone(decision.signal)

    def test_hide_launcher_when_visible_emits_false_signal(self):
        decision = model.decide_hide_launcher(
            self.state.copy(launcher_visible=True))
        self.assertTrue(decision.ok)
        self.assertEqual(decision.signal, ("LauncherVisibleChanged", False))

    def test_toggle_hides_when_visible(self):
        decision = model.decide_toggle_launcher(
            self.state.copy(launcher_visible=True))
        self.assertEqual(decision.signal, ("LauncherVisibleChanged", False))

    def test_toggle_shows_when_not_visible(self):
        decision = model.decide_toggle_launcher(
            self.state.copy(launcher_visible=False))
        self.assertEqual(decision.signal, ("LauncherVisibleChanged", True))

    def test_toggle_twice_returns_to_original_state(self):
        """契约 §1.3 幂等 I-1：连续两次回到原状态。"""
        state = self.state.copy(launcher_visible=False)
        first = model.decide_toggle_launcher(state)
        self.assertEqual(first.signal[1], True)
        second = model.decide_toggle_launcher(state.copy(launcher_visible=True))
        self.assertEqual(second.signal[1], False)

    def test_toggle_also_checks_preconditions(self):
        """契约 §1.3："错误 同 1.1"。"""
        decision = model.decide_toggle_launcher(self.state.copy(locked=True))
        self.assertEqual(decision.error, contract.ERROR_BUSY)


# ---------------------------------------------------------------------------
# ⑤ ShowDesktop（§1.4）
# ---------------------------------------------------------------------------
class ShowDesktopTest(unittest.TestCase):
    def test_fullscreen_is_busy_when_wm_can_toggle(self):
        """契约 §1.4 前置条件：当前工作区无全屏窗口；有 → Busy。"""
        state = model.ShellState(wm_showing_desktop=True, fullscreen_count=1)
        decision = model.decide_show_desktop(state)
        self.assertEqual(decision.error, contract.ERROR_BUSY)
        self.assertIn("全屏", decision.detail)

    def test_ok_when_wm_can_toggle_and_no_fullscreen(self):
        state = model.ShellState(wm_showing_desktop=True, fullscreen_count=0)
        decision = model.decide_show_desktop(state)
        self.assertTrue(decision.ok)
        self.assertIsNone(decision.signal,
                          "§1.4：不要新增 ShowDesktopChanged 信号")

    def test_never_falls_back_to_minimizing_windows(self):
        """契约 §1.4 降级列：**不得**用"最小化所有窗口"模拟（会丢失还原信息）。"""
        state = model.ShellState(wm_showing_desktop=False)
        decision = model.decide_show_desktop(state)
        self.assertFalse(decision.ok)
        self.assertEqual(decision.error, contract.ERROR_UNAVAILABLE)
        self.assertIn("ming-wm", decision.detail)


# ---------------------------------------------------------------------------
# ⑥ SetDockVisible（§1.5）—— 授权、参数、全屏抑制
# ---------------------------------------------------------------------------
class SetDockVisibleTest(unittest.TestCase):
    def setUp(self):
        self.state = model.ShellState(
            dock_present=True, ready=True,
            dock_allowed_pids={1001, 1002}, session_uid=1000, self_pid=999)

    def visibility(self, visible=True, intent=True):
        return model.DockVisibility(visible=visible, intent=intent)

    def test_non_bool_argument_is_invalid_argument(self):
        for bad in ("true", 1, None, 0):
            decision = model.decide_set_dock_visible(
                self.state, self.visibility(), bad, 1001, 1000)
            self.assertEqual(decision.error, contract.ERROR_INVALID_ARGUMENT,
                             "visible=%r 应被拒" % (bad,))

    def test_unauthorized_pid_is_not_authorized(self):
        """§0.5：pid 不在 allowed-peers 里 → NotAuthorized。"""
        decision = model.decide_set_dock_visible(
            self.state, self.visibility(), False, 2002, 1000)
        self.assertEqual(decision.error, contract.ERROR_NOT_AUTHORIZED)
        self.assertIn("allowed-peers", decision.detail)

    def test_wrong_uid_is_not_authorized(self):
        """§0.5 第一个条件：uid 必须是会话所有者。"""
        decision = model.decide_set_dock_visible(
            self.state, self.visibility(), False, 1001, 4242)
        self.assertEqual(decision.error, contract.ERROR_NOT_AUTHORIZED)
        self.assertIn("uid", decision.detail)

    def test_root_uid_is_allowed(self):
        """session-peers.h：root 例外（运维/取证）。"""
        decision = model.decide_set_dock_visible(
            self.state, self.visibility(), False, 1001, 0)
        self.assertTrue(decision.ok)

    def test_missing_allowed_peers_fails_closed(self):
        """文件不可用 → 拒绝一切（不是放行一切）。"""
        state = self.state.copy(dock_allowed_pids=None)
        decision = model.decide_set_dock_visible(
            state, self.visibility(), False, 1001, 1000)
        self.assertEqual(decision.error, contract.ERROR_NOT_AUTHORIZED)
        self.assertIn("fail-closed", decision.detail)

    def test_self_pid_is_allowed_for_selfcheck(self):
        decision = model.decide_set_dock_visible(
            self.state, self.visibility(), False, 999, None)
        self.assertTrue(decision.ok)

    def test_dock_missing_is_failed_not_unavailable(self):
        """§1.5 降级列写"无（纯 SHELL 侧操作）"→ 内部失败用 Failed。"""
        state = self.state.copy(dock_present=False)
        decision = model.decide_set_dock_visible(
            state, self.visibility(), False, 1001, 1000)
        self.assertEqual(decision.error, contract.ERROR_FAILED)

    def test_hide_actually_changes_visibility_and_emits_signal(self):
        vis = self.visibility(visible=True, intent=True)
        decision = model.decide_set_dock_visible(
            self.state, vis, False, 1001, 1000)
        self.assertTrue(decision.ok)
        self.assertFalse(vis.visible, "实际可见性必须真的改了")
        self.assertFalse(vis.intent, "意图必须真的记了")
        self.assertEqual(decision.signal, ("DockVisibilityChanged", False))

    def test_no_change_is_idempotent_and_emits_no_signal(self):
        """§1.5 幂等 I-0 + §1.7"只在实际变化时"发信号。"""
        vis = self.visibility(visible=True, intent=True)
        decision = model.decide_set_dock_visible(
            self.state, vis, True, 1001, 1000)
        self.assertTrue(decision.ok)
        self.assertIsNone(decision.signal)

    def test_fullscreen_suppresses_but_records_intent_and_returns_ok(self):
        """§1.5 硬规则①：全屏时记录意图、不生效、**不发信号**，但返回 ok。"""
        state = self.state.copy(fullscreen_count=2)
        vis = self.visibility(visible=True, intent=True)
        decision = model.decide_set_dock_visible(
            state, vis, False, 1001, 1000)
        self.assertTrue(decision.ok, "用户的动作被接受了，必须 ok（否则 UI 报错）")
        self.assertFalse(vis.intent, "意图必须被记录")
        self.assertTrue(vis.visible, "全屏中实际可见性不得改变")
        self.assertIsNone(decision.signal, "§1.5：意图变化但实际未变 → 不发信号")
        self.assertIn("全屏抑制", decision.log)

    def test_intent_restored_when_fullscreen_count_returns_to_zero(self):
        """§1.5 硬规则①的后半：计数归零后按意图恢复。"""
        vis = self.visibility(visible=True, intent=True)
        state = self.state.copy(fullscreen_count=1)
        model.decide_set_dock_visible(state, vis, False, 1001, 1000)
        self.assertTrue(vis.visible, "全屏中不生效")
        applied, changed, new_visible = vis.on_fullscreen_count_changed(1, 0)
        self.assertTrue(applied)
        self.assertTrue(changed)
        self.assertFalse(new_visible, "退出全屏后按意图（隐藏）恢复")
        self.assertEqual(new_visible, vis.intent)

    def test_no_restore_when_count_does_not_reach_zero(self):
        vis = self.visibility(visible=True, intent=True)
        vis.intent = False
        applied, changed, _ = vis.on_fullscreen_count_changed(2, 1)
        self.assertFalse(applied)
        self.assertFalse(changed)
        self.assertTrue(vis.visible, "计数没归零不得恢复")

    def test_no_restore_when_intent_matches_actual(self):
        vis = self.visibility(visible=True, intent=True)
        applied, changed, _ = vis.on_fullscreen_count_changed(1, 0)
        self.assertFalse(applied)
        self.assertFalse(changed)


class AllowedPeersParsingTest(unittest.TestCase):
    def test_parses_one_pid_per_line(self):
        pids, problems = model.parse_allowed_peers("1001\n1002\n")
        self.assertEqual(pids, {1001, 1002})
        self.assertEqual(problems, [])

    def test_ignores_blank_lines(self):
        pids, problems = model.parse_allowed_peers("\n1001\n\n  \n")
        self.assertEqual(pids, {1001})
        self.assertEqual(problems, [])

    def test_deduplicates(self):
        pids, _ = model.parse_allowed_peers("1001\n1001\n")
        self.assertEqual(pids, {1001})

    def test_rejects_non_numeric_line(self):
        """session-peers.h：禁止其它字符（不做注释语法）。"""
        pids, problems = model.parse_allowed_peers("1001\n# comment\n")
        self.assertEqual(pids, set(), "畸形必须 fail-closed 成空集合")
        self.assertTrue(problems)

    def test_rejects_out_of_range_pid(self):
        pids, problems = model.parse_allowed_peers("0\n")
        self.assertEqual(pids, set())
        self.assertTrue(problems)
        pids, problems = model.parse_allowed_peers("4194305\n")
        self.assertEqual(pids, set())
        self.assertTrue(problems)

    def test_none_is_an_error_not_an_empty_allow_list(self):
        pids, problems = model.parse_allowed_peers(None)
        self.assertEqual(pids, set())
        self.assertTrue(problems)


# ---------------------------------------------------------------------------
# ⑦ ShowOSD（§1.6）—— 参数校验是真的，绘制是假的
# ---------------------------------------------------------------------------
class ShowOsdArgumentTest(unittest.TestCase):
    def setUp(self):
        self.state = model.ShellState(osd_available=False)

    def check(self, kind, value):
        return model.check_osd_argument(kind, value)

    def test_unknown_kind_is_invalid_argument(self):
        """契约 §1.6 第 209 行：未知 kind → InvalidArgument（不得静默忽略）。"""
        for kind in ("input-method", "Volume", "", "volume "):
            ok, error, _m, detail = self.check(kind, 50)
            self.assertFalse(ok, "未知 kind %r 应被拒" % (kind,))
            self.assertEqual(error, contract.ERROR_INVALID_ARGUMENT)
            self.assertIn("未知 kind", detail)

    def test_non_string_kind_is_invalid_argument(self):
        ok, error, _m, _d = self.check(50, 50)
        self.assertFalse(ok)
        self.assertEqual(error, contract.ERROR_INVALID_ARGUMENT)

    def test_type_mismatch_is_invalid_argument(self):
        """契约 §1.6 第 210 行：value 类型不符 → InvalidArgument。"""
        cases = [
            ("volume", "50"),          # u 收到 s
            ("volume", True),          # u 收到 b（bool 是 int 子类，最容易漏）
            ("volume-muted", 1),       # b 收到 u
            ("keyboard-layout", 3),    # s 收到 u
            ("screenshot", 3),         # s 收到 u
            ("brightness", 1.5),       # u 收到 double
        ]
        for kind, value in cases:
            ok, error, _m, detail = self.check(kind, value)
            self.assertFalse(ok, "kind=%r value=%r 应被拒" % (kind, value))
            self.assertEqual(error, contract.ERROR_INVALID_ARGUMENT)
            self.assertIn("需要类型", detail)

    def test_volume_out_of_range_is_invalid_argument(self):
        for value in (-1, 101, 1000):
            ok, error, _m, _d = self.check("volume", value)
            self.assertFalse(ok, "volume=%d 越界应被拒" % value)
            self.assertEqual(error, contract.ERROR_INVALID_ARGUMENT)

    def test_brightness_bounds_are_inclusive(self):
        for value in (0, 100):
            ok, _e, _m, _d = self.check("brightness", value)
            self.assertTrue(ok, "brightness=%d 在 0–100 内应合法" % value)

    def test_screenshot_requires_absolute_path(self):
        ok, error, _m, _d = self.check("screenshot", "shot.png")
        self.assertFalse(ok)
        self.assertEqual(error, contract.ERROR_INVALID_ARGUMENT)
        ok, _e, _m, _d = self.check("screenshot", "/tmp/shot.png")
        self.assertTrue(ok)

    def test_all_frozen_kinds_accept_a_valid_value(self):
        """契约 §1.6 的 11 种 kind 都要有能通过的取值（表不能被写窄）。"""
        samples = {"u": 5, "b": True, "s": "us"}
        for kind, type_name in contract.OSD_KINDS.items():
            value = "/tmp/a.png" if kind == "screenshot" else samples[type_name]
            ok, error, _m, detail = self.check(kind, value)
            self.assertTrue(ok, "kind=%r value=%r 应合法：%s"
                            % (kind, value, detail))

    def test_validation_runs_before_availability(self):
        """参数错时错误名是 InvalidArgument，**不是** NotSupported。

        这是契约 §1.6 的明确要求（调用方 bug 必须暴露），也说明校验没被
        "OSD 未实现"掩盖掉。
        """
        decision = model.decide_show_osd(self.state, "bogus", 1)
        self.assertEqual(decision.error, contract.ERROR_INVALID_ARGUMENT)

    def test_valid_args_still_fail_because_osd_is_not_drawn(self):
        decision = model.decide_show_osd(self.state, "volume", 50)
        self.assertFalse(decision.ok)
        self.assertEqual(decision.error, contract.ERROR_NOT_SUPPORTED)
        self.assertIn("OSD", decision.detail)


# ---------------------------------------------------------------------------
# ⑧ §0.4 标准属性
# ---------------------------------------------------------------------------
class StandardPropertiesTest(unittest.TestCase):
    def test_owner_string_format(self):
        """契约 §0.4：`Owner` = "进程名 + PID，如 ming-shell/1234"。"""
        self.assertEqual(model.owner_string(1234), "ming-shell/1234")

    def test_ready_requires_export_startup_and_activation(self):
        cases = [
            (False, False, False, False),
            (True, False, False, False),
            (True, True, False, False),
            (True, True, True, True),
        ]
        for exported, startup, activated, expected in cases:
            ready, reason = model.compute_ready(
                exported=exported, startup_done=startup, activated=activated)
            self.assertEqual(ready, expected,
                             "exported=%s startup=%s activated=%s -> %s"
                             % (exported, startup, activated, reason))
            self.assertIn("Ready=", reason)

    def test_ready_reason_names_the_missing_fact(self):
        ready, reason = model.compute_ready(
            exported=True, startup_done=False, activated=False)
        self.assertFalse(ready)
        self.assertIn("do_startup", reason)
        self.assertIn("顶栏", reason)

    def test_ready_does_not_depend_on_the_readiness_socket(self):
        """compute_ready 只收三个参数 —— socket 就绪不算（见函数注释）。

        这条用例防止有人把 ipc.py 的 socket 状态塞进 Ready：那会让
        "总线名拿到了但 socket 没建起来"永远不 Ready。
        """
        import inspect
        params = list(inspect.signature(model.compute_ready).parameters)
        self.assertEqual(params, ["exported", "startup_done", "activated"])


class ShellStateTest(unittest.TestCase):
    def test_copy_does_not_mutate_original(self):
        state = model.ShellState(ready=False)
        clone = state.copy(ready=True)
        self.assertFalse(state.ready)
        self.assertTrue(clone.ready)

    def test_copy_rejects_unknown_field(self):
        """防止拼错字段名导致"改了个不存在的开关"而静默无效。"""
        state = model.ShellState()
        with self.assertRaises(AttributeError):
            state.copy(lanucher_available=True)

    def test_fullscreen_count_is_never_negative(self):
        self.assertEqual(model.ShellState(fullscreen_count=-5).fullscreen_count,
                         0)

    def test_default_capabilities_are_all_false(self):
        """默认值必须是"什么都做不到" —— 忘传参数时不能悄悄变成假成功。"""
        state = model.ShellState()
        self.assertFalse(state.launcher_available)
        self.assertFalse(state.osd_available)
        self.assertFalse(state.wm_showing_desktop)
        self.assertFalse(state.dock_present)
        self.assertFalse(state.ready)


if __name__ == "__main__":
    unittest.main(verbosity=2)
