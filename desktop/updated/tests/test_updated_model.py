#!/usr/bin/env python3
# 职责：`updated_model.py` 的纯逻辑单测。零 GTK、零网络、零真实文件 I/O。
# 契约：docs/design/ming-desktop-config-schema.md §1.14（update.*）、§0.1（未知枚举回退）
# 状态：M6 前置
# 负责人：ming-updated（更新守护）
#
# 覆盖重点：
#   1. 抖动 —— 同 seed 稳定、落在 ±10% 内、不同 seed 会错开
#   2. 间隔钳制 1–168
#   3. 检查门禁三条（开关 / 计费网络 / 未到点）各自独立短路
#   4. **自动重启必须同时满足"开关开" + "当次确认"**（最重要）
#   5. 镜像 fallback 链（不是二选一）
#   6. 通道归一化 + 未知回退
#   7. 畸形输入一律 fail-safe（读不到就当"没有更新"，绝不反过来）

import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

import updated_model as M  # noqa: E402

HOUR = 3600


class JitterTests(unittest.TestCase):
    """抖动：稳定、有界、会错开。"""

    def test_same_seed_is_stable(self):
        """同一台机器两次算出来必须一样 —— 否则每次重算都换时间，等于没有间隔。"""
        a = M.next_check_at(1000, 6, jitter_seed=7)
        b = M.next_check_at(1000, 6, jitter_seed=7)
        self.assertEqual(a, b)

    def test_jitter_within_ten_percent(self):
        """所有 seed 都必须落在 ±10% 内（契约明文）。"""
        base = 6 * HOUR
        for seed in range(0, 200):
            offset = M.jitter_seconds(6, seed)
            self.assertLessEqual(abs(offset), base * 0.10 + 1, "seed=%d" % seed)

    def test_jitter_actually_spreads_machines(self):
        """不同 seed 必须真的错开 —— 否则全球装机同一秒打服务器。"""
        offsets = set(M.jitter_seconds(6, seed) for seed in range(0, 21))
        self.assertGreater(len(offsets), 5, "抖动档位太少：%s" % sorted(offsets))

    def test_jitter_zero_at_middle_seed(self):
        """seed 使 step==10 时偏移必须恰好为 0（±10% 的中点）。"""
        self.assertEqual(M.jitter_seconds(6, 10), 0)

    def test_jitter_handles_garbage_seed(self):
        """seed 是字符串/None 时不崩，按 0 处理。"""
        self.assertIsInstance(M.jitter_seconds(6, "not-a-number"), int)
        self.assertIsInstance(M.jitter_seconds(6, None), int)


class IntervalTests(unittest.TestCase):
    """间隔钳制。"""

    def test_clamp_low(self):
        self.assertEqual(M.clamp_interval_hours(0), 1)

    def test_clamp_high(self):
        self.assertEqual(M.clamp_interval_hours(999), 168)

    def test_clamp_in_range_passthrough(self):
        self.assertEqual(M.clamp_interval_hours(24), 24)

    def test_clamp_garbage_uses_default(self):
        self.assertEqual(M.clamp_interval_hours("nope"), M.DEFAULT_INTERVAL_HOURS)
        self.assertEqual(M.clamp_interval_hours(None), M.DEFAULT_INTERVAL_HOURS)

    def test_next_check_at_includes_interval(self):
        """next_check_at 必须至少推进 interval 小时（不能比这更早）。"""
        now = 1_000_000
        nxt = M.next_check_at(now, 6, jitter_seed=10)   # seed 10 → 抖动 0
        self.assertEqual(nxt, now + 6 * HOUR)


