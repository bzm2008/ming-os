"""No QA user, disk, VM, X server, real credential or host account access."""
import json
from pathlib import Path
import sys
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SHA = "a"*40
DIGEST = "e"*64
PIN = "52128275466 "+SHA+" "+DIGEST+" 1859125248"
BUILD = dict(source_commit=SHA, iso_sha256=DIGEST, iso_size=1859125248, version="27.0.0",
             architecture="amd64", profile="release-candidate", release_eligible=True,
             build_id="2700-release-aaaaaaaaaaaa-20261227T151659Z")


class Authlab(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.object(sys, "path", [str(ROOT/"tools/vm27")] + sys.path):
            import authlab_probe
            cls.api = authlab_probe

    def test_identity(self):
        report = self.api.candidate(PIN+"\n", BUILD, SHA)
        self.assertFalse(report["passed"])
        self.assertFalse(report["polkit_tested"])
        self.assertFalse(report["standard_lightdm_tested"])
        self.assertEqual(report["disk_gib"], 48)
        for field, bad in (("source_commit", "b"*40), ("iso_size", 1859125249), ("iso_size", True),
                           ("architecture", "arm64"), ("profile", "release"), ("release_eligible", 0),
                           ("iso_sha256", "0"*64), ("version", "27.0.0-rc.1"), ("build_id", "other")):
            with self.assertRaises(RuntimeError):
                self.api.candidate(PIN, dict(BUILD, **{field: bad}), SHA)
        for invalid in (PIN.rsplit(" ", 1)[0], PIN+" x", PIN+"\r\n", PIN+"\n\n", PIN+"\n"+PIN,
                        PIN.replace(" ", "  "), PIN.replace("1859125248", "01859125248")):
            with self.assertRaises(RuntimeError):
                self.api.candidate(invalid, BUILD, SHA)

    def test_no_runtime_access_on_guard_failure(self):
        with mock.patch.object(self.api.owner, "ci_only", return_value=False):
            with self.assertRaises(RuntimeError):
                self.api.main(None)
            with self.assertRaises(RuntimeError):
                self.api.prepare(None)
        with mock.patch.object(self.api.guest, "identity", side_effect=RuntimeError()), \
                mock.patch.object(self.api.guest, "command") as command:
            with self.assertRaises(RuntimeError):
                self.api.guest.provision(None)
            command.assert_not_called()

    def test_private_mounts(self):
        check = self.api.guest.safe_mounts
        private = ["50 32 0:30 / "+p+" rw - tmpfs tmpfs rw" for p in ("/etc", "/home", "/run", "/tmp", "/var")]
        binds = ["51 32 0:33 / "+p+" ro - ext4 /dev/vda2 ro"
                 for p in ("/etc/pam.d", "/etc/security", "/etc/login.defs")]
        check(private+binds)
        for unsafe in (private[1:]+binds, private+binds[1:], private+binds+private,
                       [p.replace("tmpfs", "ext4") for p in private]+binds,
                       private+[p.replace(" ro ", " rw ") for p in binds],
                       private+binds+["52 50 0:1 / /etc/shadow rw - ext4 /dev/vda2 rw"],
                       private+binds+["52 50 0:1 / /home/mingtester ro - ext4 /dev/vda4 ro"]):
            with self.assertRaises((RuntimeError, ValueError, KeyError)):
                check(unsafe)

    def test_no_arbitrary_serial_evidence(self):
        trace = b"unrelated output\nMING_AUTHLAB:private;MING_AUTHLAB:standard;"
        events = self.api.consume(trace, [])
        self.assertEqual(events, ["private", "standard"])
        for bad in (b"other", b"complete", b"failed", b"private", b"standard"):
            with self.assertRaises(RuntimeError):
                self.api.consume(trace+b"MING_AUTHLAB:"+bad+b";", events)
        with self.assertRaises(RuntimeError):
            self.api.consume(b"", events)
        self.assertNotIn("unrelated", json.dumps(events))

    def test_only_allowlisted_details_survive_failure(self):
        trace = (b"MING_AUTHSTEP:skip/loader;MING_AUTHSTEP:skip/display;MING_AUTHSTEP:skip/error-content;"
                 b"MING_AUTHSTEP:other/identity;MING_AUTHLAB:failed;")
        self.assertEqual(self.api.diagnostics(trace), {"skip": ["loader", "display"]})
        with self.assertRaises(RuntimeError):
            self.api.consume(trace, [])
        with mock.patch.object(self.api.guest, "detail") as detail:
            allowed = self.api.guest.checks("skip", b"unknown\nAUTHSTEP:private-content\nAUTHSTEP:gtk\n")
            self.assertEqual(allowed, "gtk")
            detail.assert_called_once_with("skip", "gtk")
        self.assertEqual(self.api.guest.wrapper_hint(b"dbus-run-session: details"), "bus-failed")
        self.assertEqual(self.api.guest.wrapper_hint(b"unrecognized"), "wrapper")

    def test_unit_and_scope(self):
        unit = self.api.unit(BUILD["build_id"]).decode()
        for value in ("Before=display-manager.service", "PrivateNetwork=yes", "ProtectSystem=strict",
                      "BindReadOnlyPaths=/etc/pam.d", "PrivateMounts=yes", "TemporaryFileSystem=/etc:",
                      "StandardError=null", "TimeoutStartSec="):
            self.assertIn(value, unit)
        for value in ("PKEXEC_UID", "/etc/shadow", "/etc/passwd", "polkit", "autologin"):
            self.assertNotIn(value, unit)
        with self.assertRaises(RuntimeError):
            self.api.unit(BUILD["build_id"]+"\nExecStart=anything")
        workflow = (ROOT/".github/workflows/ming-27-authlab.yml").read_text()
        self.assertIn("paths: ['tools/vm27/authlab-candidate', 'tools/vm27/authlab-checkpoint']", workflow)
        self.assertIn("unshare --net", workflow)
        self.assertEqual(workflow.split("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02")[1].count("path:"), 1)
        self.assertIn("path: ${{ runner.temp }}/authlab-report.json", workflow)
