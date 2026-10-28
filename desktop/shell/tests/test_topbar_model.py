#!/usr/bin/env python3
# 职责：`topbar_model.py` 的纯逻辑单测。零 GTK、零 X、零真实文件 I/O。
# 契约：docs/design/ming-desktop-config-schema.md §2.2（行 370–390）
# 状态：M3 第 4 步
# 负责人：ming-shell（桌面外壳）
#
# 覆盖重点（为什么是这些）：
#   1. 默认布局必须**逐字**等于契约 `:385-387` —— 这是"用户什么都不改"时的行为，
#      错了就是所有人的开箱体验都错。
#   2. 未知组件名要忽略而不是让顶栏空白 —— 契约 `:389` 明写"忽略并记 warning"。
#   3. `show_*` 开关要真的过滤 —— 这是最容易写成"读了键但没用"的地方
#      （今晚已经在 `_as_bool`、`--replace` 等处踩过）。
#   4. 时钟格式三条路径 + 非法 custom 的兜底。非法格式在两个平台上表现不同，
#      必须都覆盖到（见 topbar_model `_format_is_safe` 的注释）。
#   5. 坏配置（字符串/None/list 当 settings）不崩。
import os
import sys
import time
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import topbar_model as T  # noqa: E402

# 固定时刻，避免用例受运行时间影响。
_TM = time.strptime("2026-10-26 14:03:07", "%Y-%m-%d %H:%M:%S")


def _s(**topbar):
    """构造 settings：`_s(show_volume=False)` → `{"topbar": {...}}`。"""
    return {"topbar": dict(topbar)}


class FrozenNameTests(unittest.TestCase):
    """契约 `:388` 的冻结组件名。"""

    def test_known_items_are_exactly_the_contract_list(self):
        # 硬编码期望值（**不用本模块的常量反推** —— 那等于自证）。
        expected = {
            "launcher", "workspace-name", "clock", "battery", "network",
            "volume", "status", "user", "spacer", "separator",
        }
        self.assertEqual(set(T.KNOWN_ITEMS), expected)

    def test_default_lists_match_contract_verbatim(self):
        self.assertEqual(T.DEFAULT_LEFT, ("launcher", "workspace-name"))
        self.assertEqual(T.DEFAULT_CENTER, ())
        self.assertEqual(T.DEFAULT_RIGHT,
                         ("volume", "network", "battery", "status", "clock"))


class NormalizeItemsTests(unittest.TestCase):

    def test_unknown_names_are_dropped_but_rest_kept(self):
        self.assertEqual(
            T.normalize_items(["launcher", "typo", "clock"], T.DEFAULT_LEFT),
            ("launcher", "clock"))

    def test_unknown_names_emit_warning(self):
        seen = []
        T.normalize_items(["typo"], T.DEFAULT_LEFT, warn=seen.append)
        self.assertTrue(any("typo" in m for m in seen), seen)

    def test_duplicates_keep_first_position(self):
        self.assertEqual(
            T.normalize_items(["clock", "volume", "clock"], T.DEFAULT_RIGHT),
            ("clock", "volume"))

    def test_all_unknown_falls_back_to_default(self):
        # 关键：全错不能返回空 —— 否则那一段顶栏什么都没有。
        self.assertEqual(T.normalize_items(["a", "b"], T.DEFAULT_LEFT),
                         T.DEFAULT_LEFT)

    def test_empty_list_falls_back_to_default(self):
        self.assertEqual(T.normalize_items([], T.DEFAULT_RIGHT), T.DEFAULT_RIGHT)

    def test_non_list_falls_back_to_default(self):
        for bad in (None, "launcher", 42, {"launcher": 1}):
            self.assertEqual(T.normalize_items(bad, T.DEFAULT_LEFT),
                             T.DEFAULT_LEFT, bad)

    def test_non_string_entries_are_dropped(self):
        self.assertEqual(
            T.normalize_items(["clock", 7, None, "volume"], T.DEFAULT_RIGHT),
            ("clock", "volume"))

    def test_empty_fallback_stays_empty(self):
        # center 的 fallback 就是 ()：用户清空 center 与写错 center 都得到空。
        self.assertEqual(T.normalize_items([], T.DEFAULT_CENTER), ())

    def test_order_is_preserved_exactly(self):
        self.assertEqual(
            T.normalize_items(["clock", "launcher"], T.DEFAULT_LEFT),
            ("clock", "launcher"))


