#!/usr/bin/env python3
# 职责：OSD 纯逻辑的单元测试（osd_model.py）。零 GTK、零 X、零文件 IO。
# 契约：docs/design/ming-desktop-dbus-api.md §1.6
#       docs/design/ming-desktop-config-schema.md §1.11
#
# 为什么测这些：
#   "按音量键没反应"是第三方复核点名的 P0。它的成因有两半 ——
#   WM 不 grab（断点①，C 侧）和 shell 不画（断点②，本文件覆盖其逻辑）。
#   OSD 的错法很贵：数字跳错、静音后显示 100%、连按闪烁，
#   用户都会归因为"键盘坏了/系统不行"。这些全是能穷举的算术。
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ming_shell import osd_model as model   # noqa: E402


class StepTests(unittest.TestCase):
    """音量/亮度步进 —— 契约 §1.11 的 ±5 / ±10。"""

    def test_volume_step_matches_contract(self):
        # 契约 `:471`：shell.osd_volume_up = 音量 +5
        self.assertEqual(model.step_volume(50, model.VOLUME_STEP), 55)
        self.assertEqual(model.step_volume(50, -model.VOLUME_STEP), 45)

    def test_brightness_step_matches_contract(self):
        # 契约 `:474`：shell.osd_brightness_up = 亮度 +10
        self.assertEqual(model.step_brightness(40, model.BRIGHTNESS_STEP), 50)

    def test_volume_clamps_at_top(self):
        """加到 100 还继续按 —— 停在 100，不报错、不溢出。"""
        self.assertEqual(model.step_volume(100, 5), 100)
        self.assertEqual(model.step_volume(98, 5), 100)

    def test_volume_clamps_at_bottom(self):
        self.assertEqual(model.step_volume(0, -5), 0)
        self.assertEqual(model.step_volume(3, -5), 0)

    def test_volume_none_treated_as_zero_not_error(self):
        """读不到音量（pactl 缺失）时按一下至少要有反应 —— 不当成错误。"""
        self.assertEqual(model.step_volume(None, 5), 5)
        self.assertEqual(model.step_volume(None, -5), 0)

    def test_brightness_clamps(self):
        self.assertEqual(model.step_brightness(95, 10), 100)
        self.assertEqual(model.step_brightness(None, -10), 0)


class ClampTests(unittest.TestCase):
    def test_clamp_percent_basic(self):
        self.assertEqual(model.clamp_percent(150), 100)
        self.assertEqual(model.clamp_percent(-7), 0)
        self.assertEqual(model.clamp_percent(42), 42)

    def test_clamp_percent_bad_type_returns_low(self):
        self.assertEqual(model.clamp_percent("abc"), 0)
        self.assertEqual(model.clamp_percent(None), 0)


class ParseRequestTests(unittest.TestCase):
    """WM → shell 的请求文件格式。两端是同一份约定，写坏不能崩。"""

    def test_all_five_actions_parse(self):
        for action in (model.OSD_ACTION_VOLUME_UP, model.OSD_ACTION_VOLUME_DOWN,
                       model.OSD_ACTION_VOLUME_MUTE,
                       model.OSD_ACTION_BRIGHTNESS_UP,
                       model.OSD_ACTION_BRIGHTNESS_DOWN):
            got, why = model.parse_request(action + "\n")
            self.assertEqual(got, action, "动作 %r 应解析成功（%s）" % (action, why))

    def test_trailing_crlf_and_spaces_ok(self):
        """WM 侧写的是 "\\n"，但不排除工具加 \\r 或空格。"""
        self.assertEqual(model.parse_request("volume-up\r\n")[0], "volume-up")
        self.assertEqual(model.parse_request("  volume-up  ")[0], "volume-up")

    def test_empty_rejected(self):
        self.assertIsNone(model.parse_request("")[0])
        self.assertIsNone(model.parse_request("\n")[0])
        self.assertIsNone(model.parse_request("   ")[0])

    def test_unknown_action_rejected(self):
        """未知动作必须返回 None —— 显示一个凭空的数字比不显示更糟。"""
        got, why = model.parse_request("volume-explode\n")
        self.assertIsNone(got)
        self.assertIn("未知", why)

    def test_non_string_rejected(self):
        self.assertIsNone(model.parse_request(None)[0])
        self.assertIsNone(model.parse_request(123)[0])

    def test_partial_write_rejected(self):
        """原子 rename 之前的半个动作名（理论上不该发生，但发生了不能误解）。"""
        self.assertIsNone(model.parse_request("volume-u")[0])


