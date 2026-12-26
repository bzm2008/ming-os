"""Regression coverage for the real GTK4 notification tick and suppressions."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_notify_dbus as fakes


class NotificationTickTest(unittest.TestCase):
    def setUp(self):
        self.calls, self.bus, saved = fakes.install_fakes()
        self.addCleanup(fakes.restore_fakes, saved)
        from ming_shell import notifications
        self.module = notifications
        fakes.silence_logs(notifications)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.service = notifications.NotificationDaemon(
            connection=self.bus, history_path=str(Path(home.name) / "history"))
        self.addCleanup(self.service.unexport)

    def send(self, name, urgency=1, replace=0, timeout=5000):
        return self.service.notify(name, replace, "", name, "", [],
                                   {"urgency": urgency}, timeout)

    def test_first_real_surface_then_another_tick_and_restack(self):
        module = self.module

        # GTK4 X11Surface has no move_resize(). A fake with a catch-all
        # __getattr__ would conceal the original exception in _on_tick().
        class Surface:
            def get_display(self):
                return SimpleNamespace(sync=lambda: None)

            def get_scale_factor(self):
                return 2

            def get_width(self):
                return 360

            def get_height(self):
                return 97

        repo = sys.modules["gi.repository"]
        repo.GdkX11 = SimpleNamespace(X11Surface=Surface)
        with patch.object(module.Gtk.Window, "get_surface", return_value=Surface()), \
                patch.object(module.NotificationBubble, "_lookup_xid", side_effect=[1, 2]), \
                patch.object(module.x11_mod, "set_override_redirect", return_value=True), \
                patch.object(module.x11_mod, "set_window_type"), \
                patch.object(module.x11_mod, "send_moveresize") as managed_move, \
                patch.object(module.x11_mod, "get_geometry", return_value=(0, 0, 720, 194)), \
                patch.object(module.x11_mod, "move_resize", return_value=True) as move:
            first = self.send("输入法")
            self.assertTrue(self.service._on_tick())
            move.assert_called_with(1, 1816, 88, 720, 194)
            self.send("网络")
            self.assertTrue(self.service._on_tick())
            move.assert_called_with(2, 1816, 298, 720, 194)
            self.service.close_notification(first)
            move.assert_called_with(2, 1816, 88, 720, 194)
            self.service._on_tick()
            self.assertEqual(move.call_count, 3)
            managed_move.assert_not_called()

    def test_generic_gtk4_display_lacks_primary_monitor(self):
        bounds = SimpleNamespace(x=1024, y=64, width=1280, height=800)
        monitor = SimpleNamespace(get_geometry=lambda: bounds)
        monitors = SimpleNamespace(get_n_items=lambda: 1, get_item=lambda _: monitor)
        display = SimpleNamespace(get_monitors=lambda: monitors)
        with patch.object(self.module.Gdk.Display, "get_default", return_value=display):
            self.assertEqual(self.service._layout_for_count(1), [(1932, 108)])

    def test_lock_hides_existing_critical_and_drops_pending_display(self):
        for index in range(6):
            self.send(str(index), urgency=2)
        self.assertEqual(len(self.service.bubbles), 4)
        self.service.set_locked(True)
        self.assertFalse(self.service.bubbles)
        self.assertFalse(self.service.model.queue)
        self.send("锁屏中的通知", urgency=2)
        self.service.set_locked(False)
        self.service._on_tick()
        self.assertFalse(self.service.bubbles)
        self.assertEqual(len(self.service.model.history), 7)

    def test_fullscreen_and_dnd_suppress_updates_and_promotions(self):
        first = self.send("普通")
        critical = self.send("重要", urgency=2)
        self.service.set_fullscreen(True)
        self.assertEqual(list(self.service.bubbles), [critical])
        self.assertEqual(self.send("替换", replace=critical), critical)
        self.assertFalse(self.service.bubbles)
        self.service.set_fullscreen(False)
        self.service.close_notification(first)
        self.assertFalse(self.service.bubbles)
        self.send("可见")
        # The taskbar configures the model directly.
        self.service.model.set_dnd(True)
        self.service._on_tick()
        self.assertFalse(self.service.bubbles)
        self.assertIn(self.send("紧急", urgency=2), self.service.bubbles)

    def test_tick_expiration_promotes_and_emits_once(self):
        first = self.send("过期")
        for index in range(4):
            last = self.send(str(index))
        self.service.model.get(first).updated_at = 1
        self.service._on_tick()
        self.assertIn(last, self.service.bubbles)
        self.assertFalse(self.service.on_bubble_expired(first))
        self.assertEqual([signal[4].unpack() for signal in self.bus.signals], [(first, 1)])
