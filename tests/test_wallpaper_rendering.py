"""Rendering checks for the active GTK3 desktop, using offscreen Cairo."""
import importlib.util
import pathlib
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]


class WallpaperRenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import cairo
            import gi

            gi.require_version("Gtk", "3.0")
            gi.require_foreign("cairo")
        except (ImportError, ValueError) as exc:
            raise unittest.SkipTest(f"GTK3 and Cairo not available: {exc}") from exc
        cls.cairo = cairo
        spec = importlib.util.spec_from_file_location(
            "ming_desktop_wallpaper_test", ROOT / "assets" / "ming-phone-desktop.py")
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def image(self, width, height):
        return self.cairo.ImageSurface(self.cairo.FORMAT_RGB24, width, height)

    def draw(self, state, width, height):
        widget = types.SimpleNamespace(get_allocated_width=lambda: width,
                                       get_allocated_height=lambda: height)
        image = self.image(width, height)
        self.module.WallpaperCanvas.on_draw(state, widget, self.cairo.Context(image))
        image.flush()
        return bytes(image.get_data())

    def test_cache_survives_exposes_and_theme_change_rebuilds_only_on_resize(self):
        state = types.SimpleNamespace(surface=None, surface_size=None, dark=False)
        with patch.object(state, "load_wallpaper", create=True, side_effect=self.image) as loader:
            first = self.draw(state, 80, 60)
            self.assertEqual(first, self.draw(state, 80, 60))
            state.dark = True
            self.assertNotEqual(first, self.draw(state, 80, 60))
            self.draw(state, 60, 80)
        self.assertEqual([args.args for args in loader.call_args_list], [(80, 60), (60, 80)])

    def test_missing_paths_and_invalid_image_fall_back(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = pathlib.Path(folder) / "broken.png"
            bad.write_bytes(b"not a PNG")
            with patch.object(self.module, "WALLPAPER_PATHS", (bad.with_name("missing"), bad)):
                self.assertIsNone(self.module.WallpaperCanvas.load_wallpaper(80, 60))

    def test_cover_crops_to_the_center_and_keeps_edges_opaque(self):
        with tempfile.TemporaryDirectory() as folder:
            png = pathlib.Path(folder) / "fixture.png"
            source = self.image(120, 40)
            cr = self.cairo.Context(source)
            cr.set_source_rgb(1, 0, 0)
            cr.paint()
            cr.set_source_rgb(0, 1, 0)
            cr.rectangle(39, 0, 42, 40)
            cr.fill()
            source.write_to_png(str(png))
            with patch.object(self.module, "WALLPAPER_PATHS", (png,)):
                result = self.module.WallpaperCanvas.load_wallpaper(40, 40)
                self.assertEqual((result.get_width(), result.get_height()), (40, 40))
                result.flush()
                # The unused byte of RGB24 is unspecified; compare color only.
                self.assertEqual(set(result.get_data()[1::4]), {255})

    def test_extreme_aspect_ratio_renders_without_oversized_scale_buffer(self):
        with tempfile.TemporaryDirectory() as folder:
            png = pathlib.Path(folder) / "fixture.png"
            self.image(120, 1).write_to_png(str(png))
            with patch.object(self.module, "WALLPAPER_PATHS", (png,)):
                result = self.module.WallpaperCanvas.load_wallpaper(2, 4000)
            self.assertEqual((result.get_width(), result.get_height()), (2, 4000))


if __name__ == "__main__":
    unittest.main()
