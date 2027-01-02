"""No QEMU, credentials, real block devices or network required."""
import hashlib
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/ostree2701"
NEW = QA / "upgrade"
IDS = dict(zip(("A", "B", "home", "boot"), (f"{n:08x}-abcd-abcd-abcd-0123456789ff" for n in range(4))))
PAIR = "e" * 64
BLS = f"""title Ming
version 1
linux /ostree/ming-{PAIR}/vmlinuz-6.12.0-amd64
initrd /ostree/ming-{PAIR}/initramfs-6.12.0-amd64.img
options root=UUID={IDS['B']} rw quiet ostree=/ostree/boot.1/ming/{PAIR}/0
"""


def load(path):
    spec = importlib.util.spec_from_file_location("qa_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lab = load(NEW / "identity.py")
contract = load(QA / "installed/contract.py")


class UpgradeContracts(unittest.TestCase):
    def setUp(self):
        self.modules = patch.dict(sys.modules, {"contract": contract, "identity": lab})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_pins_cannot_be_overridden(self):
        for side, pin in (("old", contract.PIN), ("new", lab.PATCH)):
            result = subprocess.check_output([sys.executable, "-B", NEW / "identity.py", side], universal_newlines=True)
            self.assertEqual(result.strip(), " ".join(map(str, pin)))
        self.assertEqual(lab.PATCH[0], "52952548523")
        self.assertEqual(lab.PATCH[2], "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a")
        self.assertIn(lab.PATCH[1][:12], lab.BUILD)
        self.assertNotEqual(lab.PATCH, contract.PIN)
        for tool, expected in (("ming-slot-users", lab.ACCOUNT), ("ming-state-compat", lab.COMPAT)):
            script = ROOT / "assets" / (tool + ".py")
            if script.exists():  # Sparse worktrees may omit assets.
                self.assertEqual(hashlib.sha256(script.read_bytes()).hexdigest(), expected)

    def test_one_shot_is_consumed_on_b_only(self):
        text = lab.menu(IDS, BLS)
        self.assertEqual(text.count("menuentry "), 1)
        self.assertEqual(text.count("load_env -f ($qa_root)/boot/grub/grubenv qa_next"), 2)
        self.assertLess(text.index("save_env"), text.index("MING_TREE_CONSUMED"))
        self.assertLess(text.index("MING_TREE_CONSUMED"), text.index("set default="))
        self.assertEqual(text.count("set default="), 1)
        self.assertIn("root=UUID=" + IDS["B"], text)
        for name in ("home", "boot", "A"):
            self.assertNotIn(IDS[name], text)
        for bad in ("saved_entry", "set default=0", "halt", "reboot", "grub.cfg"):
            self.assertNotIn(bad, text)
        self.assertIn('if [ -n "$qa_choice" ]; then', text)

    def test_no_other_tree_or_kernel_inputs(self):
        for value in (BLS.replace("quiet", "quiet init=/bin/sh"), BLS.replace("rw", "ro"),
                      BLS.replace(IDS["B"], IDS["A"]), BLS.replace(PAIR, "0" * 64, 1),
                      BLS.replace("amd64", "amd64;halt"), BLS + "linux /another\n"):
            with self.assertRaises(ValueError):
                lab.menu(IDS, value)
        with self.assertRaises(ValueError):
            lab.menu(dict(IDS, B=IDS["A"]), BLS.replace(IDS["B"], IDS["A"]))

    def test_real_app_sequence_and_offline_workflow(self):
        steps = load(NEW / "session.py").STEPS
        self.assertEqual("".join(k for _, k, _ in steps), "AABABA")
        self.assertEqual([action for _, _, action in steps],
                         ["seed", "recovered", "upgraded", "returned", "persisted", "returned"])
        wf = (ROOT / ".github/workflows/ming-2701-ostree-upgrade.yml").read_text()
        self.assertIn("paths: ['tools/qa/ostree2701/upgrade-request']", wf)
        self.assertIn("sudo unshare --net -- env -i", wf)
        self.assertIn("github.repository == 'bzm2008/ming-os'", wf)
        self.assertEqual(wf.count("github.token"), 1)
        for bad in ("secrets.", "workflow_dispatch", "--privileged", "actions: write", "contents: write"):
            self.assertNotIn(bad, wf)
        self.assertEqual(len(re.findall(r"\$\{\{ runner.temp \}\}/native-evidence/", wf)), 2)

    def test_source_and_live_program_checks(self):
        guest = (NEW / "upgrade.py").read_text()
        self.assertIn('run("blockdev", "--getro", "/dev/vdc") == "1"', guest)
        self.assertIn('"/patch/var/."', guest)
        self.assertIn('"/patch/etc/."', guest)
        self.assertNotIn('"/original/etc/."', guest)
        self.assertNotIn('"/original/var/."', guest)
        self.assertLess(guest.index('migration["preflight"]'), guest.index('admin("deploy"'))
        self.assertIn('migration["install_accounts"]', guest)
        self.assertIn('old_objects', guest)
        for path in (*NEW.glob("*.py"), NEW / "control-init"):
            self.assertNotRegex(path.read_text(), r"\b(?:mkfs|dd)\b")
        body = (QA / "installed/check-boot").read_text()
        for script in re.findall(r"<<'PYTHON'\n(.*?)\nPYTHON", body, re.S):
            compile(script, "systemd-check", "exec")
        self.assertIn('os.uname().release', body)
        self.assertIn('["dpkg", "--audit"]', body)
        self.assertIn('["dpkg-query", "-W"]', body)
        self.assertIn('QA_PATCH_INVENTORY', body)


if __name__ == "__main__":
    unittest.main()
