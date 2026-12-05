# 职责：OOBE 拉起侧的**纯逻辑 + I/O**单测 —— 不需要 GTK、不需要 X server，
#       在 macOS 上直接 `python3 -m unittest` 即可跑。
#       覆盖：契约 §1.15 的判定（`oobe.completed` 不为 true → 必须拉起）、
#       settings.json 读取的四种失败模式、ming-oobe 的两条定位路径、
#       拉起时的 argv 与失败处理。
# 契约：docs/design/ming-desktop-config-schema.md §1.15
#         "`oobe.completed = false` 时，`ming-shell` 必须自动拉起 OOBE，
#          且**禁止**用户关闭它（只能最小化）。"
# 状态：M5 第 1 步（OOBE 本体在 desktop/oobe/，本文件测"该不该拉、怎么拉"）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -t desktop/shell -v
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import oobe_launch, shell_model       # noqa: E402


class ShouldLaunchOobeTests(unittest.TestCase):
    """契约 §1.15 的判定 —— **只有严格的 JSON true 才算已完成**。"""

    def test_completed_true_does_not_launch(self):
        self.assertFalse(shell_model.should_launch_oobe(
            {"oobe": {"completed": True}}))

    def test_completed_false_launches(self):
        self.assertTrue(shell_model.should_launch_oobe(
            {"oobe": {"completed": False}}))

    def test_completed_string_false_launches(self):
        """字符串 `"false"` 是真值 —— 按 truthy 判断会**跳过引导**。

        这是本函数用 `is True` 而不是 `if x:` 的核心理由：
        一个写坏的配置文件会让新装机器永远见不到引导，而这台机器上
        可能连网络都还没配。
        """
        self.assertTrue(shell_model.should_launch_oobe(
            {"oobe": {"completed": "false"}}))

    def test_completed_number_one_launches(self):
        """数字 `1` 不是 `True` —— JSON 里 `true` 与 `1` 是不同类型。"""
        self.assertTrue(shell_model.should_launch_oobe(
            {"oobe": {"completed": 1}}))

    def test_missing_oobe_key_launches(self):
        self.assertTrue(shell_model.should_launch_oobe({}))

    def test_empty_oobe_dict_launches(self):
        self.assertTrue(shell_model.should_launch_oobe({"oobe": {}}))

    def test_oobe_not_a_dict_launches(self):
        self.assertTrue(shell_model.should_launch_oobe({"oobe": "yes"}))

    def test_malformed_settings_launches_without_raising(self):
        """畸形输入不许抛 —— 抛了 shell 会在 do_startup 里崩。"""
        for bad in (None, "not a dict", [], 42):
            with self.subTest(bad=bad):
                self.assertTrue(shell_model.should_launch_oobe(bad))


class SettingsPathTests(unittest.TestCase):
    """契约权威路径 `~/.config/ming/settings.json`（config-schema.md:20）。"""

    def test_uses_xdg_config_home(self):
        old = os.environ.get("XDG_CONFIG_HOME")
        try:
            os.environ["XDG_CONFIG_HOME"] = "/tmp/xyz"
            self.assertEqual(oobe_launch.settings_path(),
                             "/tmp/xyz/ming/settings.json")
        finally:
            if old is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old

    def test_default_is_dot_config_ming(self):
        old = os.environ.pop("XDG_CONFIG_HOME", None)
        try:
            self.assertTrue(oobe_launch.settings_path().endswith(
                os.path.join(".config", "ming", "settings.json")))
        finally:
            if old is not None:
                os.environ["XDG_CONFIG_HOME"] = old

    def test_path_is_not_ming_os(self):
        """B19 修过"双路径分叉"：必须用 `ming/`，不是 `ming-os/`。"""
        self.assertNotIn("ming-os", oobe_launch.settings_path())


class ReadSettingsTests(unittest.TestCase):
    """四种失败模式都必须返回 `{}` 而不是抛。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _write(self, text):
        path = os.path.join(self._tmp.name, "settings.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def test_valid_settings_returned(self):
        path = self._write('{"oobe": {"completed": false}}')
        self.assertEqual(oobe_launch.read_settings(path),
                         {"oobe": {"completed": False}})

    def test_missing_file_returns_empty(self):
        missing = os.path.join(self._tmp.name, "nope.json")
        self.assertEqual(oobe_launch.read_settings(missing), {})

    def test_malformed_json_returns_empty(self):
        path = self._write("{not json")
        self.assertEqual(oobe_launch.read_settings(path), {})

    def test_non_dict_json_returns_empty(self):
        path = self._write("[1, 2, 3]")
        self.assertEqual(oobe_launch.read_settings(path), {})

    def test_broken_settings_still_leads_to_launch(self):
        """端到端串起来：文件坏了 → 读成 {} → 判定为"未完成" → 该拉。"""
        path = self._write("{broken")
        self.assertTrue(shell_model.should_launch_oobe(
            oobe_launch.read_settings(path)))


class LocateOobeTests(unittest.TestCase):
    """两条定位路径：PATH → 开发树 `desktop/oobe/ming-oobe`。"""

    def test_finds_development_tree_exe(self):
        """真实仓库里 desktop/oobe/ming-oobe 存在，必须能找到。"""
        found = oobe_launch.locate_oobe(_HERE)
        self.assertIsNotNone(found, "locate_oobe 在真实开发树上应当找到 ming-oobe")
        self.assertTrue(os.path.isfile(found))
        self.assertTrue(found.endswith(os.path.join("oobe", "ming-oobe")))

    def test_returns_none_when_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_pkg = os.path.join(tmp, "shell", "ming_shell")
            os.makedirs(fake_pkg)
            # PATH 里也不该有真的 ming-oobe（若开发者装了，跳过这条断言）
            if oobe_launch.shutil.which("ming-oobe") is None:
                self.assertIsNone(oobe_launch.locate_oobe(fake_pkg))


class LaunchOobeTests(unittest.TestCase):
    """拉起：argv 正确、失败不抛。"""

    def test_spawns_with_executable_path(self):
        calls = []
        ok, detail = oobe_launch.launch_oobe(
            spawn=lambda argv: calls.append(argv), path="/usr/bin/ming-oobe")
        self.assertTrue(ok)
        self.assertEqual(detail, "/usr/bin/ming-oobe")
        self.assertEqual(calls, [["/usr/bin/ming-oobe"]])

    def test_spawn_failure_is_reported_not_raised(self):
        def boom(_argv):
            raise OSError("no such file")
        ok, detail = oobe_launch.launch_oobe(spawn=boom, path="/nope/ming-oobe")
        self.assertFalse(ok)
        self.assertIn("spawn failed", detail)

    def test_missing_executable_is_reported_not_raised(self):
        """定位不到 ming-oobe → (False, "not found")，**不抛**。

        用猴补把 locate_oobe 打成返回 None —— 本机可能真装了 ming-oobe，
        不猴补的话这条分支永远走不到（那样测试就是摆设）。
        """
        original = oobe_launch.locate_oobe
        oobe_launch.locate_oobe = lambda *_a, **_k: None
        try:
            ok, detail = oobe_launch.launch_oobe()
        finally:
            oobe_launch.locate_oobe = original
        self.assertFalse(ok)
        self.assertIn("not found", detail)


if __name__ == "__main__":
    unittest.main()
