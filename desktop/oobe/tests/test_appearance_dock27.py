"""Only a confirmed layout may change the nested Dock preference."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "desktop/oobe"), str(ROOT / "assets")]
import ming_oobe
import ming_dock_layout27 as picker


class AppearanceTests(unittest.TestCase):
    def test_three_distinct_offline_previews(self):
        images = {picker.thumbnail(mode) for mode in picker.MODES}
        self.assertEqual(len(images), 3)
        for svg in images:
            root = ElementTree.fromstring(svg)
            self.assertEqual(root.get("viewBox"), "0 0 312 48")
            self.assertNotIn("href", svg)

    def test_record_layout_keeps_freshest_pins_and_other_answers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            previous = {"dock": {"pinned": ["b", "a"], "size_mode": "large",
                                 "opacity": 80, "fullscreen_edge": False},
                        "oobe": {"language": "zh-CN"}, "appearance": {"theme": "dark"}}
            path.write_text(json.dumps(previous))
            for mode in ("classic", "unified", "split"):
                result = ming_oobe.record_choice(path, dock_layout=mode)
                self.assertEqual(result, ming_oobe.load_settings(path))
                self.assertEqual(result["dock"].pop("layout"), mode)
                self.assertEqual(result, previous)
            original = path.read_bytes()
            for invalid in (["classic"], "mac", False, ""):
                with self.assertRaises(ValueError):
                    ming_oobe.record_choice(path, dock_layout=invalid)
                self.assertEqual(path.read_bytes(), original)
            path.write_text('{"dock":"unknown"}')
            with self.assertRaises(ValueError):
                ming_oobe.record_choice(path, dock_layout="classic")
            self.assertEqual(path.read_text(), '{"dock":"unknown"}')
