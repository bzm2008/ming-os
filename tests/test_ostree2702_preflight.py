"""Host contracts; real mount/space checks run through the synthetic Linux KVM."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools/qa/ostree2701"), str(ROOT / "desktop/updated")]
from ostree_deploy import Refused
from preflight import Need, Space, Volume, account, inspect_dir

A = Volume(8, 1, 101)
B = Volume(8, 2, 102)
B_BIND = Volume(8, 2, 103)
BOOT = Volume(8, 3, 104)
HOME = Volume(8, 4, 105)
NEEDS = {"repo": Need(18, 7, 7, 2), "deploy": Need(20, 6, 4, 1), "boot": Need(7, 2, 3, 1)}


def plan(boots_on, *, repo_free=50, boot_free=20, boot_ok=True, repo_inodes=20, expected_boot=None):
    observed = {"repo": Space(B, repo_free, repo_inodes, True),
                "deploy": Space(B, 55, 25, True),
                "boot": Space(boots_on, boot_free, 22, boot_ok)}
    pins = {"repo": B, "deploy": B, "boot": expected_boot or boots_on}
    return account(A, B, pins, NEEDS, observed, protected=(HOME,))


class PreflightAccounting(unittest.TestCase):
    def test_sums_work_and_keeps_largest_reserve_on_one_device(self):
        group, = plan(B, repo_free=52, boot_free=52)
        self.assertEqual(group, {"device": [8, 2], "roles": ["boot", "deploy", "repo"],
                                 "required_bytes": 52, "required_inodes": 17,
                                 "available_bytes": 52, "available_inodes": 20})
        with self.assertRaisesRegex(Refused, "blocks"):
            plan(B, repo_free=51, boot_free=52)

    def test_bind_mount_ids_do_not_create_new_capacity(self):
        with self.assertRaisesRegex(Refused, "blocks"):
            plan(B_BIND, repo_free=49, boot_free=57)

    def test_separate_boot_does_not_borrow_inactive_space(self):
        groups = plan(BOOT, boot_free=10)
        self.assertEqual([(r["device"], r["required_bytes"], r["required_inodes"]) for r in groups],
                         [([8, 2], 45, 15), ([8, 3], 10, 3)])
        with self.assertRaisesRegex(Refused, "blocks"):
            plan(BOOT, repo_free=152, boot_free=9)

    def test_rejects_mount_drift_active_or_home_and_readonly(self):
        for kwargs in (dict(boots_on=B_BIND, expected_boot=B), dict(boots_on=A),
                       dict(boots_on=HOME), dict(boots_on=BOOT, boot_ok=False)):
            with self.subTest(kwargs=kwargs), self.assertRaises(Refused):
                plan(**kwargs)

    def test_rejects_inode_exhaustion_even_with_free_blocks(self):
        with self.assertRaisesRegex(Refused, "inodes"):
            plan(BOOT, repo_free=100, repo_inodes=14)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux /proc fdinfo")
    def test_probe_rejects_symlink_and_reads_dir_fd_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            link = folder / "link"
            link.symlink_to(folder)
            with self.assertRaises(Refused):
                inspect_dir(link)
            got = inspect_dir(folder)
            self.assertGreater(got.volume.mount_id, 0)
            self.assertGreater(got.available_inodes, 0)
            self.assertTrue(got.writable)


if __name__ == "__main__":
    unittest.main()
