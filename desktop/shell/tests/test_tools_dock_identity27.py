"""Offline Dock checks for the six pages sharing one Ming Tools window."""
import ast
import ctypes
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dock_render import DockRenderTest, _FakeLib


TOOLS = Path(__file__).resolve().parents[3] / "apps/ming-tools"
PHOTOS = "照片 · 铭览"


class ToolDisplay(_FakeLib):
    """Provide actual Xlib-shaped replies, including byte counts and pending events."""

    def __init__(self, module):
        super().__init__()
        self.module = module
        self.atoms = {}
        self.classes = {7: b"ming-tools\0Ming-tools\0"}
        self.title = PHOTOS.encode()
        self.title_type = b"UTF8_STRING"
        self.title_requests = []

    def XInternAtom(self, display, name, only_if_exists):
        return self.atoms.setdefault(name, len(self.atoms) + 100)

    def XGetWindowProperty(self, display, xid, atom, offset, length, delete,
                           req_type, actual_type, actual_format, nitems, bytes_after, data):
        name = next(key for key, value in self.atoms.items() if value == atom)
        kind, fmt = req_type, 32
        if name == b"_NET_CLIENT_LIST":
            values = list(self.classes)
        elif name == b"_NET_ACTIVE_WINDOW":
            values = [7]
        elif name == b"WM_CLASS":
            kind, fmt, values = 31, 8, self.classes[xid]
        elif name == b"_NET_WM_NAME":
            self.title_requests.append((xid, length, req_type))
            kind = self.XInternAtom(display, self.title_type, 0)
            fmt, values = 8, self.title[:length * 4]
            bytes_after._obj.value = len(self.title) - len(values)
        else:
            return 1
        self.buffer = (ctypes.create_string_buffer(values) if fmt == 8 else
                       (ctypes.c_ulong * len(values))(*values))
        actual_type._obj.value = kind
        actual_format._obj.value = fmt
        nitems._obj.value = len(values)
        data._obj.value = ctypes.addressof(self.buffer)
        return 0

    def XNextEvent(self, display, event_ptr):
        xid, name = self.event_queue.pop(0)
        event = ctypes.cast(event_ptr, ctypes.POINTER(self.module.XPropertyEvent)).contents
        event.type, event.window, event.atom = 28, xid, self.XInternAtom(display, name, 0)
        return 0


