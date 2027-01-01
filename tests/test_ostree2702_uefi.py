import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools/qa/ostree2701/upgrade")]
import secure


class EnrolledAcceptanceContracts(unittest.TestCase):
    def test_do_not_accept_disabled_firmware_or_fake_flags(self):
        good = dict(SecureBoot=1, SetupMode=0, lockdown="none [integrity] confidentiality")
        self.assertTrue(secure.session(good))
        for row in (None, dict(good, SecureBoot=0), dict(good, SecureBoot=True),
                    dict(good, SetupMode=1), dict(good, lockdown="[none] integrity confidentiality"),
                    dict(good, surprise=1)):
            self.assertFalse(secure.session(row))

    def test_job_is_pinned_to_independent_branch_and_readonly_token(self):
        wf = (ROOT / ".github/workflows/ming-2702-ostree-uefi.yml").read_text()
        self.assertIn(secure.BRANCH, wf)
        self.assertIn("MING_TREE_UEFI_SECURE=1", wf)
        self.assertIn("ovmf python3-virt-firmware", wf)
        self.assertIn("sudo unshare --net", wf)
        self.assertIn("actions: read\n  contents: read", wf)
        self.assertNotIn("--privileged", wf)
        self.assertNotIn("secrets.", wf)


if __name__ == "__main__":
    unittest.main()
