"""Optional native GTK smoke test: run in an isolated graphical session/Xvfb."""

import importlib.util
from pathlib import Path
import tempfile
import time
import unittest

SPEC = importlib.util.spec_from_file_location(
    "ming_files_gtk", Path(__file__).resolve().parents[1] / "assets/ming-files.py"
)
UI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UI)


@unittest.skipUnless(UI.GTK_AVAILABLE, "GTK4/libadwaita not installed")
class MingFilesGtkTest(unittest.TestCase):
    def wait_for(self, condition):
        context = UI.GLib.MainContext.default()
        until = time.monotonic() + 3
        while not condition() and time.monotonic() < until:
            while context.pending():
                context.iteration(False)
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_real_window_search_clear_folder_navigation_and_theme(self):
        if not UI.Gtk.init_check() or UI.Gdk.Display.get_default() is None:
            self.skipTest("no GTK display")
        with tempfile.TemporaryDirectory(prefix="ming-files-gtk-") as folder:
            root = Path(folder)
            empty = root / "Empty"
            empty.mkdir()
            (root / "Example.txt").write_text("fixture", encoding="utf-8")
            app = UI.MingFilesApplication(new_window=True)
            self.assertTrue(app.register(None))
            app.open([UI.Gio.File.new_for_path(folder)], "")
            window = app.get_active_window()
            self.addCleanup(window.destroy)
            self.wait_for(lambda: window.has_location and not window.pending_query)
            self.assertEqual(window.store.get_n_items(), 2)
            self.assertTrue(window._on_key_pressed(None, UI.Gdk.KEY_f, 0, UI.Gdk.ModifierType.CONTROL_MASK))
            focus = window.get_focus()
            self.assertTrue(focus is window.search or focus.is_ancestor(window.search))
            window.search.set_text("Example")
            self.assertFalse(window.pending_query)
            window.search.emit("activate")
            self.wait_for(lambda: window.active_search == "Example" and not window.pending_query)
            self.assertEqual(window.store.get_n_items(), 1)
            self.assertTrue(window.clear_button.get_visible())

            window.search.set_text("nothing matches")
            window.search.emit("activate")
            self.wait_for(lambda: window.active_search == "nothing matches" and not window.pending_query)
            self.assertTrue(window.empty_state.get_visible())
            self.assertEqual(window.empty_kind, "search")
            window.empty_action.emit("clicked")
            self.wait_for(lambda: not window.active_search and not window.pending_query)
            self.assertEqual(window.store.get_n_items(), 2)

            self.assertTrue(window._on_key_pressed(None, UI.Gdk.KEY_l, 0, UI.Gdk.ModifierType.CONTROL_MASK))
            toplevels = UI.Gtk.Window.get_toplevels()
            dialog = next(w for w in toplevels if isinstance(w, UI.Gtk.Dialog))
            entry = next(child for child in dialog.get_content_area() if isinstance(child, UI.Gtk.Entry))
            entry.set_text(str(empty))
            dialog.response(UI.Gtk.ResponseType.OK)
            self.wait_for(lambda: window.model.current_uri == empty.as_uri() and not window.pending_query)
            self.assertEqual(window.empty_kind, "folder")
            self.assertTrue(window.empty_action.get_visible())
            window.empty_action.emit("clicked")
            new_folder = next(w for w in toplevels if isinstance(w, UI.Gtk.Dialog))
            entry = next(child for child in new_folder.get_content_area() if isinstance(child, UI.Gtk.Entry))
            entry.set_text("Created by test")
            new_folder.response(UI.Gtk.ResponseType.OK)
            self.wait_for(lambda: window.store.get_n_items() == 1 and not window.pending_query)
            self.assertTrue((empty / "Created by test").is_dir())
            window.go_history("back")
            self.wait_for(lambda: window.model.current_uri == root.as_uri() and not window.pending_query)
            self.assertEqual(window.store.get_n_items(), 2)
            window.navigate((root / "does-not-exist").as_uri())
            self.wait_for(lambda: not window.pending_query)
            self.assertEqual(window.model.current_uri, root.as_uri())
            self.assertEqual(window.store.get_n_items(), 2)

            style = UI.Adw.StyleManager.get_default()
            original = style.get_color_scheme()
            try:
                style.set_color_scheme(UI.Adw.ColorScheme.FORCE_DARK)
                self.wait_for(lambda: not window.has_css_class("ming-sage"))
                style.set_color_scheme(UI.Adw.ColorScheme.FORCE_LIGHT)
                self.wait_for(lambda: window.has_css_class("ming-sage") != style.get_high_contrast())
            finally:
                style.set_color_scheme(original)

    def test_storage_home_search_categories_stars_and_history(self):
        import os
        import shutil
        import subprocess
        from dataclasses import replace
        from unittest import mock

        if not UI.Gtk.init_check() or UI.Gdk.Display.get_default() is None:
            self.skipTest("no GTK display")
        with tempfile.TemporaryDirectory(prefix="ming-files-home-") as folder:
            home = Path(folder).resolve()
            data_dir = home / ".local/share"
            data_dir.mkdir(parents=True)
            names = ("文档/旅行计划.docx", "图片/西湖清晨.jpg", "文档/家庭收支表.xlsx",
                     "下载/本地安装包.deb", "视频/家人聚会.mp4")
            files = []
            for index, name in enumerate(names):
                path = home / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"fixture" * (100 + index * 120))
                files.append(path)
            links = ''.join('<bookmark href="%s" visited="2026-12-2%dT12:00:00Z"/>'
                            % (path.as_uri(), 5 - index) for index, path in enumerate(files))
            (data_dir / "recently-used.xbel").write_text("<xbel>" + links + "</xbel>")
            # A temporary directory stands in for a separately mounted home.
            # statvfs still reports actual test filesystem bytes.
            root = replace(UI.STORAGE.inspect_root(home, home, {}), eligible=True)
            inv = UI.STORAGE.Inventory((root,), frozenset())
            with mock.patch.dict(os.environ, {"HOME": str(home)}), \
                    mock.patch.object(UI.GLib, "get_user_data_dir", return_value=str(data_dir)), \
                    mock.patch.object(UI.STORAGE, "discover", return_value=inv):
                app = UI.MingFilesApplication(new_window=True)
                # NON_UNIQUE skips name ownership but still exports an object
                # on the process-wide session bus connection.
                app.set_application_id("org.mingos.Files.StorageTest")
                self.assertTrue(app.register(None))
                app.activate()
                window = app.get_active_window()
                try:
                    self.wait_for(lambda: window.on_home and not window.pending_query
                                  and window.home_page.get_mapped())
                    self.assertEqual([p.as_uri() for p in files], [i.uri for i in window.model.items])
                    self.assertEqual(7, len(window.category_buttons))
                    self.wait_for(lambda: window.trash_list.get_width() and
                                  all(btn.get_width() for btn in window.category_buttons.values()))
                    for widget in (window.search, window.trash_list, *window.category_buttons.values()):
                        ok, rect = widget.compute_bounds(window)
                        self.assertTrue(ok and rect.get_x() >= 0 and rect.get_y() >= 0)
                        self.assertLessEqual(rect.get_x() + rect.get_width(), window.get_width() + 1)
                        self.assertLessEqual(rect.get_y() + rect.get_height(), window.get_height() + 1)
                    self.assertLessEqual(window.search.get_width(), 310)
                    evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
                    if evidence and shutil.which("import"):
                        until = time.monotonic() + .45
                        self.wait_for(lambda: time.monotonic() >= until)
                        directory = Path(evidence)
                        directory.mkdir(parents=True, exist_ok=True)
                        subprocess.run(["import", "-window", "root", str(directory / "files.png")],
                                       check=True, timeout=10)
                    window._manage_space(window.model.snapshot)
                    dialog = next(w for w in UI.Gtk.Window.list_toplevels()
                                  if w.get_transient_for() is window and isinstance(w, UI.Adw.MessageDialog))
                    self.wait_for(lambda: dialog.get_mapped())
                    self.assertTrue(dialog.get_response_enabled("join"))
                    self.assertFalse(dialog.has_response("remove"))
                    if evidence and shutil.which("import"):
                        until = time.monotonic() + .45
                        self.wait_for(lambda: time.monotonic() >= until)
                        subprocess.run(["import", "-window", "root", str(directory / "manage-space.png")],
                                       check=True, timeout=10)
                    dialog.response("close")
                    # Actual native dialog and Linux temporary-file publish. All
                    # paths are in this disposable directory and no real trash is used.
                    original = files[0]
                    before = original.read_bytes()
                    other = home / original.name
                    other.write_bytes(b"already here")
                    def active_dialog(response):
                        return next((w for w in UI.Gtk.Window.list_toplevels()
                                     if w.get_transient_for() is window and isinstance(w, UI.Adw.MessageDialog)
                                     and w.get_mapped() and w.has_response(response)), None)
                    window._preview_storage_copy(original.as_uri())
                    self.wait_for(lambda: active_dialog("copy") is not None)
                    preview = active_dialog("copy")
                    self.assertEqual(preview.get_response_label("copy"), "保留两份")
                    if evidence and shutil.which("import"):
                        until = time.monotonic() + .45
                        self.wait_for(lambda: time.monotonic() >= until)
                        subprocess.run(["import", "-window", "root", str(directory / "copy-preview.png")],
                                       check=True, timeout=10)
                    preview.response("copy")
                    self.wait_for(lambda: not window.operation_token and not window.pending_query)
                    record = UI.STORAGE.read_copy_record(window.model.data_dir)
                    self.assertIsNotNone(record)
                    self.assertFalse(record.pending)
                    self.assertEqual(record.target.read_bytes(), before)
                    window._last_copy()
                    self.wait_for(lambda: active_dialog("undo") is not None)
                    def trash(uri, _token):
                        self.assertEqual(uri, record.target.as_uri())
                        record.target.rename(home / ".fixture-trash")
                    with mock.patch.object(window.model.backend, "trash", side_effect=trash):
                        active_dialog("undo").response("undo")
                        self.wait_for(lambda: not window.operation_token and not window.pending_query)
                    self.assertEqual((home / ".fixture-trash").read_bytes(), before)
                    self.assertEqual(other.read_bytes(), b"already here")
                    self.assertEqual(original.read_bytes(), before)
                    self.assertIsNone(UI.STORAGE.read_copy_record(window.model.data_dir))
                    window.category_buttons["packages"].emit("clicked")
                    self.wait_for(lambda: not window.pending_query)
                    self.assertEqual([files[3].as_uri()], [i.uri for i in window.model.items])
                    window._toggle_star(window.model.items[0])
                    window.navigate(UI.STORAGE.STARRED)
                    self.wait_for(lambda: not window.pending_query)
                    self.assertEqual([files[3].as_uri()], [i.uri for i in window.model.items])
                    window.go_history("up")
                    self.wait_for(lambda: not window.pending_query and window.on_home)
                    window.search.set_text("西湖")
                    window.search.emit("activate")
                    self.wait_for(lambda: not window.pending_query)
                    self.assertFalse(window.on_home)
                    self.assertEqual([files[1].as_uri()], [i.uri for i in window.model.items])
                    window._clear_search()
                    self.wait_for(lambda: not window.pending_query and window.on_home)
                    window._new_folder_dialog()
                    dialog = next(d for d in UI.Gtk.Window.get_toplevels() if isinstance(d, UI.Gtk.Dialog))
                    dialog.response(UI.Gtk.ResponseType.OK)
                    self.wait_for(lambda: not window.pending_query and window.model.current_uri == UI.STORAGE.ALL)
                    self.assertTrue((home / "新建文件夹").is_dir())
                    window.go_history("back")
                    self.wait_for(lambda: not window.pending_query and window.on_home)
                    with mock.patch.object(UI.STORAGE, "discover",
                                           return_value=UI.STORAGE.Inventory((), frozenset(), 1)):
                        window.reload()
                        self.wait_for(lambda: not window.pending_query)
                        self.assertEqual([], window.model.items)
                        self.assertTrue(window.home_page.get_visible())
                finally:
                    window.close()
