"""Host contracts for guest-side menu generation and cold boot observation."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from test_ostree2701 import A, B, BLS, LINK, QA, ROOT, load, observer, tree

with patch.dict(sys.modules, {"ostree_deploy": tree, "run": observer}):
    monitor = load("ostree_grub_run", QA / "grub_run.py")
    with patch.dict(sys.modules, {"controller": load("ostree_controller", QA / "controller.py")}):
        grub = load("ostree_grub_controller", QA / "grub_controller.py")


class GrubContracts(unittest.TestCase):
    def test_firmware_has_no_host_choice(self):
        args = monitor.boot_command(Path("/qa"))
        for forbidden in ("-kernel", "-append", "-initrd", "-qmp", "-no-reboot"):
            self.assertNotIn(forbidden, args)
        iso = (QA / "grub-iso.cfg").read_text()
        self.assertIn("configfile (hd0)/boot/grub/ming.cfg", iso)
        self.assertNotIn("ostree=", iso)
        self.assertNotIn("ming.phase", iso)

    def test_paths_must_be_bls_bound(self):
        second = LINK[:-1] + "1"
        entries = [dict(link=LINK, checksum=A.checksum, priority=2),
                   dict(link=second, checksum=B.checksum, priority=1)]
        labels = {LINK: BLS, second: BLS.replace(LINK, second).replace("version 2", "version 1")}
        menu = grub.config(grub.selections(entries, labels))
        self.assertIn("set default=ming-" + A.checksum, menu)
        self.assertLess(menu.index("save_env"), menu.index("set default=ming-" + B.checksum))
        self.assertEqual(menu.count("load_env"), 2)
        self.assertEqual(menu.count("ming.phase=grub"), 2)
        self.assertIn("ostree=" + second, menu)
        self.assertNotIn("failed", menu)
        for altered in (BLS.replace("vmlinuz-", "vmlinuz-$(evil)"), BLS.replace("quiet", "init=/bad"),
                        BLS.replace("version 2", "version 1"), BLS.replace(LINK, second)):
            with self.assertRaises(tree.Refused):
                grub.selections(entries, {**labels, LINK: altered})

    def test_reset_requires_exact_pair_with_consumed_one_shot(self):
        failed = ("MING_GRUB_ISO\nMING_GRUB_CONSUMED\nMING_GRUB_PICK once " + B.checksum[:12] +
                  "\nMING_PREPARE_OK\nMING_MOUNT failed 2 " + B.checksum + "\nMING_UNHEALTHY failed\n")
        fallback = ("MING_GRUB_ISO\nMING_GRUB_PICK default " + A.checksum[:12] +
                    "\nMING_PREPARE_OK\nMING_MOUNT fallback 1 " + A.checksum + "\nMING_HEALTHY fallback\n")
        for path, data in (("before.txt", "owner-before"), ("state.json", '{"dock":"three"}')):
            fallback += f"MING_FILE fallback {observer.content(data)}  {path}\n"
        expected = [("failed", B, "once"), ("fallback", A, "default")]
        self.assertEqual(len(monitor.observe(failed + fallback, expected)), 2)
        for text in (failed, fallback, fallback + failed, failed.replace("CONSUMED", "ignored") + fallback,
                     failed + fallback.replace("default", "once"), failed + failed, failed + fallback * 2):
            with self.assertRaises(tree.Refused):
                monitor.observe(text, expected)

    def test_workflow_is_independent(self):
        workflow = (ROOT / ".github/workflows/ming-2701-ostree-grub.yml").read_text()
        self.assertIn("paths: ['tools/qa/ostree2701/grub-request']", workflow)
        self.assertIn("MING_TREE_BOOT=grub", workflow)
        self.assertNotIn("workflow_dispatch", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("--privileged", workflow)


if __name__ == "__main__":
    unittest.main()