class ShouldCheckTests(unittest.TestCase):
    """检查门禁：三条独立短路。"""

    def test_auto_check_off_blocks(self):
        ok, reason = M.should_check({"update": {"auto_check": False}}, 0, 0, False)
        self.assertFalse(ok)
        self.assertEqual(reason, "auto_check off")

    def test_auto_check_off_real_bool_blocks(self):
        """**用户真的关掉**（backend 写的 JSON `false`）必须阻断。"""
        ok, reason = M.should_check({"update": {"auto_check": False}}, 0, 0, False)
        self.assertFalse(ok)
        self.assertEqual(reason, "auto_check off")

    def test_auto_check_corrupted_string_falls_back_to_contract_default(self):
        """**文件被手改坏**（字符串 `"false"`）时回退契约默认 `true`，不是当 false。

        这看着反直觉，但方向是对的，理由分两层：

        1. **用户真关掉时 backend 写的是 JSON `false`（布尔）** ——
           上面那条用例已经覆盖，用户的真实意图不会被吃掉。
           字符串 `"false"` 只可能来自手改坏的文件，不代表用户意图。

        2. **两种错法的代价不对等**：
           · 当成 `true`（本实现）→ 继续检查 → 只是多用一点流量，**无害**；
           · 当成 `false`            → 再也不检查 → 用户**永远不知道有安全更新**。

        这与 `auto_download` / `auto_reboot` / `metered_ok` 的从严方向相反，
        但**不是不一致**：那三个写坏的代价是"擅自花钱/丢数据"，
        所以它们一律落回 `false`；`auto_check` 写坏的代价只是流量，
        所以落回契约默认 `true`。**判据是"错了会怎样"，不是"哪个方向更保守"。**
        """
        ok, reason = M.should_check({"update": {"auto_check": "false"}}, 100 * HOUR, 0, False)
        self.assertTrue(ok, "损坏的 auto_check 应回退契约默认 true")
        self.assertEqual(reason, "due")

    def test_not_due_blocks(self):
        now = 100 * HOUR
        ok, reason = M.should_check({"update": {}}, now, last_check_at=now, is_metered=False)
        self.assertFalse(ok)
        self.assertEqual(reason, "not due")

    def test_due_passes(self):
        last = 0
        now = 7 * HOUR
        ok, reason = M.should_check({"update": {}}, now, last_check_at=last, is_metered=False)
        self.assertTrue(ok)
        self.assertEqual(reason, "due")

    def test_metered_blocks(self):
        ok, reason = M.should_check({"update": {}}, 100 * HOUR, 0, is_metered=True)
        self.assertFalse(ok)
        self.assertEqual(reason, "metered network")

    def test_metered_ok_allows(self):
        settings = {"update": {"metered_ok": True}}
        ok, reason = M.should_check(settings, 100 * HOUR, 0, is_metered=True)
        self.assertTrue(ok)
        self.assertEqual(reason, "due")

    def test_metered_ok_string_true_does_not_allow(self):
        """`"true"` 字符串不算 true —— 宁可少检查一次，也不能擅自花用户流量费。"""
        settings = {"update": {"metered_ok": "true"}}
        ok, _ = M.should_check(settings, 100 * HOUR, 0, is_metered=True)
        self.assertFalse(ok)

    def test_off_beats_meted(self):
        """开关判定必须**先于**计费网络 —— 关了就是关了，理由要报开关。"""
        settings = {"update": {"auto_check": False, "metered_ok": False}}
        ok, reason = M.should_check(settings, 100 * HOUR, 0, is_metered=True)
        self.assertFalse(ok)
        self.assertEqual(reason, "auto_check off")


class ShouldDownloadTests(unittest.TestCase):
    """下载门禁（契约默认关）。"""

    def test_default_is_off(self):
        self.assertFalse(M.should_download({}))
        self.assertFalse(M.should_download({"update": {}}))

    def test_explicit_true_enables(self):
        self.assertTrue(M.should_download({"update": {"auto_download": True}}))

    def test_string_true_does_not_enable(self):
        self.assertFalse(M.should_download({"update": {"auto_download": "true"}}))


class ShouldRebootTests(unittest.TestCase):
    """**最重要的安全断言**：自动重启必须双条件。"""

    def test_default_off(self):
        self.assertFalse(M.should_reboot({}))

    def test_on_but_no_confirmation_does_not_reboot(self):
        """开关开着但没当次确认 → 不重启。

        这是本文件最该存在的断言：配置写错不能变成用户数据的损失。
        """
        self.assertFalse(M.should_reboot({"update": {"auto_reboot": True}}))

    def test_on_and_confirmed_allows(self):
        self.assertTrue(
            M.should_reboot({"update": {"auto_reboot": True}}, user_confirmed=True))

    def test_confirmed_but_off_does_not_reboot(self):
        """确认了也不能越权 —— 开关关着就是不自动重启（确认只对"这次"有效，
        不代表改写用户的配置）。"""
        self.assertFalse(M.should_reboot({"update": {"auto_reboot": False}},
                                         user_confirmed=True))

    def test_string_true_is_not_enough(self):
        self.assertFalse(M.should_reboot({"update": {"auto_reboot": "true"}},
                                         user_confirmed=True))


