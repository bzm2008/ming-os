"""The dual-output motion evidence must separate the owned and foreign rectangles."""
from pathlib import Path
import sys
import unittest

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = ImageDraw = None

if Image is not None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/qa/dual2701"))
    from pixels import anchor, contains, evidence


@unittest.skipIf(Image is None, "Pillow needed for motion evidence")
class DualPixelTests(unittest.TestCase):
    def setUp(self):
        self.left = (0, 0, 1280, 800)
        self.right = (1280, 0, 1024, 768)
        self.dock = (600, 740, 40, 40)

    def test_anchor_requires_entire_icon_on_own_output(self):
        self.assertEqual(anchor(self.left, self.dock), (self.dock, "published-dock"))
        expected = (1770, 714, 44, 44)
        self.assertEqual(anchor(self.right, self.dock), (expected, "own-monitor-fallback"))
        self.assertEqual(anchor(self.right, (1270, 740, 45, 20)), (expected, "own-monitor-fallback"))
        self.assertFalse(contains(self.right, self.dock))

    def test_spatial_mask_uses_changed_color_not_static_wallpaper(self):
        vacant = Image.new("RGB", (2304, 800), (22, 60, 32))
        ImageDraw.Draw(vacant).rectangle((500, 100, 800, 120), fill=(230, 24, 190))
        moving = vacant.copy()
        target, _ = anchor(self.right, self.dock)
        ImageDraw.Draw(moving).rectangle((1760, 640, 1820, 691), fill=(96, 25, 110))
        local = evidence(moving, vacant, self.right, target)
        foreign = evidence(moving, vacant, self.left, target)
        self.assertEqual(local["body_bbox"], [1760, 640, 1821, 692])
        self.assertGreater(local["anchor_corridor_pixels"], 100)
        self.assertEqual(foreign["body_pixels"], 0)
        ImageDraw.Draw(moving).rectangle((610, 600, 660, 630), fill=(220, 35, 200))
        self.assertGreater(evidence(moving, vacant, self.left, target)["body_pixels"], 100)


if __name__ == "__main__":
    unittest.main()
