"""首次登录的原子写、默认设置、已有偏好和断点续做。"""

import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ming_oobe as welcome
import oobe_model as model


class WelcomeStorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.settings = self.base / "config/ming/settings.json"

    def test_skip_on_clean_profile_does_not_require_an_account(self):
        saved = welcome.record_choice(self.settings, version="27.0.0")
        self.assertEqual(saved["oobe"], {"completed": True, "completed_version": "27.0.0",
                                        "language": "zh-CN"})
        self.assertEqual(welcome.load_settings(self.settings), saved)
        self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
        self.assertEqual(model.next_step(saved), model.STEP_DONE)

    def test_skip_preserves_prior_answers_and_live_preferences(self):
        original = {"oobe": {"language": "zh-TW", "account_created": True, "custom": 2},
                    "care": {"enabled": True}, "appearance": {"theme": "dark"}}
        self.assertTrue(welcome.save_settings(original, self.settings))
        welcome.record_choice(self.settings, model.STEP_TIMEZONE, "Asia/Shanghai")
        latest = welcome.load_settings(self.settings)
        latest["dock"] = {"pinned": ["os.ming.app.files"]}
        self.assertTrue(welcome.save_settings(latest, self.settings))
        saved = welcome.record_choice(self.settings, version="27")
        self.assertEqual(saved["dock"], latest["dock"])
        self.assertEqual(saved["appearance"], original["appearance"])
        self.assertEqual(saved["care"], original["care"])
        for key, value in latest["oobe"].items():
            self.assertEqual(saved["oobe"][key], value)

    def test_shell_and_oobe_share_xdg_config_path(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.base / "config"),
                        XDG_STATE_HOME=str(self.base / "state")):
            self.assertEqual(welcome._settings_path(), self.settings)
            self.assertEqual(welcome._progress_path(), self.base / "state/ming/oobe-progress.json")

    def test_bad_config_is_never_overwritten(self):
        self.settings.parent.mkdir(parents=True)
        for data in (b'{"unfinished":', b"[]", b"\xff"):
            self.settings.write_bytes(data)
            with self.assertRaises(ValueError):
                welcome.record_choice(self.settings, version="27")
            self.assertEqual(self.settings.read_bytes(), data)

    def test_failed_rename_keeps_existing_settings_intact(self):
        self.assertTrue(welcome.save_settings({"keep": True}, self.settings))
        with patch.object(welcome.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                welcome.record_choice(self.settings, version="27")
        self.assertEqual(json.loads(self.settings.read_text()), {"keep": True})
        self.assertFalse(list(self.settings.parent.glob("settings-*")))

    def test_language_preselection_and_interrupted_flow(self):
        choices = [(model.STEP_LANGUAGE, welcome.LANGUAGE_ENFORCED),
                   (model.STEP_TIMEZONE, welcome.TIMEZONE_CHOICES[0][0]),
                   (model.STEP_THEME, "dark"), (model.STEP_CARE, False)]
        progress_file = self.base / "progress.json"
        for step, choice in choices:
            settings = welcome.load_settings(self.settings)
            progress = welcome.load_progress(progress_file)
            self.assertEqual(model.next_step(settings, progress), step)
            welcome.record_choice(self.settings, step, choice)
            self.assertTrue(welcome.save_progress(model.progress_mark(progress, step), progress_file))
        self.assertEqual(model.next_step(welcome.load_settings(self.settings),
                                         welcome.load_progress(progress_file)), model.STEP_ACCOUNT)
        saved = welcome.record_choice(self.settings, version="27")
        self.assertEqual(saved["appearance"]["theme"], "dark")
        self.assertFalse(saved["care"]["enabled"])
        self.assertTrue(model.is_completed(saved))
        self.assertNotIn("account_created", saved["oobe"])

    def test_backtracking_and_restarting_keeps_written_answers_and_live_state(self):
        progress_file = self.base / "state/oobe-progress.json"
        self.assertTrue(welcome.save_settings({"dock": {"pinned": ["files"]}}, self.settings))
        progress = model.progress_reset()
        for step, value in zip(model.CHOICE_STEPS, ("zh-CN", "Asia/Tokyo", "dark", False)):
            welcome.record_choice(self.settings, step, value)
            progress = model.progress_mark(progress, step)
        for page in (model.STEP_CARE, model.STEP_THEME, model.STEP_TIMEZONE):
            self.assertTrue(welcome.save_progress(model.progress_page(progress, page), progress_file))
            saved = welcome.load_settings(self.settings)
            restored = welcome.load_progress(progress_file)
            self.assertEqual(model.resume_page(saved, restored), (page, False))
            self.assertEqual(saved["oobe"]["timezone"], "Asia/Tokyo")
            self.assertEqual(saved["appearance"]["theme"], "dark")
            self.assertIs(saved["care"]["enabled"], False)
            self.assertEqual(saved["dock"]["pinned"], ["files"])
            self.assertEqual(stat.S_IMODE(progress_file.stat().st_mode), 0o600)

    def test_finish_and_skip_notify_after_settings_are_durable(self):
        for action in ("skip", "finish"):
            def verify(actual):
                self.assertEqual(actual, action)
                with welcome._lock(self.settings, fcntl.LOCK_SH | fcntl.LOCK_NB):
                    self.assertTrue(model.is_completed(json.loads(self.settings.read_text())))

            self.assertTrue(welcome.save_settings({"oobe": {"completed": False}}, self.settings))
            with patch.object(welcome, "notify_completion", side_effect=verify) as notify:
                welcome.complete_setup(self.settings, "27", action)
                notify.assert_called_once_with(action)

    def test_print_next_step_matches_backtracked_page_without_launching_gtk(self):
        def printed_page():
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(welcome.main(["--print-next-step"]), 0)
            return output.getvalue().strip()

        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.base / "config"),
                        XDG_STATE_HOME=str(self.base / "state")):
            self.assertEqual(printed_page(), "language")
            welcome.record_choice(self.settings, model.STEP_LANGUAGE, "zh-CN")
            self.assertEqual(printed_page(), "timezone")
            welcome.save_progress(model.progress_page(model.progress_reset(), "language"))
            self.assertEqual(printed_page(), "language")
            welcome.record_choice(self.settings, version="27")
            self.assertEqual(printed_page(), "done")

    def test_failed_primary_write_never_records_success(self):
        with patch.object(welcome.os, "replace", side_effect=OSError("disk full")), \
                patch.object(welcome, "notify_completion") as notify:
            with self.assertRaises(OSError):
                welcome.complete_setup(self.settings, "27", "skip")
            notify.assert_not_called()

    def test_local_completion_helper_optional_bounded_and_no_profile_arguments(self):
        for error in (OSError(), subprocess.TimeoutExpired("helper", 2),
                      subprocess.CalledProcessError(1, "helper")):
            with patch.object(welcome.os.path, "isfile", return_value=True), \
                    patch.object(welcome.os, "access", return_value=True), \
                    patch.object(subprocess, "run", side_effect=error) as run:
                self.assertTrue(model.is_completed(welcome.complete_setup(self.settings, "27", "finish")))
                run.assert_called_once_with(
                    ["/usr/libexec/ming-first-run", "finish"], timeout=2, check=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with patch.object(subprocess, "run") as run:
            welcome.notify_completion("skip", str(self.base / "missing"))
            run.assert_not_called()

    def test_only_existing_settings_flow_handles_account_and_network(self):
        with patch.object(welcome.os, "access", return_value=True), \
                patch.object(subprocess, "Popen") as launch:
            for page in ("account", "network"):
                self.assertTrue(welcome.open_settings(page))
                self.assertEqual(launch.call_args.args[0],
                                 ["/usr/local/bin/ming-settings", "--page", page])
            self.assertFalse(welcome.open_settings("unexpected"))
            self.assertEqual(launch.call_count, 2)
        with patch.object(welcome.os, "access", return_value=False), \
                patch.object(subprocess, "Popen") as launch:
            self.assertFalse(welcome.open_settings("account"))
            launch.assert_not_called()
        with patch.object(welcome.os, "access", return_value=True), \
                patch.object(subprocess, "Popen", side_effect=OSError()):
            self.assertFalse(welcome.open_settings("account"))
