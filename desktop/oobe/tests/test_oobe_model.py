#!/usr/bin/env python3
# 职责：`oobe_model.py` 的纯逻辑单测。零 GTK、零真实文件 I/O。
# 契约：docs/design/ming-desktop-config-schema.md §1.15（§1.4 主题、§1.13 关怀、§0.1 枚举回退）
# 状态：M5 第 1 步
# 负责人：ming-oobe（首次启动引导）
#
# 覆盖重点：
#   1. 续做判定（空 settings → 第一步；部分完成 → 正确续做；全完成 → done）
#   2. 布尔步骤的缺口（care/account 无法从 settings 区分"答了 false"与"没答"）
#   3. 写回映射（theme → appearance.theme + appearance.dark；care → care.enabled）
#   4. 纯函数性（不修改入参 —— 调用方可能还要用旧值做对比）
#   5. 契约 §0.1：未知枚举回退 auto，不崩
#
# 跑法：
#   python3 -m unittest discover -s desktop/oobe/tests -p 'test_*.py' -v
import os
import sys
import unittest

# `oobe_model.py` 与 `tests/` 同级（都在 desktop/oobe/ 下），不是子包。
# 与 desktop/shell/tests/test_launcher_model.py 同一套写法：把包根塞进 sys.path，
# 这样从仓库根 discover 也能 import（否则 ModuleNotFoundError）。
_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/oobe
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

import oobe_model as M                       # noqa: E402


class NextStepTests(unittest.TestCase):
    """续做判定：从已写回的值推断该从哪一步继续。"""

    def test_empty_settings_starts_at_language(self):
        self.assertEqual(M.next_step({}), M.STEP_LANGUAGE)

    def test_none_settings_starts_at_language(self):
        self.assertEqual(M.next_step(None), M.STEP_LANGUAGE)

    def test_language_only_resumes_at_timezone(self):
        """★ 任务书要求的实测：只填了 language → 必须返回 timezone。"""
        settings = {"oobe": {"language": "zh-CN"}}
        self.assertEqual(M.next_step(settings), M.STEP_TIMEZONE)

    def test_language_and_timezone_resumes_at_theme(self):
        settings = {"oobe": {"language": "zh-CN", "timezone": "Asia/Shanghai"}}
        self.assertEqual(M.next_step(settings), M.STEP_THEME)

    def test_three_strings_filled_resumes_at_care(self):
        settings = {
            "oobe": {
                "language": "zh-CN",
                "timezone": "Asia/Shanghai",
                "theme_choice": "dark",
            }
        }
        self.assertEqual(M.next_step(settings), M.STEP_CARE)

    def test_whitespace_only_string_counts_as_unanswered(self):
        """空白串等于没答 —— 否则用户点"下一步"但空输入会跳过该步骤。"""
        settings = {"oobe": {"language": "   "}}
        self.assertEqual(M.next_step(settings), M.STEP_LANGUAGE)

    def test_non_string_value_counts_as_unanswered(self):
        """契约里这些键都是 `s`；类型不对时按未答处理，而不是崩。"""
        settings = {"oobe": {"language": 123}}
        self.assertEqual(M.next_step(settings), M.STEP_LANGUAGE)

    def test_oobe_section_wrong_type_does_not_crash(self):
        """配置被手改成 `"oobe": "oops"` 时也必须有确定行为。"""
        self.assertEqual(M.next_step({"oobe": "oops"}), M.STEP_LANGUAGE)