class MirrorTests(unittest.TestCase):
    """镜像：自定义优先，否则 fallback 链。"""

    def test_custom_mirror_wins(self):
        url, reason = M.pick_mirror({"update": {"mirror": "https://example.test/m/"}})
        self.assertEqual(url, "https://example.test/m")     # 尾部斜杠去掉
        self.assertEqual(reason, "custom mirror")

    def test_empty_mirror_uses_chain_head(self):
        url, _ = M.pick_mirror({"update": {}})
        self.assertEqual(url, M.MIRROR_CHAIN[0])

    def test_chain_is_fallback_not_either_or(self):
        """链首不可达时必须落到链尾，而不是"没有镜像"。"""
        url, reason = M.pick_mirror({"update": {}}, reachable={M.MIRROR_CHAIN[0]: False,
                                                              M.MIRROR_CHAIN[1]: True})
        self.assertEqual(url, M.MIRROR_CHAIN[1])
        self.assertEqual(reason, "fallback chain")

    def test_all_unreachable_still_returns_a_url(self):
        """全不可达也返回具体域名，让调用方报一个具体失败。"""
        url, reason = M.pick_mirror({"update": {}}, reachable={})
        self.assertEqual(url, M.MIRROR_CHAIN[-1])
        self.assertEqual(reason, "all mirrors unreachable")

    def test_mirror_whitespace_only_is_auto(self):
        url, _ = M.pick_mirror({"update": {"mirror": "   "}})
        self.assertEqual(url, M.MIRROR_CHAIN[0])


class ChannelTests(unittest.TestCase):
    """通道归一化。"""

    def test_known_channels(self):
        for ch in M.CHANNELS:
            self.assertEqual(M.normalize_channel(ch), ch)

    def test_unknown_falls_back_to_stable(self):
        self.assertEqual(M.normalize_channel("nightly"), "stable")

    def test_case_and_space_normalized(self):
        self.assertEqual(M.normalize_channel("  BETA  "), "beta")

    def test_garbage_falls_back(self):
        self.assertEqual(M.normalize_channel(None), "stable")
        self.assertEqual(M.normalize_channel(42), "stable")


class CheckResultTests(unittest.TestCase):
    """check-result.json 解析：畸形输入必须 fail-safe。"""

    def test_normal_payload(self):
        r = M.parse_check_result({
            "available": True, "ready": True, "version": "26.5.0",
            "notes": "x", "update_type": "major", "checked_at_epoch": 123,
        })
        self.assertTrue(r["available"])
        self.assertEqual(r["version"], "26.5.0")
        self.assertEqual(r["checked_at_epoch"], 123)

    def test_none_is_not_available(self):
        """读不到就当作没有更新 —— 绝不反过来触发下载/重启。"""
        r = M.parse_check_result(None)
        self.assertFalse(r["available"])
        self.assertTrue(r["error"])

    def test_garbage_dict_is_not_available(self):
        r = M.parse_check_result({"available": "yes"})
        self.assertFalse(r["available"])

    def test_non_dict_is_not_available(self):
        self.assertFalse(M.parse_check_result([1, 2, 3])["available"])


class FailSafeTests(unittest.TestCase):
    """整体 fail-safe：畸形 settings 不能变成"要自动重启"。"""

    def test_malformed_settings_never_reboot(self):
        for bad in (None, [], "text", 42, {"update": "nope"}, {"update": None}):
            self.assertFalse(M.should_reboot(bad, user_confirmed=True), repr(bad))

    def test_malformed_settings_never_download(self):
        for bad in (None, [], "text", 42, {"update": "nope"}):
            self.assertFalse(M.should_download(bad), repr(bad))


if __name__ == "__main__":
    unittest.main()
