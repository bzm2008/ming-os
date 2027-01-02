"""Check the frame detector independently of identities and any guest secret."""
from pathlib import Path
import sys
import unittest
from PIL import Image
HERE = Path(__file__).resolve().parents[1] / 'tools/vm27'
sys.path.insert(0, str(HERE))
from update_gui import auth_bar
sys.path.pop(0)


def window(active=True, width=764, shift=0):
    im = Image.new('RGB', (1280, 800), (211, 217, 219))
    left = 640 - width//2 + shift
    bar = left, 232, left+width, 233
    tone = (232, 246, 241) if active else (240, 244, 243)
    im.paste(tone, (left, 226, left+width, 254))
    if active:
        im.paste((136, 192, 208), (left, 226, left+width, 228))
    return im, bar


class AuthorizationFrame(unittest.TestCase):
    def test_only_active_is_eligible(self):
        for width in (764, 766, 782, 242):
            for active in (True, False):
                with self.subTest(width=width, active=active):
                    frame, expected = window(active, width)
                    self.assertEqual(auth_bar(frame, narrow=width<400), expected)
                    self.assertEqual(auth_bar(frame, focused=True, narrow=width<400),
                                     expected if active else None)
                    self.assertIsNone(auth_bar(frame, narrow=width>=400))

    def test_missing_highlight_off_center_or_occluded(self):
        self.assertIsNone(auth_bar(window(shift=18)[0], focused=True))
        self.assertIsNone(auth_bar(window()[0].resize((1024, 768)), focused=True))
        for pixel in [(258, 226, 1022, 228), (480, 232, 560, 233), (258, 252, 1022, 253)]:
            frame, _ = window()
            frame.paste((19, 42, 45), pixel)
            self.assertIsNone(auth_bar(frame, focused=True))

    def test_entry_separates_outline_and_caret_from_input(self):
        from update_gui import active_empty_entry
        im, bar = window(width=695)
        l, r = bar[0]+65, bar[2]-20
        im.paste((53, 132, 228), (l, 355, r, 389))
        im.paste((255, 255, 255), (l+2, 357, r-2, 387))
        self.assertTrue(active_empty_entry(im, bar))
        im.paste((46, 52, 54), (l+15, 361, l+16, 381))
        self.assertTrue(active_empty_entry(im, bar))
        for rect in ((l+17, 371, l+21, 375), (l+15, 369, l+16, 373),
                     (l+50, 355, l+100, 357)):
            changed = im.copy()
            changed.paste((26, 80, 42), rect)
            self.assertFalse(active_empty_entry(changed, bar))
