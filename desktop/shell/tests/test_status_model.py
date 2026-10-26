# 职责：status_model.py（顶栏状态区与关机菜单的**纯逻辑**）的单测。
#       本文件**不需要 gi / GTK / X / 真服务**，macOS 上直接跑 —— 这正是把
#       判断从采集与渲染里拆出来的理由（任务书"数据采集与呈现分离"）。
# 契约：docs/design/ming-desktop-dbus-api.md §0.5（token）、§2.1-§2.5（五个动作）
#       docs/design/ming-desktop-config-schema.md §1.9（电量阈值）、§2.2（topbar.*）
# 状态：M3 第 3 步
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_status_model.py' -v
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import status_model as m    # noqa: E402


# ---------------------------------------------------------------------------
# ① 网络：有线 / 无线（含信号强度）/ 断开 / 未知
# ---------------------------------------------------------------------------
class NetworkViewTest(unittest.TestCase):
    def test_wired_icon_text_and_color(self):
        view = m.network_view({"kind": "wired", "iface": "enp3s0"})
        self.assertEqual(view.icon, "net-wired")
        self.assertEqual(view.text, "有线")
        self.assertEqual(view.color_token, m.COLOR_NORMAL)
        self.assertIn("enp3s0", view.tooltip)

    def test_wireless_excellent(self):
        view = m.network_view({"kind": "wireless", "strength": 90})
        self.assertEqual(view.icon, "net-wireless-excellent")
        self.assertEqual(view.text, "Wi-Fi")
        self.assertIn("90%", view.tooltip)

    def test_wireless_good_ok_weak_none_buckets(self):
        cases = [(60, "net-wireless-good"), (30, "net-wireless-ok"),
                 (10, "net-wireless-weak"), (0, "net-wireless-none")]
        for strength, icon in cases:
            view = m.network_view({"kind": "wireless", "strength": strength})
            self.assertEqual(view.icon, icon, "strength=%s" % strength)

    def test_wireless_without_strength_is_unknown_not_zero(self):
        """读不到强度 ≠ 信号 0（否则用户会以为网卡坏了）。"""
        view = m.network_view({"kind": "wireless", "strength": None})
        self.assertEqual(view.icon, "net-wireless-unknown")
        self.assertIn("未知", view.tooltip)

    def test_disconnected_is_offline_and_muted(self):
        view = m.network_view({"kind": "disconnected"})
        self.assertEqual(view.icon, "net-offline")
        self.assertEqual(view.text, "未连接")
        self.assertEqual(view.color_token, m.COLOR_MUTED)

    def test_unknown_kind_shows_unknown_with_reason(self):
        view = m.network_view({"kind": "unknown", "reason": "读 /sys 失败"})
        self.assertEqual(view.icon, "net-unknown")
        self.assertEqual(view.text, "未知")
        self.assertEqual(view.color_token, m.COLOR_MUTED)
        self.assertIn("读 /sys 失败", view.detail)
        self.assertIn("读 /sys 失败", view.tooltip)

    def test_unrecognised_kind_degrades_to_unknown(self):
        """没见过的 kind（驱动/内核新名字）→ 未知，**不猜**有线也不猜断开。"""
        view = m.network_view({"kind": "zigbee"})
        self.assertEqual(view.icon, "net-unknown")

    def test_none_raw_does_not_crash(self):
        self.assertEqual(m.network_view(None).icon, "net-unknown")

    def test_signal_bucket_boundaries(self):
        self.assertEqual(m.signal_bucket(100), "excellent")
        self.assertEqual(m.signal_bucket(75), "excellent")
        self.assertEqual(m.signal_bucket(74), "good")
        self.assertEqual(m.signal_bucket(50), "good")
        self.assertEqual(m.signal_bucket(49), "ok")
        self.assertEqual(m.signal_bucket(25), "ok")
        self.assertEqual(m.signal_bucket(24), "weak")
        self.assertEqual(m.signal_bucket(1), "weak")
        self.assertEqual(m.signal_bucket(0), "none")
        self.assertIsNone(m.signal_bucket(None))
        self.assertIsNone(m.signal_bucket("abc"))


