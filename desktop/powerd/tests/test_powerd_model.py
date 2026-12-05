#!/usr/bin/env python3
# 职责：`powerd_model.py` 的纯逻辑单测。零 subprocess、零真 sysfs。
# 契约：docs/design/ming-desktop-config-schema.md §1.11
# 状态：M6 前置
# 负责人：ming-powerd（电源守护）
#
# 覆盖重点（按"错了会怎样"排序）：
#   1. **充电中绝不报低电量** —— 假警报会让用户学会无视所有电源提示
#   2. **critical >= low 必须回退** —— 否则强制挂起阈值永远追不上警告阈值
#   3. **跨阈值只警告一次** —— 每 30 秒弹一次窗等于没有提示
#   4. **插电（critical→low）不警告** —— "充上电了请拔掉"是傻提示
#   5. 多电池取放电中的最低值（保守，不低估风险）
#   6. 合盖未知值回退 suspend（不是 nothing）
#   7. logind 片段格式正确且不碰 HandlePowerKey

import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

import powerd_model as M  # noqa: E402


# ---------------------------------------------------------------------------
# 测试用的假文件系统
# ---------------------------------------------------------------------------


class FakeFS(object):
    """用内存字典模拟 sysfs 目录树。"""

    def __init__(self, tree):
        # tree = {"BAT0/type": "Battery", "BAT0/capacity": "12", ...}
        self.tree = dict(tree)

    def listdir(self, path):
        prefix = path.rstrip("/") + "/"
        names = set()
        for key in self.tree:
            if key.startswith(prefix):
                rest = key[len(prefix):]
                names.add(rest.split("/")[0])
        if names:
            return sorted(names)
        # 没有任何子项：若树里存在以该路径开头的文件（说明目录"存在"），返回空；
        # 否则当作目录不存在。真实 sysfs 里 /sys/class/power_supply 永远存在。
        return []

    def exists(self, path):
        prefix = path.rstrip("/") + "/"
        return any(k.startswith(prefix) or k == path for k in self.tree)

    def read_text(self, path):
        if path not in self.tree:
            raise OSError("no such file: %s" % path)
        return self.tree[path]


def battery_tree(root="/sys/class/power_supply", **batteries):
    """构造 {name: (capacity, status)} → FakeFS。"""
    tree = {}
    for name, spec in batteries.items():
        capacity, status = spec
        tree["%s/%s/type" % (root, name)] = "Battery"
        if capacity is not None:
            tree["%s/%s/capacity" % (root, name)] = str(capacity)
        tree["%s/%s/status" % (root, name)] = status
    return FakeFS(tree)


def settings_with(low=None, critical=None):
    section = {}
    if low is not None:
        section["battery_low_pct"] = low
    if critical is not None:
        section["battery_critical_pct"] = critical
    return {"power": section}


# ---------------------------------------------------------------------------
# A. 电池读数
# ---------------------------------------------------------------------------


class ReadBatteryTests(unittest.TestCase):
    def test_single_battery_normal(self):
        fs = battery_tree(BAT0=(72, "Discharging"))
        r = M.read_battery(fs=fs)
        self.assertTrue(r["present"])
        self.assertEqual(r["capacity"], 72)
        self.assertEqual(r["status"], M.STATUS_DISCHARGING)

    def test_no_battery_is_not_an_error(self):
        """台式机没有电池 —— present=False，不抛，有 reason。"""
        fs = FakeFS({"AC/type": "Mains"})
        r = M.read_battery(fs=fs)
        self.assertFalse(r["present"])
        self.assertIsNone(r["capacity"])
        self.assertIn("没有电池", r["reason"])

    def test_missing_root_does_not_raise(self):
        class BrokenFS(object):
            def listdir(self, path):
                raise OSError("No such file or directory: %s" % path)
        r = M.read_battery(fs=BrokenFS())
        self.assertFalse(r["present"])
        self.assertIn("失败", r["reason"])

    def test_charging_status_parsed(self):
        fs = battery_tree(BAT0=(55, "Charging"))
        r = M.read_battery(fs=fs)
        self.assertEqual(r["status"], M.STATUS_CHARGING)

    def test_not_charging_treated_as_discharging(self):
        """`Not charging` 是"插着电但没在充"（保护电池），仍算放电侧。"""
        self.assertEqual(M.parse_battery_status("Not charging\n"),
                         M.STATUS_DISCHARGING)

    def test_unknown_status_string(self):
        self.assertEqual(M.parse_battery_status("banana"), M.STATUS_UNKNOWN)
        self.assertEqual(M.parse_battery_status(""), M.STATUS_UNKNOWN)

    def test_unreadable_capacity_keeps_battery_but_null_capacity(self):
        fs = FakeFS({
            "/p/BAT0/type": "Battery",
            "/p/BAT0/status": "Discharging",
            # capacity 文件缺失
        })
        r = M.read_battery(fs=fs, root="/p")
        self.assertTrue(r["present"])
        self.assertIsNone(r["capacity"])
        self.assertIn("capacity", r["reason"])

    def test_non_battery_entries_ignored(self):
        fs = FakeFS({
            "/p/AC/type": "Mains",
            "/p/BAT0/type": "Battery",
            "/p/BAT0/capacity": "40",
            "/p/BAT0/status": "Discharging",
        })
        r = M.read_battery(fs=fs, root="/p")
        self.assertEqual(len(r["batteries"]), 1)
        self.assertEqual(r["batteries"][0]["name"], "BAT0")


