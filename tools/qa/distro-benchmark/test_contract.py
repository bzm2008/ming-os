import hashlib
import importlib.util
from pathlib import Path
import re
import unittest


HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run = load("run")
guest = load("guest")


class Contract(unittest.TestCase):
    def test_pins_all_media_and_hardware(self):
        self.assertEqual(set(run.CFG["media"]), {"ming", "mint", "lubuntu", "ubuntu", "deepin"})
        self.assertEqual(run.CFG["configuration"], {"vcpus": 2, "memory_mib": [2048,4096], "system_disk_gib": 48, "firmware": "uefi", "display": [1280,800], "nic": "none"})
        for key, row in run.CFG["media"].items():
            self.assertRegex(row["sha256"], r"^[a-f0-9]{64}$")
            self.assertGreater(row["size"], 10**9)
            self.assertRegex(row["file"], r"^[a-zA-Z0-9._-]+\.iso$")
            if key not in ("ming","deepin"):
                self.assertRegex(row["fingerprint"], r"^[A-F0-9]{40}$")
        self.assertIsNone(run.CFG["media"]["deepin"]["fingerprint"])

    def test_no_install_or_unverified_terminal(self):
        self.assertIsNone(run.try_button([("Try or Install Ubuntu",20,20)]))
        self.assertIsNone(run.try_button([("Install Ubuntu",20,20)]))
        self.assertEqual(run.try_button([("Try Ubuntu",20,20)]),(20,20))
        self.assertTrue(run.terminal_visible("ubuntu@ubuntu:~$"))
        self.assertFalse(run.terminal_visible("Install Ubuntu\nTry Ubuntu"))
        self.assertTrue(all(c.isascii() and (c.isalnum() or c in run.SYMBOL) for c in run.PREPARE+run.LAUNCH))
        self.assertIn("BENCHDATA",run.PREPARE)
        self.assertIn("mount -o ro",run.PREPARE)
        self.assertIn("sha256sum -c bench.sha256",run.PREPARE)

    def test_workflow_branch_and_hosted_isolation(self):
        root=HERE.parents[2]
        source=(root/".github/workflows/ming-27-distro-benchmark.yml").read_text()
        self.assertIn("branches: [dot/ming27-distro-benchmark]",source)
        self.assertIn("paths: ['tools/qa/distro-benchmark/request.json']",source)
        self.assertNotIn("matrix:",source)
        self.assertEqual(source.count("runs-on: ubuntu-24.04"),1)
        actions=re.findall(r"uses: actions/[^@]+@([a-f0-9]+)", source)
        self.assertEqual(len(actions), 6)
        self.assertTrue(all(len(pin)==40 for pin in actions))
        product=(root/".github/workflows/ming-27-iso.yml").read_text()
        expected=re.search(r"actions/upload-artifact@([a-f0-9]{40})",product).group(1)
        self.assertEqual(source.count("actions/upload-artifact@"+expected),5)
        self.assertNotIn("self-hosted",source)
        self.assertNotIn("release-request",source)
        for name in run.CFG["media"]:
            self.assertIn(f"run.py {name} ",source)
        self.assertIn("127.0.0.1", (HERE/"guest.py").read_text())
        self.assertIn(b"LOCAL DESKTOP TEST",guest.PAGE)

    def test_guest_measurements_parse_equal_definitions(self):
        old=guest.text
        try:
            guest.text=lambda _: "MemTotal: 2048000 kB\nMemAvailable: 1200000 kB\nSwapTotal: 300 kB\nSwapFree: 200 kB\n"
            r=guest.mem()
            self.assertEqual(r["MemTotal"]-r["MemAvailable"],848000)
            self.assertEqual(r["SwapTotal"]-r["SwapFree"],100)
        finally:
            guest.text=old


if __name__=="__main__":
    unittest.main()