class KindMappingTests(unittest.TestCase):
    """动作 → 契约 §1.6 的 kind。"""

    def test_volume_actions_map_to_volume_kind(self):
        self.assertEqual(model.kind_for_action(model.OSD_ACTION_VOLUME_UP),
                         "volume")
        self.assertEqual(model.kind_for_action(model.OSD_ACTION_VOLUME_DOWN),
                         "volume")

    def test_mute_maps_to_volume_muted(self):
        # 契约 §1.6：volume-muted 是 bool，不是 0%。
        self.assertEqual(model.kind_for_action(model.OSD_ACTION_VOLUME_MUTE),
                         "volume-muted")

    def test_brightness_maps_to_brightness_kind(self):
        self.assertEqual(model.kind_for_action(model.OSD_ACTION_BRIGHTNESS_UP),
                         "brightness")

    def test_unknown_action_kind_is_none(self):
        self.assertIsNone(model.kind_for_action("nope"))

    def test_all_kinds_are_in_contract_table(self):
        """每个映射目标都必须是契约冻结表里的名字，不能自造。"""
        contract_kinds = {
            "volume", "volume-muted", "brightness", "workspace",
            "keyboard-layout", "airplane", "night-light", "caps-lock",
            "num-lock", "screenshot", "care-mode",
        }
        for action, kind in model.ACTION_KINDS.items():
            self.assertIn(kind, contract_kinds,
                          "动作 %r 映射到 %r，不在契约表里" % (action, kind))


class LabelTests(unittest.TestCase):
    """显示文本。用户看到的就是这串字。"""

    def test_percent_label(self):
        self.assertEqual(model.label_for("volume", 55), "55%")
        self.assertEqual(model.label_for("brightness", 0), "0%")

    def test_percent_label_clamped(self):
        """绝不显示 105% 或 -3% —— 钳过再格式化。"""
        self.assertEqual(model.label_for("volume", 105), "100%")
        self.assertEqual(model.label_for("brightness", -3), "0%")

    def test_muted_label_is_text_not_zero(self):
        """静音显示"已静音"，不是 0% —— 0% 会让用户以为音量被调没了。"""
        self.assertEqual(model.label_for("volume-muted", True), "已静音")

    def test_workspace_is_one_based_for_display(self):
        """契约内部 0 基索引，显示给人看是 1 基。"""
        self.assertEqual(model.label_for("workspace", 0), "工作区 1")
        self.assertEqual(model.label_for("workspace", 2), "工作区 3")

    def test_unknown_kind_label_empty(self):
        self.assertEqual(model.label_for("screenshot", "/tmp/x.png"), "")

    def test_titles_cover_the_actions_we_drive(self):
        for action in model.ACTION_KINDS:
            kind = model.kind_for_action(action)
            self.assertTrue(model.title_for(kind),
                            "kind %r 没有标题" % (kind,))


class IconTests(unittest.TestCase):
    """图标按音量档位切换 —— 这是用户不看数字也能判断的唯一线索。"""

    def test_volume_icon_tiers(self):
        self.assertEqual(model.icon_name_for("volume", 0),
                         "audio-volume-muted-symbolic")
        self.assertEqual(model.icon_name_for("volume", 20),
                         "audio-volume-low-symbolic")
        self.assertEqual(model.icon_name_for("volume", 50),
                         "audio-volume-medium-symbolic")
        self.assertEqual(model.icon_name_for("volume", 90),
                         "audio-volume-high-symbolic")

    def test_brightness_icon(self):
        self.assertEqual(model.icon_name_for("brightness", 50),
                         "display-brightness-symbolic")

    def test_unknown_kind_has_fallback_icon(self):
        """未知 kind 也要有图标 —— 返回空名会让 Gtk.Image 显示破图。"""
        self.assertTrue(model.icon_name_for("nonsense"))
        self.assertTrue(model.icon_name_for("nonsense").endswith("-symbolic"))


class TimeoutTests(unittest.TestCase):
    def test_visible_for_two_seconds(self):
        self.assertEqual(model.VISIBLE_MS, 2000)
        self.assertFalse(model.should_fade_out(0))
        self.assertFalse(model.should_fade_out(1999))
        self.assertTrue(model.should_fade_out(2000))
        self.assertTrue(model.should_fade_out(5000))


