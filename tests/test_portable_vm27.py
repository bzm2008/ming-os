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
