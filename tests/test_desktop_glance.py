import ast
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("glance_weather", BASE / "assets/ming-glance-weather.py")
weather = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(weather)


class GlanceTests(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        self.path = Path(self.storage.name) / "weather.json"
        self.base = {"version": 1, "city": "公园", "temperature_c": 17.6, "conditions": "有雨",
                     "source": "本地 QA", "observed_at": 100}

    def test_current_stale_unconfigured_texts(self):
        self.path.write_text(json.dumps(self.base), encoding="utf-8")
        report = weather.read_snapshot(self.path, now=100)
        self.assertEqual(report["source"], "本地 QA")
        self.assertEqual(weather.weather_text(report, now=130), "公园 · 18°C · 有雨")
        self.assertIn("已过时", weather.weather_text(report, now=11001))
        self.assertIn("启用联网天气", weather.weather_text(None))

    def test_reject_invalid_or_future_data(self):
        for extras in ({"temperature_c": True}, {"temperature_c": float("inf")}, {"city": ""},
                       {"observed_at": 10000}, {"source": "含\r控制符"}, {"version": 3}):
            self.path.write_text(json.dumps(self.base | extras), encoding="utf-8")
            with self.assertRaises(ValueError):
                weather.read_snapshot(self.path, now=100)
        self.path.write_bytes(b"z" * (weather.MAX_SNAPSHOT + 1))
        with self.assertRaises(ValueError):
            weather.read_snapshot(self.path, now=100)

    def test_geometry_and_packaging(self):
        path = BASE / "assets/ming-phone-desktop.py"
        parsed = ast.parse(path.read_text())
        fn = next(node for node in parsed.body if getattr(node, "name", "") == "glance_geometry")
        namespace = {}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), namespace)
        for column in (320, 600, 800, 1280, 1920):
            x, y, width = namespace["glance_geometry"](column)
            self.assertEqual(column - (x + width), 16)
            self.assertLessEqual(width, 320)
            self.assertEqual(y, 8)
        hook = (BASE / "modules/03_desktop.sh").read_text()
        self.assertIn('"${lib_dir}/ming-glance-weather.py"', hook)
        self.assertIn('"ming-recorder.desktop"', path.read_text())
        self.assertIn("geoclue-2.0", (BASE / "modules/02_apps.sh").read_text())


if __name__ == "__main__":
    unittest.main()
