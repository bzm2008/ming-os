"""Synthetic host, schema and failure-path checks. Never execute third-party code."""
import copy
import hashlib
import io
import tarfile
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/vm27"))
try:
    import domestic_probe as host
    import domestic_guest as guest
finally:
    sys.path.pop(0)
media = host.MEDIA


def complete_result():
    result = {}
    for phase in guest.PHASES:
        data = dict.fromkeys(guest.FLAGS, True)
        data.update(outcome="done", apt_actions=1 if phase == "remove" else 2, process_count=3,
                    gio_quoted_field_compatible=False,
                    sandbox_disabled=False, desktop_sandbox_disabled=False, binary_is_link=False, gio_dbus=False, width=460, height=330, renderer_count=2,
                    no_new_privs=2, filtered=2, profile_files=3)
        result[phase] = dict(events=host.order(phase), guest=data, qmp_readonly=True,
                             disk_readback=True, hosts_and_policy_unchanged=True, root_journal_confirmed=True)
    return result


class OfflineDomesticTest(unittest.TestCase):
    def test_raw_catalog_default_requires_reviewed_publisher_identity(self):
        catalog = json.loads((ROOT / 'assets/ming-store-catalog/vendor-official.json').read_text())
        item = next(row for row in catalog['applications'] if row['app_id'] == 'switchhosts')
        _, _, plan = media['plan']('switchhosts')
        self.assertFalse(item["enabled"])
        self.assertFalse(guest.reviewed_removal_entry(item, plan))
        item = dict(item, enabled=True)  # Only model the previously deployed 04 record.
        self.assertTrue(guest.reviewed_removal_entry(item, plan))
        self.assertTrue(guest.reviewed_removal_entry(dict(item, installation_mode='catalog'), plan))
        for changed in (dict(item, installation_mode='user-provided'), dict(item, protected=True),
                        dict(item, enabled=False), dict(item, identity={'type': 'sha256', 'sha256': '0'*64})):
            self.assertFalse(guest.reviewed_removal_entry(changed, plan))

    def test_explicit_scope_only_and_consecutive_pins(self):
        self.assertEqual({"switchhosts", "picgo", "yank-note", "motrix", "marktext", "drawio-desktop",
                          "openlist-desktop"}, set(media["PILOT"]))
        for app_id in media["PILOT"]:
            app, releases, plan = media["plan"](app_id)
            self.assertEqual(app["architecture"], "amd64")
            self.assertEqual(set(plan[stage]["sha256"] for stage in ("old", "new")),
                             set(x["sha256"] for x in releases))
            self.assertNotEqual(plan["old"]["sha256"], plan["new"]["sha256"])
            self.assertNotIn("sandbox", plan["command"])
            self.assertFalse(app.get("requires_explicit_license_acceptance_for_runtime"))
            self.assertTrue(all(r.get("source_license") for r in releases))
        for app in ("tiny-rdm", "rubick", "another-redis-desktop-manager", "rustdesk", "reqable", "unknown"):
            with self.assertRaises(ValueError):
                media["plan"](app)

    def test_exact_command_and_architecture(self):
        plan = media["plan"]("picgo")[2]
        identity = dict(package="picgo", version="3.0.5", architecture="amd64",
                        desktop_entries=[dict(id="PicGo.desktop", Type="Application", Exec=plan["command"])])
        media["validate_identity"](identity, plan, "old")
        for delta in (dict(architecture="arm64"), dict(version="3.1.0"), dict(package="other"),
                      dict(desktop_entries=identity["desktop_entries"] * 2),
                      dict(desktop_entries=[dict(identity["desktop_entries"][0], Exec=plan["command"]+" --no-sandbox")])):
            with self.assertRaises(ValueError):
                media["validate_identity"](dict(identity, **delta), plan, "old")

    def test_request_format_and_replay_scope(self):
        obj = dict(image="52501223408 " + "a"*40 + " " + "b"*64 + " 1869017088", apps=["switchhosts"], attempt=1)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "input"
            path.write_text(json.dumps(obj))
            self.assertEqual(media["request"](path), obj)
            for change in (dict(image=obj["image"]+"\n"), dict(apps=["switchhosts", "switchhosts"]),
                           dict(apps=["another-redis-desktop-manager"]), dict(apps=["rubick"]), dict(extra="argv"),
                           dict(attempt=True), dict(apps=[])):
                path.write_text(json.dumps(dict(obj, **change)))
                with self.assertRaises(ValueError):
                    media["request"](path)
            with self.assertRaises(ValueError):
                media["prepare"]("switchhosts", Path(temp))

    def test_apt_refuses_extra_changes_or_wrong_target(self):
        text = "Inst switch-hosts [5.0.3] (5.0.4 local-deb [amd64])\nConf switch-hosts (5.0.4 local-deb [amd64])\n"
        self.assertTrue(guest.apt_plan(text, "switch-hosts", "5.0.4", False))
        for bad in (text + "Remv libgtk-3-0\n", text + "Inst extra\n", text.replace("5.0.4", "5.0.40"),
                    text.replace("switch-hosts", "wrong"), "", "Purg switch-hosts\n"):
            self.assertFalse(guest.apt_plan(bad, "switch-hosts", "5.0.4", False))
        self.assertTrue(guest.apt_plan("Remv tinyrdm [1.2.7]", "tinyrdm", None, True))
        self.assertFalse(guest.apt_plan("Remv tinyrdm [1.2.7]\nRemv unrelated", "tinyrdm", None, True))

    def test_verified_submission_requires_fresh_order_and_stops_on_focus_loss(self):
        row = dict(events=host.order("new")[:3], qmp_readonly=True)
        vm = types.SimpleNamespace(report={"new": row}, flags=["-S", "-smbios", host.DMI+"new"], key=Mock())
        with patch.dict(sys.modules, {"owner_probe": types.SimpleNamespace(ci_only=lambda: True)}), \
                patch.object(host, "records", side_effect=[row["events"], row["events"] + ["focus-lost"]]):
            with self.assertRaises(RuntimeError):
                host.authorize(vm, "new", "a"*20)
            vm.key.assert_called_once_with("a")
            with self.assertRaises(RuntimeError):
                host.authorize(vm, "new", "a"*20)
            self.assertNotIn("a"*20, json.dumps(vm.report))

    def test_only_fixed_guest_fields_leave_vm(self):
        row = dict(offline=True, outcome="dependency", mentioned_libraries=["libwebkit2gtk-4.1-0"])
        self.assertEqual(row, host.checked(row))
        for delta in (dict(token="unexpected"), dict(title="not permitted"), dict(mentioned_libraries=["private"]),
                      dict(offline=1), dict(profile_files=True), dict(outcome="random"), dict(width=-1)):
            with self.assertRaises(RuntimeError):
                host.checked(dict(row, **delta))

    def test_absent_catalog_profiles_or_sandbox_proof_cannot_pass(self):
        report = complete_result()
        self.assertTrue(host.complete(report))
        for phase, key, val in (("old", "renderer_restricted", False), ("old", "filtered", 1),
                                ("new", "window_stable", False), ("new", "profile_files", 0),
                                ("new", "previous_intact", False), ("new", "bad_archive_rejected", False),
                                ("new", "sandbox_disabled", True), ("remove", "catalog_hit", False),
                                ("remove", "marker_retained", False), ("remove", "profile_retained", False)):
            data = copy.deepcopy(report)
            data[phase]["guest"][key] = val
            self.assertFalse(host.complete(data), key)
        report["remove"] = {"events": [], "failure": "no-catalog"}
        self.assertFalse(host.complete(report))

    def test_immutable_inputs_and_workflow_boundaries(self):
        workflow = (ROOT / ".github/workflows/ming-27-release-domestic.yml").read_text()
        self.assertIn("paths: ['tools/vm27/domestic-request']", workflow)
        self.assertNotIn("workflow_dispatch", workflow)
        self.assertIn("unshare --net -- env -i", workflow)
        self.assertEqual(workflow.count("GH_TOKEN:"), 1)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("${{ runner.temp }}/domestic-report.json", workflow)
        self.assertNotIn("upload-artifact@v", workflow)
        source = (ROOT / "tools/vm27/domestic_guest.py").read_text()
        self.assertIn('runpy.run_path(STORE, run_name="__main__")', source)
        self.assertNotIn("sudo", source)
        self.assertNotIn("SIGTERM", source)
        self.assertNotIn("--no-sandbox", source)
        self.assertNotIn("pkexec /usr/bin/apt", source)
        self.assertIn('owner["inspect_prompt"]', source)
        self.assertIn('["/usr/bin/apt-get", "-s", "--no-download"', source)
        self.assertIn('os.listdir("/sys/class/net")', source)