if __name__ == "__main__":
    unittest.main()


class LoadCssTests(unittest.TestCase):
    """跨 GTK 版本的 CSS 装载（tokens.load_css）。

    **这条是今晚挖出来的真 bug**：产品代码硬写
    `provider.load_from_data(css.encode("utf-8"), -1)`（2 参数），
    而 GTK 4.4 的 Python 绑定是 `load_from_data(self, data:list)`（1 参数，
    且要**字节列表**）。⇒ dock / launcher / panel 三个表面的样式表
    在验证机上**一个都没装上**，界面静默退化成 GTK 默认样式。
    """

    def _provider(self, behaviour):
        """造一个假 provider，`behaviour` 决定哪种调用形式成功。"""
        class FakeProvider:
            def __init__(self):
                self.used = None

            def load_from_string(self, css):
                if behaviour != "string":
                    raise AttributeError("no load_from_string")
                self.used = "load_from_string"

            def load_from_data(self, data, length=None):
                if behaviour == "data_len" and length is not None:
                    self.used = "load_from_data(data,-1)"
                    return
                if behaviour == "data_list" and isinstance(data, list):
                    self.used = "load_from_data(list[byte])"
                    return
                if behaviour == "data_len" and length is None:
                    raise TypeError("missing length")
                raise TypeError("Item 0: Must be number, not str")
        return FakeProvider()

    def test_prefers_load_from_string(self):
        from ming_shell import tokens as tokens_mod
        prov = self._provider("string")
        ok, how = tokens_mod.load_css(prov, "window {}")
        self.assertTrue(ok, how)
        self.assertIn("load_from_string", how)

    def test_falls_back_to_data_with_length(self):
        from ming_shell import tokens as tokens_mod
        prov = self._provider("data_len")
        ok, how = tokens_mod.load_css(prov, "window {}")
        self.assertTrue(ok, how)
        self.assertIn("-1", how)

    def test_falls_back_to_byte_list(self):
        """GTK 4.4 走这条 —— 它要 list[byte]，不是 str。"""
        from ming_shell import tokens as tokens_mod
        prov = self._provider("data_list")
        ok, how = tokens_mod.load_css(prov, "window {}")
        self.assertTrue(ok, how)
        self.assertIn("list", how)

    def test_reports_failure_honestly(self):
        """三种形式全失败时必须返回 False —— 不许静默假装装上。"""
        from ming_shell import tokens as tokens_mod
        prov = self._provider("none")
        ok, how = tokens_mod.load_css(prov, "window {}")
        self.assertFalse(ok)
        self.assertTrue(how)

    def test_rejects_empty_css(self):
        """空 CSS 必须算失败。

        `build_stylesheet(None)` 返回 ""（tokens 没加载到时就是这种情况）。
        四种 load 形式对空串**全都成功** —— 于是 provider 里什么都没有，
        界面静默退化成 GTK 默认样式，而调用方以为装上了。
        这正是本项目的"返回成功但什么都没做"。
        """
        from ming_shell import tokens as tokens_mod
        for bad in ("", "   ", "\n\t ", None):
            prov = self._provider("string")   # 连"最能成功"的 provider 也必须被拒
            ok, how = tokens_mod.load_css(prov, bad)
            self.assertFalse(ok, "空 CSS %r 被当成成功了：%s" % (bad, how))
            self.assertIn("空", how)
            self.assertIsNone(prov.used, "不该真的调用 load_*：%r" % (bad,))

    def test_osd_styles_are_in_the_shared_stylesheet(self):
        """OSD 的 CSS 必须真的在 tokens.build_stylesheet 里 ——
        否则 osd.py 加了 class 也没有任何视觉效果（静默）。"""
        from ming_shell import tokens as tokens_mod

        class Stub:
            def color(self, _n):
                return "#000000"

            def get_size(self, _n):
                return 8

            def get_raw(self, _n, d=None):
                return d or "none"

        css = tokens_mod.build_stylesheet(Stub())
        for cls in ("ming-osd", "ming-osd-body", "ming-osd-icon",
                    "ming-osd-title", "ming-osd-value"):
            self.assertIn(cls, css, "样式表里没有 .%s" % cls)
