"""No physical input, secret text, display or host udev required."""
import ast
import math
from types import SimpleNamespace
from pathlib import Path
import runpy
import string
import tempfile
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "desktop/greeter/lightdm27/touch27.py"
touch = runpy.run_path(str(MODULE))


class TouchTests(unittest.TestCase):
    def test_layout_covers_printable_ascii_only(self):
        letters = "".join(touch["LETTERS"])
        layout = letters + letters.upper() + "".join(touch["SYMBOLS"]) + " "
        self.assertEqual(set(layout), set(string.printable[:95]))

    def test_no_text_read_and_no_stale_or_disabled_target(self):
        field = Mock(spec=["get_mapped", "is_sensitive", "get_editable",
                           "get_position", "get_selection_bounds", "delete_text",
                           "insert_text", "set_position"])
        field.get_position.return_value = 8
        field.get_selection_bounds.return_value = (6, 2)
        field.insert_text.return_value = 3
        edit = touch["edit"]
        edit(field, "X")
        field.delete_text.assert_called_once_with(2, 6)
        field.insert_text.assert_called_once_with("X", 2)
        field.set_position.assert_called_once_with(3)
        field.reset_mock()
        field.get_selection_bounds.return_value = ()
        edit(field, "⌫")
        field.delete_text.assert_called_once_with(7, 8)
        field.set_position.assert_called_once_with(7)
        field.reset_mock()
        edit(None, "x")
        for invalid in ("\r", "\x00", "\n", "", "not-a-key"):
            edit(field, invalid)
        for name in ("get_mapped", "is_sensitive", "get_editable"):
            getattr(field, name).return_value = False
            edit(field, "x")
            getattr(field, name).return_value = True
        field.insert_text.assert_not_called()
        field.delete_text.assert_not_called()
        field.set_position.assert_not_called()

    def test_no_input_capture_or_injection(self):
        code = ast.parse(MODULE.read_text())
        self.assertEqual({n.module for n in ast.walk(code) if isinstance(n, ast.ImportFrom)},
                         {"pathlib", "gi.repository"})
        self.assertEqual({a.name for n in ast.walk(code) if isinstance(n, ast.Import) for a in n.names},
                         {"weakref", "re"})
        self.assertFalse(any(isinstance(n, ast.Attribute) and n.attr in {
            "get_text", "set_text", "get_chars", "get_clipboard", "emit", "activate",
            "write_text", "write_bytes", "submit", "respond",
        } for n in ast.walk(code)))

    def test_udev_seat_filter_ignore_non_touch_and_replug(self):
        with tempfile.TemporaryDirectory() as base:
            dev, db = Path(base) / "inputs", Path(base) / "udev"
            dev.mkdir()
            db.mkdir()
            for n, flags in enumerate((
                    "E:ID_INPUT_TOUCHSCREEN=1", "E:ID_INPUT_TOUCHPAD=1", "E:ID_INPUT_TABLET=1",
                    "E:ID_INPUT_TOUCHSCREEN=1\nE:ID_SEAT=seat1",
                    "E:ID_INPUT_TOUCHSCREEN=1\nE:LIBINPUT_IGNORE_DEVICE=1",
                    "E:ID_INPUT_TOUCHSCREEN=0\nE:NAME=Touchscreen", "E:ID_INPUT_MOUSE=1")):
                node = dev / ("event" + str(n))
                node.mkdir()
                (node / "dev").write_text("13:%d\n" % n)
                (db / ("c13:%d" % n)).write_text(flags + "\n")
            self.assertEqual(touch["touch_nodes"]("seat0", dev, db), (1, 1, 0))
            self.assertEqual(touch["touch_nodes"]("seat1", dev, db), (1, 0, 0))
            (dev / "event0").rename(dev / "gone")
            (db / "c13:1").unlink()
            self.assertEqual(touch["touch_nodes"]("seat0", dev, db), (0, 1, 1))
            (dev / "gone").rename(dev / "event0")
            self.assertEqual(touch["touch_nodes"]("seat0", dev, db), (1, 1, 1))

    def test_file_dialog_preserves_ordinary_keyboard_layout(self):
        source = ast.parse((ROOT / "assets/ming-files.py").read_text())
        methods = [m for m in source.body if isinstance(m, ast.FunctionDef)
                   and m.name in {"_dialog_input", "_touch_keyboard"}]
        namespace = dict(Path=Mock(), Gdk=SimpleNamespace(
            InputSource=SimpleNamespace(TOUCHSCREEN="screen"),
            SeatCapabilities=SimpleNamespace(TOUCH="touch")))
        exec(compile(ast.Module(body=methods, type_ignores=[]), "", "exec"), namespace)
        entry = Mock()
        seat = entry.get_display.return_value.get_default_seat.return_value
        for devices in ([], [Mock(get_source=lambda: "touchpad")], [Mock(get_source=lambda: "pen")]):
            seat.get_devices.return_value = devices
            self.assertIs(namespace["_dialog_input"](entry), entry)
        entry.set_hexpand.assert_not_called()

    def test_reader_scales_from_start_and_bounded_cairo_surface(self):
        source = (ROOT / "apps/ming-reader/main.py").read_text()
        methods = [m for m in ast.walk(ast.parse(source)) if isinstance(m, ast.FunctionDef)
                   and m.name in {"pan_begin", "pan_update", "pan_end", "pinch_begin",
                                  "pinch_end", "pinch_scale", "drag_start"}]
        namespace = {"math": math, "Gtk": SimpleNamespace(
            EventSequenceState=SimpleNamespace(CLAIMED="claim", DENIED="deny"))}
        exec(compile(ast.Module(body=methods, type_ignores=[]), "", "exec"), namespace)
        view = SimpleNamespace(document=True, width=600, height=800, scale=1.0,
                               pinch_origin=None, copy_allowed=True, set_zoom=Mock())
        gesture = Mock()
        namespace["drag_start"](view, gesture, 20, 60)
        gesture.set_state.assert_called_once_with("deny")
        view.viewport = Mock()
        vertical = view.viewport.get_vadjustment.return_value
        horizontal = view.viewport.get_hadjustment.return_value
        vertical.get_value.return_value = 150
        horizontal.get_value.return_value = 10
        namespace["pan_begin"](view, gesture, 15, 200)
        namespace["pan_update"](view, gesture, -5, -50)
        vertical.set_value.assert_called_once_with(200)
        horizontal.set_value.assert_called_once_with(15)
        namespace["pinch_begin"](view, gesture, None)
        namespace["pan_update"](view, gesture, 0, -90)
        vertical.set_value.assert_called_once_with(200)
        for ratio, expected in ((1.2, 1.2), (1.3, 1.3), (8, 4), (.01, .25)):
            namespace["pinch_scale"](view, gesture, ratio)
            view.set_zoom.assert_called_with(expected)
            view.scale = expected
        view.width = 12000
        namespace["pinch_scale"](view, gesture, 10)
        view.set_zoom.assert_called_with(1.0)
        view.set_zoom.reset_mock()
        for bad in (float("inf"), float("nan"), -1, 0):
            namespace["pinch_scale"](view, gesture, bad)
        namespace["pinch_end"](view, gesture, None)
        namespace["pinch_scale"](view, gesture, 1.5)
        view.set_zoom.assert_not_called()
        gesture.get_current_sequence.return_value = None
        view.scale = 1.0
        view.offset = lambda _: (0, 0)
        view.sheet = Mock()
        namespace["drag_start"](view, gesture, 20, 60)
        self.assertEqual(view.drag, (20, 60, 0, 0))

    def test_udev_recognition_is_not_a_live_display(self):
        summary = touch["touch_summary"]
        self.assertIn("尚未接入", summary((1, 0, 0), 0))
        self.assertIn("不可读", summary((0, 0, 1), 0))
        self.assertIn("忽略", summary((0, 1, 0), 0))
        self.assertIn("识别到 1", summary((0, 0, 1), 1))
        self.assertIn("未检测到", summary((0, 0, 0), 0))


if __name__ == "__main__":
    unittest.main()