class WebKitDependencyTest(unittest.TestCase):
    def test_cache_request_is_opt_in_only_for_approved_targets(self):
        obj = dict(image="52510475308 " + "a"*40 + " " + "b"*64 + " 1869520896",
                   apps=["switchhosts"], attempt=2, dependencies="webkit41")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "input"
            path.write_text(json.dumps(obj))
            self.assertEqual(media["request"](path), obj)
            for change in (dict(apps=["tiny-rdm"]), dict(apps=["rubick"]), dict(apps=["rubick", "tiny-rdm"]),
                           dict(dependencies="anything"), dict(dependencies=None)):
                path.write_text(json.dumps(dict(obj, **change)))
                with self.assertRaises(ValueError):
                    media["request"](path)

    def test_signed_index_requires_expected_suite_validity_and_amd64_packages(self):
        sample = ("Origin: Debian\nCodename: trixie-security\nArchitectures: all amd64 arm64\n"
                  "Date: Tue, 29 Dec 2026 00:00:00 UTC\nValid-Until: Tue, 05 Jan 2027 00:00:00 UTC\n"
                  "SHA256:\n " + "a"*64 + "      321 main/binary-amd64/Packages\n"
                  " " + "b"*64 + " 32 main/binary-amd64/Packages.xz\n")
        parse = host.DEPS["signed_index"]
        now = 1798544221
        self.assertEqual(parse(sample, "trixie-security", now)[:2], ("a"*64, 321))
        for value in (sample.replace("Debian", "unknown"), sample.replace("trixie-security", "trixie"),
                      sample.replace("05 Jan 2027", "05 Jan 2026"), sample.replace("amd64", "i386"),
                      sample.replace("Valid-Until:", "Unknown:")):
            with self.assertRaises(RuntimeError):
                parse(value, "trixie-security", now)

    def test_additive_solver_and_cache_files_cannot_replace_existing_packages(self):
        deps = host.DEPS
        before = deps["inventory"](b"Package: libc6\nStatus: install ok installed\nVersion: 2.41-1\nArchitecture: amd64\n")
        self.assertEqual(before, {"libc6": ["2.41-1", "amd64"]})
        root = deps["ROOT"]
        text = f"Inst {root} (2.50 Debian-Security:13/stable-security [amd64])\n"
        self.assertEqual(deps["planned"](text, before), {root: "2.50"})
        for extra in ("Remv libc6", "Purg other", "Inst libc6 (2.42 x)", "Inst libc6 [2.41-1] (2.42 x)", text):
            with self.assertRaises(RuntimeError):
                deps["planned"](text + extra, before)
        row = dict(package=root, architecture="amd64", sha256="a"*64, version="2.50", size=124,
                   file=root+"_2.50_amd64.deb")
        deps["validate_archives"]([row], before)
        for delta in (dict(architecture="arm64"), dict(file="../other.deb"), dict(size=0),
                      dict(sha256="a"*63), dict(version="2.51"), dict(file=root+"_2.50_amd64.deb/..")):
            with self.assertRaises(RuntimeError):
                deps["validate_archives"]([dict(row, **delta)], before)
        with self.assertRaises(RuntimeError):
            deps["validate_archives"]([row, row], before)

    def test_guest_requires_matching_actions_and_versions_for_each_package(self):
        expected = {"tinyrdm": "1.2.6", "libwebkit2gtk-4.1-0": "2.50"}
        lines = [f"{action} {n} ({v} local [amd64])" for action in ("Inst", "Conf") for n, v in expected.items()]
        text = "\n".join(lines)
        self.assertTrue(guest.cache_plan(text, expected))
        for bad in (text+"\nRemv libc6", text.replace("2.50", "2.51"), "\n".join(lines[1:]),
                    text+"\n"+lines[-1], text+"\nInst extra (1.0 test)", text.replace(" (2.50", " [2.49] (2.50")):
            self.assertFalse(guest.cache_plan(bad, expected))
        self.assertEqual(guest.apt_error("Depends: library but it is not installable"), "no-candidate")
        self.assertEqual(guest.apt_error("E: Unable to fetch some archives"), "missing-archive")

    def test_prefetch_never_substitutes_for_authorized_on_demand_install(self):
        report = complete_result()
        report["dependency_cache"] = dict(archives=[{}], installed_by_store_transaction=True)
        for stage in guest.PHASES:
            report[stage]["expected_installed_set"] = True
        old = report["old"]["guest"]
        old.update(apt_only_target=False, cache_count=1, apt_actions=4,
                   cache_verified=True, dependency_plan_exact=True)
        self.assertTrue(host.complete(report))
        for key in ("cache_verified", "dependency_plan_exact", "authenticated"):
            old[key] = False
            self.assertFalse(host.complete(report))
            old[key] = True
        report["new"]["expected_installed_set"] = False
        self.assertFalse(host.complete(report))
        report["new"]["expected_installed_set"] = True
        report["dependency_cache"]["installed_by_store_transaction"] = False
        self.assertFalse(host.complete(report))

    def test_switchhosts_uses_both_exact_roots(self):
        deps = host.DEPS
        targets = ("libwebkit2gtk-4.1-0", "libayatana-appindicator3-1")
        self.assertEqual(deps["TARGETS"], {"tiny-rdm": targets[:1], "switchhosts": targets})
        rows = [dict(package=k, architecture="amd64", sha256="a"*64, version="3.2", size=100,
                     file=k+"_3.2_amd64.deb") for k in targets]
        lines = [f"Inst {k} (3.2 Debian:13 [amd64])" for k in targets]
        for i in (0, 1):
            with self.assertRaises(RuntimeError):
                deps["planned"](lines[i], {}, "switchhosts")
            with self.assertRaises(RuntimeError):
                deps["validate_archives"]([rows[i]], {}, "switchhosts")
        self.assertEqual(set(deps["planned"]("\n".join(lines), {}, "switchhosts")), set(targets))
        deps["validate_archives"](rows, {}, "switchhosts")
        with self.assertRaises(RuntimeError):
            deps["validate_archives"](rows, {}, "rubick")


