"""No X connection. Window metadata and raw pixels are synthetic values."""

import ctypes as c
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import dock_model, tasks_model as model, window_preview as preview


class TasksTests(unittest.TestCase):
    def test_tools_task_icon_matches_dock_without_guessing_from_display_text(self):
        path = Path(__file__).resolve().parents[3]/"apps/ming-tools/ming-photos.desktop"
        key = "os.ming.app.photos"
        entries = {key: dock_model.parse_desktop(path.read_text(encoding="utf-8"), app_id=key,
                                                 desktop_file=str(path))}
        for instance, expected in (("ming-tools", True), ("unrelated", False)):
            win = dock_model.WindowInfo(42, wm_instance=instance, wm_class="Ming-tools", title="照片 · 铭览")
            task = model.task_for(win, "照片 · 铭览", entries, True)
            self.assertEqual(task.app_id == key, expected)
            self.assertEqual(task.icon == "ming-photos", expected)
            self.assertEqual(task.app_id, next(iter(dock_model.group_windows([win], entries)[0])))

    def test_only_anonymous_clients_without_any_identity_are_dropped(self):
        blank = dock_model.WindowInfo(7)
        self.assertIsNone(model.task_for(blank, "  ", {}, False))
        self.assertEqual(model.task_for(blank, "文档", {}, False).title, "文档")
        for window in (dock_model.WindowInfo(8, wm_class="Editor"),
                       dock_model.WindowInfo(9, wm_instance="Editor"),
                       dock_model.WindowInfo(10, title="Editor")):
            self.assertEqual(model.task_for(window, "", {}, True).title, "Editor")
        app_id = "org.example.Editor"
        entries = {app_id: dock_model.DesktopEntry(app_id=app_id, name="编辑器")}
        task = model.task_for(blank, "", entries, True, app_id)
        self.assertEqual((task.title, task.app_id), ("编辑器", app_id))
        self.assertEqual(model.task_for(blank, "", {}, False, app_id).title, app_id)

    def test_current_workspace_and_sticky_clients_remain_separate(self):
        windows = [dock_model.WindowInfo(xid, wm_class="editor") for xid in (7, 8, 9)]
        self.assertTrue(model.eligible(windows[0], 2, 2, False, set()))
        self.assertTrue(model.eligible(windows[1], 2, 0xffffffff, False, set()))
        self.assertFalse(model.eligible(windows[2], 2, 1, False, set()))

    def test_exclude_shell_special_windows_hidden_and_duplicates(self):
        for window in (dock_model.WindowInfo(7, skip_taskbar=True),
                       dock_model.WindowInfo(7, wm_class="Ming-Lock"),
                       dock_model.WindowInfo(7, wm_instance="ming-greeter"),
                       dock_model.WindowInfo(7, window_type="_NET_WM_WINDOW_TYPE_DOCK"),
                       dock_model.WindowInfo(7, window_type="_NET_WM_WINDOW_TYPE_DESKTOP"),
                       dock_model.WindowInfo(7, window_type="_NET_WM_WINDOW_TYPE_TOOLTIP")):
            self.assertFalse(model.eligible(window, 0, None, False, set()))
        self.assertFalse(model.eligible(dock_model.WindowInfo(8), 0, 0, True, set()))
        self.assertFalse(model.eligible(dock_model.WindowInfo(8), 0, 0, False, {8}))

    def test_title_is_plain_single_line_bounded_and_handles_invalid_utf8(self):
        self.assertEqual(model.decode_title("  文件\n<标题>\0ignored".encode()), "文件 <标题>")
        self.assertEqual(model.decode_title(None), "")
        self.assertEqual(model.decode_title(b"a\xff"), "a\ufffd")
        self.assertEqual(len(model.decode_title(b"a" * 500)), 256)

    def test_paging_and_keyboard_edges(self):
        self.assertEqual(model.browse(0, 0, -1), 0)
        self.assertEqual(model.browse(0, 5, -1), 4)
        self.assertEqual(model.browse(4, 5, 1), 0)
        self.assertEqual(model.browse(3, 6, 4), 5)
        self.assertEqual(model.browse(5, 6, -4), 1)

    def test_two_rows_fit_above_dock(self):
        for width, height, dock in ((1440, 900, 87), (1024, 768, 66), (800, 600, 66)):
            w, h = model.task_size(width, height, dock)
            self.assertLessEqual(2 * w + 46, width - 48)
            self.assertLessEqual(2 * (h + 46) + 12 + 56 + dock + 14, height)

    def test_root_is_never_sampled(self):
        reader = preview.WindowPreview(None, None)
        reader.lib = Mock()
        reader.lib.XDefaultRootWindow.return_value = 12
        reader.composite = Mock()
        self.assertIsNone(reader.read(12, (465, 308)))
        self.assertIsNone(reader.read(12, (465, 308), rgba=True))
        reader.composite.XCompositeNameWindowPixmap.assert_not_called()

    def test_per_pixel_alpha_preserves_transparent_corners_and_antialiasing(self):
        # Little-endian premultiplied ARGB: transparent, half-alpha, opaque.
        data = c.create_string_buffer(bytes([0, 0, 0, 0, 16, 32, 64, 128, 4, 5, 6, 255]))
        image = preview._Image(width=3, height=1, format=2, depth=32, bits_per_pixel=32,
                               data=c.addressof(data), bytes_per_line=12)
        self.assertEqual(preview._pixels(image, (3, 1), rgba=True),
                         (3, 1, bytes([0, 0, 0, 0, 64, 32, 16, 128, 6, 5, 4, 255])))
        self.assertEqual(preview._pixels(image, (3, 1))[2], bytes([0, 0, 0, 64, 32, 16, 6, 5, 4]))
        self.assertIsNone(preview._pixels(image, (0, 1), rgba=True))

    def test_alpha_sampling_respects_padded_rows_and_24_bit_filler(self):
        rows = [bytes([1, 2, 3, alpha] * 3 + [99] * 4) for alpha in (50, 100, 150, 200)]
        data = c.create_string_buffer(b"".join(rows))
        image = preview._Image(width=3, height=4, format=2, depth=32, bits_per_pixel=32,
                               data=c.addressof(data), bytes_per_line=16)
        self.assertEqual(preview._pixels(image, (2, 2), rgba=True),
                         (2, 2, bytes([3, 2, 1, 50] * 2 + [3, 2, 1, 150] * 2)))
        image.depth = 24
        self.assertEqual(preview._pixels(image, (2, 2), rgba=True),
                         (2, 2, bytes([3, 2, 1, 255] * 4)))

    def test_synthetic_bgrx_with_padding_and_sampling(self):
        data = c.create_string_buffer(bytes([7, 8, 9, 0, 4, 5, 6, 0, 3, 2, 1, 0]))
        image = preview._Image(width=2, height=1, format=2, depth=24, bits_per_pixel=32,
                               data=c.addressof(data), bytes_per_line=12)
        self.assertEqual(preview._pixels(image, (2, 1)), (2, 1, bytes([9, 8, 7, 6, 5, 4])))
        self.assertEqual(preview._pixels(image, (1, 1)), (1, 1, bytes([9, 8, 7])))
        image.bytes_per_line = 3
        self.assertIsNone(preview._pixels(image, (2, 1)))
        image.bytes_per_line = 12
        image.bits_per_pixel = 16
        self.assertIsNone(preview._pixels(image, (2, 1)))
