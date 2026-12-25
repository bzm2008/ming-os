"""首次登录的原子写、默认设置、已有偏好和断点续做。"""

import json
import os
from pathlib import Path
import stat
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
