"""Synthetic first-failure observations. No vendor, X11 session or real /proc reads."""
import io
import json
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    for name in ("vm_guest", "domestic_guest", "domestic_probe", "vm_scope", "vm_evidence", "picker"):
        sys.modules.pop(name, None)
    runner = runpy.run_path(str(ROOT / "tools/qa/brands27/vm_run.py"))
    diagnostics = runpy.run_path(str(ROOT / "tools/qa/vendor27/launch_diagnostics.py"))
guest = runner["vm_guest"]
base = guest.base
guest.configure()
PRIVATE = b"PRIVATE_UNREVIEWED_TEXT"
STATUS = b"Name:\t" + PRIVATE + b"\nUid: 1001 1001 1001 1001\nState: S (sleeping)\n"


class RejectionEvidence(unittest.TestCase):
    def test_every_existing_blocker_in_each_shape(self):
        self.assertEqual({flag for _, flag in guest.WPS_MARKERS}, diagnostics["OFF"])
        for kind, marker in guest.WPS_MARKERS:
            for form, raw in (
                    ("argv", PRIVATE + b"\0" + marker + b"\0"),
                    ("flat", PRIVATE + b"\t" + marker + b" --type=utility\0"),
                    ("substring", b"Q\0--text=" + marker + b"-embedded\0")):
                self.assertTrue(diagnostics["unsafe_flags"](raw))
                evidence = guest.wps_hit_arguments(raw, False)
                self.assertEqual([key for key in evidence if key.startswith("wps_hit_no_")],
                                 ["wps_hit_" + kind + "_" + form])
                self.assertTrue(set(evidence) <= set(guest.WPS_FLAGS))
                self.assertTrue(all(type(value) is bool for value in evidence.values()))
                self.assertNotIn(PRIVATE.decode(), json.dumps(evidence))

    def test_multiple_blockers_one_process_and_conflicting_roles(self):
        raw = (b"X\0--no-sandbox\0--foo --disable-setuid-sandbox\0"
               b"--foo=--disable-seccomp-filter-sandbox\0--type=renderer\0--type=utility")
        evidence = guest.wps_hit_arguments(raw, True)
        self.assertTrue(evidence["wps_hit_no_sandbox_argv"])
        self.assertTrue(evidence["wps_hit_no_setuid_flat"])
        self.assertTrue(evidence["wps_hit_no_seccomp_substring"])
        self.assertTrue(evidence["wps_hit_role_unknown"])

    def test_role_tokens_only(self):
        for token, expected in [(b"renderer", "renderer"), (b"zygote", "zygote"),
                                (b"gpu-process", "gpu"), (b"utility", "utility"), (PRIVATE, "other")]:
            for separator in (b" ", b"\0"):
                raw = b"program" + separator + b"--type=" + token + b"\0--no-sandbox\0"
                result = guest.wps_hit_arguments(raw, True)
                self.assertTrue(result["wps_hit_role_" + expected])
                self.assertEqual(result["wps_hit_flat_role"], separator == b" ")
                self.assertNotIn(PRIVATE.decode(), json.dumps(result))
        args = b"X\0--label=--type=renderer\0--no-sandbox"
        self.assertTrue(guest.wps_hit_arguments(args, False)["wps_hit_role_unknown"])
        self.assertTrue(guest.wps_hit_arguments(args, True)["wps_hit_role_main_candidate"])

    def test_status_only_numeric_modes_and_boolean_nnp(self):
        for mode in (0, 1, 2):
            for nnp in (0, 1):
                raw = STATUS + ("Seccomp: %d\nNoNewPrivs: %d\n" % (mode, nnp)).encode()
                path = Mock()
                path.open.return_value = io.BytesIO(raw)
                with patch.object(guest.os, "getuid", return_value=1001):
                    result = guest.wps_hit_status(path)
                self.assertEqual(result, dict(wps_hit_status_readable=True, wps_hit_seccomp_mode=mode,
                                              wps_hit_nnp=bool(nnp)))
                self.assertIs(result["wps_hit_nnp"], bool(nnp))

    def test_unreadable_foreign_zombie_and_unknown_are_not_negative_proof(self):
        for raw in (b"", STATUS.replace(b"1001", b"1002", 1), STATUS.replace(b"S (", b"Z ("),
                    STATUS + b"Seccomp: 123456\nNoNewPrivs: SECRET\n", STATUS + b"x"*65536,
                    FileNotFoundError("private"), PermissionError("private")):
            path = Mock()
            if isinstance(raw, bytes):
                path.open.return_value = io.BytesIO(raw)
            else:
                path.open.side_effect = raw
            with patch.object(guest.os, "getuid", return_value=1001):
                result = guest.wps_hit_status(path)
            self.assertEqual(set(result), {"wps_hit_status_readable"})

    def reject(self, app="wps", previous=False, failure=None):
        private = "/opt/PRIVATE_UNREVIEWED_TEXT/wps"
        process = {98765: private, 98766: private}
        checks = Mock(side_effect=[{}, {98765: private}, process] if previous else [{}, process])
        sample = Mock(return_value=("98765", "98767", (600, 400)))
        run = Mock(return_value=private)
        info = SimpleNamespace(launch=Mock(return_value=True))
        data = {}
        raw = PRIVATE + b"\0--type=renderer\0--no-sandbox\0"
        statuses = Mock(side_effect=failure, return_value=dict(wps_hit_status_readable=False))
        with patch.multiple(base, create=True, diagnostics=diagnostics,
                            check={"run": run, "vendor_processes": checks},
                            owner={"focused_agent": lambda: False}, driver={"window": sample}, data=data), \
                patch.object(guest, "entry", return_value=info), \
                patch.object(guest, "staging", side_effect=lambda data: data.update(staging_clean=True)), \
                patch.object(guest, "wps_hit_status", statuses), patch.object(base, "finish") as finish, \
                patch.object(guest.time, "sleep"), patch.object(Path, "read_bytes", autospec=True,
                    side_effect=[b"ok", raw] if previous else [raw]) as reader:
            with self.assertRaisesRegex(RuntimeError, "^sandbox-disabled$") as caught:
                guest.launch(data, dict(app=app, package="fixture"))
            base.failed(caught.exception)
            finish.assert_called_once_with("sandbox-disabled")
        self.assertEqual(reader.call_count, 1 + int(previous))
        self.assertEqual(sample.call_count, int(previous))  # never poll once the gate has fired
        run.assert_called_once_with("dpkg-query", "-L", "fixture")
        if app == "wps":
            statuses.assert_called_once_with(Path("/proc/98765/status"))
        else:
            statuses.assert_not_called()
        self.assertTrue(data["sandbox_disabled"])
        self.assertNotIn("exited_after_close", data)
        self.assertNotIn("window_stable", data)
        encoded = json.dumps(data)
        for value in (PRIVATE.decode(), "98765", "98766", "98767", "/opt/", "--no-sandbox"):
            self.assertNotIn(value, encoded)
        return runner["lab"].checked(dict(data, outcome="sandbox-disabled"))

    def test_first_hit_rejects_even_when_observer_fails(self):
        self.assertTrue(self.reject(failure=ValueError("private"))["wps_hit_incomplete"])
        self.assertTrue(self.reject(failure=FileNotFoundError("private"))["wps_hit_incomplete"])
        self.assertFalse(self.reject()["wps_hit_prior_window"])
        self.assertTrue(self.reject(previous=True)["wps_hit_prior_window"])
        self.assertFalse(any(k.startswith("wps_hit_") for k in self.reject(app="feishu")))

    def test_guest_serialization_and_host_boundary(self):
        # Conservative envelope: even flags never emitted together are present.
        data = dict.fromkeys(base.FLAGS, False)
        data.update(dict.fromkeys(base.COUNTS, 100000))
        data.update(wps_hit_seccomp_mode=2, sandbox_disabled=True, mentioned_libraries=list(base.LIBS))
        stream = io.StringIO()
        destination = Mock()
        destination.open.return_value.__enter__ = lambda _: stream
        destination.open.return_value.__exit__ = lambda *_: False
        with patch.multiple(base, create=True, data=data, phase="old", result=lambda _: destination), \
                patch.object(base, "mark") as mark, patch.object(base.time, "sleep"), \
                patch.object(base.os, "fsync"), patch.object(base.os, "_exit") as stop, \
                patch.object(stream, "fileno", return_value=12):
            base.failed(RuntimeError("sandbox-disabled"))
            stop.assert_called_once_with(1)
            mark.assert_called_once_with("sandbox-disabled")
        payload = stream.getvalue().encode()
        self.assertLess(len(payload), 8192)
        checked = runner["lab"].checked(json.loads(payload))
        self.assertEqual(checked["outcome"], "sandbox-disabled")
        for bad in (dict(wps_hit_argv="private"), dict(wps_hit_role_renderer=1),
                    dict(wps_hit_nnp="1"), dict(wps_hit_seccomp_mode=False)):
            with self.assertRaises(RuntimeError):
                runner["lab"].checked(dict(checked, **bad))