# ---------------------------------------------------------------------------
# ② 音量：0 / 静音 / 50% / 100% / 超界
# ---------------------------------------------------------------------------
class VolumeViewTest(unittest.TestCase):
    def test_zero_is_muted_icon(self):
        view = m.volume_view({"available": True, "level": 0, "muted": False})
        self.assertEqual(view.text, "静音")
        self.assertEqual(view.icon, "vol-muted")

    def test_muted_shows_slash_icon_and_keeps_previous_level(self):
        view = m.volume_view({"available": True, "level": 50, "muted": True})
        self.assertEqual(view.text, "静音")
        self.assertEqual(view.icon, "vol-muted")
        self.assertEqual(view.color_token, m.COLOR_MUTED)
        self.assertIn("50%", view.tooltip)

    def test_fifty_percent(self):
        view = m.volume_view({"available": True, "level": 50, "muted": False})
        self.assertEqual(view.text, "50%")
        self.assertEqual(view.icon, "vol-medium")

    def test_hundred_percent(self):
        view = m.volume_view({"available": True, "level": 100, "muted": False})
        self.assertEqual(view.text, "100%")
        self.assertEqual(view.icon, "vol-high")

    def test_over_range_is_clamped_in_text_but_flagged_in_tooltip(self):
        view = m.volume_view({"available": True, "level": 150, "muted": False})
        self.assertEqual(view.text, "100%")
        self.assertIn("150%", view.tooltip)

    def test_negative_level_is_muted(self):
        view = m.volume_view({"available": True, "level": -5, "muted": False})
        self.assertEqual(view.text, "静音")

    def test_unavailable_shows_unknown_not_zero(self):
        """采集失败显示"未知"，**不是** 0%（0% 会让人以为被静音了）。"""
        view = m.volume_view({"available": False, "reason": "pactl 不可用"})
        self.assertEqual(view.text, "未知")
        self.assertEqual(view.color_token, m.COLOR_MUTED)
        self.assertIn("pactl", view.detail)

    def test_level_none_is_unknown(self):
        view = m.volume_view({"available": True, "level": None})
        self.assertEqual(view.icon, "vol-unknown")

    def test_level_not_a_number_is_unknown(self):
        view = m.volume_view({"available": True, "level": "abc"})
        self.assertEqual(view.icon, "vol-unknown")

    def test_low_and_medium_icon_boundaries(self):
        self.assertEqual(
            m.volume_view({"available": True, "level": 33}).icon, "vol-low")
        self.assertEqual(
            m.volume_view({"available": True, "level": 34}).icon, "vol-medium")
        self.assertEqual(
            m.volume_view({"available": True, "level": 66}).icon, "vol-medium")
        self.assertEqual(
            m.volume_view({"available": True, "level": 67}).icon, "vol-high")


# ---------------------------------------------------------------------------
# ③ 电池：满 / 充电中 / 低电量 / 无电池 / 未知
# ---------------------------------------------------------------------------
class BatteryViewTest(unittest.TestCase):
    def test_no_battery_is_hidden(self):
        """台式机没有电池 → **不显示**（契约 §2.2 show_battery 的"无电池自动隐藏"）。"""
        view = m.battery_view({"present": False, "reason": "没有电池"})
        self.assertFalse(view.visible)
        self.assertEqual(view.text, "")

    def test_show_flag_false_hides_even_with_battery(self):
        view = m.battery_view({"present": True, "percent": 80}, show=False)
        self.assertFalse(view.visible)
        self.assertIn("已关闭", view.tooltip)

    def test_full_is_success_token(self):
        view = m.battery_view({"present": True, "percent": 100,
                               "state": "full"})
        self.assertTrue(view.visible)
        self.assertEqual(view.icon, "battery-full")
        self.assertEqual(view.color_token, m.COLOR_SUCCESS)
        self.assertEqual(view.text, "100%")

    def test_charging_is_success_token(self):
        view = m.battery_view({"present": True, "percent": 40,
                               "state": "charging"})
        self.assertEqual(view.icon, "battery-charging")
        self.assertEqual(view.color_token, m.COLOR_SUCCESS)

    def test_low_battery_is_warning_token(self):
        view = m.battery_view({"present": True, "percent": 10,
                               "state": "discharging"})
        self.assertEqual(view.icon, "battery-low")
        self.assertEqual(view.color_token, m.COLOR_WARNING)

    def test_critical_battery_is_danger_token(self):
        view = m.battery_view({"present": True, "percent": 3,
                               "state": "discharging"})
        self.assertEqual(view.icon, "battery-critical")
        self.assertEqual(view.color_token, m.COLOR_DANGER)

    def test_threshold_boundaries(self):
        """§1.9：<= low_pct 警告、<= critical_pct 危险（边界含等号）。"""
        self.assertEqual(m.battery_view({"present": True, "percent": 15})
                         .color_token, m.COLOR_WARNING)
        self.assertEqual(m.battery_view({"present": True, "percent": 16})
                         .color_token, m.COLOR_NORMAL)
        self.assertEqual(m.battery_view({"present": True, "percent": 5})
                         .color_token, m.COLOR_DANGER)
        self.assertEqual(m.battery_view({"present": True, "percent": 6})
                         .color_token, m.COLOR_WARNING)

    def test_unknown_percent_stays_visible_but_muted(self):
        view = m.battery_view({"present": True, "percent": None})
        self.assertTrue(view.visible)
        self.assertEqual(view.text, "未知")
        self.assertEqual(view.color_token, m.COLOR_MUTED)

    def test_percent_garbage_is_unknown(self):
        view = m.battery_view({"present": True, "percent": "x"})
        self.assertEqual(view.icon, "battery-unknown")

    def test_normal_level(self):
        view = m.battery_view({"present": True, "percent": 70,
                               "state": "discharging"})
        self.assertEqual(view.icon, "battery-normal")
        self.assertEqual(view.color_token, m.COLOR_NORMAL)

    def test_custom_thresholds_are_respected(self):
        view = m.battery_view({"present": True, "percent": 30}, low_pct=40)
        self.assertEqual(view.color_token, m.COLOR_WARNING)