class BooleanStepGapTests(unittest.TestCase):
    """布尔步骤的可续做性是契约缺口，这里把行为钉死。"""

    def _through_theme(self):
        return {
            "oobe": {
                "language": "zh-CN",
                "timezone": "Asia/Shanghai",
                "theme_choice": "light",
            }
        }

    def test_care_without_progress_is_reasked(self):
        """★ progress 缺失时，care 一律当未答（保守：宁可多问一次）。"""
        self.assertEqual(M.next_step(self._through_theme()), M.STEP_CARE)

    def test_care_answered_false_with_progress_moves_on(self):
        """care_choice=False 且 progress 记了 care → 不该再问 care。"""
        settings = self._through_theme()
        settings["oobe"]["care_choice"] = False
        progress = {"version": 1, "answered": ["care"]}
        self.assertEqual(M.next_step(settings, progress), M.STEP_ACCOUNT)

    def test_old_storage_progress_is_not_a_scallion_login(self):
        settings = self._through_theme()
        settings["oobe"]["care_choice"] = False
        settings["oobe"]["account_created"] = False
        progress = {"version": 1, "answered": ["care", "account"]}
        self.assertEqual(M.next_step(settings, progress), M.STEP_SCALLION)
        self.assertEqual(M.resume_page(settings, progress), (M.STEP_SCALLION, False))
        settings["oobe"]["completed"] = True
        self.assertEqual(M.resume_page(settings, progress), (M.STEP_DONE, False))

    def test_account_not_marked_keeps_account_step(self):
        settings = self._through_theme()
        progress = {"version": 1, "answered": ["care"]}
        self.assertEqual(M.next_step(settings, progress), M.STEP_ACCOUNT)

    def test_malformed_progress_falls_back_to_reasking(self):
        for bad in (None, {}, {"answered": "care"}, {"version": 1, "answered": [{}]}):
            with self.subTest(progress=bad):
                self.assertEqual(
                    M.next_step(self._through_theme(), bad), M.STEP_CARE)


class IsCompletedTests(unittest.TestCase):

    def test_default_is_false(self):
        self.assertFalse(M.is_completed({}))

    def test_true_only_for_real_bool(self):
        self.assertTrue(M.is_completed({"oobe": {"completed": True}}))

    def test_string_false_is_not_completed(self):
        """★ 配置被手改成 `"completed": "false"` 时不能误判为已完成
        （Python 里非空字符串是 truthy）。"""
        self.assertFalse(M.is_completed({"oobe": {"completed": "false"}}))
        self.assertFalse(M.is_completed({"oobe": {"completed": 1}}))


class ApplyStepTests(unittest.TestCase):

    def test_language_writes_contract_key(self):
        updated = M.apply_step({}, M.STEP_LANGUAGE, "zh-CN")
        self.assertEqual(updated["oobe"]["language"], "zh-CN")

    def test_timezone_writes_contract_key(self):
        updated = M.apply_step({}, M.STEP_TIMEZONE, "Asia/Shanghai")
        self.assertEqual(updated["oobe"]["timezone"], "Asia/Shanghai")

    def test_theme_writes_theme_choice_and_appearance(self):
        """★ 主题步骤必须同时写 `oobe.theme_choice` 与 `appearance.theme`
        —— 后者才是真正的渲染开关（契约 §1.4）。"""
        updated = M.apply_step({}, M.STEP_THEME, "dark")
        self.assertEqual(updated["oobe"]["theme_choice"], "dark")
        self.assertEqual(updated["appearance"]["theme"], "dark")
        self.assertIs(updated["appearance"]["dark"], True)

    def test_theme_auto_roundtrip(self):
        updated = M.apply_step({}, M.STEP_THEME, "auto")
        self.assertEqual(updated["oobe"]["theme_choice"], "auto")
        self.assertEqual(updated["appearance"]["theme"], "auto")
        # auto 无法用布尔表达 → 派生值写 False；权威值是 appearance.theme
        self.assertIs(updated["appearance"]["dark"], False)

    def test_theme_unknown_enum_falls_back_to_auto(self):
        """契约 §0.1：未知枚举 → 回退默认值并记 warning，不崩溃。"""
        warnings = []
        updated = M.apply_step({}, M.STEP_THEME, "solarized", warn=warnings.append)
        self.assertEqual(updated["oobe"]["theme_choice"], "auto")
        self.assertEqual(len(warnings), 1)
        self.assertIn("solarized", warnings[0])

    def test_theme_case_insensitive_and_trimmed(self):
        updated = M.apply_step({}, M.STEP_THEME, "  DARK  ")
        self.assertEqual(updated["oobe"]["theme_choice"], "dark")

    def test_care_writes_care_choice_and_care_enabled(self):
        """★ 关怀步骤必须同时写 `care.enabled`，否则 ming-tokens-gen 不会用关怀倍率。"""
        updated = M.apply_step({}, M.STEP_CARE, True)
        self.assertIs(updated["oobe"]["care_choice"], True)
        self.assertIs(updated["care"]["enabled"], True)

    def test_care_false_still_writes_care_enabled_false(self):
        updated = M.apply_step({"care": {"enabled": True}}, M.STEP_CARE, False)
        self.assertIs(updated["oobe"]["care_choice"], False)
        self.assertIs(updated["care"]["enabled"], False)

    def test_account_writes_account_created(self):
        updated = M.apply_step({}, M.STEP_ACCOUNT, True)
        self.assertIs(updated["oobe"]["account_created"], True)

    def test_unknown_step_returns_copy_unchanged(self):
        original = {"oobe": {"language": "zh-CN"}}
        updated = M.apply_step(original, "nonsense-step", "x")
        self.assertEqual(updated, original)

    def test_apply_step_does_not_mutate_input(self):
        """★ 纯函数性：调用方可能还要用旧值。"""
        original = {"oobe": {"language": "zh-CN"}, "care": {"enabled": False}}
        snapshot = {"oobe": {"language": "zh-CN"}, "care": {"enabled": False}}
        M.apply_step(original, M.STEP_CARE, True)
        self.assertEqual(original, snapshot)

    def test_apply_step_self_heals_non_dict_sections(self):
        """`"oobe": "oops"` / `"appearance": []` 都应该被自愈成 dict，而不是抛
        `AttributeError: 'str' object has no attribute '...'`。"""
        updated = M.apply_step({"oobe": "oops", "appearance": []}, M.STEP_THEME, "light")
        self.assertIsInstance(updated["oobe"], dict)
        self.assertIsInstance(updated["appearance"], dict)
        self.assertEqual(updated["appearance"]["theme"], "light")


