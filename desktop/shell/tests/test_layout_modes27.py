"""Geometry, preview ownership and persistence without GTK, HOME or a real bus."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from ming_shell import dock_model as model, dock_settings27, layout27
from ming_shell.dock_reveal27 import Reveal


class LayoutModeTests(unittest.TestCase):
    def test_missing_and_corrupt_modes_keep_original_coordinates(self):
        monitor = (0, 0, 1280, 800)
        original = layout27.layout(monitor, 10)
        for mode in (None, 1, [], "mac", {}, "split"):
            self.assertEqual(original, layout27.layout(monitor, 10, {"layout": mode}))
        self.assertEqual(original.rectangles, (original.left, original.middle, original.right))
        self.assertEqual(original.surface, (377, 724, 526, 60))

    def test_geometry_capacity_and_edge_reveal(self):
        for width in (320, 480, 640, 719, 720, 800, 1024, 1159, 1160, 1280, 1366, 2560):
            monitor = (103, 34, width, 768)
            for size in layout27.SIZE_MODES:
                for mode in ("unified", "classic"):
                    for text in (1, 1.5, 2):
                        for count in (1, 10, 30):
                            config = dict(size_mode=size, icon_size=96, layout=mode)
                            d = layout27.layout(monitor, count, config, text)
                            self.assertEqual(d.rectangles, (d.surface,))
                            x, y, w, h = d.surface
                            self.assertEqual(y + h + d.inset, 802)
                            self.assertEqual(d.middle[0], x + d.left[2])
                            self.assertLessEqual(d.middle[0] + d.middle[2], d.right[0])
                            self.assertEqual(d.right[0] + d.right[2], x + w)
                            self.assertEqual(d.strut(2)[-2:], [x*2, (x+w)*2 - 1])
                            if mode == "classic":
                                self.assertEqual((x, w, d.inset), (103, width, 0))
                            else:
                                self.assertGreater(x, 103)
                                self.assertIn(width - w - 2*(x - 103), (0, 1))
                                self.assertEqual(d.middle[0] + d.middle[2], d.right[0])
                            for index in range(min(d.capacity, count)):
                                px, py = d.center(index)
                                self.assertLessEqual(d.middle[0] + d.hit // 2, px)
                                self.assertLessEqual(px + d.hit // 2, d.right[0])
                                self.assertEqual(py, d.middle_y)
                            self.assertLessEqual(d.panel_left + d.panel_width, width - 16)
                            anchor = d.control[0] - d.right[0]
                            center = d.control[0] + d.popup_offset(anchor, d.center_width)
                            self.assertGreaterEqual(center - d.center_width / 2, 103 + 15)
                            self.assertLessEqual(center + d.center_width / 2, 103 + width - 15)
                            reveal = Reveal()
                            reveal.sample(0, monitor, d, (106, 801, False))
                            reveal.sample(300, monitor, d, (106, 801, False))
                            self.assertTrue(reveal.visible)
                            reveal.sample(400, monitor, d, (106, 40, False))
                            reveal.sample(1200, monitor, d, (106, 40, False))
                            self.assertFalse(reveal.visible)

    def test_pin_reorder_reload_and_overflow_preserve_a_running_item(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            names = ["app%d" % i for i in range(28)]
            pins = model.reorder_pinned(model.normalize_pinned(names), "app3", "app0")
            names = list(dict(pins))
            self.assertEqual(names[0], "app3")
            original = {"size_mode": "compact", "pinned": names, "opacity": 84}
            path.write_text(json.dumps({"dock": original}))
            items = [model.DockItem(key, pinned=True, running=(index == 0))
                     for index, key in enumerate(names)]
            with patch.object(dock_settings27, "settings_path", return_value=path):
                for mode in ("classic", "unified", "split"):
                    dock_settings27.write_dock_option("layout", mode)
                    config = json.loads(path.read_text())["dock"]
                    self.assertEqual(config, dict(original, layout=mode))
                    plan = layout27.layout((0, 0, 640, 480), len(items), config)
                    visible = layout27.fold(items, plan.capacity)
                    self.assertTrue(visible[-1].overflow)
                    self.assertTrue(visible[0].running)
                    self.assertEqual(visible[:-1] + visible[-1].folded, items)

    def test_switch_moves_the_actual_rows_without_orphans_or_duplicate_buttons(self):
        from test_dock_render import _install_fake_gi, _restore

        class Box:
            def __init__(self, **kwargs):
                self.children, self.parent = [], None
                self.classes = set()
                self.set_hexpand = Mock()
                self.set_size_request = Mock()
                self.set_visible = Mock()

            def append(self, child):
                assert child.parent is None
                child.parent = self
                self.children.append(child)

            def insert_child_after(self, child, after):
                assert child.parent is None
                child.parent = self
                self.children.insert(self.children.index(after) + 1, child)

            def remove(self, child):
                assert child.parent is self
                self.children.remove(child)
                child.parent = None

            def get_parent(self):
                return self.parent

            def add_css_class(self, name):
                self.classes.add(name)

            def remove_css_class(self, name):
                self.classes.discard(name)

        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import taskbar27
            bar = taskbar27.Taskbar.__new__(taskbar27.Taskbar)
            bar._slots = None
            bar._windows = [Mock() for _ in range(3)]
            rows = [Box() for _ in range(3)]
            bar.left, bar.window, status = bar._windows
            bar.left_box, bar.box = rows[:2]
            bar.status = SimpleNamespace(window=status, row=rows[2])
            for win, row in zip(bar._windows, rows):
                win.get_child.return_value = Box()
                win.get_child().append(row)
            with patch.object(taskbar27.Gtk, "Box", Box):
                for mode in ("split", "classic", "unified", "classic", "split", "unified", "split"):
                    bar.plan = layout27.layout((0, 0, 1366, 768), 10, {"layout": mode})
                    bar._arrange()
                    frame = bar.window.get_child()
                    if mode == "split":
                        self.assertFalse(frame.classes)
                        self.assertIsNone(bar._slots)
                        self.assertEqual([win.get_child().children for win in bar._windows],
                                         [[row] for row in rows])
                    else:
                        self.assertEqual(bar.surfaces, (bar.window,))
                        self.assertEqual(frame.classes, {mode})
                        self.assertEqual(frame.children, [*bar._slots[:2], bar._space, bar._slots[2]])
                        self.assertEqual([slot.children for slot in bar._slots], [[row] for row in rows])
                        self.assertFalse(bar.left.get_child().children)
                        self.assertFalse(status.get_child().children)
                        bar._space.set_visible.assert_called_with(mode == "classic")
        finally:
            _restore(saved)

    def test_preview_only_accepts_current_client_and_owner_may_restore(self):
        from test_dock_render import _install_fake_gi, _restore
        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import dock_preview27
            bus, changed = Mock(), Mock()
            with patch.object(dock_preview27, "Gio", Mock()):
                preview = dock_preview27.Preview(bus, changed)
                client = preview.CLIENTS[0]
                preview._appeared(bus, client, ":1.123")

                def send(owner, token, mode, signature="(ss)"):
                    params = SimpleNamespace(unpack=lambda: (token, mode),
                                             get_type_string=lambda: signature)
                    preview._signal(bus, owner, None, None, None, params)

                send(":1.999", "x", "classic")
                send(":1.123", "x", "other")
                send(":1.123", "x", "classic", "(sv)")
                changed.assert_not_called()
                send(":1.123", "x", "unified")
                send(":1.123", "y", "classic")
                send(":1.123", "x", "")
                self.assertEqual(preview.value, "classic")
                send(":1.123", "y", "")
                changed.assert_called_with(None)
                send(":1.123", "z", "unified")
                preview._gone(bus, client)
                self.assertIsNone(preview.value)
                self.assertIsNone(preview.active)
                self.assertEqual(changed.call_count, 5)
                bus.signal_unsubscribe.assert_called_once()
                preview.close()
        finally:
            _restore(saved)
