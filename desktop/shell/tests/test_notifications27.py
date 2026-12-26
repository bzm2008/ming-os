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

    def enable_session(self):
        """Run the worker and its GLib completion separately without real IPC."""
        from ming_shell import session27
        self.work = []
        self.callbacks = []
        self.service._session = session27.NativeSessionClient()

        def worker(*, target, daemon):
            self.assertTrue(daemon)
            return SimpleNamespace(start=lambda: self.work.append(target))

        patches = [
            patch.object(self.module.threading, "Thread", worker),
            patch.object(self.module.GLib, "idle_add", create=True,
                         new=lambda *args: self.callbacks.append(args)),
            patch.object(session27, "_exchange", return_value={
                "result": "ok", "status": {"phase": "running", "locked": False}}),
        ]
        for mock in patches:
            self.exchange = mock.start()
            self.addCleanup(mock.stop)

    def finish_check(self):
        self.work.pop(0)()
        callback, *args = self.callbacks.pop(0)
        self.assertFalse(callback(*args))

    def test_session_probe_is_read_only_and_coalesces_storm(self):
        self.enable_session()
        for index in range(100):
            self.send("消息 %d" % index)
        self.assertFalse(self.service.bubbles)
        self.assertEqual(len(self.work), 1)
        self.exchange.assert_not_called()
        self.finish_check()
        # Only ids present at request time may use its response.
        self.assertEqual(len(self.service.bubbles), 1)
        self.assertEqual(len(self.work), 1)
        self.finish_check()
        self.assertEqual(len(self.service.bubbles), 4)
        self.assertEqual(len(self.work), 0)
        self.assertEqual(self.exchange.call_count, 2)
        for call in self.exchange.call_args_list:
            self.assertEqual(call.args[0], {"type": "get_status"})

    def test_probe_hides_existing_and_new_bubbles_during_lock(self):
        self.enable_session()
        first = self.send("首条", urgency=2)
        self.finish_check()
        self.assertIn(first, self.service.bubbles)
        self.exchange.return_value["status"]["locked"] = True
        self.service._checked_at -= 2
        self.service._on_tick()
        self.finish_check()
        self.assertFalse(self.service.bubbles)
        self.send("锁屏期间", urgency=2)
        self.finish_check()
        self.exchange.return_value["status"]["locked"] = False
        self.service._on_tick()
        self.assertFalse(self.service.bubbles)
        self.assertFalse(self.work)
        self.assertEqual(len(self.service.model.history), 2)

    def test_closed_expired_or_unexported_while_waiting_never_maps(self):
        self.enable_session()
        first = self.send("关闭")
        self.service.close_notification(first)
        self.finish_check()
        second = self.send("到期")
        self.service.model.get(second).updated_at = 1
        self.finish_check()
        self.assertFalse(self.service.bubbles)
        self.assertEqual([s[4].unpack() for s in self.bus.signals], [(first, 3), (second, 1)])
        self.send("退出会话")
        self.service.unexport()
        self.finish_check()
        self.assertFalse(self.service.bubbles)
        self.assertFalse(self.work)

    def test_session_timeout_disconnect_and_stale_results_fail_closed(self):
        self.enable_session()
        for failure in (TimeoutError(), ConnectionError(), PermissionError()):
            self.exchange.side_effect = failure
            self.send("临时 %d" % self.exchange.call_count, urgency=2)
            self.finish_check()
            self.assertFalse(self.service.bubbles)
        self.exchange.side_effect = None
        self.send("过时的回复")
        self.work.pop(0)()
        callback, versions, started, allowed = self.callbacks.pop(0)
        callback(versions, started - 2, allowed)
        self.assertFalse(self.service.bubbles)

    def test_replacement_requires_fresh_probe_and_resets_timeout(self):
        self.enable_session()
        first = self.send("旧内容")
        self.finish_check()
        bubble = self.service.bubbles[first]
        self.send("新内容", replace=first)
        self.send("最后一次替换", replace=first)
        self.finish_check()
        self.assertEqual(bubble._summary.markup, "旧内容")
        bubble._on_timeout()
        self.finish_check()
        self.assertIs(self.service.bubbles[first], bubble)
        self.assertEqual(bubble._summary.markup, "最后一次替换")

    def test_anonymous_transient_and_replacement_are_never_persisted(self):
        self.enable_session()
        first = self.send("持久内容")
        self.finish_check()
        for ident in (first, 0):
            self.service.notify("", ident, "", "私密标题", "私密正文", [],
                                {"transient": fakes.FakeVariant("b", True)}, -1)
        self.exchange.side_effect = TimeoutError()
        self.finish_check()
        self.assertFalse(self.service.bubbles)
        self.assertFalse(self.service.model.history)
        self.service.flush_history()
        self.assertEqual(Path(self.service.history_path).read_bytes(), b"")
