"""Offline checks of the cut observer. No process signal, guest or disk write."""
import ast
import importlib.util
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools/vm27"), str(ROOT/"tools/qa/beta-stage27")]
import beta_cut_pin
import beta_stage_pin as gate
import cut_watch as observer


class CutObservationTests(unittest.TestCase):
    def test_exact_parent_and_child(self):
        doc = dict(version="27.0.0-rc.3", build_id="2700-rc3-0123456789ab-20261228T133000Z", checksum="c"*64)
        child = ["unsquashfs", "-f", "-d", "/run/ming-ota-inactive",
                 "/run/ming-ota-iso.1KSV3o/live/filesystem.squashfs"]
        parent = ["bash", "/usr/local/sbin/ming-ota-ab-stage", "--require-beta-release", "--iso",
                  "/var/lib/ming-update/ab-staging/beta-RNTfD3_a.iso", "--version", doc["version"],
                  "--build-id", doc["build_id"], "--checksum", doc["checksum"]]
        self.assertTrue(observer.verified_args(child, parent, doc))
        for index in range(len(parent)):
            other = parent.copy()
            other[index] = "incorrect"
            self.assertFalse(observer.verified_args(child, other, doc))
        for index in range(len(child)):
            other = child.copy()
            other[index] = "incorrect"
            self.assertFalse(observer.verified_args(other, parent, doc))
        self.assertFalse(observer.verified_args(child+["--help"], parent, doc))

    def test_real_writes_needed(self):
        enough = [300*observer.MIB, 32000, 299*observer.MIB, 900]
        self.assertTrue(observer.io_ready(*enough))
        for index in range(len(enough)):
            probe = enough.copy()
            probe[index] = 0
            self.assertFalse(observer.io_ready(*probe))
        self.assertFalse(observer.io_ready(2*1024**3, *enough[1:]))

    def test_independent_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp)/"cut-request"
            with patch.object(beta_cut_pin, "REQUEST", req):
                self.assertRaises(ValueError, beta_cut_pin.requested)
                req.write_text(gate.BASELINE)
                self.assertRaises(ValueError, beta_cut_pin.requested)
                spec = "80099995421 " + "1"*40 + " " + "2"*64 + " 1999999999"
                req.write_text(spec+"\n")
                with patch.object(gate, "pins", beta_cut_pin.requested):
                    self.assertEqual(gate.pins(), (gate.BASELINE, spec))

    def test_isolation(self):
        flow = (ROOT/".github/workflows/ming-27-beta-cut.yml").read_text()
        self.assertIn("paths: ['tools/qa/beta-stage27/cut-request']", flow)
        self.assertNotIn("beta-stage27/request", flow)
        for term in ("branches: [codex/ming-os-27-rc3]", "unshare --net", "env -i",
                     "beta_cut_pin.py", "beta_cut.py", "beta-cut/report.json"):
            self.assertIn(term, flow)
        for term in ("workflow_dispatch", "secrets.", "contents: write", "actions: write", "pull_request"):
            self.assertNotIn(term, flow)
        for path in (ROOT/"tools/vm27/beta_cut.py", gate.QA/"cut_watch.py"):
            code = path.read_text()
            for method in ("kill", "killpg", "terminate", "send_signal", "system_powerdown", "system_reset"):
                self.assertNotRegex(code, r"\b" + method + r"\b")
            ast.parse(code)


@unittest.skipUnless(importlib.util.find_spec("PIL"), "QEMU runner dependencies not installed")
class CutHostTests(unittest.TestCase):
    def setUp(self):
        import beta_cut
        self.cut = beta_cut
        self.events = b"".join(b"BETA_STAGE:"+s.encode()+b";\n" for s in self.cut.EXPECTED)
        self.good = (b"PREVIOUS_WATCH_READY\nCUT_ARMED\n" + self.events +
                     b"CUT_EXTRACTOR\nCUT_WRITING:314572800:123456:303432342:5900;\n")

    def test_valid_reading(self):
        self.assertEqual(self.cut.proof(self.good), dict(extractor_write_bytes=314572800,
                new_B_sectors=123456, B_allocated_bytes=303432342, B_inodes=5900))

    def test_disallow_early_or_late_cut(self):
        for word in (b"PREVIOUS_WATCH_READY", b"CUT_ARMED", b"CUT_EXTRACTOR", b":postauth;",
                     b":challenge;", b"CUT_WRITING", b":resumed;"):
            with self.assertRaises((AssertionError, ValueError)):
                self.cut.proof(self.good.replace(word, b""))
        for extra in (b"CUT_MISSED", b"CUT_REFUSED:54;", b"BETA_STAGE:staged;", b"PREVIOUS_OOBE_OPEN",
                      b"PREVIOUS_WATCH_END", self.good):
            self.assertRaises(AssertionError, self.cut.proof, self.good + extra)
        self.assertRaises(AssertionError, self.cut.proof, self.good.replace(b":123456:", b":0:"))
        self.assertRaises(AssertionError, self.cut.stop_guest, object(), Path("other"))

    def test_recovery_gate(self):
        src = self.cut.session().decode()
        ast.parse(src)
        self.assertIn('await call("unlink")', src)
        self.assertLess(src.index('if ready.read_text() == "retry"'), src.index("offer = await transfer"))
        self.assertIn("asyncio.to_thread(beta.stage, offer, api=client)", src)
        self.assertIn("NoNewPrivileges=yes", self.cut.WATCH)
        self.assertIn("ConditionVirtualization=vm", self.cut.WATCH)

    def test_qmp_order(self):
        import inspect
        code = inspect.getsource(self.cut.stop_guest)
        order = ['proof(serial.read_bytes())', 'vm.call("stop")', 'vm.call("query-status")',
                 'state["status"] == "paused"', 'vm.call("quit")', 'vm.proc.wait(timeout=30)']
        offsets = [code.index(text) for text in order]
        self.assertEqual(offsets, sorted(offsets))
        self.assertIn('vm.sock.getpeername() == str(vm.monitor)', code)
        self.assertIn('vm.phase == "stage"', code)
        self.assertIn('vm.disk == vm.work/"disposable.qcow2"', code)


    def test_post_quit_reset_requires_success_and_no_guest_shutdown(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        def machine(status, already, unread):
            stream = Mock()
            stream.readline.side_effect = unread
            return SimpleNamespace(proc=SimpleNamespace(returncode=status),
                                   stream=stream,sock=Mock(),terminal_events=already)
        event = {"event":"SHUTDOWN","data":{"guest":False,"reason":"host-qmp-quit"}}
        fixture = machine(0, [event], [ConnectionResetError()])
        result = self.cut.finish_cut_monitor(fixture)
        self.assertTrue(result["reset_after_confirmed_exit"])
        self.assertEqual(result["host_shutdown_events"], 1)
        self.assertRaises(AssertionError, self.cut.finish_cut_monitor,
                          machine(1, [], [ConnectionResetError()]))
        self.assertRaises(AssertionError, self.cut.finish_cut_monitor,
                          machine(0, [], [b'{"event":"SHUTDOWN","data":{"guest":true}}', ConnectionResetError()]))
        self.assertRaises(TimeoutError, self.cut.finish_cut_monitor,
                          machine(0, [], [TimeoutError()]))
