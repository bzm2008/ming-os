"""Desktop light mode. Exercise the real settings writer and shell callbacks without X11."""

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class DesktopLightweightTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, HOME=temp.name, XDG_CONFIG_HOME=temp.name + "/cfg",
                         MING_REDUCED_MOTION="")
        env.start()
        self.addCleanup(env.stop)
        self.gtk = Mock(Application=object)
        self.glib = Mock()
        repository = SimpleNamespace(Gtk=self.gtk, GLib=self.glib, Gio=Mock(), Gdk=Mock(),
                                     Pango=Mock(), Adw=Mock(ApplicationWindow=object, Application=object))
        modules = patch.dict(sys.modules, {"gi": Mock(), "gi.repository": repository})
        modules.start()
        self.addCleanup(modules.stop)
        # A private package keeps fake GI modules out of other shell tests.
        load("light_shell", "desktop/shell/ming_shell/__init__.py")
        self.app = load("light_shell.app_gtk", "desktop/shell/ming_shell/app_gtk.py")
        self.settings = load("light_settings", "assets/ming-settings.py")
        self.launch = load("light_launch", "assets/ming-launch.py")
        self.path = self.settings.native_config("settings.json")
        self.effects = self.app.shell_model_mod.desktop_effects

    def test_default_strict_booleans_and_care_precedence(self):
        for invalid in (None, {}, 1, "true", "false", []):
            self.assertEqual(self.effects({"appearance": {"lightweight": invalid}}), (False, False))
            self.assertEqual(self.effects({"appearance": invalid, "care": invalid}), (False, False))
        self.assertEqual(self.effects({"appearance": {"animations": False}}), (False, True))
        self.assertEqual(self.effects({"care": {"enabled": True}}), (False, True))
        self.assertEqual(self.effects({"care": {"enabled": True, "motion": "normal"}}), (False, False))
        self.assertEqual(self.effects({"care": {"enabled": False, "motion": "none"}}), (False, False))

    def test_advanced_switch_is_opt_in_and_survives_reopening(self):
        page = Mock(native_shell=True)
        page.page_scroller.return_value = (Mock(), Mock())
        self.settings.MingSettings.build_advanced(page)
        args, = [call.args for call in page.backend_switch_row.call_args_list
                 if call.args[2] == "appearance.lightweight"]
        self.assertIn("桌面轻量模式", args[0])
        self.assertIs(args[3], False)
        owner = object.__new__(self.settings.MingSettings)
        owner.native_shell = True
        self.settings.run_task_async = lambda task, done: done(task(), None)
        row = owner.backend_switch_row(*args)
        row.set_active.assert_called_with(False)
        self.assertFalse(self.path.exists())
        row.get_active.return_value = True
        row.connect.call_args.args[1](row, None)
        self.assertEqual(self.settings.read_preferences(self.path), {"appearance": {"lightweight": True}})
        owner.backend_switch_row(*args).set_active.assert_called_with(True)

    def test_native_write_and_launch_readback_preserve_preferences(self):
        self.assertFalse(self.launch.reduced_motion_enabled())
        self.settings.save_preference(self.path, "appearance.animations", False)
        self.settings.save_preference(self.path, "care.enabled", True)
        self.settings.save_preference(self.path, "dock.pinned", ["app.desktop"])
        original = self.settings.read_preferences(self.path)
        for enabled in (True, False):
            self.settings.save_preference(self.path, "appearance.lightweight", enabled)
            data = self.app.oobe_launch_mod.read_settings()
            self.assertEqual(self.effects(data), (enabled, True))
            self.assertEqual(self.launch.reduced_motion_enabled(), enabled)
            self.assertIs(data["appearance"].pop("lightweight"), enabled)
            self.assertEqual(data, original)
        self.settings.save_preference(self.path, "reduced_motion", True)
        self.assertTrue(self.launch.reduced_motion_enabled())
        with patch.dict(os.environ, MING_REDUCED_MOTION="off"):
            self.assertFalse(self.launch.reduced_motion_enabled())
        self.path.write_text('{"appearance":42}')
        with self.assertRaises(ValueError):
            self.settings.save_preference(self.path, "appearance.lightweight", True)
        self.assertEqual(self.path.read_text(), '{"appearance":42}')
        self.assertFalse(self.launch.reduced_motion_enabled())

    def test_live_switch_cancels_reads_and_releases_only_its_own_motion_override(self):
        tasks = load("light_shell.tasks27", "desktop/shell/ming_shell/tasks27.py")
        shell = object.__new__(self.app.ShellApplication)
        shell.lightweight = shell._motion_override = False
        shell._theme_gate = self.app.tokens_mod.DebounceGate()
        shell._storage_cues = Mock()
        shell._notifications = Mock()
        shell._dock = Mock(application=shell)
        overview = shell._dock.overview = object.__new__(tasks.Overview)
        overview.owner = shell._dock
        overview.window = Mock()
        overview.reader = Mock()
        overview.draw_next = 91
        overview.cards = {0: Mock()}
        overview.grid = Mock()
        overview.grid.get_first_child.return_value = None
        overview.monitor = (0, 0, 1024, 768)
        overview.owner.plan = SimpleNamespace(inset=10, left=(0, 0, 64, 48))
        overview.selected, overview.tasks = 0, [Mock()]
        overview._card = Mock()
        for name in ("bottom", "hint", "hint_text", "prev", "counter", "next", "empty"):
            setattr(overview, name, Mock())
        gtk = self.gtk.Settings.get_default.return_value
        tasks.WindowPreview = Mock()
        changed = Mock()
        changed.get_path.return_value = str(self.path)

        def update(key, value):
            self.settings.save_preference(self.path, key, value)
            shell._on_theme_dir_changed(None, changed, None, self.app.Gio.FileMonitorEvent.CREATED)

        update("appearance.lightweight", True)
        self.assertTrue(shell.lightweight)
        self.glib.source_remove.assert_called_once_with(91)
        self.assertIsNone(overview.reader)
        self.assertIsNone(overview.draw_next)
        self.glib.idle_add.assert_not_called()
        tasks.WindowPreview.assert_not_called()
        gtk.set_property.assert_called_once_with("gtk-enable-animations", False)
        update("appearance.animations", False)
        update("appearance.lightweight", False)
        self.assertFalse(shell.lightweight)
        tasks.WindowPreview.assert_called_once()
        self.glib.idle_add.assert_called_once()
        gtk.reset_property.assert_not_called()
        update("appearance.animations", True)
        gtk.reset_property.assert_called_once_with("gtk-enable-animations")
        self.assertEqual(shell._storage_cues.configure.call_count, 4)
        self.glib.timeout_add.assert_called_once()
        with patch.object(self.app.time, "monotonic", return_value=0):
            self.assertTrue(shell._fire_theme_swap())


if __name__ == "__main__":
    unittest.main()
