"""Use only a fake logind proxy and temporary file descriptors."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ming_shell.shutdown_delay import INTERFACE, PATH, SERVICE, ShutdownDelay


class Variant:
    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def is_of_type(self, signature):
        return signature == self.signature

    def unpack(self):
        return self.value


class FakeBusError(Exception):
    pass


class DelayTests(unittest.TestCase):
    def setUp(self):
        self.proxy = Mock()
        self.proxy.get_name_owner.return_value = ":1.2"
        self.gio = SimpleNamespace(
            Cancellable=Mock(), BusType=SimpleNamespace(SYSTEM=7),
            DBusProxyFlags=SimpleNamespace(DO_NOT_LOAD_PROPERTIES=1, DO_NOT_AUTO_START=2),
            DBusCallFlags=SimpleNamespace(NO_AUTO_START=4), DBusProxy=Mock())
        self.gio.DBusProxy.new_for_bus_finish.return_value = self.proxy
        self.glib = SimpleNamespace(Error=FakeBusError, Variant=Variant,
                                    VariantType=SimpleNamespace(new=lambda signature: signature))
        self.app = Mock()
        self.log = Mock()
        self.audit = Mock()
        self.delay = ShutdownDelay(self.app, self.gio, self.glib, self.log, self.audit)
        self.addCleanup(self.delay.close)
        self.delay.start()
        arguments = self.gio.DBusProxy.new_for_bus.call_args.args
        self.assertEqual(arguments[:6], (7, 3, None, SERVICE, PATH, INTERFACE))
        arguments[-2](None, None, None)
        method, params, flags, timeout, *_ = self.proxy.call_with_unix_fd_list.call_args.args
        self.assertEqual(method, "Inhibit")
        self.assertEqual(params.unpack()[::3], ("shutdown", "delay"))
        self.assertEqual((flags, timeout), (4, 1000))

    def emit(self, active, sender=":1.2", signature="(b)"):
        self.delay._on_signal(self.proxy, sender, "PrepareForShutdown", Variant(signature, (active,)))

    def finish_inhibit(self, generation=None):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.proxy.call_with_unix_fd_list_finish.return_value = (
            Variant("(h)", (0,)), SimpleNamespace(get=lambda _handle: write_fd))
        self.delay._on_inhibit(self.proxy, None, self.delay.generation if generation is None else generation)
        return read_fd, write_fd

    def assert_closed(self, fd):
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_prepare_quits_only_with_lock_and_releases_after_cleanup(self):
        self.emit(True)
        self.app.quit.assert_not_called()
        _, fd = self.finish_inhibit()
        self.app.quit.assert_called_once()
        self.assertEqual([call.args[0] for call in self.audit.call_args_list],
                         ["delay-acquired", "delay-prepare"])
        os.fstat(fd)
        self.emit(True)
        self.app.quit.assert_called_once()
        self.delay.close()
        self.assert_closed(fd)

    def test_wrong_sender_or_malformed_signal_is_ignored(self):
        _, fd = self.finish_inhibit()
        self.emit(True, sender=":1.99")
        self.emit(True, signature="(s)")
        self.app.quit.assert_not_called()
        os.fstat(fd)

    def test_cancel_before_inhibit_response_keeps_current_shell_running(self):
        self.emit(True)
        self.emit(False)
        _, fd = self.finish_inhibit()
        self.app.quit.assert_not_called()
        self.assertEqual(self.delay.fd, fd)
        self.emit(True)
        self.app.quit.assert_called_once()

    def test_denied_inhibitor_does_not_trigger_cleanup_and_can_retry(self):
        self.proxy.call_with_unix_fd_list_finish.side_effect = FakeBusError()
        self.delay._on_inhibit(self.proxy, None, self.delay.generation)
        self.emit(True)
        self.app.quit.assert_not_called()
        self.assertIsNone(self.delay.fd)
        self.emit(False)
        self.assertEqual(self.proxy.call_with_unix_fd_list.call_count, 2)

    def test_owner_change_drops_stale_reply_and_reacquires(self):
        old_generation = self.delay.generation
        self.proxy.get_name_owner.return_value = ":1.3"
        self.delay._on_owner(self.proxy, None)
        _, stale = self.finish_inhibit(generation=old_generation)
        self.assert_closed(stale)
        self.assertIsNone(self.delay.fd)
        _, valid = self.finish_inhibit()
        self.assertEqual(self.delay.fd, valid)
        self.emit(True, sender=":1.2")
        self.app.quit.assert_not_called()
        self.emit(True, sender=":1.3")
        self.app.quit.assert_called_once()

    def test_late_result_after_close_is_released(self):
        self.delay.close()
        _, fd = self.finish_inhibit()
        self.assert_closed(fd)
        self.app.quit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
