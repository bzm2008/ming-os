"""Static and synthetic guard checks only. No network, VM or real account."""
import copy
import json
from pathlib import Path
import runpy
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
        for name in ("ming_market27.py", "ming_install_review.py", "ming_apt_plan.py"):
            files[str(guest.CORE.with_name(name))] = name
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

    def test_new_owner_readback_uses_only_the_bound_test_account(self):
        vm = types.SimpleNamespace(source=ROOT, report={"profile": "release-candidate"},
                                   fresh_owner=True)
        disk = mock.Mock()
        disk.realpath.side_effect = lambda path: path
        disk.is_file.return_value = True
        disk.statns.return_value = {"st_uid": 0}
        disk.exists.return_value = False
        files = dict(host.FILES)
        for name in ("ming_market27.py", "ming_install_review.py", "ming_apt_plan.py"):
            files[str(guest.CORE.with_name(name))] = name

        def fixture(path):
            if path == "/home/ming/.config/ming/settings.json":
                return b'{"oobe":{"completed":true}}'
            if path == "/home/mingtester/.config/ming/settings.json":
                raise RuntimeError("missing predecessor account")
            return (ROOT / "assets" / files[path]).read_bytes()

        disk.read_file.side_effect = fixture
        host.verify_payload(vm, disk)
        disk.read_file.assert_any_call("/home/ming/.config/ming/settings.json")
        self.assertNotIn(mock.call("/home/mingtester/.config/ming/settings.json"), disk.read_file.call_args_list)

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

    def test_office_meeting_patch_candidate_is_exact_and_single_app(self):
        sha = "5669ed59e2f33d0004cc076e3dfb1892e824be9c"
        digest = "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a"
        pin = f"52952548523 {sha} {digest} 1860415488"
        frozen = dict(self.build, version="27.0.1", profile="release-candidate",
                      xiahai_included=False, source_commit=sha, iso_sha256=digest, iso_size=1860415488,
                      build_id="2701-release-5669ed59e2f3-20261231T110035Z")
        report = host.candidate(pin, frozen, sha, "tencent-meeting")
        self.assertEqual((report["version"], report["package_version"]), ("27.0.1", "3.26.10.401"))
        self.assertFalse(report["real_accounts"])
        self.assertFalse(report["vendor_agreement_accepted"])
        for bad_pin, body, app in (
            (pin, frozen, "qq"),
            (pin.replace("52952548523", "52952548524"), frozen, "tencent-meeting"),
            (pin, dict(frozen, build_id="2701-release-5669ed59e2f3-20261231T110036Z"), "tencent-meeting"),
        ):
            with self.subTest(app=app, pin=bad_pin), self.assertRaises(RuntimeError):
                host.candidate(bad_pin, body, sha, app)

    def test_immutable_app_identities_and_chinese_titles(self):
        catalog = json.loads((ROOT / "assets/ming-store-catalog/vendor-official.json").read_text())
        titles = runpy.run_path(str(ROOT / "assets/ming_market27.py"))
        self.assertEqual(set(guest.APPS), {"workbuddy", "wechat", "qq", "tencent-meeting", "xmind", "utools"})
        for app, (pkg, name, version, desktop, digest, origins) in guest.APPS.items():
            item, = [x for x in catalog["applications"] if x["app_id"] == app]
            self.assertEqual(titles["title"](item), guest.TITLES[app])
            self.assertTrue(titles["matches"](item, name))
            self.assertTrue(titles["matches"](item, guest.QUERIES[app]))
            if app == "workbuddy":
                self.assertEqual(item["installation_mode"], "website")
                self.assertFalse(item["enabled"])
                self.assertEqual(item["identity"], {"type": "website"})
                self.assertEqual(origins, ("download.codebuddy.cn", "www.workbuddy.cn"))
                with self.assertRaises(RuntimeError):
                    host.candidate(self.pin, self.build, "a"*40, app)
                continue
            self.assertEqual((pkg, name, version, desktop, digest),
                             (item["package_name"], item["name"], item["version"],
                              item["desktop_ids"][0], item["identity"]["sha256"]))
            self.assertTrue(item["download_url"].startswith("https://" + origins[0] + "/"))
            self.assertNotIn("?", item["download_url"])
            self.assertEqual(len(origins), 2 if app in {"qq", "utools"} else 1)
        self.assertIn("im.qq.com", guest.APPS["qq"][-1])

    def test_workbuddy_requires_installed_provider_approval_and_exact_object(self):
        # Synthetic in-memory provider only, never alter the repository or VM.
        core = runpy.run_path(str(ROOT / "assets/ming-store-core.py"))
        cls = core["VendorOfficialProvider"]
        catalog = ROOT / "assets/ming-store-catalog"
        core["VendorOfficialProvider"] = lambda: cls(catalog)
        approval = core["_approved_brand"].__globals__
        with mock.patch.dict(approval, APPROVED_BRAND_DEBS=frozenset()):
            with self.assertRaises(core["ProviderUnavailable"]):
                guest.approved_workbuddy(core)
        with mock.patch.dict(approval, APPROVED_BRAND_DEBS=frozenset([guest.APPS["workbuddy"][4]])):
            item = guest.approved_workbuddy(core)
            self.assertEqual(item["desktop_ids"], ["workbuddy.desktop"])
            self.assertEqual(item["download_url"], guest.WORKBUDDY_URL)
            for change in ({"enabled":False}, {"sha256":"0"*64}, {"desktop_sha256":"0"*64},
                           {"download_url":guest.WORKBUDDY_URL + "?s=1"}, {"version":"5.11.9"}):
                with mock.patch.object(cls, "resolve", return_value=dict(item, **change)), self.assertRaises(RuntimeError):
                    guest.approved_workbuddy(core)
            with mock.patch.dict(core["BRAND_DEB_PINS"]["workbuddy"], selector="https://www.workbuddy.cn/"):
                with self.assertRaises(RuntimeError):
                    guest.approved_workbuddy(core)

    def test_cached_dependency_confirmation_is_offline_and_no_upgrades(self):
        policy = runpy.run_path(str(ROOT / "assets/ming_install_review.py"))
        row = {"name":"libarchive2","version":"1.1-2+deb13u1","source":"Debian trixie main",
               "download_bytes":0, "installed_bytes":2048, "size_known":True}
        plan = dict(dependencies=[row], installed_bytes=3048576, download_bytes=0, size_known=True, needs_network=False)
        def allowed(data):
            return guest.cached_plan(policy["summary"](data), policy["detail_lines"](data))
        self.assertTrue(allowed(plan))
        for change in ({"needs_network":True}, {"download_bytes":1}, {"size_known":False}):
            self.assertFalse(allowed(dict(plan, **change)))
        for change in ({"source":"Third party"}, {"previous_version":"1.0"}, {"download_bytes":1024}):
            self.assertFalse(allowed(dict(plan, dependencies=[dict(row, **change)])))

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

    def test_cold_removal_challenge_cannot_reuse_install_or_enable_network(self):
        prefix = list(guest.COLD_STEPS["remove"][:4])
        vm = types.SimpleNamespace(phase="vendor-remove", vendor_check="workbuddy", key=mock.Mock(),
            work=Path("/fixture"), permit=mock.Mock(),
            report={"submitted":True, "link_down":True, "offline_boots":["reopen","remove"],
                    "remove":{"events":prefix}})
        vm.permit.exists.return_value = False
        stream = b"".join(b"MING_VENDOR27:"+label.encode()+b";" for label in prefix)
        with mock.patch.object(host, "bound") as bound, mock.patch.object(Path, "read_bytes", return_value=stream):
            for changes in ({"link_down":False}, {"submitted":False}, {"offline_boots":["remove"]},
                            {"remove":{"events":list(guest.STEPS[:6])}}):
                with mock.patch.dict(vm.report, changes), self.assertRaises(RuntimeError):
                    host.authorize(vm, "a"*20)
            vm.permit.exists.return_value = True
            with self.assertRaises(RuntimeError):
                host.authorize(vm, "a"*20)
            vm.permit.exists.return_value = False
            vm.key.assert_not_called()
            host.authorize(vm, "a"*20)
            with self.assertRaises(RuntimeError):
                host.authorize(vm, "a"*20)
            bound.assert_called_once_with(vm, "vendor-remove")
            self.assertTrue(vm.report["remove_submitted"])
            self.assertNotIn("a"*20, json.dumps(vm.report))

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
        self.assertIn("'wechat', 'qq', 'tencent-meeting', 'xmind', 'utools', 'workbuddy'", flow)
        self.assertIn('tools/vm27/vendor_probe.py', flow)
        self.assertNotIn('ming27-beta-$sha', flow)
        self.assertNotIn('workflow_dispatch:', flow)

    def test_cold_close_does_not_confer_exit_or_renderer_evidence(self):
        diag = host.DIAGNOSTICS
        sample = dict.fromkeys(diag["COUNTS"], 0)
        sample.update(dict.fromkeys(diag["FLAGS"], False))
        sample.update(phase="offline", elapsed_ms=4800, owned_processes=10, mapped=1, managed=1,
                      entry_owned=True, exec_owned=True, entry_visible=True)
        window = dict(size=[1200, 720], stable_seconds=4, renderer_count=0, renderer_restricted=False)
        data = dict(result="done", stage="window-closed", windows=[window], window_closed=True,
                    remaining_at_nine=10, close_remaining=10)
        result = host.validated_window(data, [sample])
        self.assertTrue(result["window_closed"])
        self.assertFalse(result["normal_exit"])
        self.assertFalse(result["renderer_restricted"])
        for change in ({"close_remaining":True}, {"window_closed":False}, {"title":"private"},
                       {"windows":[dict(window, renderer_restricted=True)]}):
            with self.assertRaises(RuntimeError):
                host.validated_window(dict(data, **change), [sample])
        data.update(close_remaining=0)
        window.update(renderer_count=1, renderer_restricted=True)
        sample.update(renderer_count=1, filtered=1, no_new_privs=1)
        result = host.validated_window(data, [sample])
        self.assertTrue(result["normal_exit"] and result["renderer_restricted"])
        for change in ({"unreadable":1}, {"descendants_without_exe":1}, {"filtered":0}, {"no_new_privs":0}):
            self.assertFalse(host.validated_window(data, [dict(sample, **change)])["renderer_restricted"])
        for change in ({"entry_disables_sandbox":True}, {"process_sandbox_off":1}, {"exec_owned":False}):
            with self.assertRaises(RuntimeError):
                host.validated_window(data, [dict(sample, **change)])

    def test_workbuddy_window_waits_for_passive_sampling_before_original_close(self):
        for phase, stage in (("install", "offline"), ("reopen", "closed")):
            probe = guest.Probe.__new__(guest.Probe)
            probe.app, probe.phase, probe.stage = "workbuddy", phase, stage
            probe.start, probe.failure = 0, "no-window"
            sample = ("41", "0x123", [1280, 724])
            probe.stable, probe.owned = (sample[:2], 1), set()
            probe.passive = mock.Mock()
            probe.passive.tick.return_value = True
            probe.require_offline, probe.diagnose_launch = mock.Mock(), mock.Mock()
            probe.data = {"windows": []}
            windows = mock.Mock()
            windows.list_toplevels.return_value = []
            with mock.patch.multiple(guest, create=True, Gtk=types.SimpleNamespace(Window=windows),
                                     check={"run": mock.Mock()}, owner={},
                                     driver={"window": mock.Mock(return_value=sample)}), \
                    mock.patch.object(guest.time, "monotonic", return_value=8):
                self.assertTrue(probe.tick())
                guest.check["run"].assert_not_called()
                probe.passive.tick.assert_called_once_with(probe, guest.check, guest.owner, sample)
            self.assertEqual(probe.stage, stage)
            self.assertEqual(probe.data["windows"], [])

    def test_passive_evidence_is_separate_from_original_window_acceptance(self):
        counts = dict.fromkeys(host.TRAY["ROLE_COUNTS"], 0)
        counts.update(total=2, inspected=2, owner=1, zygote=1, both=1, no_new_privs=1, filtered=1)
        isolation = dict.fromkeys(host.TRAY["PASSIVE_COUNTS"], 0)
        isolation.update(tree_incomplete=False, unattributed_descendants=1)
        passive = [dict(elapsed_ms=0, state="observed", processes=counts, isolation=isolation)]
        diag = host.DIAGNOSTICS
        sample = dict.fromkeys(diag["COUNTS"], 0)
        sample.update(dict.fromkeys(diag["FLAGS"], False))
        sample.update(phase="offline", elapsed_ms=28000, owned_processes=2, mapped=1, managed=1,
                      entry_owned=True, exec_owned=True, entry_visible=True)
        window = dict(size=[1200, 720], stable_seconds=4, renderer_count=0, renderer_restricted=False)
        data = dict(result="done", stage="window-closed", windows=[window], window_closed=True,
                    remaining_at_nine=2, close_remaining=2, passive_samples=passive)
        mock_disk = mock.Mock()
        mock_disk.realpath.side_effect = lambda path: path
        mock_disk.is_file.return_value = True
        mock_disk.filesize.return_value = 1024
        mock_disk.read_file.return_value = json.dumps(data)
        vm = types.SimpleNamespace(vendor_check="workbuddy", phase=host.PHASE, report={"shell_sources_bound": True})
        result = host.result_data(vm, mock_disk)
        self.assertEqual(vm.report["passive_samples"], passive)
        self.assertNotIn("passive_samples", result)
        window_result = host.validated_window(result, [sample])
        self.assertFalse(window_result["renderer_restricted"])
        self.assertFalse(window_result["normal_exit"])
        with mock.patch.dict(vm.report, shell_sources_bound=False):
            with self.assertRaises(RuntimeError):
                host.result_data(vm, mock_disk)

    def test_workbuddy_three_boot_order_and_separate_exit_gate(self):
        for clean, rendered in ((True, True), (False, False), (False, True), (True, False)):
            vm = types.SimpleNamespace(vendor_check="workbuddy", report={"passed":False, "windows":[]},
                                       boot=mock.Mock(), call=mock.Mock(), permit=mock.Mock())
            boots = []
            def new_boot(machine, phase):
                self.assertTrue(machine.report["link_down"])
                machine.phase = phase
            def exercise(machine, secret):
                boots.append((machine.phase, host.steps(machine)))
                if machine.phase != "vendor-remove":
                    machine.report["windows"].append(dict(normal_exit=clean, renderer_restricted=rendered))
            with mock.patch.dict(sys.modules, {"owner_probe":mock.Mock(), "run":mock.Mock()}), \
                    mock.patch.multiple(host, bound=mock.Mock(), save=mock.Mock(), endpoints=mock.Mock(),
                                        prepare=mock.Mock(), inspect=mock.Mock(), session=exercise, next_boot=new_boot):
                if clean and rendered:
                    host.exercise_vendor(vm, "a"*20)
                else:
                    with self.assertRaisesRegex(RuntimeError, "incomplete exit"):
                        host.exercise_vendor(vm, "a"*20)
            self.assertEqual(boots, [(host.PHASE, guest.COLD_STEPS["install"]),
                                     ("vendor-reopen", guest.COLD_STEPS["reopen"]),
                                     ("vendor-remove", guest.COLD_STEPS["remove"])])
            self.assertTrue(vm.report["window_lifecycle_passed"])
            self.assertEqual(vm.report["passed"], clean and rendered)
            vm.call.assert_called_once_with("set_link", name="vendorlink", up=False)

    def test_resident_waits_for_real_window_close_and_never_removes_in_same_session(self):
        probe = guest.Probe.__new__(guest.Probe)
        probe.app, probe.phase, probe.stage = "workbuddy", "install", "first"
        probe.steps, probe.start, probe.failure = guest.COLD_STEPS["install"], 0, "still-running"
        probe.data, probe.seen = {}, set()
        probe.running = mock.Mock(return_value={n:"/test" for n in range(10)})
        probe.residence = mock.Mock()
        probe.residence.finish.return_value = {"package_processes": 10}
        probe.require_offline = mock.Mock()
        windows = mock.Mock()
        windows.list_toplevels.return_value = []
        visible = mock.Mock(return_value={"mapped":1})
        with mock.patch.multiple(guest, create=True, Gtk=types.SimpleNamespace(Window=windows),
                                 check={"run":mock.Mock()}, diagnostics={"window_observations":visible},
                                 mark=mock.Mock()) as _patches, mock.patch.object(guest.time, "monotonic") as clock:
            clock.return_value = 9
            self.assertTrue(probe.tick())
            self.assertEqual(probe.stage, "first")
            clock.return_value = 21
            with self.assertRaisesRegex(RuntimeError, "window-open"):
                probe.tick()
            visible.return_value = {"mapped":0}
            self.assertTrue(probe.tick())
            self.assertEqual(probe.stage, "window-closed")
            probe.residence.sample.assert_called_once_with(probe.running.return_value)
            probe.residence.finish.assert_called_once_with(probe.running.return_value)
            self.assertEqual(probe.data, dict(remaining_at_nine=10, close_remaining=10, window_closed=True,
                                               residence={"package_processes":10}))
            self.assertEqual(probe.seen, {"background-resident"})
            self.assertEqual(probe.steps[-1], "done")
            self.assertNotIn("remove", probe.steps)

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
