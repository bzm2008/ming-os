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
