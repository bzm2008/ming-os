import pathlib
import sys
import unittest
from unittest import mock

BASE = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "tools/qa/ostree2701"), str(BASE / "desktop/updated")]

from bootfault import DeployObserver
from bootfault_run import attach, read_events, valid_a
from ostree_deploy import Refused


class BootFaultContracts(unittest.TestCase):
    def test_reject_bad_guest_and_dispatch_paths(self):
        with mock.patch("bootfault.require_maintenance_guest", side_effect=Refused("wrong guest")) as guard:
            with self.assertRaisesRegex(Refused, "wrong guest"):
                __import__("bootfault").scope()
            guard.assert_called_once()
        worker = object.__new__(DeployObserver)
        with self.assertRaises(Refused):
            worker.admin("set-default", "0")
        with self.assertRaises(Refused):
            worker.admin("deploy", "--retain")

    def test_preserves_payload_when_blspointer_rotates_only(self):
        baseline = dict(files={"a": 6}, linux="x", initrd="y", oobe="z", etc="t", grub=["q"], loader="loader.0")
        self.assertTrue(valid_a(baseline, dict(baseline, loader="loader.1")))
        for name in ("files", "linux", "initrd", "oobe", "etc", "grub"):
            self.assertFalse(valid_a(baseline, dict(baseline, **{name: "changed"})))

    def test_reject_repeated_guest_receipt(self):
        line = 'MING_EVENT {"kind":"x"}'
        self.assertEqual(read_events([line]), {"x": {"kind": "x"}})
        with self.assertRaises(Refused):
            read_events([line, line])

    def test_pin_workflow_and_no_privileged_runner_disks(self):
        wf = (BASE / ".github/workflows/ming-2702-ostree-bootfault.yml").read_text()
        self.assertIn("branches: [dot/2702-ostree-bootfault-20270101]", wf)
        self.assertIn("unshare --net -- setpriv --reuid", wf)
        self.assertIn("permissions:\n  contents: read", wf)
        for forbidden in ("--privileged", "secrets.", "actions: write", "--device /", "id-token: write"):
            self.assertNotIn(forbidden, wf)
        with self.assertRaises(Refused):
            attach([], "boot", pathlib.Path("/dev/null"), "raw")


if __name__ == "__main__":
    unittest.main()
