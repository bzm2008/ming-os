"""Native taskbar logic and optional real GTK3/X11 window tests."""

import importlib.util
from pathlib import Path
import types
import time
import unittest
from unittest.mock import patch

try:
    spec = importlib.util.spec_from_file_location(
        "ming_taskbar", Path(__file__).resolve().parents[1] / "assets/ming-taskbar.py"
    )
    taskbar = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(taskbar)
except ImportError:
    taskbar = None


@unittest.skipUnless(taskbar, "GTK3 Python runtime unavailable")
class TaskbarRuntimeTests(unittest.TestCase):
    def test_budgets_fit_narrow_and_conserve_status(self):
        self.assertEqual(taskbar.taskbar_width_for(320), 304)
        self.assertEqual(taskbar.taskbar_width_for(600), 584)
        self.assertEqual(taskbar.taskbar_width_for(1920), 820)
        self.assertEqual(taskbar.layout_budget(304, 6, 15), (1, 0, True, False))
        self.assertEqual(taskbar.layout_budget(584, 6, 15), (6, 1, True, True))
        self.assertEqual(taskbar.layout_budget(820, 6, 15), (6, 3, False, True))

    def test_real_wmctrl_line_keeps_title_without_client_host(self):
        result = types.SimpleNamespace(
            returncode=0, stdout="0x00200013 0 80 24 600 800 editor.Editor localhost Project notes\n"
            "0xNaN 0 80 24 600 800 nope.Nope localhost broken\n"
            "0x00200012 -1 20 600 450 56 ming-taskbar.MingTaskbar localhost Dock\n",
        )
        with patch.object(taskbar, "run_command", return_value=result):
            self.assertEqual(taskbar.window_rows(), [{
                "id": "0x00200013", "desktop": "0", "title": "Project notes",
                "class": "editor.Editor",
            }])

    def test_nonzero_window_activation_is_not_success(self):
        with patch.object(taskbar, "run_command", return_value=types.SimpleNamespace(returncode=1)):
            self.assertFalse(taskbar.activate_window("0x123"))
        with patch.object(taskbar, "run_command", return_value=types.SimpleNamespace(returncode=0)):
            self.assertTrue(taskbar.activate_window("0x123"))

    def test_native_window_overflow_failure_and_fullscreen_restore(self):
        if not taskbar.Gtk.init_check([])[0]:
            self.skipTest("no GTK3 display")
        sample_windows = [{"id": "0x%x" % (index + 100), "desktop": "0",
                           "title": "Synthetic window %d" % index, "class": "test.Application"}
                          for index in range(12)]
        context = taskbar.GLib.MainContext.default()

        def settle(seconds=0.1):
            stop = time.monotonic() + seconds
            while time.monotonic() < stop:
                while context.pending():
                    context.iteration(False)
                time.sleep(.003)

        with patch.object(taskbar, "monitor_geometry", return_value=(0, 0, 320, 480)), \
                patch.object(taskbar, "window_rows", return_value=sample_windows), \
                patch.object(taskbar, "run_json", return_value={}), \
                patch.object(taskbar, "active_fullscreen_window", return_value=False) as full:
            bar = taskbar.MingTaskbar()
            self.addCleanup(bar.destroy)
            bar.show_all()
            settle()
            self.assertEqual(bar.get_size().width, 304)
            self.assertFalse(bar.search_button.get_visible())
            self.assertTrue(bar.more_apps_button.get_visible())
            self.assertTrue(bar.windows_button.get_visible())
            self.assertTrue(bar.quick_button.get_visible())
            self.assertTrue(bar.clock.get_visible())
            self.assertEqual(len([btn for btn in bar._app_buttons if btn.get_visible()]), 1)
            with patch.object(bar, "_popup_actions") as menu:
                bar._show_window_menu(bar.windows_button)
                self.assertEqual(len(menu.call_args.args[1]), 12)
                bar._show_more_apps(bar.more_apps_button)
                self.assertEqual(len(menu.call_args.args[1]), 5)

            with patch.object(taskbar, "launch", return_value=None):
                bar._launch_command("absent-fixture", bar.menu_button, "测试应用")
            self.assertIn("无法启动", bar._feedback.get_child().get_text())
            with patch.object(taskbar, "launch", return_value=types.SimpleNamespace(poll=lambda: 17)):
                bar._launch_command("failed-fixture", bar.menu_button, "测试应用")
            self.assertTrue(bar.menu_button.get_style_context().has_class("taskbar-starting"))
            settle((taskbar.STARTUP_PROBE_MS + 80) / 1000)
            self.assertIn("未能启动", bar._feedback.get_child().get_text())
            self.assertFalse(bar.menu_button.get_style_context().has_class("taskbar-starting"))

            bar._enter_keyboard_mode()
            self.assertTrue(bar.get_accept_focus())
            self.assertTrue(bar._on_key_press(bar, types.SimpleNamespace(keyval=taskbar.Gdk.KEY_Escape)))
            self.assertFalse(bar.get_accept_focus())
            full.return_value = True
            bar.refresh_immersive()
            self.assertFalse(bar.get_visible())
            full.return_value = False
            bar.refresh_immersive()
            settle()
            self.assertTrue(bar.get_visible())
            self.assertFalse(bar.search_button.get_visible())
            self.assertFalse(bar._status_labels["audio"].get_visible())


if __name__ == "__main__":
    unittest.main()