class FinishTests(unittest.TestCase):

    def test_finish_sets_completed_and_version(self):
        updated = M.finish({"oobe": {"language": "zh-CN"}}, "26.5.0")
        self.assertIs(updated["oobe"]["completed"], True)
        self.assertEqual(updated["oobe"]["completed_version"], "26.5.0")
        # 之前的键必须保留（不重置用户数据，契约 §4.2 规则 2）
        self.assertEqual(updated["oobe"]["language"], "zh-CN")

    def test_finish_without_version_writes_unknown(self):
        updated = M.finish({}, None)
        self.assertEqual(updated["oobe"]["completed_version"], "unknown")

    def test_finish_does_not_mutate_input(self):
        original = {"oobe": {"language": "zh-CN"}}
        M.finish(original, "26.5.0")
        self.assertNotIn("completed", original["oobe"])


class VersionParseTests(unittest.TestCase):
    """版本号来自 `/etc/os-release`（`modules/01_base.sh` 只写这个文件）。"""

    def test_plain_value(self):
        text = 'NAME="Ming OS"\nVERSION_ID=26.5.0\nID=ming-os\n'
        self.assertEqual(M.read_version_from_os_release(text), "26.5.0")

    def test_quoted_value(self):
        text = 'VERSION_ID="26.5.0"\n'
        self.assertEqual(M.read_version_from_os_release(text), "26.5.0")

    def test_single_quoted_value(self):
        text = "VERSION_ID='26.5.0'\n"
        self.assertEqual(M.read_version_from_os_release(text), "26.5.0")

    def test_missing_key_returns_unknown(self):
        self.assertEqual(M.read_version_from_os_release('NAME="Ming OS"\n'), "unknown")

    def test_garbage_returns_unknown_instead_of_raising(self):
        for bad in ("", None, "\x00\x01", "VERSION_ID=", "=====", "VERSION_ID"):
            with self.subTest(text=bad):
                self.assertEqual(M.read_version_from_os_release(bad), "unknown")

    def test_comment_line_ignored(self):
        text = '# VERSION_ID=9.9.9\nVERSION_ID=26.5.0\n'
        self.assertEqual(M.read_version_from_os_release(text), "26.5.0")


