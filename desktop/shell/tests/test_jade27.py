"""Material selection and contrast without GTK, a display or a live profile."""
import copy
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from ming_shell import jade27


def luminance(rgb):
    def linear(channel):
        v = channel / 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4

    return sum(weight * linear(value) for value, weight in zip(rgb, (.2126, .7152, .0722)))


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + .05) / (low + .05)


class MaterialTests(unittest.TestCase):
    def test_auto_uses_session_render_mode_and_memory(self):
        for memory in (0, 1894, 4030, 4096):
            self.assertEqual(jade27.resolve({}, memory_mib=memory, env={}), "lite")
        self.assertEqual(jade27.resolve({}, memory_mib=8192, env={"MING_UI_RENDER_MODE": "automatic"}), "full")
        for env in ({"GSK_RENDERER": "cairo"}, {"MING_LOW_RESOURCE": "1"}, {"GALLIUM_DRIVER": "llvmpipe"},
                    {"MING_REDUCED_MOTION": "1"}, {"LIBGL_ALWAYS_SOFTWARE": "true"},
                    *({"MING_UI_RENDER_MODE": value} for value in ("boot", "user", "no-render-node"))):
            self.assertEqual(jade27.resolve({"glass": "auto"}, env=env, memory_mib=16384), "lite")
        self.assertEqual(jade27.resolve({}, reduced=True, env={}, memory_mib=8192), "lite")

    def test_preferences_handle_legacy_keys_and_accessibility(self):
        for settings in ({"appearance": {"transparency": False, "glass": "full"}},
                         {"appearance.transparency": False}, {"care.enabled": True},
                         {"care": {"enabled": True, "contrast": "maximum"}}):
            self.assertEqual(jade27.resolve(jade27.appearance(settings), env={}, memory_mib=8192), "solid")
        for pref in ("software_ui", "lightweight"):
            self.assertEqual(jade27.resolve(jade27.appearance({"appearance." + pref: True}),
                                            env={}, memory_mib=8192), "lite")
        settings = {"care": {"enabled": True, "contrast": "normal"},
                    "appearance": {"glass": "lite"}, "appearance.glass": "full"}
        self.assertEqual(jade27.resolve(jade27.appearance(settings), env={}, memory_mib=2048), "full")
        self.assertEqual(jade27.resolve({"glass": "full"}, env={"GTK_THEME": "HighContrast"}), "solid")
        for bad in ([], None, {}, "bogus", 0, "full; color: red"):
            self.assertEqual(jade27.resolve({"glass": bad}, env={}, memory_mib=8192), "full")

    def test_solid_then_restore_does_not_change_saved_opacity(self):
        settings = {"dock": {"opacity": 47}, "appearance": {"glass": "full"}}
        before = copy.deepcopy(settings)
        with patch.dict(jade27.os.environ, {}, clear=True):
            def style():
                return jade27.shell_css(False, settings["dock"]["opacity"], False, jade27.appearance(settings))

            full = style()
            self.assertIn(",0.47)", full)
            settings["appearance"]["glass"] = "solid"
            solid = style()
            self.assertNotIn("rgba(", solid)
            self.assertNotIn(".47", solid)
            settings["appearance"]["glass"] = "full"
            self.assertEqual(style(), full)
        self.assertEqual(settings, before)

    def test_each_mode_changes_paint_only(self):
        for night in (False, True):
            variants = set()
            for mode in ("full", "lite", "solid"):
                css = jade27.shell_css(night, 94, False, mode=mode)
                variants.add(css)
                self.assertNotRegex(css, r"(?i)url\(|filter:|transition:|animation:|opacity:|"
                                         r"padding:|margin:|width:|height:|border-radius:|font-size:")
                self.assertNotIn(".confirm27", css)
                self.assertNotRegex(css, r"\.tile\.on[ {,]")
                self.assertEqual(css.count("{"), css.count("}"))
                self.assertTrue(all("none" == shadow for shadow in re.findall(
                    r"box-shadow: ([^;]+);", jade27.shell_css(night, 94, False, {"shadows": False}, mode=mode))))
            self.assertEqual(len(variants), 3)

    def test_dock_clock_over_worst_case_wallpaper(self):
        for night in (False, True):
            ink = (235, 255, 247) if night else (28, 53, 51)
            wallpaper = 255 if night else 0
            for mode, options in jade27._DOCK.items():
                for stop in options[night]:
                    rgb = bytes.fromhex(stop[1:])
                    # At lower opacities the labels get a separate backing.
                    alpha = 1 if mode == "solid" else .8
                    mixed = [v * alpha + wallpaper * (1-alpha) for v in rgb]
                    self.assertGreaterEqual(contrast(ink, mixed), 4.5, (night, mode, stop))
                if mode != "solid":
                    self.assertIn(".glass .clock", jade27.shell_css(night, 35, False, mode=mode))

    def test_solid_skips_fade_even_during_a_live_change(self):
        from test_dock_render import _install_fake_gi, _restore
        from test_fade27 import Panel
        from types import SimpleNamespace

        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import menus27
            panel = Panel()
            owner = SimpleNamespace(reduced=False, glass_mode="full")
            with patch.object(menus27, "GLib", SimpleNamespace(get_monotonic_time=lambda: 0)):
                menus27.fade_in(panel, owner)
                panel.step(15000)
                self.assertLess(panel.opacity, 1)
                owner.glass_mode = "solid"
                panel.step(30000)
                self.assertEqual(panel.opacity, 1)
                self.assertFalse(panel.ticks)
                menus27.fade_in(panel, owner)
                self.assertEqual(panel.opacity, 1)
                self.assertFalse(panel.ticks)
        finally:
            _restore(saved)
