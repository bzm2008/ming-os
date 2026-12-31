"""No disk tools run on a developer workstation."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/ostree2701/installed"
spec = importlib.util.spec_from_file_location("tree_installed_contract", QA / "contract.py")
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)
IDS = dict(zip(("A", "B", "home", "boot"), (f"{n:08x}-abcd-abcd-abcd-0123456789ff" for n in range(4))))
PAIR = "e" * 64
BLS = f"""title Ming
version 1
linux /ostree/ming-{PAIR}/vmlinuz-6.12.0-amd64
initrd /ostree/ming-{PAIR}/initramfs-6.12.0-amd64.img
options root=UUID={IDS['B']} rw quiet ostree=/ostree/boot.1/ming/{PAIR}/0
"""


class InstalledTreeContracts(unittest.TestCase):
    def test_only_one_shot_or_original_default(self):
        cfg = lab.menu(IDS, BLS)
        self.assertIn("set default=old", cfg)
        self.assertLess(cfg.index("save_env"), cfg.index("linux "))
        self.assertEqual(cfg.count("load_env"), 2)
        self.assertEqual(cfg.count("ming.reject=1"), 1)
        self.assertEqual(cfg.count("ming.reject=0"), 1)
        self.assertIn("linux /ming-slots/A/vmlinuz root=UUID=" + IDS["A"], cfg)
        self.assertNotIn(IDS["home"], cfg)

    def test_root_and_boot_paths_cannot_be_substituted(self):
        for bad in (BLS.replace(IDS["B"], IDS["A"]), BLS.replace(PAIR, "a" * 64, 1),
                    BLS.replace("quiet", "quiet init=/bin/sh"), BLS.replace("vmlinuz-", "../vmlinuz-"),
                    BLS + "options root=/dev/vda2\n", BLS.replace("initramfs-", "initramfs-${evil}")):
            with self.assertRaises(ValueError):
                lab.menu(IDS, bad)

    def test_only_fresh_unique_volumes(self):
        layout = dict(schema=1, layout="ming-ab-v1", slots={k: dict(uuid=IDS[k]) for k in ("A", "B")},
                      boot=dict(uuid=IDS["boot"]), home=dict(uuid=IDS["home"]))
        self.assertEqual(lab.volumes(layout), IDS)
        layout["slots"]["B"]["uuid"] = IDS["home"]
        with self.assertRaises(ValueError):
            lab.volumes(layout)

    def test_deployment_defaults_are_separate_from_migrated_local_state(self):
        script = (QA / "deploy.py").read_text()
        self.assertIn('"--tree=dir=/compose", "--tree=dir=/vendor-defaults"', script)
        self.assertIn('defaults / "usr/etc/os-release"', script)
        self.assertIn('not (TREE / "etc").exists()', script)
        self.assertNotIn('TREE / "etc/os-release"', script)
        self.assertIn('"/original/etc/.", deploy / "etc"', script)
        self.assertLess(script.index('admin("deploy"'), script.index('    configure(deploy, ids)'))

    def test_exact_isolation(self):
        workflow = (ROOT / ".github/workflows/ming-2701-ostree-installed.yml").read_text()
        self.assertIn("paths: ['tools/qa/ostree2701/installed-request']", workflow)
        self.assertIn("sudo unshare --net", workflow)
        self.assertIn("ming27-release-$commit", workflow)
        self.assertNotIn("workflow_dispatch", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("--privileged", workflow)
        deploy = (QA / "deploy.py").read_text()
        self.assertIn('require(set(os.listdir(B)) <= {"lost+found"}', deploy)
        self.assertEqual(deploy.count('"ro,noload"'), 2)
        self.assertNotIn("mkfs", deploy)
        self.assertIn("NO_PUBKEY", deploy)
        observer = (QA / "observe.py").read_text()
        self.assertIn("preservation_pin.media", observer)
        self.assertIn("continuity_checks.first_run_proof", observer)
        self.assertIn("preservation_checks.account_guard", observer)
        self.assertIn("owner_probe.login", observer)
        self.assertIn('vm.boot(stage)', observer)


if __name__ == "__main__":
    unittest.main()
