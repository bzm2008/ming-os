"""Synthetic host, schema and failure-path checks. Never execute third-party code."""
import copy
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
                    sandbox_disabled=False, width=460, height=330, renderer_count=2,
                    no_new_privs=2, filtered=2, profile_files=3)
        result[phase] = dict(events=host.order(phase), guest=data, qmp_readonly=True,
                             disk_readback=True, hosts_and_policy_unchanged=True, root_journal_confirmed=True)
    return result


class OfflineDomesticTest(unittest.TestCase):
    def test_explicit_scope_only_and_consecutive_pins(self):
        self.assertEqual({"switchhosts", "tiny-rdm", "rubick"}, set(media["PILOT"]))
        for app_id in media["PILOT"]:
            app, releases, plan = media["plan"](app_id)
            self.assertEqual(app["architecture"], "amd64")
            self.assertEqual(set(plan[stage]["sha256"] for stage in ("old", "new")),
                             set(x["sha256"] for x in releases))
            self.assertNotEqual(plan["old"]["sha256"], plan["new"]["sha256"])
            self.assertNotIn("sandbox", plan["command"])
            self.assertFalse(app.get("requires_explicit_license_acceptance_for_runtime"))
            self.assertTrue(all(r.get("source_license") for r in releases))
        for app in ("another-redis-desktop-manager", "rustdesk", "reqable", "unknown"):
            with self.assertRaises(ValueError):
                media["plan"](app)

    def test_exact_command_and_architecture(self):
        plan = media["plan"]("rubick")[2]
        identity = dict(package="rubick", version="4.3.7", architecture="amd64",
                        desktop_entries=[dict(id="rubick.desktop", Type="Application", Exec=plan["command"])])
        media["validate_identity"](identity, plan, "old")
        for delta in (dict(architecture="arm64"), dict(version="4.3.8"), dict(package="other"),
                      dict(desktop_entries=identity["desktop_entries"] * 2),
                      dict(desktop_entries=[dict(identity["desktop_entries"][0], Exec=plan["command"]+" --no-sandbox")])):
            with self.assertRaises(ValueError):
                media["validate_identity"](dict(identity, **delta), plan, "old")

    def test_request_format_and_replay_scope(self):
        obj = dict(image="52501223408 " + "a"*40 + " " + "b"*64 + " 1869017088", apps=["tiny-rdm"], attempt=1)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "input"
            path.write_text(json.dumps(obj))
            self.assertEqual(media["request"](path), obj)
            for change in (dict(image=obj["image"]+"\n"), dict(apps=["tiny-rdm", "tiny-rdm"]),
                           dict(apps=["another-redis-desktop-manager"]), dict(extra="argv"),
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
        self.assertIn("path: ${{ runner.temp }}/domestic-report.json", workflow)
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