# ---------------------------------------------------------------------------
# ④ 关机菜单：哪些动作在什么条件下置灰
# ---------------------------------------------------------------------------
REACHABLE = {"reachable": True,
             "methods": ["Lock", "Logout", "Reboot", "Shutdown", "Suspend"]}
REACHABLE_WITH_HIBERNATE = {"reachable": True,
                            "methods": ["Lock", "Logout", "Reboot", "Shutdown",
                                        "Suspend", "Hibernate"]}
UNREACHABLE = {"reachable": False, "methods": [],
               "reason": "会话服务未运行"}
BATTERY_OK = {"present": True, "percent": 60, "state": "discharging"}


class MenuViewTest(unittest.TestCase):
    def test_six_actions_in_order(self):
        items = m.menu_view(REACHABLE, BATTERY_OK)
        self.assertEqual([item.key for item in items],
                         ["shutdown", "reboot", "suspend", "hibernate",
                          "logout", "lock"])
        self.assertEqual([item.label for item in items],
                         ["关机", "重启", "挂起", "休眠", "注销", "锁屏"])

    def test_session_unreachable_disables_everything_with_reason(self):
        items = m.menu_view(UNREACHABLE, BATTERY_OK)
        self.assertEqual(len(items), 6)
        for item in items:
            self.assertFalse(item.enabled, item.key)
            self.assertEqual(item.reason, "会话服务未运行")
            self.assertTrue(item.reason, "置灰必须能说出原因")

    def test_session_unreachable_without_reason_uses_default(self):
        items = m.menu_view({"reachable": False}, BATTERY_OK)
        self.assertEqual(items[0].reason, m.UNREACHABLE_REASON)

    def test_session_raw_none_is_unreachable(self):
        items = m.menu_view(None, BATTERY_OK)
        self.assertFalse(items[0].enabled)

    def test_hibernate_disabled_when_contract_has_no_such_method(self):
        """契约 §2 只定义 Lock/Logout/Reboot/Shutdown/Suspend —— 没有 Hibernate。"""
        items = m.menu_view(REACHABLE, BATTERY_OK)
        hibernate = m.menu_item(items, "hibernate")
        self.assertFalse(hibernate.enabled)
        self.assertIn("休眠", hibernate.reason)

    def test_hibernate_enabled_when_service_declares_it_and_battery_present(self):
        items = m.menu_view(REACHABLE_WITH_HIBERNATE, BATTERY_OK)
        self.assertTrue(m.menu_item(items, "hibernate").enabled)

    def test_hibernate_disabled_without_battery(self):
        """无电池（台式机）却有"休眠" → 置灰并说明。"""
        items = m.menu_view(REACHABLE_WITH_HIBERNATE, {"present": False})
        hibernate = m.menu_item(items, "hibernate")
        self.assertFalse(hibernate.enabled)
        self.assertIn("没有电池", hibernate.reason)

    def test_hibernate_disabled_at_low_battery(self):
        """电量 <= power.battery_low_pct（§1.9 默认 15）→ 休眠置灰。"""
        items = m.menu_view(REACHABLE_WITH_HIBERNATE,
                            {"present": True, "percent": 10})
        hibernate = m.menu_item(items, "hibernate")
        self.assertFalse(hibernate.enabled)
        self.assertIn("电量过低", hibernate.reason)

    def test_suspend_allowed_at_low_but_not_critical_battery(self):
        """挂起只受 critical（§1.9 默认 5）约束：10% 仍可挂起。"""
        items = m.menu_view(REACHABLE, {"present": True, "percent": 10})
        self.assertTrue(m.menu_item(items, "suspend").enabled)

    def test_suspend_disabled_at_critical_battery(self):
        items = m.menu_view(REACHABLE, {"present": True, "percent": 3})
        suspend = m.menu_item(items, "suspend")
        self.assertFalse(suspend.enabled)
        self.assertIn("电量极低", suspend.reason)

    def test_suspend_enabled_without_battery(self):
        """台式机（无电池）挂起照常可用：电量闸门只对有电池的机器生效。"""
        items = m.menu_view(REACHABLE, {"present": False})
        self.assertTrue(m.menu_item(items, "suspend").enabled)

    def test_token_methods_need_confirmation(self):
        """契约 §0.5：Logout/Reboot/Shutdown 必须由确认对话框发起。"""
        items = m.menu_view(REACHABLE, BATTERY_OK)
        for key in ("shutdown", "reboot", "logout"):
            self.assertTrue(m.menu_item(items, key).needs_confirm, key)
        for key in ("suspend", "hibernate", "lock"):
            self.assertFalse(m.menu_item(items, key).needs_confirm, key)

    def test_destructive_flags(self):
        items = m.menu_view(REACHABLE, BATTERY_OK)
        self.assertTrue(m.menu_item(items, "shutdown").destructive)
        self.assertTrue(m.menu_item(items, "reboot").destructive)
        self.assertTrue(m.menu_item(items, "logout").destructive)
        self.assertFalse(m.menu_item(items, "lock").destructive)

    def test_methods_map_to_contract_names(self):
        items = m.menu_view(REACHABLE, BATTERY_OK)
        self.assertEqual([item.method for item in items],
                         ["Shutdown", "Reboot", "Suspend", "Hibernate",
                          "Logout", "Lock"])

    def test_custom_thresholds_change_gating(self):
        """阈值来自 settings（§1.9），不是写死在模型里。"""
        # critical=10 → 8% 时挂起也置灰（默认 critical=5 时它还是可用的）
        items = m.menu_view(REACHABLE, {"present": True, "percent": 8},
                            low_pct=25, critical_pct=10)
        self.assertFalse(m.menu_item(items, "suspend").enabled)
        # low=10 → 20% 时休眠可用（默认 low=15 时同样可用，但阈值确实被读了）
        items = m.menu_view(REACHABLE_WITH_HIBERNATE,
                            {"present": True, "percent": 20},
                            low_pct=10, critical_pct=5)
        self.assertTrue(m.menu_item(items, "hibernate").enabled)
        # low=30 → 20% 时休眠置灰
        items = m.menu_view(REACHABLE_WITH_HIBERNATE,
                            {"present": True, "percent": 20},
                            low_pct=30, critical_pct=5)
        self.assertFalse(m.menu_item(items, "hibernate").enabled)

    def test_suspend_greyed_when_logind_says_no(self):
        """契约 §7.2 第 807 行：CanSuspend() == "no" → 按钮不可用。"""
        items = m.menu_view(REACHABLE, BATTERY_OK,
                            power_raw={"can_suspend": "no"})
        suspend = m.menu_item(items, "suspend")
        self.assertFalse(suspend.enabled)
        self.assertIn("不支持挂起", suspend.reason)

    def test_hibernate_greyed_when_logind_says_no(self):
        items = m.menu_view(REACHABLE_WITH_HIBERNATE, BATTERY_OK,
                            power_raw={"can_hibernate": "no"})
        self.assertFalse(m.menu_item(items, "hibernate").enabled)

    def test_challenge_na_and_unknown_do_not_grey_out(self):
        """challenge（走 polkit 认证）/ na / 查询失败（None）→ **不**置灰。"""
        for value in ("challenge", "na", None):
            items = m.menu_view(REACHABLE, BATTERY_OK,
                                power_raw={"can_suspend": value})
            self.assertTrue(m.menu_item(items, "suspend").enabled, value)

    def test_power_raw_none_does_not_gate(self):
        items = m.menu_view(REACHABLE, BATTERY_OK, power_raw=None)
        self.assertTrue(m.menu_item(items, "suspend").enabled)

    def test_menu_item_lookup_missing_returns_none(self):
        self.assertIsNone(m.menu_item(m.menu_view(REACHABLE, BATTERY_OK),
                                      "selfdestruct"))
        self.assertIsNone(m.menu_item(None, "shutdown"))

    def test_every_disabled_item_has_a_nonempty_reason(self):
        """不变量：置灰 ⇒ 有原因。任务书"不能点了没反应"。"""
        for session in (UNREACHABLE, REACHABLE, REACHABLE_WITH_HIBERNATE):
            for battery in (BATTERY_OK, {"present": False},
                            {"present": True, "percent": 2}):
                for item in m.menu_view(session, battery):
                    if not item.enabled:
                        self.assertTrue(item.reason,
                                        "%s 置灰却没有原因" % item.key)

    def test_session_methods_default_is_contract_set(self):
        self.assertEqual(m.session_methods({}),
                         frozenset(m.CONTRACT_SESSION_METHODS))
        self.assertNotIn("Hibernate", m.session_methods({}))


