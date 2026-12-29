"""No network, real media, GTK or AppImages. Exercise public pins and fail-closed VM predicates."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/portable-vm27"
sys.path.insert(0, str(HERE))
import portable_guest as guest
import portable_scope as scope
sys.path.pop(0)


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.sha = "b" * 40
        self.plan = scope.plan("fuse", self.sha)

    def test_immutable_inputs_no_new_asset_on_disk(self):
        self.assertEqual(self.plan["old"]["tag"], "v1.37.2")
        self.assertEqual(self.plan["new"]["tag"], "v1.38.0")
        self.assertNotEqual(self.plan["new"]["executable_sha256"], self.plan["old"]["executable_sha256"])
        self.assertEqual(len(scope.PROOFS), 2)
        self.assertEqual(scope.HOSTS, ("api.github.com", "release-assets.githubusercontent.com"))
        with patch.object(Path, "read_bytes", return_value=b"{}"), self.assertRaises(scope.static.Refused):
            scope.plan("extract", self.sha)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(scope.static.Refused):
                scope.prior(Path(tmp), "fuse")
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_archive_approval_is_not_a_blanket_world_writable_exception(self):
        report = json.loads((HERE / "reviews/52567225170.json").read_bytes())
        for stage in ("previous", "current"):
            data = report["versions"][stage]["analysis"]["programs"][0]["image_audit"]["world_writable"]
            scope.check_modes(stage, data)
            with self.assertRaises(scope.static.Refused):
                scope.check_modes(stage, dict(data, truncated=True))
            data["paths_by_mode_and_role"]["-rwxrwxrwx executable"][0] = "usr/bin/saber"
            with self.assertRaises(scope.static.Refused):
                scope.check_modes(stage, data)

    def test_request_cannot_choose_hosts_binaries_or_paths(self):
        req = dict(image=f"52567225171 {self.sha} {'a'*64} 1234567890", attempt=1, modes=["fuse", "extract"])
        self.assertEqual(req, scope.request(req))
        for bad in (dict(image="old"), dict(image=req["image"] + "\n"), dict(attempt=True),
                    dict(modes=["extract", "extract"]), dict(modes=[]), dict(modes=["auto"]),
                    dict(url="https://untrusted.invalid"), dict(app="unknown")):
            with self.assertRaises(scope.static.Refused):
                scope.request(dict(req, **bad))

    def test_exact_preview_and_original_desktop_identity(self):
        plan = self.plan
        files = guest.paths(plan)
        self.assertIn(plan["old"]["sha256"], files["desktop"].name)
        self.assertIn(plan["new"]["sha256"], files["new"].name)
        self.assertEqual(files["old"].parent, files["new"].parent)
        fields = ["更新 Saber · amd64 · 个人 AppImage", "当前 1.37.2 → 1.38.0 · 34,413,048 字节",
                  "SHA256 " + plan["new"]["sha256"], "位置 " + str(files["meta"].parent),
                  "https://github.com/saber-notes/saber/releases/tag/v1.38.0", "未验证厂商签名", "个人文件"]
        self.assertTrue(guest.preview_matches("\n".join(fields), plan))
        for field in fields:
            self.assertFalse(guest.preview_matches("\n".join(v for v in fields if v != field), plan))

    def test_actual_mount_and_private_extraction_are_distinct(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            exe = root / "usr/bin/saber"
            exe.parent.mkdir(parents=True, mode=0o755)
            exe.write_bytes(b"synthetic")
            exe.chmod(0o755)
            mount = {"target": str(root), "fstype": "fuse.saber", "options": "ro,nosuid,nodev"}
            uid = os.getuid()
            self.assertEqual(guest.launch_mode(exe, root, mount, "fuse", uid), 0o700)
            with self.assertRaises(RuntimeError):
                guest.launch_mode(exe, root, dict(mount, options="rw,nosuid"), "fuse", uid)
            with self.assertRaises(RuntimeError):
                guest.launch_mode(exe, root, mount, "extract", uid)
            ext = dict(mount, target="/", fstype="ext4", options="rw")
            self.assertEqual(guest.launch_mode(exe, root, ext, "extract", uid), 0o700)
            for change, mode in ((exe, 0o777), (exe.parent, 0o777), (root, 0o755)):
                before = change.stat().st_mode & 0o777
                change.chmod(mode)
                with self.assertRaises(RuntimeError):
                    guest.launch_mode(exe, root, ext, "extract", uid)
                change.chmod(before)
            with self.assertRaises(RuntimeError):
                guest.launch_mode(exe, root, ext, "extract", uid + 1)

    def test_only_real_clicked_signal_releases_final_consent(self):
        events = []
        class Button:
            def connect_after(self, signal, callback):
                self.callback = callback
                self.signal = signal

        button = Button()
        ui = NS(carrier=lambda: True, relay_routes=lambda: True, click=lambda w: events.append("activate"),
                Gtk=NS(Window=NS(list_toplevels=lambda: [NS(get_mapped=lambda: True)])),
                labels=lambda _: [], button=lambda *_: button)
        with patch.multiple(guest, create=True, ui=ui, phase="new", pair=self.plan,
                            base=NS(mark=events.append), Adw=NS(ApplicationWindow=NS)), \
                patch.object(guest, "preview_matches", return_value=True), patch.object(guest, "apps", return_value=set()):
            driver = guest.Driver()
            driver.go("connect", "panel")
            driver.step()
            self.assertEqual(events, ["activate"])
            self.assertEqual(button.signal, "clicked")
            button.callback(button)
            self.assertEqual(events, ["activate", "approved"])
            with self.assertRaises(RuntimeError):
                button.callback(button)

    def test_network_phase_rejects_any_running_copy(self):
        with patch.multiple(guest, phase="new", create=True), patch.object(guest, "apps", return_value={1001}):
            with self.assertRaisesRegex(RuntimeError, "unexpected-launch"):
                guest.Driver().step()

    def test_workflow_binds_real_iso_and_exports_no_payload(self):
        flow = (ROOT / ".github/workflows/ming-27-portable-vm.yml").read_text()
        for word in ("tools/qa/portable-vm27/request.json", "persist-credentials: false", "actions: read",
                     "contents: read", "git -C pinned-portable-source rev-parse HEAD", "sudo timeout", "env -i",
                     "ming27-release-$sha", "portable_scope.py prior", ".current_prefetched==false",
                     ".old.guest.verified_runtime==$mode", ".reopen.guest.verified_runtime==$mode"):
            self.assertIn(word, flow)
        self.assertEqual(flow.count("github.token"), 1)
        self.assertNotIn("workflow_dispatch", flow)
        archive = flow.split("uses: actions/upload-artifact@")[1].split("path: |")[1].split("if-no-files-found")[0]
        self.assertEqual(archive.splitlines()[1:], [
            "            ${{ runner.temp }}/portable-report.json",
            "            ${{ runner.temp }}/objects/prior.json", "          "])
        self.assertEqual(tuple(guest.PHASES), ("old", "new", "reopen", "remove"))
        self.assertTrue(all(len(events) <= 10 for events in guest.PHASES.values()))

    def test_update_sequence_rechecks_old_version_and_waits_for_disconnect(self):
        plan, events, checked = self.plan, [], []
        text = "\n".join(["更新 Saber · amd64 · 个人 AppImage", "当前 1.37.2 → 1.38.0 · 34,413,048 字节",
                         "SHA256 " + plan["new"]["sha256"], "位置 " + str(guest.paths(plan)["meta"].parent),
                         "https://github.com/saber-notes/saber/releases/tag/v1.38.0", "未验证厂商签名", "个人文件"])
        status = ["可更新", str(guest.paths(plan)["old"])]
        final = ["已更新。", "已是商店当前版本", str(guest.paths(plan)["new"])]
        class Button:
            callback = None

            def connect_after(self, signal, callback):
                self.callback = callback

        def labels(_):
            if driver.state in ("preview", "review", "connect"):
                return [text]
            return final if driver.state == "transfer" else status

        confirmed = Button()
        def click(button):
            if button is confirmed:
                self.assertEqual(driver.state, "confirm-click")
                confirmed.callback(button)

        ui = NS(Gtk=NS(Window=NS(list_toplevels=lambda: [NS(get_mapped=lambda: True)])),
                carrier=lambda: driver.state in ("connect", "transfer"),
                relay_routes=lambda: True, click=click, labels=labels,
                button=lambda _, t: confirmed if t == "确认更新" else None if t in ("预览更新", "重试检查")
                and driver.state == "transfer" else Button())
        with patch.multiple(guest, create=True, ui=ui, phase="new", pair=plan, Adw=NS(ApplicationWindow=NS),
                            base=NS(mark=events.append, finish=events.append)), \
                patch.object(guest, "apps", return_value=set()), patch.object(guest, "installed", checked.append):
            driver = guest.Driver()
            driver.go("status", "panel")
            for expected in ("preview", "cancelled", "review", "connect", "transfer", "disconnect"):
                driver.step()
                self.assertEqual(driver.state, expected)
            driver.step()
        self.assertEqual(checked, ["old", "new"])
        self.assertEqual(events, list(guest.PHASES["new"][2:]))

    def test_launch_required_evidence_and_strict_failure_fields(self):
        complete = {k: True for k in guest.REQUIRED}
        complete.update(application_pid=4567, single_arg=True, samples=17)
        self.assertTrue(guest.verified_launch(complete, 4567))
        self.assertFalse(guest.verified_launch(complete, 4568))
        for key in guest.REQUIRED:
            self.assertFalse(guest.verified_launch(dict(complete, **{key: False}), 4567))
        for bad in (dict(args="unsafe"), dict(application_pid=True), dict(same_start=1),
                    dict(samples=2**16), dict(exit_signal=-1), dict(single_arg="abc")):
            with self.assertRaises(RuntimeError):
                guest.verified_launch(dict(complete, **bad), 4567)

    def test_window_timeout_is_not_inferred_to_be_an_exit(self):
        data = {}
        for key, reason in (
            (None, "no-click"), ("clicked", "no-process-observed"), ("manager_seen", "no-window"),
            ("executable_seen", "no-window-pid"), ("x11_pid", "not-viewable"),
            ("x11_visible", "undersized"), ("x11_bounds", "unstable-window"),
            ("stable_identity", "not-painted")):
            if key:
                data[key] = True
            self.assertEqual(guest.failure_code(data), reason)
        self.assertEqual(guest.failure_code(dict(clicked=True, container_seen=True, process_lost=True)),
                         "process-lost")
        self.assertEqual(guest.exit_fields(127 << 8), {"exit_observed": True, "exit_code": 127})
        self.assertEqual(guest.exit_fields(11), {"exit_observed": True, "exit_signal": 11})

    def test_kernel_identity_and_digest_before_a_window_exists(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp) / "3456"
            proc.mkdir()
            body = b"synthetic-fake-elf"
            (proc / "exe").write_bytes(body)
            values = ["S", "234"] + ["0"] * 48
            values[19] = "789"
            (proc / "stat").write_text("3456 (synthetic (demo)) " + " ".join(values))
            self.assertEqual(guest.process_stat(proc), (789, 234, False, 0))
            info = (proc / "exe").stat()
            obj = guest.Launch.__new__(guest.Launch)
            obj.stage = "old"
            obj.container = Path("/synthetic/pinned.AppImage")
            obj.data, obj.checked = {}, {}
            (proc / "environ").write_bytes(b"APPIMAGE=/synthetic/pinned.AppImage\0SECRET=never-export\0")
            with patch.object(guest, "hash_file", lambda p: hashlib.sha256(p.read_bytes()).hexdigest()), \
                    patch.object(guest, "pair", self.plan, create=True):
                self.assertFalse(obj.probe_elf(proc, 789, info))
                self.plan["old"]["executable_sha256"] = hashlib.sha256(body).hexdigest()
                obj.checked.clear()
                self.assertFalse(obj.probe_elf(proc, 123, info))
                self.assertTrue(obj.probe_elf(proc, 789, info))
                self.assertEqual(obj.data["application_pid"], 3456)
                self.assertNotIn("never-export", json.dumps(guest.report_fields(obj.data)))
                self.assertFalse(guest.verified_launch(obj.data, 3456))

    def test_painted_requires_both_tones_inside_content_bounds(self):
        inner = NS(width=760, height=532)
        image = NS(size=(800, 600))
        image.crop = lambda rect: NS(convert=lambda _: inner if rect == (20, 50, 780, 582) else None)
        for dark, light, expected in ((0, 10000, False), (10000, 0, False), (50, 500, False), (500, 500, True)):
            inner.histogram = lambda: [dark] + [0] * 254 + [light]
            self.assertEqual(guest.painted(image), expected)

    def test_fallback_only_when_stopped_and_never_converts_original_failure(self):
        for stopped in (False, True):
            launch = NS(data={"clicked": True, "manager_seen": True, "process_lost": True},
                        stopped=lambda: stopped, finished=False)
            with patch.multiple(guest, create=True, phase="old", base=NS(data={})), \
                    patch.object(guest, "desktop_control") as control:
                driver = guest.Driver()
                driver.launch = launch
                driver.go("window", "no-window", -1)
                with self.assertRaisesRegex(RuntimeError, "process-lost"):
                    driver.step()
                self.assertEqual(control.call_count, int(stopped))
                self.assertTrue(launch.finished)
                self.assertFalse(guest.verified_launch(launch.data, 123))

    def test_control_is_ineligible_on_host_and_errors_are_not_exported(self):
        with self.assertRaises(RuntimeError):
            guest.desktop_control(None, {})
        raw = (b"/home/private-user/library: error while loading shared libraries: "
               b"libsecret-1.so.0: cannot open shared object file https://test.invalid/?secret=redact")
        fields = guest.control_fields(guest.classify(raw))
        self.assertEqual(fields, {"loader": True, "loader_libsecret-1": True})
        self.assertNotIn("redact", json.dumps(fields))
        self.assertEqual(guest.classify(b"Flutter error: Failed to create GL context"), {"graphics": True, "flutter": True})
        for invalid in ({"stderr": "secret"}, {"exit_signal": -1}, {"loader": "yes"}, {"loader_unknown": True}):
            with self.assertRaises(RuntimeError):
                guest.control_fields(invalid)

    def test_loader_reports_only_explicit_missing_version_and_provider_class(self):
        sample = (
            b"/home/private/demo: /lib/x86_64-linux-gnu/libc.so.6: version `GLIBC_2.9' not found (required by /home/x)\n"
            b"demo: /lib/x86_64-linux-gnu/libc.so.6: version `GLIBC_2.10' not found (required by /home/y)\n"
            b"demo: /tmp/.mount_Test123/lib/libstdc++.so.6: version 'GLIBCXX_3.4.10' not found\n"
            b"demo: /tmp/appimage_extracted_abc/lib/libstdc++.so.6: version 'CXXABI_1.3.9' not found\n"
            b"Informational GLIBC_9.98 does not identify a failure\n"
        )
        result = guest.control_fields(guest.classify(sample))
        self.assertEqual(result, {"abi": True, "missing_GLIBC_os": [2, 10],
                                  "missing_GLIBCXX_bundle": [3, 4, 10], "missing_CXXABI_bundle": [1, 3, 9]})
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(guest.classify(b"unsupported GLIBC_9.98"), {"abi": True})
        self.assertEqual(guest.classify(b"symbol lookup error: undefined symbol: private"),
                         {"abi": True, "loader": True, "undefined_symbol": True})
        missing = guest.classify(b"libmpv.so.2: cannot open shared object file: No such file or directory")
        self.assertTrue(missing["shared_object_missing"] and missing["loader_libmpv"])
        self.assertNotIn("abi", missing)

    def test_loader_report_cannot_embed_text_or_arbitrary_keys(self):
        for bad in ({"missing_GLIBC_os": "3.5"}, {"missing_GLIBC_os": [2, True]},
                    {"missing_GLIBC_os": [2, 10, 3, 4, 5]}, {"missing_CXXABI_unknown": [1000, 1]},
                    {"missing_GLIBC_sys": [2, 99]}, {"missing_OTHER_os": [2, 2]}):
            with self.assertRaises(RuntimeError):
                guest.control_fields(bad)
        localized = "demo: /other/private.so: 版本‘GCC_4.2.0’未找到".encode()
        self.assertEqual(guest.missing_versions(localized), {"missing_GCC_unknown": [4, 2, 0]})
