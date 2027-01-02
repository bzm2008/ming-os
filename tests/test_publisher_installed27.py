"""Host-only policy and actual UI text contract for the isolated Ming pilot."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/vm27"))
sys.path.insert(0, str(ROOT / "apps/ming-compat"))
import publisher_forward as forward
import publisher_guest as guest
import publisher_probe as probe
import publisher27 as channel


class InstalledPublisherTests(unittest.TestCase):
    def test_limited_relays(self):
        permit = Path("/tmp/ming27-abcd1234/publisher-access")
        hosts = {"flathub.org": "1.1.1.1", "dl.flathub.org": "9.9.9.9"}
        args, records = probe.transport(hosts, permit)
        self.assertEqual(records.splitlines(), ["10.0.2.100 flathub.org", "10.0.2.101 dl.flathub.org"])
        self.assertIn("restrict=on", args[1])
        self.assertEqual(args[1].count("guestfwd="), 2)
        self.assertEqual(args[1].count(":443-cmd:"), 2)
        for invalid in (dict(hosts, unknown="1.1.1.1"), {"flathub.org": "127.0.0.1", "dl.flathub.org": "8.8.8.8"}):
            with self.assertRaises((RuntimeError, ValueError)):
                probe.transport(invalid, permit)
        with self.assertRaises((RuntimeError, ValueError)):
            probe.transport(hosts, Path("/tmp/other"))
        with patch.object(forward, "transfer") as transfer, self.assertRaises(ValueError):
            forward.forward("unknown.invalid", "1.1.1.1", str(permit))
        transfer.assert_not_called()

    def test_signed_plan_fields(self):
        entry = channel._entry(guest.APP)
        self.assertEqual(guest.APP, "io.github.mihnea_radulescu.quickpdfjoin")
        self.assertEqual(guest.TITLE, entry["name"])
        import runpy
        market = runpy.run_path(str(ROOT / 'assets/ming_market27.py'))
        self.assertEqual(guest.LOCAL_TITLE, market["title"](dict(entry, source_id="publisher-flatpak")))
        self.assertEqual(guest.RUNTIME, entry["runtime"])
        self.assertTrue(guest.DIGEST.fullmatch(guest.APP_COMMIT))
        self.assertTrue(guest.DIGEST.fullmatch(guest.RUNTIME_COMMIT))
        self.assertEqual(guest.FINGERPRINT, channel.FINGERPRINT)
        self.assertEqual(guest.URL, channel.URL)
        self.assertEqual(guest.ORIGIN, channel.REMOTE)
        target = dict(ref=guest.APP_REF, commit="a"*64, size=1234567, download=987654)
        visible = channel.SOURCE + "\n" + channel._summary(target) + "\nContext / shared = ipc;"
        self.assertEqual(guest.expected_description(visible, guest.APP_REF), {k:v for k,v in target.items() if k != "ref"})
        for bad in [visible.replace(guest.FINGERPRINT, ""), visible.replace(guest.APP_REF, guest.RUNTIME_REF),
                    visible.replace("Context", ""), visible.replace(guest.URL, "http://example.invalid/")]:
            with self.assertRaises(RuntimeError):
                guest.expected_description(bad, guest.APP_REF)

    def test_offline_boot_is_distinct(self):
        self.assertEqual(sum(map(len, guest.STEPS.values())), 23)
        self.assertIn("window", guest.STEPS["offline"])
        self.assertIn("approve-source", guest.STEPS["install"])
        self.assertNotIn("window", guest.STEPS["install"])
        self.assertNotIn("approve-source", guest.STEPS["offline"])
        self.assertFalse(set(guest.ERRORS) & set(guest.STEPS["install"] + guest.STEPS["offline"]))
        # Match the independently audited image, including its exact byte count.
        # The CI workflow also reads the upstream release job and media receipt.
        reference = ROOT / "tools/qa/beta-audit27/request"
        self.assertFalse(probe.PIN.is_symlink() or reference.is_symlink())
        self.assertRegex(probe.PIN.read_text(), r"\A[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n\Z")
        self.assertEqual(probe.PIN.read_bytes(), reference.read_bytes())

    def test_only_both_explicit_on_link_routes_are_needed(self):
        local = ["10.0.2.100 dev enp0s2 src 10.0.2.15 uid 1000", "10.0.2.101 dev enp0s2 src 10.0.2.15 uid 1000"]
        with patch.object(guest, "command", side_effect=local) as route:
            self.assertTrue(guest.relay_routes())
            self.assertEqual([call.args[-1] for call in route.call_args_list], ["10.0.2.100", "10.0.2.101"])
        for unsafe in ("10.0.2.101 via 10.0.2.2 dev enp0s2 src 10.0.2.15", "10.0.2.101 dev lo src 10.0.2.15",
                       "10.0.2.101 dev other src 10.0.2.15", "10.0.2.101 dev enp0s2 src 10.0.2.3", ""):
            with patch.object(guest, "command", side_effect=[local[0], unsafe]):
                self.assertFalse(guest.relay_routes())

    def test_export_must_resolve_inside_reviewed_flatpak_deployment(self):
        from unittest.mock import Mock
        fs = Mock()
        target = (guest.HOME / ".local/share/flatpak" / guest.APP_REF / guest.APP_COMMIT /
                  "export/share/applications" / (guest.APP + ".desktop"))
        fs.realpath.return_value = str(target)
        fs.is_symlink.side_effect = lambda path: path == str(guest.DESKTOP)
        fs.is_file.side_effect = lambda path: path == str(target)
        fs.statns.return_value = {"st_uid": 1000}
        fs.filesize.return_value = 243
        text = (f"[Desktop Entry]\nType=Application\nName={guest.TITLE}\n"
                f"Exec=/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=QuickPdfJoin {guest.APP}\n"
                f"X-Flatpak={guest.APP}\n")
        fs.read_file.return_value = text.encode()
        probe.verify_launcher(fs)
        fs.read_file.assert_called_once_with(str(target))
        for changed in (text.replace("--branch=stable", "--branch=beta"),
                        text.replace(guest.APP, "org.test.Unrelated"), text.replace("flatpak run", "false run")):
            fs.read_file.return_value = changed.encode()
            with self.assertRaises(RuntimeError):
                probe.verify_launcher(fs)
        fs.read_file.reset_mock()
        for wrong in ("/tmp/other.desktop", str(target).replace(guest.APP_COMMIT, "a"*64)):
            fs.realpath.return_value = wrong
            with self.assertRaises(RuntimeError):
                probe.verify_launcher(fs)
        fs.read_file.assert_not_called()