class ProgressTests(unittest.TestCase):

    def test_mark_adds_step_once(self):
        progress = M.progress_reset()
        once = M.progress_mark(progress, M.STEP_CARE)
        twice = M.progress_mark(once, M.STEP_CARE)
        self.assertEqual(twice["answered"], [M.STEP_CARE])

    def test_mark_ignores_done_and_unknown_steps(self):
        progress = M.progress_reset()
        self.assertEqual(M.progress_mark(progress, M.STEP_DONE)["answered"], [])
        self.assertEqual(M.progress_mark(progress, "nonsense")["answered"], [])

    def test_mark_does_not_mutate_input(self):
        progress = M.progress_reset()
        M.progress_mark(progress, M.STEP_CARE)
        self.assertEqual(progress["answered"], [])

    def test_sanity(self):
        self.assertTrue(M.progress_is_sane(M.progress_reset()))
        self.assertFalse(M.progress_is_sane(None))
        self.assertFalse(M.progress_is_sane({"version": 999, "answered": []}))
        self.assertFalse(M.progress_is_sane({"version": 1, "answered": "care"}))


class FullWalkthroughTests(unittest.TestCase):
    """端到端：模拟用户走完一遍，同时验证每一步之后 next_step 都推进一格。"""

    def test_walk_all_steps_in_order(self):
        settings = {}
        progress = M.progress_reset()

        expected = [M.STEP_LANGUAGE, M.STEP_TIMEZONE, M.STEP_THEME,
                    M.STEP_CARE, M.STEP_STORAGE, M.STEP_SCALLION,
                    M.STEP_QUICKSTART, M.STEP_DONE]
        answers = {
            M.STEP_LANGUAGE: "zh-CN",
            M.STEP_TIMEZONE: "Asia/Shanghai",
            M.STEP_THEME: "dark",
            M.STEP_CARE: True,
            M.STEP_STORAGE: None,
            M.STEP_SCALLION: None,
            M.STEP_QUICKSTART: None,
        }

        for index, step in enumerate(expected):
            self.assertEqual(M.next_step(settings, progress), step,
                             "第 %d 步应为 %s" % (index + 1, step))
            if step == M.STEP_DONE:
                break
            settings = M.apply_step(settings, step, answers[step])
            progress = M.progress_mark(progress, step)

        settings = M.finish(settings, "26.5.0")
        self.assertTrue(M.is_completed(settings))
        self.assertEqual(settings["appearance"]["theme"], "dark")
        self.assertIs(settings["care"]["enabled"], True)
        self.assertNotIn("account_created", settings["oobe"])
        self.assertEqual(M.next_step(settings, progress), M.STEP_DONE)

    def test_interrupted_after_theme_resumes_at_care(self):
        """★ 契约 §1.15 的核心要求：中断后从下一步继续，不是从头再来。"""
        settings = {}
        progress = M.progress_reset()
        for step, value in ((M.STEP_LANGUAGE, "zh-CN"),
                           (M.STEP_TIMEZONE, "Asia/Shanghai"),
                           (M.STEP_THEME, "light")):
            settings = M.apply_step(settings, step, value)
            progress = M.progress_mark(progress, step)
        # ... 用户在这里强制关机 ...
        self.assertEqual(M.next_step(settings, progress), M.STEP_CARE)

    def test_steps_remaining_counts_down(self):
        self.assertEqual(M.steps_remaining({}), len(M.STEPS))
        settings = M.apply_step({}, M.STEP_LANGUAGE, "zh-CN")
        self.assertEqual(M.steps_remaining(settings), len(M.STEPS) - 1)

    def test_step_index_helpers(self):
        self.assertEqual(M.step_index(M.STEP_LANGUAGE), 0)
        self.assertEqual(M.step_index(M.STEP_DONE), len(M.STEPS))
        self.assertEqual(M.step_index("nonsense"), -1)


