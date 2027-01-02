"""Offline settings checks using only disposable Fcitx user directories."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("inputs_ime", ROOT / "assets/ming-ime27/ming_ime.py")
ime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ime)


class ShiftSettings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.settings = ime.Settings(root / "config", root / "data")
        self.path = self.settings.path("config")

    def test_both_shifts_toggle_not_only_temporary_english(self):
        self.settings.migrate()
        values = ime.values(ime.read(self.path))
        self.assertEqual([values["Hotkey/TriggerKeys", str(n)] for n in range(3)],
                         ["Control+space", "Shift_L", "Shift_R"])
        self.assertEqual(values["Hotkey/EnumerateForwardKeys", "0"], "Control+Shift+space")
        self.assertTrue(self.settings.private())
        self.assertEqual(self.settings.migrate(), [])

    def test_known_release_seed_only_migrates_once(self):
        self.assertNotIn("1=Shift_L", ime.RC1_CONFIG)
        self.assertNotIn("1=Shift_L", ime.PRE_SHIFT_CONFIG)
        ime.atomic(self.path, ime.PRE_SHIFT_CONFIG)
        self.assertIn("config", self.settings.migrate())
        self.assertEqual(ime.read(self.path.with_name("config.ming2701-shift.bak")), ime.PRE_SHIFT_CONFIG)
        self.assertEqual(self.settings.migrate(), [])
        self.assertEqual(ime.read(self.path), ime.DEFAULTS["config"])

    def test_never_rewrite_personal_shortcuts_or_existing_backup(self):
        for seed in (ime.PRE_SHIFT_CONFIG + "# custom\n",
                     ime.PRE_SHIFT_CONFIG.replace("Control+space", "Super+space"),
                     ime.PRE_SHIFT_CONFIG.replace("0=Control+space", "0=Control+space\n1=Shift_R")):
            ime.atomic(self.path, seed)
            self.assertNotIn("config", self.settings.migrate())
            self.assertEqual(ime.read(self.path), seed)
        ime.atomic(self.path, ime.PRE_SHIFT_CONFIG)
        saved = self.path.with_name("config.ming2701-shift.bak")
        ime.atomic(saved, "existing")
        self.assertNotIn("config", self.settings.migrate())
        self.assertEqual(ime.read(saved), "existing")
        self.assertEqual(ime.read(self.path), ime.PRE_SHIFT_CONFIG)


if __name__ == "__main__":
    unittest.main()