# ---------------------------------------------------------------------------
# B. 多电池聚合（这是本模块最需要说清"为什么"的地方）
# ---------------------------------------------------------------------------


class AggregateCapacityTests(unittest.TestCase):
    def test_only_discharging_batteries_count(self):
        """一块在放电 8%、一块满电 100% → 取 8%，不是平均 54%。

        平均会高估：顺序放电的机型上，满电那块此时是备用，用不上。
        """
        batteries = [
            {"name": "BAT0", "capacity": 8, "status": M.STATUS_DISCHARGING},
            {"name": "BAT1", "capacity": 100, "status": M.STATUS_FULL},
        ]
        self.assertEqual(M.aggregate_capacity(batteries), 8)

    def test_two_discharging_takes_min(self):
        batteries = [
            {"name": "BAT0", "capacity": 30, "status": M.STATUS_DISCHARGING},
            {"name": "BAT1", "capacity": 12, "status": M.STATUS_DISCHARGING},
        ]
        self.assertEqual(M.aggregate_capacity(batteries), 12)

    def test_no_discharging_falls_back_to_min_of_all(self):
        batteries = [
            {"name": "BAT0", "capacity": 60, "status": M.STATUS_CHARGING},
            {"name": "BAT1", "capacity": 80, "status": M.STATUS_FULL},
        ]
        self.assertEqual(M.aggregate_capacity(batteries), 60)

    def test_all_capacities_none(self):
        batteries = [{"name": "BAT0", "capacity": None,
                      "status": M.STATUS_DISCHARGING}]
        self.assertIsNone(M.aggregate_capacity(batteries))

    def test_empty_list(self):
        self.assertIsNone(M.aggregate_capacity([]))

    def test_aggregate_status_any_discharging_wins(self):
        batteries = [
            {"name": "BAT0", "capacity": 50, "status": M.STATUS_FULL},
            {"name": "BAT1", "capacity": 50, "status": M.STATUS_DISCHARGING},
        ]
        self.assertEqual(M.aggregate_status(batteries), M.STATUS_DISCHARGING)


# ---------------------------------------------------------------------------
# C. 阈值（钳制 + 交叉校验）
# ---------------------------------------------------------------------------


class ThresholdTests(unittest.TestCase):
    def test_defaults_when_section_absent(self):
        self.assertEqual(M.thresholds({}), (15, 5))
        self.assertEqual(M.thresholds(None), (15, 5))

    def test_explicit_values(self):
        self.assertEqual(M.thresholds(settings_with(low=25, critical=10)),
                         (25, 10))

    def test_low_clamped_to_contract_range(self):
        # low 范围 5–50
        self.assertEqual(M.thresholds(settings_with(low=1, critical=1))[0], 5)
        self.assertEqual(M.thresholds(settings_with(low=99, critical=1))[0], 50)

    def test_critical_clamped_to_contract_range(self):
        # critical 范围 1–20
        self.assertEqual(M.thresholds(settings_with(low=40, critical=0))[1], 1)
        self.assertEqual(M.thresholds(settings_with(low=50, critical=99))[1], 20)

    def test_critical_gte_low_falls_back_both_with_warning(self):
        """**最重要的阈值断言**：交叉校验失败必须两个都回退，不是只调一个。"""
        warnings = []
        low, critical = M.thresholds(settings_with(low=10, critical=10),
                                     warn=warnings.append)
        self.assertEqual((low, critical), (15, 5))
        self.assertEqual(len(warnings), 1)
        self.assertIn("critical", warnings[0])

    def test_critical_greater_than_low_falls_back(self):
        low, critical = M.thresholds(settings_with(low=5, critical=20))
        self.assertEqual((low, critical), (15, 5))

    def test_garbage_values_use_contract_defaults(self):
        low, critical = M.thresholds(settings_with(low="abc", critical="xyz"))
        self.assertEqual((low, critical), (15, 5))

    def test_bool_is_not_accepted_as_int(self):
        """`True` 是 int 的子类，若不挡掉会被当成 1 用。"""
        low, critical = M.thresholds(settings_with(low=True, critical=True))
        self.assertEqual((low, critical), (15, 5))


