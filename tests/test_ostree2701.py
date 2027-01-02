"""Host-safe contracts only. Native deployment is exercised by the isolated KVM workflow."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/ostree2701"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: module}):
        spec.loader.exec_module(module)
    return module


tree = load("ostree_deploy", ROOT / "desktop/updated/ostree_deploy.py")
with patch.dict(sys.modules, {"ostree_deploy": tree}):
    observer = load("ostree_observer", QA / "run.py")


A = tree.Release("a" * 64, "", 1)
B = tree.Release("b" * 64, A.checksum, 2)
BOOT = "c" * 64
LINK = f"/ostree/boot.0/ming/{BOOT}/0"
BLS = f"""title Ming QA
version 2
linux /ostree/ming-{BOOT}/vmlinuz-6.12-amd64
initrd /ostree/ming-{BOOT}/initramfs-6.12-amd64.img
options {' '.join(tree.KARGS)} ostree={LINK}
"""


class Contracts(unittest.TestCase):
    def test_host_root_not_supported(self):
        for path in ("/", "/home", "/target/../target", ".", "/var/tmp"):
            with self.assertRaises(tree.Refused):
                tree.OfflineSysroot(path)

    def test_chain(self):
        A.validate(None)
        B.validate(A)
        for invalid in (A, tree.Release(B.checksum, "c" * 64, 2), tree.Release("zz", A.checksum, 2),
                        tree.Release(A.checksum, A.checksum, 2), tree.Release(B.checksum, A.checksum, 3)):
            with self.assertRaises(tree.Refused):
                invalid.validate(A)
        with self.assertRaises(tree.Refused):
            B.validate(None)

    def test_load_bls(self):
        self.assertEqual(tree.parse_bls(BLS)["link"], LINK)
        self.assertEqual(tree.parse_bls(BLS.replace(" /ostree/", " /boot/ostree/"))["priority"], 2)

    def test_ostree_2025_fallback_paths_are_exact_and_paired(self):
        stem = f"/ostree/deploy/ming/deploy/{A.checksum}.0/usr/lib/ostree-boot/aboot"
        pair = f"aboot {stem}.img\nabootcfg {stem}.cfg\n"
        self.assertEqual(tree.parse_bls(BLS + pair)["aboot_deployment"], A.checksum + ".0")
        for invalid in (pair.splitlines()[0], pair.replace(A.checksum, B.checksum, 1),
                        pair.replace("ming/deploy", "other/deploy"), pair.replace(".cfg", ".img"),
                        pair.replace("/usr/lib", "/usr/../lib"), pair + pair):
            with self.assertRaises(tree.Refused):
                tree.parse_bls(BLS + invalid)

    def test_reject_extra_arguments_paths_or_boot_keys(self):
        for text in (BLS + "options init=/bin/sh\n", BLS + "extra danger\n", BLS.replace("quiet", "rw"),
                     BLS.replace("quiet", "init=/bin/sh"), BLS.replace("quiet", "ostree=" + LINK),
                     BLS.replace("boot.0", "boot.2"), BLS.replace("initramfs-", "../initramfs-"),
                     BLS.replace(BOOT, "0" * 64, 1), BLS.replace("root=/dev/vda", "root=/dev/vdb")):
            with self.assertRaises(tree.Refused):
                tree.parse_bls(text)

    def test_boot_must_read_the_second_document_and_changed_state(self):
        first = ["MING_PREPARE_OK", "MING_MOUNT rollback 1 " + A.checksum, "MING_HEALTHY rollback"]
        files = {"before.txt": "owner-before", "after.txt": "owner-after", "state.json": '{"dock":"unified"}'}
        rows = ["MING_FILE rollback " + observer.content(value) + "  " + path for path, value in files.items()]
        self.assertEqual(len(observer.verify_boot(first + rows, "rollback", A)), 3)
        for broken in (first + rows[:1], first + rows[:-1], first[1:] + rows,
                       first + rows + ["MING_UNHEALTHY rollback"]):
            with self.assertRaises(tree.Refused):
                observer.verify_boot(broken, "rollback", A)

    def test_shared_object_retransmission_and_full_pull_are_not_incremental(self):
        old = dict(object_paths=["a", "b"])
        fresh = dict(object_paths=["a", "b", "c"], body_bytes=1000)
        base = dict(repo_bytes=1000, sysroot_bytes=2000)
        new = dict(repo_bytes=1100, sysroot_bytes=2120)
        report = observer.compare(old, dict(object_paths=["c"], body_bytes=100), fresh, base, new)
        self.assertEqual((report["saved_body_bytes"], report["repo_growth_bytes"]), (900, 100))
        for bad in (fresh, dict(object_paths=["a"], body_bytes=100)):
            with self.assertRaises(tree.Refused):
                observer.compare(old, bad, fresh, base, new)

    def test_ci_boundary(self):
        workflow = (ROOT / ".github/workflows/ming-2701-ostree.yml").read_text()
        self.assertIn("paths: ['tools/qa/ostree2701/request']", workflow)
        self.assertIn("branches: [codex/ming-os-27-0-1]", workflow)
        self.assertIn("unshare --net", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertNotIn("workflow_dispatch", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("--privileged", workflow)
        self.assertIn('"-nic", "none"', (QA / "run.py").read_text())
        self.assertIn('("127.0.0.1", PORT)', (QA / "controller.py").read_text())
        self.assertNotIn("ostree_deploy", (ROOT / "desktop/updated/meson.build").read_text())


if __name__ == "__main__":
    unittest.main()