# ---------------------------------------------------------------------------
# ⑤ 快照与"只在变化时刷新"
# ---------------------------------------------------------------------------
def _snapshot(level=50, kind="wired", percent=60):
    return m.build_snapshot(
        {"kind": kind}, {"available": True, "level": level, "muted": False},
        {"present": True, "percent": percent, "state": "discharging"},
        REACHABLE)


class SnapshotTest(unittest.TestCase):
    def test_first_snapshot_reports_all_slots(self):
        self.assertEqual(m.changed_slots(None, _snapshot()),
                         ["network", "volume", "battery", "menu"])

    def test_identical_snapshot_reports_nothing(self):
        """状态没变 → 空列表（上层据此**不**碰控件、不发信号）。"""
        self.assertEqual(m.changed_slots(_snapshot(), _snapshot()), [])
        self.assertFalse(m.is_changed(_snapshot(), _snapshot()))

    def test_network_change_only(self):
        changed = m.changed_slots(_snapshot(), _snapshot(kind="disconnected"))
        self.assertEqual(changed, ["network"])

    def test_volume_change_only(self):
        changed = m.changed_slots(_snapshot(), _snapshot(level=10))
        self.assertEqual(changed, ["volume"])

    def test_battery_change_only(self):
        changed = m.changed_slots(_snapshot(), _snapshot(percent=10))
        self.assertEqual(changed, ["battery"])

    def test_menu_change_is_detected(self):
        prev = _snapshot()
        cur = m.build_snapshot(
            {"kind": "wired"}, {"available": True, "level": 50},
            {"present": True, "percent": 60}, UNREACHABLE)
        self.assertEqual(m.changed_slots(prev, cur), ["menu"])

    def test_snapshot_signature_is_stable(self):
        self.assertEqual(_snapshot().signature(), _snapshot().signature())

    def test_view_equality_uses_signature(self):
        one = m.StatusView("network", icon="net-wired", text="有线")
        two = m.StatusView("network", icon="net-wired", text="有线")
        three = m.StatusView("network", icon="net-offline", text="未连接")
        self.assertEqual(one, two)
        self.assertNotEqual(one, three)
        self.assertEqual(hash(one), hash(two))

    def test_battery_hidden_when_show_battery_false_in_snapshot(self):
        snap = m.build_snapshot({"kind": "wired"},
                                {"available": True, "level": 50},
                                {"present": True, "percent": 60},
                                REACHABLE, show_battery=False)
        self.assertFalse(snap.battery.visible)

    def test_build_snapshot_passes_power_capabilities(self):
        snap = m.build_snapshot({"kind": "wired"},
                                {"available": True, "level": 50},
                                {"present": True, "percent": 60},
                                REACHABLE, power_raw={"can_suspend": "no"})
        self.assertFalse(m.menu_item(snap.menu, "suspend").enabled)

    def test_build_snapshot_uses_custom_thresholds(self):
        snap = m.build_snapshot({"kind": "wired"},
                                {"available": True, "level": 50},
                                {"present": True, "percent": 30},
                                REACHABLE, low_pct=40)
        self.assertEqual(snap.battery.color_token, m.COLOR_WARNING)


if __name__ == "__main__":
    unittest.main(verbosity=2)
