"""Static and synthetic guard checks only. No network, VM or real account."""
import copy
import json
from pathlib import Path
import ssl
import sys
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
VM_DIR = ROOT / "tools/vm27"
sys.path.insert(0, str(VM_DIR))
try:
    import vendor_forward as forward
    import vendor_guest as guest
    import vendor_probe as host
finally:
    sys.path.pop(0)


class VendorSession(unittest.TestCase):
    def setUp(self):
        self.build = dict(source_commit="a"*40, iso_sha256="b"*64, iso_size=1800000000,
                          version="27.0.0-rc.3", architecture="amd64", profile="beta-candidate",
                          release_eligible=True, build_id="2700-rc3-aaaaaaaaaaaa-20261227T101112Z")
        self.pin = "12345678901 " + "a"*40 + " " + "b"*64 + " 1800000000\n"

    def test_shared_payload_check_supports_a_domestic_vm_without_vendor_flag(self):
        vm = types.SimpleNamespace(source=ROOT, report={"profile": "release-candidate"})
        disk = mock.Mock()
        disk.realpath.side_effect = lambda path: path
        disk.is_file.return_value = True
        disk.statns.return_value = {"st_uid": 0}
        disk.exists.return_value = False
        files = dict(host.FILES)
        settings = str(guest.HOME / ".config/ming/settings.json")
        disk.read_file.side_effect = lambda path: (b'{"oobe":{"completed":true}}' if path == settings
                                                    else (ROOT / "assets" / files[path]).read_bytes())
        host.verify_payload(vm, disk)
        disk.exists.assert_any_call("/etc/polkit-1/rules.d/47-ming-live.rules")
        # The new Meeting-specific gate must still be evaluated for a Meeting VM.
        vm.vendor_check = "tencent-meeting"
        disk.is_file.side_effect = lambda path: path != "/usr/local/bin/ming-permissions"
        with self.assertRaisesRegex(RuntimeError, "privacy code mismatch"):
            host.verify_payload(vm, disk)

    def test_exact_rc3_media_only(self):
        result = host.candidate(self.pin, self.build, "a"*40, "qq")
        self.assertFalse(result["passed"])
        self.assertEqual("linuxqq", result["package"])
        for change in ({"source_commit": "c"*40}, {"version": "27.0.0-rc.1"}, {"architecture": "arm64"},
                       {"iso_size": 1}, {"iso_sha256": "0"*64}, {"profile": "release"},
                       {"build_id": "other"}, {"release_eligible": False}):
            with self.assertRaises(RuntimeError):
                host.candidate(self.pin, dict(self.build, **change), "a"*40, "qq")
        for bad in (self.pin.strip().rsplit(" ", 1)[0], self.pin + "another", self.pin.replace(" ", "\t")):
            with self.assertRaises(RuntimeError):
                host.candidate(bad, self.build, "a"*40, "qq")

    def test_release_candidate_pins_and_keeps_rc3_vendor_scope(self):
        release = dict(self.build, version="27.0.0", profile="release-candidate", xiahai_included=False,
                       build_id="2700-release-aaaaaaaaaaaa-20261229T101112Z")
        report = host.candidate(self.pin, release, "a"*40, "xmind")
        self.assertEqual(report["version"], "27.0.0")
        self.assertEqual(report["profile"], "release-candidate")
        self.assertEqual(report["package_version"], "27.2.4042-202612282018")
        self.assertEqual(report["package"], "xmind-vana")
        with self.assertRaises(RuntimeError):
            host.candidate(self.pin, self.build, "a"*40, "xmind")
        with self.assertRaises(RuntimeError):
            host.candidate(self.pin, dict(release, xiahai_included=True), "a"*40, "xmind")
        with self.assertRaises(RuntimeError):
            host.candidate(self.pin, dict(release, build_id=self.build["build_id"]), "a"*40, "utools")

    def test_five_immutable_app_identities(self):
        catalog = json.loads((ROOT / "assets/ming-store-catalog/vendor-official.json").read_text())
        for app, (pkg, name, version, desktop, digest, origins) in guest.APPS.items():
            item, = [x for x in catalog["applications"] if x["app_id"] == app]
            self.assertEqual((pkg, name, version, desktop, digest),
                             (item["package_name"], item["name"], item["version"],
                              item["desktop_ids"][0], item["identity"]["sha256"]))
            self.assertTrue(item["download_url"].startswith("https://" + origins[0] + "/"))
            self.assertNotIn("?", item["download_url"])
            self.assertEqual(len(origins), 2 if app in {"qq", "utools"} else 1)
        self.assertIn("im.qq.com", guest.APPS["qq"][-1])

    def test_network_limited_to_named_public_tls_endpoints(self):
        permit = Path("/tmp/ming27-abcd1234/vendor-access")
        for app, info in guest.APPS.items():
            hosts = {origin: "1.1.1.1" for origin in info[-1]}
            args, mappings = host.network(app, hosts, permit)
            self.assertIn("restrict=on", args[1])
            self.assertIn("ipv6=off", args[1])
            self.assertNotIn("hostfwd", str(args))
            self.assertNotIn("localhost", str(args))
            self.assertEqual(args[1].count(":443-cmd:"), len(hosts))
            self.assertEqual(len(mappings.splitlines()), len(hosts))
            self.assertIn(host.DMI, args)
            with self.assertRaises(RuntimeError):
                host.network(app, {**hosts, "example.com": "1.1.1.1"}, permit)
        for bad in ("127.0.0.1", "169.254.169.254", "10.1.2.3", "192.168.1.3", "172.16.12.3",
                    "100.64.2.3", "224.0.0.1", "0.0.0.0", "::1", "1.1.1.1 -bad", "198.51.100.6"):
            with self.assertRaises(ValueError):
                forward.public_address(bad)

    def test_only_the_client_offered_origin_is_considered(self):
        context = ssl.create_default_context()
        for domain in ("im.qq.com", "im.qq.com.invalid"):
            incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
            client = context.wrap_bio(incoming, outgoing, server_hostname=domain)
            with self.assertRaises(ssl.SSLWantReadError):
                client.do_handshake()
            data = outgoing.read()[5:]
            self.assertEqual(domain, forward.offered_name(data))
            with self.assertRaises(ValueError):
                forward.offered_name(data[:-1])

    def test_no_secret_without_correct_event_order_or_repeated_submission(self):
        vm = types.SimpleNamespace(report={"events": []}, work=Path("/fixture"), key=mock.Mock())
        sample = "a"*20
        stream = b"".join(b"MING_VENDOR27:" + name.encode() + b";" for name in guest.STEPS[:6])
        with mock.patch.object(host, "bound") as bound, mock.patch.object(Path, "read_bytes", return_value=stream):
            with self.assertRaises(RuntimeError):
                host.authorize(vm, sample)
            vm.report["events"] = list(guest.STEPS[:6])
            with self.assertRaises(RuntimeError):
                host.authorize(vm, "not-the-fixture")
            vm.key.assert_not_called()
            host.authorize(vm, sample)
            with self.assertRaises(RuntimeError):
                host.authorize(vm, sample)
            bound.assert_called_once()
            self.assertEqual([mock.call("a")] * 20 + [mock.call("ret")], vm.key.call_args_list)
            self.assertNotIn(sample, json.dumps(vm.report))
            self.assertNotIn("secret", vm.report)

    def test_focus_loss_aborts_remaining_keys(self):
        vm = types.SimpleNamespace(report={"events": list(guest.STEPS[:6])}, work=Path("/fixture"), key=mock.Mock())
        stream = b"".join(b"MING_VENDOR27:" + name.encode() + b";" for name in guest.STEPS[:6])
        with mock.patch.object(host, "bound"), mock.patch.object(
                Path, "read_bytes", side_effect=[stream, stream + b"MING_VENDOR27:auth-focus-lost;"]):
            with self.assertRaises(RuntimeError):
                host.authorize(vm, "a"*20)
        vm.key.assert_called_once_with("a")

    def test_network_counts_no_raw_payload_and_t64_provider(self):
        summary = host.network_summary({"im.qq.com": "1.1.1.1"},
                                       b"im.qq.com connected\nim.qq.com hello\nim.qq.com sample-secret\nother failed\n")
        self.assertEqual({"im.qq.com": {"connected": 1, "hello": 1}}, summary)
        g = mock.Mock()
        g.read_file.return_value = (b"Package: libgtk-3-0t64\nStatus: install ok installed\nArchitecture: amd64\n"
                                    b"Provides: libgtk-3-0 (= 3.24.1)\n\nPackage: missing\nStatus: deinstall ok config-files\n")
        self.assertEqual(["missing"], host.dependencies(g, {"dependencies": ["libgtk-3-0", "missing"]}))

    def test_report_rejects_raw_labels_or_incomplete_renderer_checks(self):
        data = {"result": "done", "stage": "removed",
                "windows": [dict(size=[320, 480], stable_seconds=4, renderer_count=2,
                                 renderer_restricted=True) for _ in range(2)]}
        self.assertEqual(len(host.verified_result(data, "qq")), 2)
        for change in ({"title": "untrusted"}, {"renderer_count": 0}, {"renderer_restricted": False},
                       {"stable_seconds": 1}, {"size": [-1, 320]}):
            altered = copy.deepcopy(data)
            altered["windows"][1].update(change)
            with self.assertRaises(RuntimeError):
                host.verified_result(altered, "qq")
        with self.assertRaises(RuntimeError):
            host.verified_result(dict(data, windows=data["windows"][:1]), "qq")

    def test_focus_request_is_scoped_and_never_authenticates(self):
        for current, xid in (("no-agent", None), ("agent-multiple", None), ("focused", "0x20")):
            with mock.patch.object(guest, "agent_window", return_value=(current, xid)), \
                    mock.patch.object(guest.subprocess, "run") as start:
                self.assertEqual(current, guest.focus_verified_agent())
                start.assert_not_called()
        with mock.patch.object(guest, "agent_window", return_value=("store-retained-focus", "0x20")), \
                mock.patch.object(guest.subprocess, "run", return_value=types.SimpleNamespace(returncode=0)) as start:
            self.assertEqual("store-retained-focus", guest.focus_verified_agent())
            self.assertEqual(["wmctrl", "-i", "-a", "0x20"], start.call_args.args[0])

    def test_workflow_upload_and_activation_boundaries(self):
        flow = (ROOT / ".github/workflows/ming-27-vendor-session.yml").read_text()
        self.assertIn("paths: ['tools/vm27/vendor-candidate', 'tools/vm27/vendor-checkpoint']", flow)
        self.assertNotIn("workflow_dispatch:", flow)
        upload = flow.split("actions/upload-artifact@v4")[-1]
        self.assertIn("vendor-report/report.json", upload)
        self.assertIn("vendor-report/review.png", upload)
        self.assertNotIn("*.png", upload)
        self.assertNotIn("frames", upload)
        script = (VM_DIR / "vendor_guest.py").read_text()
        self.assertIn('runpy.run_path(STORE, run_name="__main__")', script)
        self.assertIn("owner[\"inspect_prompt\"]", script)
        self.assertNotIn("run_transaction(", script)
        self.assertNotIn("no-sandbox", script)
        self.assertNotIn("SIGTERM", script)
        self.assertNotIn("pkexec --", script)

    def test_release_vendor_workflow_binds_release_only_image_and_reviewed_apps(self):
        flow = (ROOT / ".github/workflows/ming-27-release-vendor-session.yml").read_text()
        self.assertIn("refs/heads/codex/ming-os-27-release", flow)
        self.assertIn("ming27-release-$sha", flow)
        self.assertIn('.profile=="release-candidate"', flow)
        self.assertIn('vendor-release-candidate', flow)
        self.assertIn("'wechat', 'qq', 'tencent-meeting', 'xmind', 'utools'", flow)
        self.assertIn('tools/vm27/vendor_probe.py', flow)
        self.assertNotIn('ming27-beta-$sha', flow)
        self.assertNotIn('workflow_dispatch:', flow)

    def test_launch_diagnostics_reject_unknown_and_inconsistent_fields(self):
        diag = host.DIAGNOSTICS
        row = dict.fromkeys(diag["COUNTS"], 0)
        row.update(dict.fromkeys(diag["FLAGS"], False))
        row.update(phase="offline", elapsed_ms=5300, owned_processes=5,
                   renderer_count=2, no_new_privs=1, filtered=1)
        self.assertEqual([row], diag["verified"]([row]))
        for change in ({"cmdline": "private"}, {"pid": 4}, {"managed": True}, {"filtered": 3},
                       {"mapped": 2}, {"phase": "authorized"}, {"elapsed_ms": 100000}):
            with self.assertRaises(ValueError):
                diag["verified"]([dict(row, **change)])
        with self.assertRaises(ValueError):
            diag["verified"]([row] * 17)
        self.assertTrue(diag["unsafe_flags"](b'app "--no-sandbox" %U'))
        self.assertTrue(diag["unsafe_flags"](b'app --disable-seccomp-filter-sandbox'))
        self.assertFalse(diag["unsafe_flags"](b'app %U'))

    def test_launch_diagnostics_distinguish_hidden_small_and_wrong_pid(self):
        def read(*cmd, **kwargs):
            if cmd[0] == "xprop":
                return "0x10, 0x20, 0x30"
            if cmd[1] == "getwindowpid":
                return "3" if cmd[-1] == "0x30" else "2"
            if cmd[1] == "search":
                return "16"
            return "WIDTH=320\nHEIGHT=64"
        row = host.DIAGNOSTICS["window_observations"]({2: "/fixture/app"}, read)
        self.assertEqual(dict(managed=2, mapped=1, undersized=1, max_width=320, max_height=64), row)
