"""Native session transport tests. All connections terminate in memory."""
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import session27 as native, status_collect as collect, status_model as model


def status(**changes):
    state = {"phase": "running", "locked": False, "confirmed_power_v1": True}
    state.update(changes)
    return {"result": "ok", "status": state}


class Stream:
    def __init__(self, reply):
        payload = json.dumps(reply).encode()
        self.input = struct.pack("=I", len(payload)) + payload
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, value):
        if value <= 0:
            raise TimeoutError()

    def connect(self, address):
        if address != "in-memory":
            raise AssertionError("expected in-memory endpoint")

    def recv(self, count):
        data = self.input[:min(count, 3)]
        self.input = self.input[len(data):]
        return data

    def sendall(self, data):
        self.sent.append(data)


class NativeSessionTests(unittest.TestCase):
    def setUp(self):
        sock = patch.object(native.socket, "socket")
        self.factory = sock.start()
        self.addCleanup(sock.stop)
        self.session = collect.StatusCollector().session
        self.assertIsInstance(self.session, native.NativeSessionClient)

    def transport(self, *streams):
        self.factory.side_effect = list(streams)
        for name, result in (("_endpoint", "in-memory"), ("_validate_peer", None)):
            override = patch.object(native, name, return_value=result)
            override.start()
            self.addCleanup(override.stop)

    def test_status_never_sends_an_action_and_handles_split_frames(self):
        stream = Stream(status())
        self.transport(stream)
        state = self.session.probe()
        self.assertTrue(state["reachable"])
        self.assertEqual(set(state["methods"]), {name for _, _, name, _ in model.MENU_ACTIONS})
        payload = b'{"type":"get_status"}'
        self.assertEqual([struct.pack("=I", len(payload)) + payload], stream.sent)

    def test_locked_missing_or_old_capability_never_issues_a_token(self):
        replies = [status(locked=True), status(phase="starting"), status(confirmed_power_v1=1),
                   status(confirmed_power_v1=False), {"result": "ok"},
                   {"result": "ok", "status": {"phase": "running", "locked": False}}]
        self.transport(*(Stream(reply) for reply in replies))
        issue = Mock(side_effect=AssertionError("must not issue"))
        for _ in replies:
            self.assertFalse(self.session.dispatch("Shutdown", issue)[0])
        issue.assert_not_called()
        self.assertEqual(len(replies), self.factory.call_count)

    def test_current_menu_gates_and_legacy_server_fail_closed(self):
        self.transport(Stream(status(confirmed_power_v1=False)))
        menu = model.menu_view(self.session.probe(), power_raw={"can_suspend": "no"})
        for key in ("shutdown", "reboot", "logout", "suspend", "hibernate"):
            self.assertFalse(model.menu_item(menu, key).enabled)
        self.assertTrue(model.menu_item(menu, "lock").enabled)
        self.assertTrue(model.menu_item(menu, "shutdown").needs_confirm)

    def test_action_wire_order_and_single_delivery_with_normal_test_issuer(self):
        for key in ("shutdown", "reboot", "logout"):
            probe, action = Stream(status()), Stream({"result": "ok"})
            self.transport(probe, action)
            with tempfile.TemporaryDirectory() as directory:
                issuer = collect.issue_token
                with patch.object(collect, "issue_token", side_effect=lambda: issuer(directory)):
                    ok, message = collect.StatusCollector().dispatch(key)
                self.assertTrue(ok)
                (entry,) = list(Path(directory).iterdir())
                self.assertEqual(0o600, stat.S_IMODE(entry.stat().st_mode))
                self.assertNotIn(entry.name, message)
                expected = ('{"type":"%s","token":"%s"}' % (key, entry.name)).encode()
                self.assertEqual([struct.pack("=I", len(expected)) + expected], action.sent)

    def test_power_reply_budget_covers_logind_and_never_retries(self):
        for method in ("Shutdown", "Reboot"):
            issue = Mock(return_value=("token", ""))
            with patch.object(native, "_exchange", side_effect=[status(), TimeoutError()]) as send:
                ok, detail = self.session.dispatch(method, issue)
            self.assertFalse(ok)
            self.assertIn("未知", detail)
            self.assertEqual(send.call_count, 2)
            self.assertGreater(send.call_args.args[1], 4)
            issue.assert_called_once_with()

    def test_denial_timeout_and_bad_ack_are_not_retried_or_logged_verbatim(self):
        for error in ({"result": "error", "error": "os.ming.Error.NotAuthorized", "message": "private"},
                      {"result": "ok", "unexpected": True}, {"unknown": True}, TimeoutError()):
            stream = Stream(error if isinstance(error, dict) else {})
            if isinstance(error, Exception):
                stream.recv = Mock(side_effect=error)
            self.transport(Stream(status()), stream)
            ok, message = self.session.dispatch("Lock", Mock(side_effect=AssertionError()))
            self.assertFalse(ok)
            self.assertNotIn("private", message)
            self.assertEqual(1, len(stream.sent))

    def test_missing_token_and_unknown_method_never_send_an_action(self):
        self.transport(Stream(status()))
        issue = Mock(return_value=(None, "private"))
        self.assertFalse(self.session.dispatch("RestartComponent", issue)[0])
        self.assertFalse(self.session.dispatch("Reboot", issue)[0])
        self.assertEqual(1, self.factory.call_count)
        issue.assert_called_once_with()

    def test_invalid_status_length_or_disconnect_leave_no_enabled_actions(self):
        streams = [Stream({}) for _ in range(4)]
        for stream, payload in zip(streams, (b"", b"\x03", struct.pack("=I", 0), struct.pack("=I", 65536))):
            stream.input = payload
        self.transport(*streams)
        for _ in streams:
            self.assertFalse(any(item.enabled for item in model.menu_view(self.session.probe())))

    def test_absent_runtime_never_connects(self):
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": ""}):
            self.assertFalse(self.session.probe()["reachable"])
        self.factory.assert_not_called()

    def test_wrong_peer_pid_uid_or_binary_rejected_before_sending(self):
        for pid, uid in ((101, 501), (100, 502), (100, 501)):
            client = Stream(status())
            client.getsockopt = Mock(return_value=struct.pack("=iII", pid, uid, 20))
            self.factory.return_value = client
            with patch.object(native, "_endpoint", return_value="in-memory"), \
                    patch.object(native.socket, "SO_PEERCRED", 17, create=True), \
                    patch.object(os, "getuid", return_value=501), \
                    patch.object(os, "getppid", return_value=100), \
                    patch.object(os, "stat", return_value=Mock(st_uid=501)):
                self.assertFalse(self.session.probe()["reachable"])
            self.assertEqual([], client.sent)

    def test_untrusted_runtime_modes_block_before_connect(self):
        for modes in ((0o755, 0o700, 0o600), (0o700, 0o755, 0o600), (0o700, 0o700, 0o666)):
            entries = [Mock(st_uid=501, st_mode=kind | mode)
                       for kind, mode in zip((stat.S_IFDIR, stat.S_IFDIR, stat.S_IFSOCK), modes)]
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/runtime"}), \
                    patch.object(native.socket, "SO_PEERCRED", 17, create=True), \
                    patch.object(os, "getuid", return_value=501), patch.object(os, "geteuid", return_value=501), \
                    patch.object(os.path, "realpath", return_value="/runtime"), \
                    patch.object(os, "lstat", side_effect=entries):
                self.assertFalse(self.session.probe()["reachable"])
            self.factory.assert_not_called()

    def test_trusted_parent_and_user_owned_runtime_pass_read_only_probe(self):
        client = Stream(status())
        client.connect = Mock()
        client.getsockopt = Mock(return_value=struct.pack("=iII", 100, 501, 20))
        self.factory.return_value = client
        entries = [Mock(st_uid=501, st_mode=stat.S_IFDIR | 0o700),
                   Mock(st_uid=501, st_mode=stat.S_IFDIR | 0o700),
                   Mock(st_uid=501, st_mode=stat.S_IFSOCK | 0o600)]
        binary = Mock(st_uid=0, st_mode=stat.S_IFREG | 0o755, st_dev=1, st_ino=3)
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/runtime"}), \
                patch.object(native.socket, "SO_PEERCRED", 17, create=True), \
                patch.object(os, "getuid", return_value=501), patch.object(os, "geteuid", return_value=501), \
                patch.object(os, "getppid", return_value=100), \
                patch.object(os.path, "realpath", return_value="/runtime"), \
                patch.object(os, "lstat", side_effect=entries), patch.object(os, "stat", return_value=binary):
            self.assertTrue(self.session.probe()["reachable"])
        client.connect.assert_called_once_with("/runtime/ming/session.sock")
        self.assertEqual(1, len(client.sent))
        self.assertEqual({"type": "get_status"}, json.loads(client.sent[0][4:]))

    def test_confirmation_directory_cannot_be_a_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "data"
            target.mkdir(mode=0o700)
            link = Path(folder) / "tokens"
            link.symlink_to(target, target_is_directory=True)
            token, reason = collect.issue_token(str(link))
            self.assertIsNone(token)
            self.assertTrue(reason)
            self.assertEqual([], list(target.iterdir()))