class ResolveLayoutTests(unittest.TestCase):

    def test_empty_settings_gives_contract_defaults(self):
        layout = T.resolve_layout({})
        self.assertEqual(layout["left"], ("launcher", "workspace-name"))
        self.assertEqual(layout["center"], ())
        self.assertEqual(layout["right"],
                         ("volume", "network", "battery", "status", "clock"))

    def test_custom_lists_are_honored_in_order(self):
        layout = T.resolve_layout(_s(
            left_items=["clock"],
            center_items=["launcher"],
            right_items=["battery", "volume"]))
        self.assertEqual(layout["left"], ("clock",))
        self.assertEqual(layout["center"], ("launcher",))
        self.assertEqual(layout["right"], ("battery", "volume"))

    def test_show_volume_false_removes_volume(self):
        layout = T.resolve_layout(_s(show_volume=False))
        self.assertNotIn("volume", layout["right"])
        self.assertIn("network", layout["right"])       # 其它项不受影响

    def test_show_network_false_removes_network(self):
        self.assertNotIn("network", T.resolve_layout(_s(show_network=False))["right"])

    def test_show_battery_false_removes_battery(self):
        self.assertNotIn("battery", T.resolve_layout(_s(show_battery=False))["right"])

    def test_show_status_false_removes_status(self):
        self.assertNotIn("status", T.resolve_layout(_s(show_status=False))["right"])

    def test_show_clock_false_removes_clock(self):
        self.assertNotIn("clock", T.resolve_layout(_s(show_clock=False))["right"])

    def test_show_flags_do_not_touch_untoggled_items(self):
        # launcher / workspace-name / spacer / separator 没有开关，恒显示。
        layout = T.resolve_layout(_s(
            show_clock=False, show_volume=False, show_network=False,
            show_battery=False, show_status=False,
            left_items=["launcher", "workspace-name", "spacer"]))
        self.assertEqual(layout["left"], ("launcher", "workspace-name", "spacer"))

    def test_string_false_does_not_disable(self):
        # 严格布尔：字符串 "false" 不算 false（配置被手写坏时不要猜）。
        self.assertIn("volume", T.resolve_layout(_s(show_volume="false"))["right"])

    def test_bad_settings_does_not_raise(self):
        for bad in (None, "x", [], 42):
            layout = T.resolve_layout(bad)
            self.assertEqual(layout["left"], T.DEFAULT_LEFT, bad)


class ClockTests(unittest.TestCase):

    def test_24h(self):
        self.assertEqual(T.clock_text(_TM, _s(clock_format="24h"))[0], "14:03")

    def test_12h(self):
        self.assertEqual(T.clock_text(_TM, _s(clock_format="12h"))[0], "02:03")

    def test_12h_ampm_marker(self):
        marker = T.ampm_marker(_TM, _s(clock_format="12h"))
        self.assertIn(marker, ("PM", "下午", ""))

    def test_24h_has_no_ampm_marker(self):
        self.assertEqual(T.ampm_marker(_TM, _s(clock_format="24h")), "")

    def test_custom_format(self):
        self.assertEqual(
            T.clock_text(_TM, _s(clock_format="custom",
                                 clock_custom="%H时%M分"))[0],
            "14时03分")

    def test_invalid_custom_falls_back_to_24h(self):
        # `%Q` 在 macOS 上会返回 "Q"、在某些 glibc 上抛、在别处返回 "%Q" ——
        # 三条路径都必须回退到 14:03，而不是把 "Q" 显示给用户。
        for bad in ("%Q", "%", "%E", "%Q%H", ""):
            text, _date = T.clock_text(
                _TM, _s(clock_format="custom", clock_custom=bad))
            self.assertEqual(text, "14:03", bad)

    def test_unknown_clock_format_falls_back_to_24h(self):
        self.assertEqual(
            T.clock_text(_TM, _s(clock_format="solarized"))[0], "14:03")

    def test_show_date_false_blanks_date_only(self):
        text, date = T.clock_text(_TM, _s(show_date=False))
        self.assertEqual(text, "14:03")
        self.assertEqual(date, "")

    def test_show_date_true_gives_date(self):
        self.assertEqual(T.clock_text(_TM, _s(show_date=True))[1], "2026-10-26")

    def test_show_clock_false_blanks_both(self):
        self.assertEqual(T.clock_text(_TM, _s(show_clock=False)), ("", ""))

    def test_with_seconds_appends_seconds(self):
        self.assertEqual(
            T.clock_text(_TM, _s(clock_format="24h"), with_seconds=True)[0],
            "14:03:07")


