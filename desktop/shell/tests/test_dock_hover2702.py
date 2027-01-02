"""Ming 27.0.2 Dock zoom. Native X11/GTK frames live in tools/qa/dock2702."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import dock_hover27 as hover, layout27


class HoverTests(unittest.TestCase):
    def test_profiles(self):
        normal = dict(env={}, memory_mib=4096)
        self.assertEqual(hover.profile({}, **normal), "wave")
        self.assertEqual(hover.profile({"dock": {"zoom": True}}, **normal), "wave")
        self.assertEqual(hover.profile({}, env={}, memory_mib=1948), "single")
        self.assertEqual(hover.profile({"appearance": {"software_ui": True}}, **normal), "single")
        for flag in ("MING_LOW_RESOURCE", "MING_LIGHTWEIGHT", "MING_REDUCED_MOTION"):
            self.assertEqual(hover.profile({}, env={flag: "1"}, memory_mib=4096), "off")
        for settings in ({"dock": {"zoom": False}}, {"care": {"enabled": True, "motion": "normal"}},
                         {"care.enabled": True}, {"appearance": {"animations": False}},
                         {"appearance": {"lightweight": True}}, {"appearance.animations": False}):
            self.assertEqual(hover.profile(settings, **normal), "off", settings)

    def test_pixel_bounds_for_minimal_and_custom(self):
        for mode in ("split", "unified", "classic"):
            for width in (640, 960, 1366, 1920):
                for size in range(32, 97):
                    for profile in ("wave", "single", "off"):
                        plan = layout27.layout((0, 0, width, 768), 8, {"layout": mode, "icon_size": size}, 2)
                        main, near = hover.growth(plan, profile)
                        if mode == "classic" or profile == "off":
                            self.assertEqual((main, near), (0, 0))
                            self.assertEqual(hover.stylesheet(plan, profile), "")
                            continue
                        self.assertGreater(main, near)
                        self.assertEqual(near > 0, profile == "wave")
                        self.assertLessEqual(plan.icon + main, plan.stride)
                        self.assertLessEqual(plan.icon + main + 2 * 3 + 2, plan.middle[3])
                        self.assertEqual(main % 2, 0)
        plan = layout27.layout((0, 0, 1366, 768), 8)
        self.assertEqual(hover.growth(plan, "wave"), (12, 4))
        self.assertIn("150ms", hover.stylesheet(plan, "wave"))
        self.assertIn("120ms", hover.stylesheet(plan, "single"))

    def test_mouse_only(self):
        gdk = SimpleNamespace(InputSource=SimpleNamespace(MOUSE=1, TOUCHPAD=2),
                              ModifierType=SimpleNamespace(BUTTON1_MASK=256))
        controller = Mock()
        controller.get_current_event_state.return_value = 0
        controller.get_current_event.return_value.get_pointer_emulated.return_value = False
        source = controller.get_current_event_device.return_value.get_source
        for device in (1, 2, 3, 4, None):
            source.return_value = device
            self.assertEqual(hover.pointer_motion(controller, gdk), device in (1, 2))
        source.return_value = 1
        controller.get_current_event.return_value.get_pointer_emulated.return_value = True
        self.assertFalse(hover.pointer_motion(controller, gdk))
        controller.get_current_event_state.return_value = 256
        self.assertFalse(hover.pointer_motion(controller, gdk))
        controller.get_current_event_state.return_value = 0
        controller.get_current_event_device.return_value = None
        self.assertFalse(hover.pointer_motion(controller, gdk))

    def test_fast_crossings_and_disabled_layout(self):
        row = [Mock() for _ in range(6)]
        for i, button in enumerate(row):
            button.roles = set()
            button.add_css_class.side_effect = button.roles.add
            button.remove_css_class.side_effect = button.roles.remove
            button.has_css_class.return_value = i != 4  # separator
            button.get_prev_sibling.return_value = row[i - 1] if i else None
            button.get_next_sibling.return_value = row[i + 1] if i < 5 else None
        motion = hover.Hover("wave")
        motion.select(row[2])
        for _ in range(120):
            motion.select(row[2])
        row[2].add_css_class.assert_called_once_with("hover-main")
        self.assertEqual([b.roles for b in row], [set(), {"hover-near"}, {"hover-main"},
                                                   {"hover-near"}, set(), set()])
        for i in (3, 0, 5, 2, 1, 0, 3):
            motion.select(row[i])
            self.assertEqual(sum("hover-main" in b.roles for b in row), 1)
            self.assertFalse(row[4].roles)
        self.assertFalse(row[5].roles)
        motion.configure(SimpleNamespace(mode="classic"), "wave")
        motion.select(row[3])
        self.assertFalse(any(b.roles for b in row))
        motion.configure(SimpleNamespace(mode="unified"), "single")
        motion.select(row[3])
        self.assertEqual([b.roles for b in row if b.roles], [{"hover-main"}])
        motion.clear()
        self.assertFalse(any(b.roles for b in row))