class ToolIdentityTests(DockRenderTest):
    def setUp(self):
        super().setUp()
        self.entries = self.dock_mod.read_desktop_entries([TOOLS])
        self.lib = ToolDisplay(self.dock_mod)
        self.pins = [("os.ming.app." + page, "ming-" + page + ".desktop")
                     for page in ("photos", "notes", "print")]
        self.dock = self.make_dock(pinned=self.pins)
        self.dock._lib, self.dock._display = self.lib, 1
        self.dock._entries, self.dock._entries_loaded = self.entries, True
        self.assertTrue(self.dock.subscribe())

    def test_same_window_tracks_every_page_without_a_second_running_item(self):
        source = ast.parse((TOOLS / "ui.py").read_text(encoding="utf-8"))
        pages = next(ast.literal_eval(node.value) for node in source.body
                     if isinstance(node, ast.Assign) and node.targets[0].id == "PAGES")
        self.assertEqual(len(pages), 6)
        for page in ("photos", *pages, "photos"):
            with self.subTest(page=page):
                self.lib.title = " · ".join(pages[page]).encode()
                items = self.dock.refresh()
                active = [i for i in items if i.running]
                self.assertEqual([(i.key, i.xids, i.active) for i in active],
                                 [("os.ming.app." + page, [7], True)])
                self.assertEqual([i.key for i in items if i.pinned], [p[0] for p in self.pins])
                self.assertEqual(active[0].pinned, page in ("photos", "notes", "print"))
                if page == "photos":
                    self.assertEqual(active[0].icon, "ming-photos")
        self.assertEqual(self.dock._pinned, self.pins)

    def test_never_reads_or_watches_titles_for_unrelated_or_partial_classes(self):
        self.lib.classes.update({8: b"Navigator\0Firefox\0", 9: b"other\0Ming-tools\0",
                                 10: b"ming-tools\0Editor\0", 11: b"ming-tools\0",
                                 12: b"ming-tools-extra\0Ming-tools-extra\0",
                                 13: b"ming-tools\0Ming-tools\0other\0",
                                 14: b"ming-tools\0\0Ming-tools\0",
                                 15: b"photos\0Photos\0", 16: b"ming-photos\0Ming-photos\0"})
        self.entries.append(self.model.DesktopEntry("browser", startup_wm_class="Firefox"))
        windows = self.dock._read_windows()
        self.assertEqual(self.lib.title_requests, [(7, 8, self.lib.atoms[b"UTF8_STRING"])])
        self.assertEqual([params[0] for name, params in self.lib.calls if name == "XSelectInput"],
                         [1, 7])
        self.assertTrue(all(not window.title for window in windows[1:]))
        for window in windows[1:]:
            window.title = PHOTOS
        groups, _ = self.model.group_windows(windows, self.entries)
        self.assertEqual(groups["os.ming.app.photos"], [windows[0]])
        self.assertEqual(groups["browser"], [windows[1]])
        self.assertIn("wmclass:photos", groups)
        self.assertIn("wmclass:ming-photos", groups)

    def test_auxiliary_windows_are_not_watched(self):
        with patch.object(self.dock_mod, "read_window_type", return_value="_NET_WM_WINDOW_TYPE_DIALOG"):
            self.dock._read_windows()
        with patch.object(self.dock_mod, "read_skip_taskbar", return_value=True):
            self.dock._read_windows()
        self.assertFalse(self.dock._tools_xids)
        self.assertFalse(self.lib.title_requests)

    def test_unknown_or_malformed_title_is_not_retained_or_assigned_to_any_page(self):
        for title in (b"", b"\xff", PHOTOS.encode() + b"\0", PHOTOS.encode() + b"x" * 90,
                      "照片".encode(), "前缀 照片 · 铭览".encode()):
            self.lib.title = title
            windows = self.dock._read_windows()
            self.assertEqual(windows[0].title, "")
            groups, _ = self.model.group_windows(windows, self.entries)
            self.assertEqual(list(groups), ["wmclass:ming-tools"])
        self.lib.title, self.lib.title_type = PHOTOS.encode(), b"STRING"
        self.assertFalse(self.dock._read_windows()[0].title)

    def test_missing_hidden_or_replaced_entry_cannot_claim_window(self):
        photo = next(entry for entry in self.entries if entry.name == PHOTOS)
        windows = self.dock._read_windows()
        for attr, value in (("hidden", True), ("name", "Other"), ("exec_argv", ["other"]),
                            ("desktop_file", "other.desktop"), ("startup_wm_class", "other")):
            with patch.object(photo, attr, value):
                groups, _ = self.model.group_windows(windows, self.entries)
                self.assertEqual(list(groups), ["wmclass:ming-tools"])
        self.entries.remove(photo)
        groups, _ = self.model.group_windows(windows, self.entries)
        self.assertEqual(list(groups), ["wmclass:ming-tools"])

    def test_only_current_tool_name_events_refresh_and_navigation_keeps_xid(self):
        self.dock.refresh()
        with patch.object(self.dock_mod.GLib, "idle_add") as idle:
            self.lib.event_queue = [(8, b"_NET_WM_NAME"), (7, b"_NET_WM_ICON")]
            self.dock._on_x_events(7, None)
            idle.assert_not_called()
            self.lib.title = "便签与待办 · 铭笺".encode()
            self.lib.event_queue = [(7, b"_NET_WM_NAME")] * 2
            self.dock._on_x_events(7, None)
            idle.assert_called_once()
            idle.call_args[0][0]()
            self.assertEqual([(i.key, i.xids) for i in self.dock.items if i.running],
                             [("os.ming.app.notes", [7])])
            self.lib.classes.clear()
            self.dock.refresh()
            self.lib.event_queue = [(7, b"_NET_WM_NAME")]
            self.dock._on_x_events(7, None)
            idle.assert_called_once()