class LaunchEvidenceTest(unittest.TestCase):
    def test_immutable_launcher_modes_and_digests_from_tar_stream(self):
        plan = media["plan"]("picgo")[2]
        raw = io.BytesIO()
        with tarfile.open(mode="w", fileobj=raw) as out:
            for path in ("./usr/share/applications/PicGo.desktop", "./opt/PicGo/PicGo",
                         "ignored/token"):
                member = tarfile.TarInfo(path)
                member.size, member.mode = 4, 0o775
                out.addfile(member, io.BytesIO(b"abcd"))
        raw.seek(0)
        with tarfile.open(mode="r|", fileobj=raw) as archive:
            result = media["inspect_payload"](archive, plan)
        self.assertEqual(set(result), {"desktop", "program", "parents_safe"})
        self.assertEqual(result["program"]["path"], "/opt/PicGo/PicGo")
        self.assertEqual(result["program"]["mode"], "0o775")
        self.assertEqual(result["program"]["sha256"], hashlib.sha256(b"abcd").hexdigest())

    def test_diagnostic_equivalence_never_satisfies_command_or_mode(self):
        data = complete_result()["old"]["guest"]
        guest.entry_checks(data)
        for key, reason in (("desktop_owned", "desktop-owner"), ("desktop_no_shadow", "desktop-shadow"),
                            ("desktop_digest", "desktop-digest"), ("binary_owned", "binary-owner"),
                            ("binary_root", "binary-owner"), ("binary_digest", "binary-digest"),
                            ("binary_path", "binary-path"), ("binary_safe_mode", "binary-mode"),
                            ("desktop_sandbox_disabled", "sandbox-disabled"), ("gio_command_exact", "desktop-command"),
                            ("gio_created", "desktop-invisible"), ("gio_dbus", "desktop-dbus"),
                            ("gio_executable_exact", "desktop-command"), ("binary_dpkg_search", "binary-owner")):
            changed = dict(data, **{key: not data[key]})
            with self.assertRaisesRegex(RuntimeError, reason):
                guest.entry_checks(changed)
            self.assertFalse(host.accepted(changed, "old"))

    def test_exact_quoted_glib_field_is_only_accepted_for_reviewed_yank_note(self):
        plan = media['plan']('yank-note')[2]
        command = plan['command']
        field = '"/opt/Yank'
        self.assertTrue(guest.quoted_executable_field(plan, command, field))
        self.assertFalse(guest.quoted_executable_field(plan, command + ' --no-sandbox', field))
        self.assertFalse(guest.quoted_executable_field(dict(plan, app='picgo'), command, field))
        self.assertFalse(guest.quoted_executable_field(plan, command, '/opt/other'))
        data = dict(complete_result()['old']['guest'], gio_executable_exact=False,
                    gio_quoted_field_compatible=True)
        guest.entry_checks(data, 'yank-note')
        with self.assertRaisesRegex(RuntimeError, 'desktop-command'):
            guest.entry_checks(data, 'picgo')
        with self.assertRaisesRegex(RuntimeError, 'desktop-command'):
            guest.entry_checks(dict(data, gio_command_exact=False), 'yank-note')
        self.assertTrue(host.accepted(data, 'old', app='yank-note'))
        self.assertFalse(host.accepted(data, 'old', app='picgo'))

    def test_only_single_package_owner_accepted(self):
        path = "/usr/local/bin/tiny-rdm"
        for prefix, ok in (("tinyrdm", True), ("tinyrdm:amd64", True), ("other", False),
                           ("tinyrdm, other", False), ("tinyrdm:arm64", False)):
            with patch.object(guest, "check", {"run": lambda *a, **kw: prefix + ": " + path}, create=True):
                self.assertEqual(guest.single_owner(path, "tinyrdm"), ok)

    def test_switchhosts_can_request_signed_dependencies(self):
        workflow = (ROOT / ".github/workflows/ming-27-release-domestic.yml").read_text()
        self.assertIn("install --no-install-recommends squashfs-tools xorriso", workflow)
        self.assertIn("matrix.app == 'switchhosts'", workflow)
        self.assertIn('/dependencies.py fetch "$DOMESTIC_APP"', workflow)
        self.assertEqual(set(media["EXECUTABLES"]), set(media["PILOT"]))