class NavigationTests(unittest.TestCase):
    def test_round_trip_preserves_explicit_back_navigation(self):
        settings = {"oobe": {"language": "zh-CN", "timezone": "Asia/Tokyo",
                             "theme_choice": "dark", "care_choice": False}}
        progress = {"version": 1, "answered": ["care", "account", "scallion"]}
        page = M.STEP_QUICKSTART
        for previous in reversed((M.STEP_WELCOME,) + M.STEPS[:-1]):
            self.assertEqual(M.previous_page(page), previous)
            self.assertEqual(M.following_page(previous), page)
            position = M.progress_page(progress, previous)
            self.assertEqual(M.resume_page(settings, position), (previous, False))
            self.assertNotIn("page", progress)
            page = previous
        self.assertEqual(M.previous_page(M.STEP_TIMEZONE), M.STEP_LANGUAGE)

    def test_shortcuts_return_to_welcome_without_dropping_unanswered_questions(self):
        for page in M.SHORTCUT_STEPS:
            progress = M.progress_page(M.progress_reset(), page, shortcut=True)
            self.assertEqual(M.resume_page({}, progress), (page, True))
            self.assertEqual(M.previous_page(page, True), M.STEP_WELCOME)
            self.assertEqual(M.following_page(page, True), M.STEP_WELCOME)
            self.assertEqual(M.next_step({}, M.progress_mark(progress, page)), M.STEP_LANGUAGE)

    def test_cursor_cannot_skip_or_complete_unanswered_steps(self):
        for page in (M.STEP_DONE, M.STEP_QUICKSTART, "mystery", {}, None):
            progress = {"version": 1, "page": page, "answered": []}
            self.assertEqual(M.resume_page({}, progress), (M.STEP_WELCOME, False))
        settings = {"oobe": {"language": "zh-CN", "timezone": "Asia/Tokyo",
                             "theme_choice": "dark"}}
        progress = {"version": 1, "page": "done", "answered": list(M.STEPS)}
        self.assertEqual(M.resume_page(settings, progress), (M.STEP_QUICKSTART, False))

    def test_optional_pages_never_rewrite_legacy_account_state(self):
        for old in ({"oobe": {}}, {"oobe": {"account_created": True, "extra": 17}}):
            for step in (M.STEP_STORAGE, M.STEP_SCALLION, M.STEP_QUICKSTART):
                self.assertEqual(M.apply_step(old, step, None), old)


# ---------------------------------------------------------------------------
# 文案护栏：界面不许承诺代码做不到的事
#
# 背景（2026-10-28，第三方复核 C 角发现、PM 逐条核实）：
#   OOBE 第一步原文写「界面会立即切换成你选的语言。」
#   而全仓 gettext 0 个文件、.po 0 个、2433 处硬编码中文字面量
#   ⇒ 用户选 English，界面纹丝不动。**这是对用户撒谎。**
#   完成页还写「随时可以在「设置」里修改语言、时区和外观」——
#   设置里既没有语言页也没有时区页，三件里两件是假的。
#
# 一个"谎报功能"的 Beta 比"功能不全"的 Beta 更危险：
#   用户会以为是自己不会用，而不是软件没做。
#
# 这几条测试存在的意义：**同类文案再被加回来时立刻变红。**
# ---------------------------------------------------------------------------

import pathlib as _pathlib

_REPO_ROOT = _pathlib.Path(__file__).resolve().parents[3]
_OOBE_SRC = _pathlib.Path(_PKG_ROOT) / "ming_oobe.py"
_DESKTOP = _REPO_ROOT / "desktop"
_ASSETS = _REPO_ROOT / "assets"


def _oobe_text():
    return _OOBE_SRC.read_text(encoding="utf-8")


def _strip_comments(text):
    """去掉 # 注释与 docstring 行 —— **护栏不能被我自己的注释骗过**。

    这条是踩出来的：第一版护栏用「文件里有没有出现 gettext」判断 i18n 是否存在，
    而我自己在说明这个 bug 的注释里就写了 "gettext" 三个字，
    于是护栏判定"已有 i18n" → skipTest → **护栏把自己关掉了**。
    """
    out = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        # 去掉行尾注释（够用即可：本项目不在字符串里放 # 注释）
        idx = line.find("  #")
        out.append(line[:idx] if idx > 0 else line)
    return "\n".join(out)


def _iter_prod_py():
    """遍历**产品代码**的 .py（排除 tests/ 与 __pycache__）。

    为什么必须排除 tests：护栏扫描 `desktop/**/*.py` 时，
    **护栏测试文件自己也在里面** —— 它的 docstring 和断言里写着
    "timedatectl set-timezone"，于是护栏判定"已有代码调用" → skipTest。
    **护栏把自己关掉了。** 这个坑今晚踩了两次（另一次是注释里的 gettext）。
    """
    for root in (_DESKTOP, _ASSETS):
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            if not path.is_file():
                continue
            parts = path.parts
            if "tests" in parts or "__pycache__" in parts:
                continue
            if path.name.startswith("test_"):
                continue
            yield path


