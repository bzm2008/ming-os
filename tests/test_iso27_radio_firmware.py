"""Contracts for the ISO27 builder (not the separate legacy build script)."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {
    "wireless-regdb", "bluez-firmware", "firmware-mediatek", "firmware-libertas",
    "firmware-misc-nonfree", "firmware-iwlwifi", "firmware-realtek",
    "firmware-atheros", "firmware-brcm80211",
}
SAMPLES = {
    "firmware-mediatek": ("usr/lib/firmware/mediatek/mt7601u.bin",
                          "usr/lib/firmware/mediatek/mt7610u.bin"),
    "firmware-libertas": ("usr/lib/firmware/libertas/usb8388_v9.bin",
                          "usr/lib/firmware/mrvl/usb8766_uapsta.bin"),
    "bluez-firmware": ("usr/lib/firmware/BCM2033-FW.bin",
                       "usr/lib/firmware/brcm/BCM43430A1.hcd"),
}


def load_gate():
    spec = importlib.util.spec_from_file_location(
        "radio_firmware_check", ROOT / "tools/iso27/radio_firmware_check.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


class Iso27RadioFirmwareContracts(unittest.TestCase):
    def test_actual_base_manifest_has_all_radio_packages(self):
        packages = set((ROOT / "tools/iso27/packages").read_text().split())
        self.assertTrue(REQUIRED <= packages, REQUIRED - packages)
        self.assertFalse({"firmware-b43-installer", "firmware-b43legacy-installer",
                          "broadcom-sta-dkms"} & packages)

    def test_actual_postcompression_gate_invokes_radio_readback(self):
        script = (ROOT / "tools/iso27/package-check").read_text()
        extraction = script.index("unsquashfs")
        readback = script.index("tools/iso27/radio_firmware_check.py")
        self.assertLess(extraction, readback)
        self.assertIn("/out/radio-firmware-readback.json", script)
        self.assertIn('assert not report[\'b43_firmware_files\']', script)


class RadioReadbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.gate = load_gate()
        self.status = "\n\n".join(
            f"Package: {package}\nStatus: install ok installed\nVersion: 1\n"
            "Architecture: all\nInstalled-Size: 1"
            for package in sorted(REQUIRED | {"bluez"})) + "\n"
        self.write("var/lib/dpkg/status", self.status.encode())
        bluez_files = ("usr/bin/bluetoothctl", "usr/bin/btattach", "usr/bin/btmgmt",
                       "usr/bin/hciattach", "usr/bin/hciconfig", "usr/bin/hcitool",
                       "usr/libexec/bluetooth/bluetoothd", "usr/share/doc/bluez/copyright")
        bluez_sums = []
        for item in bluez_files:
            tool = self.write(item, ("synthetic-" + item).encode())
            if not item.startswith("usr/share/doc/"):
                tool.chmod(0o755)
            bluez_sums.append(hashlib.md5(tool.read_bytes()).hexdigest() + "  " + item)
        self.write("var/lib/dpkg/info/bluez.md5sums",
                   ("\n".join(bluez_sums) + "\n").encode())
        for package, paths in SAMPLES.items():
            payload = list(paths) + [f"usr/share/doc/{package}/copyright"]
            if package == "bluez-firmware":
                payload.append("usr/share/doc/bluez-firmware/BCM-LEGAL.txt")
            sums = []
            for item in payload:
                data = ("synthetic-" + item).encode()
                self.write(item, data)
                sums.append(hashlib.md5(data).hexdigest() + "  " + item)
            self.write(f"var/lib/dpkg/info/{package}.md5sums",
                       ("\n".join(sums) + "\n").encode())
            self.write(f"var/lib/dpkg/info/{package}.list",
                       ("\n".join("/" + item for item in payload) + "\n").encode())

    def write(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_all_packages_and_notice_files_read_back(self):
        report = self.gate.audit(self.root)
        self.assertTrue(report["ok"])
        self.assertEqual(REQUIRED, set(report["packages"]))
        self.assertEqual(3, len(report["payloads"]))
        self.assertFalse(report["physical_radio_tested"])
        self.assertEqual(2, report["payloads"]["firmware-mediatek"]["firmware_files"])

    def test_missing_package_fails_closed(self):
        self.write("var/lib/dpkg/status",
                   self.status.replace("Package: firmware-mediatek\nStatus: install ok installed",
                                       "Package: firmware-mediatek\nStatus: deinstall ok config-files").encode())
        with self.assertRaisesRegex(ValueError, "firmware-mediatek"):
            self.gate.audit(self.root)

    def test_firmware_presence_and_package_integrity_are_required(self):
        item = SAMPLES["firmware-mediatek"][0]
        self.write(item, b"wrong-firmware-bytes")
        with self.assertRaisesRegex(ValueError, "mt7601u.bin"):
            self.gate.audit(self.root)

    def test_bluez_tools_must_accompany_old_broadcom_firmware(self):
        (self.root / "usr/bin/hciattach").unlink()
        with self.assertRaisesRegex(ValueError, "hciattach"):
            self.gate.audit(self.root)

    def test_do_not_strip_vendor_redistribution_notice(self):
        (self.root / "usr/share/doc/bluez-firmware/BCM-LEGAL.txt").unlink()
        with self.assertRaisesRegex(ValueError, "BCM-LEGAL.txt"):
            self.gate.audit(self.root)

    def test_b43_private_firmware_and_dkms_are_rejected(self):
        forbidden = self.write("usr/lib/firmware/b43/private.fw", b"synthetic-prohibited")
        with self.assertRaisesRegex(ValueError, "b43"):
            self.gate.audit(self.root)
        forbidden.unlink()
        self.write("var/lib/dpkg/status", (self.status + "\nPackage: broadcom-sta-dkms\n"
                   "Status: install ok installed\nVersion: 1\nArchitecture: all\n").encode())
        with self.assertRaisesRegex(ValueError, "broadcom-sta-dkms"):
            self.gate.audit(self.root)

    def test_missing_unlisted_payload_symlink_is_rejected(self):
        relative = "usr/lib/firmware/mediatek/link.bin"
        (self.root / relative).symlink_to("absent.bin")
        listing = self.root / "var/lib/dpkg/info/firmware-mediatek.list"
        listing.write_text(listing.read_text() + "/" + relative + "\n")
        with self.assertRaisesRegex(ValueError, "link.bin"):
            self.gate.audit(self.root)


if __name__ == "__main__":
    unittest.main()