class PublisherStaticGate(unittest.TestCase):
    def test_http_diagnostic_never_copies_private_error_context(self):
        from urllib.error import HTTPError
        error = HTTPError('https://example.invalid/private-test-token', 429, 'private-test-body', {}, None)
        output = {}
        media['record_failure'](output, 'release-metadata', error)
        self.assertEqual(output, {'failure': 'HTTPError', 'failure_stage': 'release-metadata',
                                  'rejections': ['verification-failed'], 'http_status': 429})


    def test_static_request_has_no_image_and_excludes_blocked_apps(self):
        obj = dict(mode="static", apps=sorted(media["REVIEW"]), attempt=1)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "input"
            path.write_text(json.dumps(obj))
            self.assertEqual(media["request"](path), obj)
            for change in (dict(apps=["tiny-rdm"]), dict(apps=["rubick"]), dict(apps=["switchhosts"]),
                           dict(apps=["motrix", "motrix"]), dict(image="not-allowed")):
                path.write_text(json.dumps(dict(obj, **change)))
                with self.assertRaises(ValueError):
                    media["request"](path)
        workflow = (ROOT / ".github/workflows/ming-27-release-domestic.yml").read_text()
        static = workflow.split("  inspect:\n")[1].split("  offline:\n")[0]
        self.assertIn("--static", static)
        for key in ("sudo ", "gh run", "GH_TOKEN", "domestic_probe.py", "kvm", "genisoimage"):
            self.assertNotIn(key, static)

    def test_archive_policy_does_not_accept_shells_links_or_nonroot_programs(self):
        plan = media["plan"]("yank-note")[2]
        desktop = "[Desktop Entry]\nName=Yank Note\nType=Application\nExec=" + plan["command"] + "\n"
        self.assertTrue(media["exact_desktop"](desktop.encode(), plan))
        for altered in (desktop.replace('"/opt/Yank Note/yank-note"', '/usr/bin/sh'),
                        desktop + "Exec=/bin/sh\n", desktop + "DBusActivatable=true\n",
                        desktop + "[Desktop Action Other]\nExec=/bin/sh\n",
                        desktop.replace("%U", "--no-sandbox %U")):
            self.assertFalse(media["exact_desktop"](altered.encode(), plan))
        raw = io.BytesIO()
        elf = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00\x3e\x00" + bytes(44)
        with tarfile.open(mode="w", fileobj=raw) as out:
            for path, mode, content in (("usr/share/applications/yank-note.desktop", 0o644, desktop.encode()),
                                        ("opt/Yank Note/yank-note", 0o755, elf)):
                member = tarfile.TarInfo(path)
                member.size, member.mode = len(content), mode
                out.addfile(member, io.BytesIO(content))
        raw.seek(0)
        with tarfile.open(mode="r|", fileobj=raw) as archive:
            fields = media["inspect_payload"](archive, plan)
        self.assertFalse(media["payload_rejections"](fields, plan))
        for kind in ("program", "desktop"):
            for change in (dict(uid_root=False), dict(gid_root=False), dict(mode="0o775"),
                           dict(mode="0o4755"), dict(regular=False), dict(symlink=True), dict(path="/bin/sh"),
                           dict(sha256="wrong"), {"amd64_elf" if kind == "program" else "exact_entry": False}):
                altered = copy.deepcopy(fields)
                altered[kind].update(change)
                self.assertTrue(media["payload_rejections"](altered, plan))
        self.assertTrue(media["payload_rejections"](dict(fields, parents_safe=False), plan))

    def test_vm_requires_matching_static_run(self):
        sample = dict(image="52510475308 " + "c"*40 + " " + "d"*64 + " 1869520896",
                      apps=["yank-note", "marktext"], attempt=1)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "request"
            for bad in ({}, {"static_run": "12345678"}, {"static_run": True},
                        {"static_run": 22222222, "apps": ["tiny-rdm"]},
                        {"static_run": 22222222, "apps": ["switchhosts", "motrix"]}):
                path.write_text(json.dumps(dict(sample, **bad)))
                with self.assertRaises(ValueError):
                    media["request"](path)
            path.write_text(json.dumps(dict(sample, static_run=52520270218)))
            self.assertEqual(media["request"](path)["apps"], sample["apps"])
        flow = (ROOT / ".github/workflows/ming-27-release-domestic.yml").read_text()
        self.assertIn('gh run download "$STATIC_RUN"', flow)
        self.assertIn('.name==$job and .conclusion=="success"', flow)
        self.assertLess(flow.index('proof "$DOMESTIC_APP"'), flow.index('gh run download "$run"'))

    def test_prior_evidence_is_per_application_and_rejects_changed_release(self):
        app, releases, data = media["plan"]("picgo")
        proof = dict(plan=data, static_only=True, eligible=True, metadata_verified=True,
                     host_executed_packages=False, installed=False, runtime_tested=False,
                     source_license_hashes_verified=True)
        for key, release in zip(("old", "new"), releases):
            row = dict(regular=True, symlink=False, uid_root=True, gid_root=True, sha256="e"*64)
            proof[key] = dict(asset_id=release["asset_id"], url=release["url"], rejections=[],
                              source_license=release["source_license"],
                              download=dict(bytes=data[key]["size"], sha256=data[key]["sha256"],
                                            final_host="release-assets.githubusercontent.com"),
                              payload=dict(parents_safe=True,
                                           desktop=dict(row, mode="0o644", exact_entry=True,
                                                        path="/usr/share/applications/PicGo.desktop"),
                                           program=dict(row, mode="0o755", amd64_elf=True, path=data["executable"])))
        self.assertTrue(media["verify_report"](proof, "picgo", True)["eligible"])
        with self.assertRaises(ValueError):
            media["verify_report"](proof, "motrix", True)
        for change in (dict(asset_id=13), dict(url="https://example.net"),
                       dict(rejections=["desktop-owner"]), dict(failure="unknown"),
                       dict(download=dict(proof["new"]["download"], sha256="0"*64))):
            modified = copy.deepcopy(proof)
            modified["new"].update(change)
            with self.assertRaises(ValueError):
                media["verify_report"](modified, "picgo", True)

    def test_electron_renderer_is_measured_and_not_assumed(self):
        self.assertEqual(guest.ELECTRON | guest.WEBKIT, set(media["EXECUTABLES"]))
        self.assertFalse(guest.WEBKIT & guest.ELECTRON)
        for values in ({}, {"unreadable": 1}, {"no_new_privs": 1}, {"filtered": 1}, {"disabled": 1}):
            counts = dict(no_new_privs=2, filtered=2, unreadable=0, disabled=0, renderer_comm=2)
            counts.update(values)
            response = dict(renderer_count=2, renderer_restricted=True, process_diagnostics=counts)
            with patch.object(guest, "driver", {"renderer_status": Mock(return_value=response)}, create=True):
                self.assertEqual(guest.status_counts({12: "fixture"}, "picgo")["renderer_restricted"], not values)
        with self.assertRaises(RuntimeError):
            guest.status_counts({}, "rubick")

    def test_gio_launch_keeps_the_quoted_official_path(self):
        plan = media["plan"]("yank-note")[2]
        self.assertEqual(plan["executable"], "/opt/Yank Note/yank-note")
        self.assertEqual(plan["command"], '"/opt/Yank Note/yank-note" %U')
        source = (ROOT / "tools/vm27/domestic_guest.py").read_text()
        self.assertNotIn("shlex", source)
        self.assertNotIn("shell=True", source)
        self.assertIn("info.launch([], None)", source)
        self.assertIn("info.get_executable() == program", source)