class SimpleKeyTests(unittest.TestCase):

    def test_topbar_enabled_default_true(self):
        self.assertTrue(T.topbar_visible({}))
        self.assertFalse(T.topbar_visible(_s(enabled=False)))

    def test_height_clamped_to_contract_range(self):
        self.assertEqual(T.topbar_height({}), 32)
        self.assertEqual(T.topbar_height(_s(height=999)), 56)
        self.assertEqual(T.topbar_height(_s(height=1)), 24)
        self.assertEqual(T.topbar_height(_s(height=40)), 40)

    def test_height_rejects_bool_and_string(self):
        # bool 是 int 子类 —— True 不能被当成 1px。
        self.assertEqual(T.topbar_height(_s(height=True)), 32)
        self.assertEqual(T.topbar_height(_s(height="40")), 32)

    def test_position_normalized(self):
        self.assertEqual(T.topbar_position({}), "top")
        self.assertEqual(T.topbar_position(_s(position="bottom")), "bottom")
        self.assertEqual(T.topbar_position(_s(position="left")), "top")

    def test_autohide_default_false(self):
        self.assertFalse(T.topbar_autohide({}))
        self.assertTrue(T.topbar_autohide(_s(autohide=True)))

    def test_transparent_default_true(self):
        self.assertTrue(T.topbar_transparent({}))
        self.assertFalse(T.topbar_transparent(_s(transparent=False)))