# ---------------------------------------------------------------------------
# D. 电量档位
# ---------------------------------------------------------------------------


class BatteryLevelTests(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(
            M.battery_level(settings_with(), 80, M.STATUS_DISCHARGING),
            M.LEVEL_NORMAL)

    def test_low(self):
        self.assertEqual(
            M.battery_level(settings_with(), 12, M.STATUS_DISCHARGING),
            M.LEVEL_LOW)

    def test_critical(self):
        self.assertEqual(
            M.battery_level(settings_with(), 3, M.STATUS_DISCHARGING),
            M.LEVEL_CRITICAL)

    def test_boundary_low_inclusive(self):
        """等于阈值算触发（`<=`，不是 `<`）。"""
        self.assertEqual(
            M.battery_level(settings_with(), 15, M.STATUS_DISCHARGING),
            M.LEVEL_LOW)

    def test_boundary_critical_inclusive(self):
        self.assertEqual(
            M.battery_level(settings_with(), 5, M.STATUS_DISCHARGING),
            M.LEVEL_CRITICAL)

    def test_charging_never_reports_low(self):
        """**插着电时 8% 也不报警** —— 假警报会让用户无视所有提示。"""
        self.assertEqual(
            M.battery_level(settings_with(), 8, M.STATUS_CHARGING),
            M.LEVEL_NORMAL)
        self.assertEqual(
            M.battery_level(settings_with(), 3, M.STATUS_CHARGING),
            M.LEVEL_NORMAL)

    def test_full_never_reports_low(self):
        self.assertEqual(
            M.battery_level(settings_with(), 3, M.STATUS_FULL),
            M.LEVEL_NORMAL)

    def test_none_capacity_is_unknown(self):
        self.assertIsNone(
            M.battery_level(settings_with(), None, M.STATUS_DISCHARGING))

    def test_out_of_range_capacity_is_unknown_not_warning(self):
        """capacity=999 是坏数据 —— 不该据此判定，更不该触发挂起。"""
        warnings = []
        self.assertIsNone(
            M.battery_level(settings_with(), 999, M.STATUS_DISCHARGING,
                            warn=warnings.append))
        self.assertEqual(len(warnings), 1)

    def test_negative_capacity_is_unknown(self):
        self.assertIsNone(
            M.battery_level(settings_with(), -1, M.STATUS_DISCHARGING))


# ---------------------------------------------------------------------------
# E. 警告去重（跨阈值才提示）
# ---------------------------------------------------------------------------


class ShouldWarnTests(unittest.TestCase):
    def test_normal_to_low_warns(self):
        self.assertTrue(M.should_warn(M.LEVEL_NORMAL, M.LEVEL_LOW))

    def test_low_to_critical_warns(self):
        self.assertTrue(M.should_warn(M.LEVEL_LOW, M.LEVEL_CRITICAL))

    def test_low_to_low_does_not_repeat(self):
        """每 30 秒读一次，同一档位不能重复弹窗。"""
        self.assertFalse(M.should_warn(M.LEVEL_LOW, M.LEVEL_LOW))

    def test_critical_to_critical_does_not_repeat(self):
        self.assertFalse(M.should_warn(M.LEVEL_CRITICAL, M.LEVEL_CRITICAL))

    def test_critical_to_low_after_plugging_in_does_not_warn(self):
        """插上电从极低回到低 —— 不该弹"充上电了请拔掉"。"""
        self.assertFalse(M.should_warn(M.LEVEL_CRITICAL, M.LEVEL_LOW))

    def test_recovery_to_normal_does_not_warn(self):
        self.assertFalse(M.should_warn(M.LEVEL_LOW, M.LEVEL_NORMAL))

    def test_first_read_into_low_warns(self):
        """启动时第一读就是低电量 —— 必须提示（prev=None）。"""
        self.assertTrue(M.should_warn(None, M.LEVEL_LOW))
        self.assertTrue(M.should_warn(None, M.LEVEL_CRITICAL))

    def test_first_read_into_normal_does_not_warn(self):
        self.assertFalse(M.should_warn(None, M.LEVEL_NORMAL))

    def test_unknown_level_never_warns(self):
        self.assertFalse(M.should_warn(M.LEVEL_LOW, None))
        self.assertFalse(M.should_warn(None, None))


# ---------------------------------------------------------------------------
# F. 合盖策略
# ---------------------------------------------------------------------------


class LidActionTests(unittest.TestCase):
    def test_all_four_actions_pass_through(self):
        for action in M.LID_ACTIONS:
            self.assertEqual(M.normalize_lid_action(action), action)

    def test_unknown_falls_back_to_suspend_not_nothing(self):
        """回退 `nothing` 等于"合盖不锁屏"，小白会以为电脑坏了。"""
        self.assertEqual(M.normalize_lid_action("banana"), "suspend")
        self.assertEqual(M.normalize_lid_action(""), "suspend")
        self.assertEqual(M.normalize_lid_action(None), "suspend")

    def test_unknown_logs_warning(self):
        warnings = []
        M.normalize_lid_action("banana", warn=warnings.append)
        self.assertEqual(len(warnings), 1)

    def test_case_and_whitespace_normalized(self):
        self.assertEqual(M.normalize_lid_action("  SUSPEND "), "suspend")

    def test_conf_has_login_section_and_keys(self):
        text = M.lid_conf_text("suspend")
        self.assertIn("[Login]", text)
        self.assertIn("HandleLidSwitch=suspend", text)
        self.assertIn("HandleLidSwitchDocked=suspend", text)

    def test_conf_never_touches_power_key(self):
        """电源键由 modules/01_base.sh 写 HandlePowerKey=ignore，不能被覆盖。

        断言精确到 `Key=`（带等号）—— 注释里**提到** `HandlePowerKey`
        是好事（告诉后来的人为什么不在这里写它），systemd 只解析 `Key=Value`，
        注释不生效。
        """
        for action in M.LID_ACTIONS:
            text = M.lid_conf_text(action)
            self.assertNotIn("HandlePowerKey=", text)
            self.assertNotIn("HandleSuspendKey=", text)
            self.assertNotIn("HandleHibernateKey=", text)

    def test_conf_every_non_comment_line_is_key_value(self):
        """systemd 的 conf 只认 `Key=Value`；任何非注释非空行都必须带等号。"""
        text = M.lid_conf_text("suspend")
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("[") and stripped.endswith("]"):
                continue        # section 头，合法
            self.assertIn("=", stripped, "非注释行必须是 Key=Value：%r" % stripped)

    def test_conf_maps_nothing_to_ignore(self):
        """契约的 `nothing` 对应 logind 的 `ignore`（而不是 `nothing`）。"""
        text = M.lid_conf_text("nothing")
        self.assertIn("HandleLidSwitch=ignore", text)

    def test_conf_maps_shutdown_to_poweroff(self):
        text = M.lid_conf_text("shutdown")
        self.assertIn("HandleLidSwitch=poweroff", text)

    def test_conf_docked_can_differ(self):
        text = M.lid_conf_text("suspend", docked_action="nothing")
        self.assertIn("HandleLidSwitch=suspend", text)
        self.assertIn("HandleLidSwitchDocked=ignore", text)


# ---------------------------------------------------------------------------
# G. 端到端串起来（用假 sysfs 走一遍完整判定）
# ---------------------------------------------------------------------------


class EndToEndModelTests(unittest.TestCase):
    def test_laptop_low_battery_sequence(self):
        """模拟：80% → 12% → 12% → 3%，警告应发生在第 2 次和第 4 次。"""
        settings = settings_with()
        seq = [(80, M.STATUS_DISCHARGING), (12, M.STATUS_DISCHARGING),
               (12, M.STATUS_DISCHARGING), (3, M.STATUS_DISCHARGING)]
        prev = None
        warned_at = []
        for index, (capacity, status) in enumerate(seq):
            level = M.battery_level(settings, capacity, status)
            if M.should_warn(prev, level):
                warned_at.append(index)
            prev = level
        self.assertEqual(warned_at, [1, 3])

    def test_plugging_in_silences_warnings(self):
        """12% 报低电量 → 插电 → 不再报警。"""
        settings = settings_with()
        level1 = M.battery_level(settings, 12, M.STATUS_DISCHARGING)
        level2 = M.battery_level(settings, 12, M.STATUS_CHARGING)
        self.assertTrue(M.should_warn(None, level1))
        self.assertFalse(M.should_warn(level1, level2))

    def test_desktop_machine_never_warns(self):
        fs = FakeFS({"AC/type": "Mains"})
        r = M.read_battery(fs=fs)
        level = M.battery_level(settings_with(), r["capacity"], r["status"])
        self.assertIsNone(level)
        self.assertFalse(M.should_warn(None, level))


if __name__ == "__main__":
    unittest.main(verbosity=2)
