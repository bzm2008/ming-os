"""Offline contracts only. No package manager, X server, users or network."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parent
CHECK = runpy.run_path(str(HERE / "check.py"))
WINDOW = runpy.run_path(str(HERE / "window.py"))


class Contracts(unittest.TestCase):
    def test_catalog_and_protection(self):
        control = runpy.run_path(str(CHECK["ASSETS"] / "ming-store-control.py"))["StoreControl"]()
        catalog = control.core.DebianAptProvider(CHECK["ASSETS"] / "ming-store-catalog",
                                                 appstream_paths=[])
        for name in set(WINDOW["APPS"]) | {"git", "python3", "steam-installer"}:
            item, = [item for item in catalog.search(name) if item["app_id"] == name]
            self.assertEqual(item["package_name"], name)
            self.assertTrue(item["enabled"])
            self.assertEqual(item["protected"], name in ("python3", "firefox-esr"))

    def test_steam_stops_after_simulation(self):
        provider = Mock()
        name = "steam-installer"
        provider.search.return_value = [dict(app_id=name, name=name, source_id="debian-apt",
                                             package_name=name, install_method="apt", protected=False,
                                             enabled=True, desktop_ids=[], license="see vendor")]
        provider.resolve.return_value = dict(apt_target=name + "=1", resolved_version="1")
        report = {"app_id": name}
        check = CHECK["check_app"]
        run = Mock(return_value=Mock(returncode=0, stdout=""))
        with patch.dict(check.__globals__, run=run):
            check(provider, None, None, report)
        self.assertIsNone(report["passed"])
        self.assertEqual([call.args[:2] for call in run.call_args_list],
                         [("apt-cache", "policy"), ("apt-get", "-s"), ("dpkg", "--print-foreign-architectures")])

    def test_uninstall_blocks_additional_removals(self):
        remove = CHECK["uninstall"]
        control = Mock()
        control._is_protected.return_value = False
        run = Mock(return_value=Mock(stdout="Remv git [1]\nRemv apt [2]\n"))
        with patch.dict(remove.__globals__, run=run):
            for name in ("firefox-esr", "python3"):
                self.assertEqual(remove(None, control, {"app_id": name}, {})["status"], "protected")
            self.assertEqual(remove(None, control, {"app_id": "git", "protected": False}, {})["status"],
                             "blocked")
        run.assert_called_once_with("apt-get", "-s", "--no-auto-remove", "remove", "git")

    def test_title_alone_never_confirms_main_window(self):
        classify = WINDOW["classify"]
        normal = {"class": "vlc", "title": "VLC media player", "types": ["NORMAL"],
                  "width": 650, "height": 150, "transient": False}
        self.assertEqual(classify("vlc", normal), "main_window")
        for change in ({"title": "Privacy and Network Access Policy"}, {"types": ["SPLASH"]},
                       {"types": ["DIALOG"]}, {"transient": True}, {"class": "other"}, {"width": 30}):
            self.assertNotEqual(classify("vlc", {**normal, **change}), "main_window")


if __name__ == "__main__":
    unittest.main()
