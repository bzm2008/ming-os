"""Machine-read APT output must not depend on the desktop language."""
import importlib.util
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ASSETS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StoreAptLocaleTests(unittest.TestCase):
    def test_debian_candidate_uses_invariant_apt_output(self):
        core = load("ming-store-core")

        def fake_run(command, **options):
            self.assertEqual("C.UTF-8", options["env"]["LC_ALL"])
            self.assertEqual("C", options["env"]["LANGUAGE"])
            if command[0] == "apt-cache":
                output = "7zip:\n  Installed: (none)\n  Candidate: 25.01-1\n"
            else:
                self.assertEqual(["dpkg", "--print-architecture"], command)
                output = "amd64\n"
            return subprocess.CompletedProcess(command, 0, output, "")

        with patch.dict(os.environ, {"LC_ALL": "zh_CN.UTF-8", "LANGUAGE": "zh_CN"}), patch.object(
                core.subprocess, "run", side_effect=fake_run):
            item = core.DebianAptProvider().resolve("7zip")
            self.assertEqual("7zip=25.01-1", item["apt_target"])
            self.assertEqual("zh_CN.UTF-8", os.environ["LC_ALL"])

    def test_control_classifies_apt_integrity_before_generic_download_failure(self):
        control = load("ming-store-control")
        checks = [
            ("E: Failed to fetch archive: Hash Sum mismatch", "integrity_failed"),
            ("E: The repository is not signed.", "integrity_failed"),
            ("W: NO_PUBKEY 42", "integrity_failed"),
            ("E: Failed to fetch archive: Could not connect", "network_failed"),
            ("E: Could not get lock /var/lib/dpkg/lock", "dpkg_lock"),
        ]
        for detail, expected in checks:
            with self.subTest(detail=detail):
                self.assertEqual(expected, control.StoreControl._apt_error(detail)[0])

    def test_control_runner_keeps_apt_errors_in_invariant_language(self):
        control = load("ming-store-control")
        with patch.object(control.subprocess, "run", return_value=subprocess.CompletedProcess(
                ("apt-get", "update"), 100, "", "an error")) as runner:
            control.default_runner(("apt-get", "update"))
        self.assertEqual("C.UTF-8", runner.call_args.kwargs["env"]["LC_ALL"])
        self.assertEqual("C", runner.call_args.kwargs["env"]["LANGUAGE"])

    def test_missing_optional_refresh_helper_preserves_result_of_other_helpers(self):
        control = load("ming-store-control")

        def run(command, timeout):
            if command[0] == "update-desktop-database":
                raise FileNotFoundError(command[0])
            return 0, "", ""

        checks = control.StoreControl(runner=run)._refresh_desktop(41900, "tester")
        self.assertFalse(checks["desktop_database"])
        self.assertTrue(checks["icon_cache"])
