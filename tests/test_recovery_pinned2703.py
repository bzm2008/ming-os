"""Fail-closed native recovery through the HTTPS relay with synthetic credentials.

Only the HTTP opener and boot/account hardware boundaries are injected. No
real socket, site, password, key file, or account database is accessed.
"""
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error

if not importlib.util.find_spec("cryptography"):
    raise unittest.SkipTest("python3-cryptography required")

DIR = Path(__file__).resolve().parents[1] / "tools/iso27/owner"
SITE_PIN = "a823a2191a8104d434e07dac950398b580eb5d3502218590f215c6c442cfe8c4"


def load(name):
    spec = importlib.util.spec_from_file_location(name, DIR / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client = load("scallion_client")
root = load("scallion_root")
transport = load("scallion_transport")


class Reply(io.BytesIO):
    status = 200
    headers = {"Content-Type": "application/json"}


class PinnedRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name).resolve()
        self.state = self.directory / "binding.json"
        self.offline = self.directory / "offline-verifier"
        self.offline.write_bytes(b"synthetic independent offline verifier")
        self.clock = SimpleNamespace(wall=1800000000, tick=12, boot="synthetic-boot")
        self.signer = client.Ed25519PrivateKey.generate()
        self.pin = client.public_hex(self.signer)
        self.owner = {"installation": "synthetic", "uid": 1000}
        self.shadow = ("ming", "$6$" + "a" * 70)
        self.command = Mock(side_effect=self.account_command)
        self.console = Mock(side_effect=self.prompt)
        self.access = {
            "current": lambda: (self.owner.copy(), list(self.shadow)),
            "protected": lambda row: row[1].startswith("$6$"),
            "encode": client.canonical,
            "DEFERRED": self.directory / "deferred",
            "trusted_boot": Mock(),
            "console": self.console,
            "sync": Mock(),
        }
        self.mode = self.failure_at = None
        self.visits = []
        opener = Mock()
        opener.open.side_effect = self.reply
        self.opener = opener
        http = patch.object(transport.urllib.request, "build_opener", return_value=opener)
        http.start()
        self.addCleanup(http.stop)
        self.addCleanup(self._patch(root, "client", lambda access: (self.local(), vars(client))))
        self.addCleanup(self._patch(root, "broker", lambda action, body: transport.relay({"action": action, "body": body})))

    @staticmethod
    def _patch(module, name, replacement):
        mock = patch.object(module, name, replacement)
        mock.start()
        return mock.stop

    def local(self):
        return client.LocalBinding(self.state, self.pin, self.clock,
                                   lambda: root.context(self.access), owner_uid=None)

    def account_command(self, args, data=None):
        self.assertEqual(args, ["/usr/bin/loginctl", "list-sessions", "--no-legend", "--no-pager"])
        self.assertIsNone(data)
        return b""

    def prompt(self, module, mode, detail=None):
        if mode == "scallion-confirm":
            return True
        self.assertEqual(mode, "scallion-password")
        return b"synthetic replacement", b""

    def reply(self, request, timeout):
        self.assertEqual(timeout, 10)
        self.assertEqual(request.get_method(), "POST")
        self.assertTrue(request.full_url.startswith(transport.BASE))
        self.assertEqual(request.get_header("Content-type"), "application/json")
        action = request.full_url.rsplit("/", 1)[1]
        body = json.loads(request.data)
        self.assertEqual(set(body), {"request", "signature"} if action == "issue" else {"challenge", "proof"})
        if action == "issue":
            wire_request = body["request"]
            self.assertTrue(client.verify(wire_request["public_key"], "issue", wire_request, body["signature"]))
            purpose = wire_request["purpose"]
            challenge = dict(request=wire_request, nonce="3" * 64, issued_at=self.clock.wall,
                             expires_at=self.clock.wall + 90)
            result = dict(challenge=challenge, signature=client.sign(self.signer, "challenge", challenge))
        else:
            challenge = body["challenge"]
            wire_request = challenge["request"]
            self.assertTrue(client.verify(wire_request["public_key"], "prove", challenge, body["proof"]))
            purpose = wire_request["purpose"]
            receipt = dict(challenge=challenge, binding="b" * 64, consumed_at=self.clock.wall)
            result = dict(receipt=receipt, signature=client.sign(self.signer, "consumed", receipt))
        self.visits.append((purpose, action))
        if (purpose, action) == self.failure_at:
            if self.mode == "offline":
                raise urllib.error.URLError("synthetic connection timeout")
            if self.mode in ("unpublished", "unavailable", "denied"):
                code = {"unpublished": 404, "unavailable": 503, "denied": 403}[self.mode]
                raise urllib.error.HTTPError(request.full_url, code, "synthetic refusal", {}, None)
            if self.mode == "empty":
                return Reply(b"")
            if self.mode == "denial-json":
                return Reply(b'{"ok":false,"reason":"denied"}')
            if self.mode == "bad-signature":
                result["signature"] = "0" * 128
        return Reply(json.dumps(result).encode("ascii"))

    def bind(self):
        local = self.local()
        root.begin(local, vars(client), local.begin_binding(True, "synthetic-owner"))
        self.assertEqual(root.finish(self.local(), vars(client), "bind"), "bound")
        self.visits.clear()

    def durable_binding(self):
        row = self.local().read()
        self.assertIsNotNone(row)
        # Pending attempts can be discarded or replaced on failure. The
        # installed owner's identity, context and long-lived binding must stay.
        return {key: value for key, value in row.items() if key != "pending"}

    def assert_password_unchanged(self):
        self.assertEqual(self.shadow, ("ming", "$6$" + "a" * 70))
        for call in self.command.call_args_list:
            self.assertEqual(call[0][0][0], "/usr/bin/loginctl")
        self.access["sync"].assert_not_called()
        self.assertEqual(self.offline.read_bytes(), b"synthetic independent offline verifier")

    def test_relay_and_client_failures_at_each_phase(self):
        self.bind()
        original = self.durable_binding()
        for phase in (("show", "issue"), ("show", "consume"), ("reset", "issue"), ("reset", "consume")):
            for mode in ("unpublished", "unavailable", "offline", "empty", "denied", "denial-json", "bad-signature"):
                with self.subTest(phase=phase, mode=mode):
                    self.mode, self.failure_at = mode, phase
                    self.visits.clear()
                    self.command.reset_mock()
                    with self.assertRaises((ValueError, client.Denied, urllib.error.URLError)):
                        root.recover_at_boot(self.access, {"command": self.command})
                    self.assertEqual(self.visits[-1], phase)
                    self.assertEqual(self.local().status()["state"], "bound")
                    self.assertEqual(self.durable_binding(), original)
                    self.assert_password_unchanged()

    def test_unpublished_site_cannot_create_binding(self):
        self.mode, self.failure_at = "unpublished", ("bind", "issue")
        local = self.local()
        with self.assertRaises(urllib.error.HTTPError):
            root.begin(local, vars(client), local.begin_binding(True, "synthetic-owner"))
        self.assertEqual(self.local().status(), {"state": "unbound"})
        self.assert_password_unchanged()

    def test_real_public_pin_rejects_fixture_key(self):
        self.assertNotEqual(self.pin, SITE_PIN)
        self.pin = SITE_PIN
        local = self.local()
        with self.assertRaises(client.Denied):
            root.begin(local, vars(client), local.begin_binding(True, "synthetic-owner"))
        self.assertEqual(self.local().status(), {"state": "unbound"})
        self.assert_password_unchanged()

    def test_pinned_image_input(self):
        pin=(DIR/"scallion-recovery-pin.json").read_bytes()
        self.assertEqual(json.loads(pin),{"schema":1,"site_public_key":SITE_PIN})
        import hashlib
        digest=hashlib.sha256(pin).hexdigest()
        for stage in (DIR/"scallion_profile",DIR.parent/"package-check"):
            self.assertIn(digest,stage.read_text())
        self.assertIn("SocketMode=0600",(DIR/"ming-scallion-recovery.socket").read_text())
        self.assertEqual([line for line in (DIR/"ming-scallion-recovery.socket").read_text().splitlines()
                          if line.startswith("Listen")],["ListenStream=/run/ming-scallion-recovery.sock"])

    def test_missing_pin_rejects_before_loading_client(self):
        self.bind()
        original = self.state.read_bytes()
        self.opener.open.reset_mock()
        real_root = load("scallion_root")
        pin_access = {"locked_file": Mock(side_effect=FileNotFoundError("synthetic missing pin"))}
        with patch.object(real_root.runpy, "run_path") as loader:
            with self.assertRaises((ValueError, FileNotFoundError)):
                real_root.client(pin_access)
            loader.assert_not_called()
        pin_access["locked_file"].assert_called_once_with(real_root.PIN, mode=0o644)
        self.assertEqual(self.state.read_bytes(), original)
        self.opener.open.assert_not_called()
        self.assert_password_unchanged()


if __name__ == "__main__":
    unittest.main()