class AutoHideTests(unittest.TestCase):
    """`should_autohide` —— 顶栏该不该收起。

    这是"顶栏消失且唤不回"的唯一防线，所以每条失败路径都必须落到**显示**。
    """

    _ON = {"topbar": {"autohide": True}}
    _OFF = {"topbar": {"autohide": False}}

    def test_autohide_off_never_hides_regardless_of_pointer(self):
        # autohide 关闭时指针位置**完全无关** —— 四个位置都不能收起。
        for y in (None, 0, 1, 2, 32, 500):
            self.assertFalse(T.should_autohide(self._OFF, y, 32),
                             "autohide=off 却因 y=%r 收起了" % (y,))

    def test_autohide_off_wins_even_with_garbage_settings_shape(self):
        self.assertFalse(T.should_autohide({"topbar": "garbage"}, 100, 32))

    def test_pointer_at_top_edge_shows(self):
        self.assertFalse(T.should_autohide(self._ON, 0, 32))

    def test_pointer_within_band_shows_inclusive(self):
        # 边界值（y == band）必须**显示**：少一像素就变成"怎么也唤不出"。
        self.assertFalse(T.should_autohide(self._ON, 2, 32))
        self.assertFalse(T.should_autohide(self._ON, 2, 32, hover_band=2))

    def test_pointer_past_band_hides(self):
        self.assertTrue(T.should_autohide(self._ON, 3, 32))
        self.assertTrue(T.should_autohide(self._ON, 32, 32))
        self.assertTrue(T.should_autohide(self._ON, 500, 32))

    def test_pointer_none_hides_when_autohide_on(self):
        # 还没收到 motion / 指针已离开窗口。
        self.assertTrue(T.should_autohide(self._ON, None, 32))

    def test_custom_band_shifts_the_boundary(self):
        self.assertFalse(T.should_autohide(self._ON, 5, 32, hover_band=5))
        self.assertTrue(T.should_autohide(self._ON, 6, 32, hover_band=5))

    def test_band_is_clamped_low(self):
        # 0 / 负数 → 1：不能归一成 0，否则"指针恰在 y=0"会算出 0>0=False
        # 却让 band=0 的"唤出条"没有高度。
        self.assertEqual(T.autohide_band(0), 1)
        self.assertEqual(T.autohide_band(-5), 1)
        self.assertFalse(T.should_autohide(self._ON, 1, 32, hover_band=0))
        self.assertTrue(T.should_autohide(self._ON, 2, 32, hover_band=0))

    def test_band_is_clamped_high(self):
        self.assertEqual(T.autohide_band(999), T.AUTOHIDE_BAND_MAX)
        self.assertEqual(T.autohide_band("bad"), T.AUTOHIDE_BAND_DEFAULT)

    def test_negative_and_nonnumeric_pointer_shows(self):
        # 负 y / 非数值只可能来自越界或坐标系异常 —— 选"显示"。
        self.assertFalse(T.should_autohide(self._ON, -1, 32))
        self.assertFalse(T.should_autohide(self._ON, "bad", 32))
        # 坏 band **不能**把判定搞崩；钳制后仍以 band 为界。
        self.assertFalse(T.should_autohide(self._ON, 1, 32, hover_band="bad"))
        self.assertTrue(T.should_autohide(self._ON, 100, 32, hover_band="bad"))

    def test_nan_pointer_shows(self):
        nan = float("nan")
        self.assertFalse(T.should_autohide(self._ON, nan, 32))

    def test_broken_settings_does_not_raise(self):
        for bad in (None, "garbage", [], 42, {"topbar": None}, {"topbar": []}):
            with self.subTest(bad=bad):
                # 只要不抛就算过；返回值按契约默认（autohide=false）→ False。
                self.assertFalse(T.should_autohide(bad, 100, 32))

    def test_does_not_mutate_settings(self):
        settings = {"topbar": {"autohide": True}}
        snapshot = {"topbar": dict(settings["topbar"])}
        T.should_autohide(settings, 100, 32)
        self.assertEqual(settings, snapshot)

    def test_mutation_guard_would_be_caught(self):
        """钉住"函数真的有判断"这件事。

        如果有人把 `should_autohide` 改成恒 False（或恒 True），上面那些
        用例必须有失败。这条不重复断言返回值，而是**同时**要求
        "autohide=on 且指针远离" 与 "autohide=on 且指针在顶部" 得到**不同**结果。
        恒返回任何单一值都会让这条失败。
        """
        near = T.should_autohide(self._ON, 0, 32)
        far = T.should_autohide(self._ON, 999, 32)
        self.assertNotEqual(near, far,
                            "should_autohide 对近/远指针给出了相同结果 —— 判定是死的")