def _has_gettext():
    """全仓是否**真的 import 了** gettext（不是注释里提过）。"""
    for path in _iter_prod_py():
        try:
            code = _strip_comments(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        for line in code.splitlines():
            t = line.strip()
            if t.startswith("import gettext") or t.startswith("from gettext"):
                return True
    return False


class CopyHonestyTests(unittest.TestCase):
    """文案只能承诺本版本真的做得到的事。"""

    #: 如果没有 i18n，这些短语就**不许出现**在 OOBE 文案里。
    I18N_PROMISES = (
        "立即切换",          # 原缺陷原话
        "修改语言",          # 完成页让用户去设置里改语言
        "切换语言",
        "界面语言会变",
    )

    def test_no_i18n_promise_without_gettext(self):
        """承诺"语言会切换"之前，必须真的有 gettext。

        这条钉的是 2026-10-28 那个 P0：文案承诺了 i18n，代码里一个 gettext 都没有。
        """
        src = _strip_comments(_oobe_text())
        if _has_gettext():
            self.skipTest("全仓已有 gettext —— 文案承诺合法")
        for phrase in self.I18N_PROMISES:
            self.assertNotIn(
                phrase, src,
                "OOBE 文案出现「%s」，但全仓没有 gettext —— 这是在向用户承诺"
                "本版本做不到的事" % phrase)

    def test_completion_page_only_points_to_existing_settings_pages(self):
        """完成页只许指向设置里**真的存在**的页。

        设置页实际清单（assets/ming-settings.py）：
          home/account/network/storage/appearance/update/display/care/
          advanced/hardware/restore
        **没有 language，没有 timezone。**
        """
        src = _strip_comments(_oobe_text())
        picker = _pathlib.Path(_REPO_ROOT) / "assets" / "ming-settings.py"
        if not picker.exists():
            self.skipTest("ming-settings.py 不在，无法核对设置页清单")
        settings_src = picker.read_text(encoding="utf-8", errors="ignore")

        # 完成页正文那一行（含「已设置完成」）
        line = ""
        for l in src.splitlines():
            if "已设置完成" in l:
                line = l
                break
        self.assertTrue(line, "找不到完成页正文")

        # 它提到的每个 "X" 都必须在设置页清单里
        for claim, key in (("语言", "language"), ("时区", "timezone")):
            if claim in line:
                self.assertIn(
                    '"%s"' % key, settings_src,
                    "完成页承诺可以在设置里改「%s」，但 settings 里没有 %r 页"
                    % (claim, key))

    def test_timezone_copy_does_not_claim_it_is_applied(self):
        """没调用 timedatectl set-timezone 之前，不许说"系统时间会按这个时区显示"。"""
        src = _strip_comments(_oobe_text())
        applied = False
        for p in _iter_prod_py():
            try:
                code = _strip_comments(p.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            # 必须是真的调用：出现在 subprocess/runner 里，或裸调用
            for line in code.splitlines():
                if "timedatectl" in line and "set-timezone" in line:
                    applied = True
                    break
            if applied:
                break
        if applied:
            self.skipTest("已有代码调用 timedatectl set-timezone —— 文案承诺合法")
        self.assertNotIn(
            "系统时间会按这个时区显示", src,
            "OOBE 说时区会生效，但没有任何代码调 timedatectl set-timezone")

    def test_language_choices_mark_the_enforced_one(self):
        """语言列表里必须有一个 `LANGUAGE_ENFORCED`，且其余项被置灰传入。"""
        src = _strip_comments(_oobe_text())
        self.assertIn("LANGUAGE_ENFORCED", src,
                      "语言步骤必须显式声明本版本唯一生效的语言")
        self.assertIn("disabled_values=others", src,
                      "语言步骤必须把非 enforced 的项置灰")


if __name__ == "__main__":
    unittest.main()
