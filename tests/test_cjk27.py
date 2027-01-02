"""The CJK lab must catch absent/clipped output even on hosts without GTK."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "tools/qa/cjk27"


def load(name):
    spec = importlib.util.spec_from_file_location(name, LAB / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LabContract(unittest.TestCase):
    def test_request_only_and_offline(self):
        source = (ROOT / ".github/workflows/ming-27-cjk.yml").read_text()
        self.assertIn("branches: [codex/ming-os-27-release]", source)
        self.assertIn("paths: ['tools/qa/cjk27/request']", source)
        self.assertIn("--network none --read-only --cap-drop ALL", source)
        self.assertIn("C04: 840c035ac465630abb3e45ed395cd2292239c8bb", source)
        self.assertNotIn("secrets.", source)
        runner, probe = load("run"), load("probe")
        self.assertEqual(runner.SCREENS, ("1366x768", "1920x1080"))
        self.assertEqual(runner.FACTORS, (100, 125, 150, 200))
        self.assertEqual(runner.PAGES, ("start", "settings"))
        self.assertEqual(probe.LABELS, ("蓝牙管理器", "设置中心", "软件安装", "输入法"))

    def test_probe_refuses_local_display(self):
        for name in ("run", "probe"):
            with self.assertRaises(SystemExit):
                load(name).main()


class InkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PIL import Image
        except ImportError:
            raise unittest.SkipTest("Pillow needed for screenshot pixel tests")
        cls.image = Image
        cls.metrics = load("metrics")

    def test_client_frame_offset_requires_consistent_visible_ink(self):
        pango = (64, 162, 75, 15)
        samples = [(pango, (69, 167, 75, 15)), (pango, (69, 168, 74, 14))]
        self.assertEqual(self.metrics.infer_offset(samples), [5, 5])
        with self.assertRaises(ValueError):
            self.metrics.infer_offset(samples + [(pango, (64, 162, 75, 15))])
        with self.assertRaises(ValueError):
            self.metrics.infer_offset([(pango, (69, 167, 74, 15))])

    def test_actual_pixel_evidence_and_missing_stroke(self):
        hidden = self.image.new("RGB", (24, 18), "#ebf3ef")
        page = hidden.copy()
        for x in range(3, 10):
            page.putpixel((x, 12), (45, 63, 58))
        cell = self.metrics.ink_samples(page, hidden, (2, 2, 10, 12))
        self.assertEqual(self.metrics.raster_bounds(page, hidden, (2, 2, 10, 12)), [3, 12, 7, 1])
        self.assertEqual(cell["pixels"], 7)
        self.assertGreater(cell["row_peak_delta"][10], 128)
        absent = self.metrics.ink_samples(page, hidden, (12, 2, 10, 12))
        self.assertEqual(absent["pixels"], 0)
        row = dict(mapped=True, allocation=(2, 2, 10, 12), ink=(3, 3, 8, 10), raster=(3, 3, 8, 10),
                   baselines=[10], unknown=0, ellipsized=False,
                   runs=[dict(family="Noto Sans CJK SC")], cells=[dict(cell, char="一")])
        viewport = (0, 0, 24, 18)
        self.assertEqual(self.metrics.violations(row, viewport), [])
        for key, value in (("mapped", False), ("raster", (8, 8, 8, 10)), ("baselines", [16]), ("ink", (1, 1, 9, 16)),
                           ("unknown", 1), ("ellipsized", True), ("cells", [dict(absent, char="一")]),
                           ("runs", [dict(family="Noto Sans CJK JP")])):
            with self.subTest(key=key):
                self.assertTrue(self.metrics.violations({**row, key: value}, viewport))
        self.assertTrue(self.metrics.violations(row, (0, 0, 24, 9)))


if __name__ == "__main__":
    unittest.main()