class StrutValuesTopTests(unittest.TestCase):
    """`_NET_WM_STRUT_PARTIAL` 的 12 个 CARDINAL（契约 §1.4 / §2.2）。

    为什么要专门测这个：顶栏是受管窗口、占 32px，但**不发布 strut 时
    ming-wm 算不出"这块边被占了"** —— `_NET_WORKAREA` 仍是全屏，最大化
    窗口会盖住顶栏。PM 早先修过 WM 的读侧（4dc0f84），写侧从来没做，
    所以这整块逻辑此前不存在。
    """

    def test_default_layout_reserves_top_by_height(self):
        """默认（不改任何键）：top = 32，x 区间覆盖整屏。"""
        values = T.strut_values_top({}, 1280)
        self.assertEqual(len(values), T.STRUT_LENGTH)
        self.assertEqual(len(values), 12)
        # EWMH 顺序：left, right, top, bottom, ...
        self.assertEqual(values[0], 0, "left 不该被顶栏占用")
        self.assertEqual(values[1], 0, "right 不该被顶栏占用")
        self.assertEqual(values[2], 32, "top 必须是顶栏高度")
        self.assertEqual(values[3], 0, "bottom 不该被顶栏占用")
        self.assertEqual(values[8], 0, "top_start_x")
        self.assertEqual(values[9], 1279, "top_end_x 必须是 width-1")

    def test_disabled_topbar_reserves_nothing(self):
        """`topbar.enabled=false` ⇒ 整条不存在 ⇒ 全 0（不能还占 32px）。"""
        values = T.strut_values_top({"topbar": {"enabled": False}}, 1280)
        self.assertEqual(values, [0] * 12)

    def test_collapsed_reserves_nothing(self):
        """autohide 收起 ⇒ 全 0。那 2px 唤出条不该占工作区。"""
        values = T.strut_values_top({}, 1280, collapsed=True)
        self.assertEqual(values, [0] * 12)

    def test_collapsed_overrides_enabled(self):
        """收起优先于 enabled：两者同时为真时仍必须全 0。"""
        settings = {"topbar": {"enabled": True}}
        self.assertEqual(T.strut_values_top(settings, 1280, collapsed=True),
                         [0] * 12)

    def test_height_is_clamped_low(self):
        """`topbar.height` 低于 24 时钳到 24（契约 `:373`）。"""
        self.assertEqual(T.strut_values_top({"topbar": {"height": 1}}, 1280)[2], 24)

    def test_height_is_clamped_high(self):
        """`topbar.height` 高于 56 时钳到 56（契约 `:373`）。"""
        self.assertEqual(T.strut_values_top({"topbar": {"height": 999}}, 1280)[2], 56)

    def test_height_custom_value_is_used(self):
        """合法自定义高度原样生效。"""
        self.assertEqual(T.strut_values_top({"topbar": {"height": 48}}, 1280)[2], 48)

    def test_top_end_x_follows_screen_width(self):
        """屏宽变化 ⇒ top_end_x 跟着变（否则窄屏上右侧会留下没保留的区段）。"""
        self.assertEqual(T.strut_values_top({}, 800)[9], 799)
        self.assertEqual(T.strut_values_top({}, 1920)[9], 1919)
        self.assertNotEqual(T.strut_values_top({}, 800)[9],
                            T.strut_values_top({}, 1920)[9])

    def test_only_top_thickness_is_nonzero(self):
        """除 top 厚度与 top 的 x 区间外，其余 10 个必须全 0。

        这条防的是"抄 dock 的实现时把 bottom 也填了"——那会让屏幕底部
        莫名多出一条保留区。
        """
        values = T.strut_values_top({}, 1280)
        for index in (0, 1, 3, 4, 5, 6, 7, 10, 11):
            self.assertEqual(values[index], 0,
                             "索引 %d 必须为 0（只有 top 相关位可非零）" % index)

    def test_zero_width_does_not_crash(self):
        """屏宽未知（0/None）仍要发 strut：top 厚度才是决定工作区的那一位。"""
        for width in (0, None, "abc"):
            values = T.strut_values_top({}, width)
            self.assertEqual(len(values), 12)
            self.assertEqual(values[2], 32, "屏宽未知时 top 厚度仍必须发出去")

    def test_bad_settings_does_not_crash(self):
        """坏 settings（字符串/None/list）不崩，且回退到契约默认。"""
        for bad in ("garbage", None, [], 42):
            values = T.strut_values_top(bad, 1280)
            self.assertEqual(values[2], 32, "坏 settings 必须回退默认高度")

    def test_string_height_falls_back_to_default(self):
        """`height` 被手改成字符串时按无效处理（不能 int("abc") 崩）。"""
        self.assertEqual(
            T.strut_values_top({"topbar": {"height": "abc"}}, 1280)[2], 32)

    def test_strut_is_empty_helper(self):
        """`strut_is_empty` 对全 0 与含非零的判断。"""
        self.assertTrue(T.strut_is_empty([0] * 12))
        self.assertTrue(T.strut_is_empty([]))
        self.assertTrue(T.strut_is_empty(None))
        self.assertFalse(T.strut_is_empty(T.strut_values_top({}, 1280)))

    def test_strut_values_are_integers(self):
        """XChangeProperty 要 32 位无符号；float 会静默截断成 0。"""
        for value in T.strut_values_top({"topbar": {"height": 40}}, 1280):
            self.assertIsInstance(value, int)
            self.assertGreaterEqual(value, 0)
            self.assertLess(value, 2 ** 32)


if __name__ == "__main__":
    unittest.main()
