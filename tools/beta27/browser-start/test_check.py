"""No browser, network, local profile, or X display needed."""
from contextlib import nullcontext
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("browser_start", Path(__file__).with_name("check.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class BrowserStartChecks(unittest.TestCase):
    def test_default_requires_real_localization_and_a_new_tab(self):
        for count, added, lang, ui, passed in [
            (1, 1, True, True, True), (2, 1, True, True, False), (1, 0, True, True, False),
            (1, 1, False, True, False), (1, 1, True, False, False),
        ]:
            with self.subTest(count=count, added=added, lang=lang, ui=ui), tempfile.TemporaryDirectory() as home:
                profile = Path(home) / "first"
                profile.mkdir()
                (profile / "extensions.json").write_text(json.dumps({"addons": [
                    {"id": check.EXTENSION, "active": True}, {"id": check.LANGPACK, "active": lang}
                ]}))
                driver = Mock()
                driver.command.side_effect = [["id"] * n for n in (count, count + 1, count + 1 + added)]
                with patch.object(check, "launch", return_value=nullcontext((driver, "1"))) as launch, \
                        patch.object(check, "xdo", return_value=check.START_PAGE), \
                        patch.object(check, "shortcut", side_effect=[ui, True]):
                    result = check.evaluate(check.default_start, Path(home))
                launch.assert_called_once_with(profile)
                self.assertEqual(result["passed"], passed)
                self.assertEqual(result["status"], "passed" if passed else "failed")

    def test_explicit_page_must_stay_until_home_shortcut(self):
        for changed, tabs_after, passed in [(False, 1, True), (True, 1, False), (False, 2, False)]:
            with tempfile.TemporaryDirectory() as home:
                local = (Path(home) / "probe.html").as_uri()
                driver = Mock()
                driver.command.side_effect = [["id"], {"value": "other" if changed else local},
                                              ["id"] * tabs_after]
                with patch.object(check, "launch", return_value=nullcontext((driver, "1"))) as launch, \
                        patch.object(check, "xdo", return_value=check.LOCAL_PAGE), \
                        patch.object(check, "shortcut", return_value=True) as shortcut:
                    result = check.evaluate(check.explicit_start, Path(home))
                launch.assert_called_once_with(Path(home) / "explicit", local)
                shortcut.assert_called_once_with("1", "alt+Home", check.START_PAGE)
                self.assertEqual(result["passed"], passed)
                self.assertNotIn(local, json.dumps(result))
