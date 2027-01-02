"""No VM, application, system tool or credentials. All process/session facts are synthetic."""
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/brands27"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    for name in ("vm_guest", "vm_scope", "vm_evidence", "domestic_probe", "domestic_guest", "picker"):
        sys.modules.pop(name, None)
    runner = runpy.run_path(str(HERE / "vm_run.py"))
scope = runner["scope"]
guest = runner["vm_guest"]
base = guest.base
guest.configure()
MODE = "wps_install_remove_only"
PIN = ("52671562825 3f820701a94fb6cf2875575ecb33d93eef74b939 "
       "b99ac6a54d68a230f4a0b773bf880c00f2fb840d3f7dea6ff5be672b5e43646a 1882212352")
REQUEST = dict(brands=["wps"], image=PIN, attempt=1, wps_install_remove_only=True)


def plan():
    pin = scope.PINS["wps"]
    old = dict(version=pin["version"], size=pin["bytes"], sha256=pin["sha256"])
    return dict(app="wps", package="wps-office", legacy=False, old=old, new=dict(old))


class InventorySafety(unittest.TestCase):
    def test_fixed_inventory_base_and_malformed_components(self):
        join = runner["relative_children"]
        self.assertEqual(list(join("/example", ["first", "/second/file"])),
                         ["/example/first", "/example/second/file"])
        for bad in (["."], [".."], [""], ["/"], ["//root"], ["name/../other"],
                    ["first", "/first"], ["nested//two"], [42], ["secret"+chr(0)]):
            with self.assertRaises(RuntimeError):
                list(join("/example", bad))

    def test_no_filename_in_failure(self):
        fn = runner["deployment_readback"]
        for cause, label in (("monitored file size", "monitored file size"),
                             ("/never-export-this", "readback unavailable")):
            row = {"guest":{}}
            with patch.dict(fn.__globals__, sensitive_inventory=lambda _: {},
                            deployment_files=Mock(side_effect=RuntimeError(cause)), save=Mock()), \
                    self.assertRaises(RuntimeError):
                fn(SimpleNamespace(before_sensitive={}), Mock(), "old", row)
            self.assertEqual(row["inventory_refusal"], label)
            self.assertNotIn("never-export", json.dumps(row))


class Receipt(unittest.TestCase):
    def test_request_only_explicit_single_pinned_wps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.json"
            def read(**overrides):
                path.write_text(json.dumps(dict(REQUEST, **overrides)))
                return scope.request(path)
            self.assertEqual(read(), REQUEST)
            for bad in ({"brands": ["wps", "feishu"]}, {"brands": ["workbuddy"]}, {MODE: 1},
                        {MODE: False}, {MODE: None}, {"extra": 1}, {"attempt": True},
                        *({"image": PIN.replace(field, "1" * len(field))} for field in PIN.split())):
                with self.assertRaises(ValueError):
                    read(**bad)
            ordinary = dict(REQUEST)
            ordinary.pop(MODE)
            path.write_text(json.dumps(ordinary))
            self.assertEqual(scope.request(path), ordinary)
            with patch.dict(scope.PINS["wps"], {"sha256": "f"*64}), self.assertRaises(ValueError):
                read()

    def test_build_and_package_are_rechecked(self):
        _, sha, digest, size = PIN.split()
        build = dict(build_id="2700-release-3f820701a94f-20261230T033054Z",
                     source_commit=sha, iso_sha256=digest, iso_size=int(size))
        data = plan()
        scope.bind_deployment({}, build, data)
        self.assertNotIn(MODE, data)
        scope.bind_deployment(REQUEST, build, data)
        self.assertIs(data[MODE], True)
        for field in build:
            with self.assertRaises(ValueError):
                scope.bind_deployment(REQUEST, dict(build, **{field: "wrong"}), plan())
        for field in data["old"]:
            item = plan()
            item["old"][field] = item["new"][field] = "wrong"
            with self.assertRaises(ValueError):
                scope.bind_deployment(REQUEST, build, item)

    def test_guest_refuses_dropped_mode_or_remove_phase(self):
        marker = Mock()
        marker.lstat.return_value = SimpleNamespace(st_uid=0, st_nlink=1, st_mode=0o100644,
                                                   st_size=len(scope.WPS_BUILD))
        marker.resolve.return_value = marker
        marker.read_bytes.return_value = scope.WPS_BUILD.encode()
        special = dict(plan(), **{MODE: True})
        with patch.object(guest, "DEPLOY_MARK", marker), patch.object(guest.os.path, "lexists", return_value=True):
            for stage in ("old", "reopen"):
                self.assertTrue(guest.deployment_guard(special, scope.WPS_BUILD, stage))
            for item, build, stage in ((plan(), scope.WPS_BUILD, "old"), (special, "wrong", "old"),
                                       (special, scope.WPS_BUILD, "remove"), (special, scope.WPS_BUILD, "retry")):
                with self.assertRaises(RuntimeError):
                    guest.deployment_guard(item, build, stage)
        with patch.object(guest.os.path, "lexists", return_value=False), self.assertRaises(RuntimeError):
            guest.deployment_guard(special, scope.WPS_BUILD, "old")

    def test_order_no_launch_or_second_authorization(self):
        self.assertIn("launched", runner["order"]("old"))
        self.assertIn("launched", runner["order"]("reopen"))
        self.assertEqual(runner["deployment_order"]("old"),
                         ["session", "review", "authorization", "transaction", "done"])
        self.assertEqual(runner["deployment_order"]("reopen"), ["session", "done"])
        with self.assertRaises(RuntimeError):
            runner["deployment_order"]("remove")

    def test_static_entry_never_launches_even_if_called_via_old_hook(self):
        info = Mock()
        data = {}
        special = dict(plan(), **{MODE: True})
        check = {"run": Mock(return_value="dummy"), "vendor_processes": Mock(return_value={})}
        with patch.object(base, "phase", "old", create=True), patch.object(base, "check", check, create=True), \
                patch.object(guest, "watch_deployment"), patch.object(guest, "entry", return_value=info):
            guest.installed_entry_only(data, special)
            self.assertTrue(data["deployment_entry_only"])
            with self.assertRaisesRegex(RuntimeError, "deployment-boundary"):
                guest.launch(data, special)
        info.launch.assert_not_called()

    def test_launcher_and_service_sightings_stop(self):
        for exe, unit, key in (("/opt/kingsoft/wps-office/office6/wps", "", "deployment_process"),
                               ("/usr/bin/bash", "wps-agent.service loaded active running", "deployment_service")):
            data = {}
            fake = Path("/proc/777")
            with patch.object(guest.os, "listdir", return_value=["lo"]), \
                    patch.object(guest.os, "readlink", return_value=exe), \
                    patch.object(guest.Path, "iterdir", return_value=[fake]), \
                    patch.object(base, "check", {"run": Mock(return_value=unit)}, create=True), \
                    self.assertRaisesRegex(RuntimeError, "deployment-activity"):
                guest.watch_deployment(data)
            self.assertTrue(data[key])
            self.assertNotIn(exe, json.dumps(data))

    def test_simulation_rejects_purge_extra_operation_and_wrong_version(self):
        ok = "Remv wps-office [12.1.2.30327.AK.preread.sw]"
        for output in (ok, ok + "\nRemv other [1]", ok.replace("Remv", "Purg"), ok.replace("30327", "2")):
            with patch.object(guest.subprocess, "run", return_value=SimpleNamespace(
                    returncode=0, stdout=output)) as run:
                self.assertEqual(guest.simulate_wps_remove(), output == ok)
                self.assertEqual(run.call_args.args[0], ["/usr/bin/apt-get", "-s", "--no-download",
                    "--no-auto-remove", "remove", "wps-office"])


class ColdReview(unittest.TestCase):
    def test_installed_details_does_not_activate_remove_or_open(self):
        data = {"deployment_installed_tab": True, "deployment_card": True}
        class Main:
            def get_mapped(self): return True
            def is_active(self): return True
        class Row:
            _detail_item = dict(app_id="wps", source_id="vendor-official", package_name="wps-office",
                                installation_mode="user-provided", vendor_homepage="https://linux.wps.cn/",
                                version=None, _installed_state=dict(installed=True, architecture="amd64",
                                                                    version=guest.picker.VERSION))
        main = Main()
        main.get_application = lambda: SimpleNamespace(get_is_remote=lambda: False)
        review = object.__new__(guest.DeploymentSession)
        review.finish_review = Mock(return_value=False)
        review.start = guest.time.monotonic()
        adw = SimpleNamespace(ApplicationWindow=Main, ActionRow=Row)
        gtk = SimpleNamespace(Window=SimpleNamespace(list_toplevels=lambda: [main]))
        ui = {"mapped": lambda _: [Row()], "activate": Mock(),
              "button": Mock(return_value=SimpleNamespace(store_action="remove"))}
        with patch.multiple(base, create=True, Gtk=gtk, Adw=adw, ui=ui, data=data,
                            owner={"focused_agent": lambda: False},
                            check={"run": Mock(return_value=str(guest.os.getpid()))}):
            self.assertFalse(review.cold_review())
        self.assertTrue(data["deployment_exact_version"])
        self.assertTrue(data["deployment_remove_button"])
        self.assertFalse(data["deployment_version_bound"])
        ui["activate"].assert_not_called()
        ui["button"].assert_called_once()
        self.assertEqual(ui["button"].call_args.args[1], "卸载")

    def test_report_always_holds_unreviewed_remove_and_ordinary_pass(self):
        report = runner["deployment_report"]()
        cold = dict(deployment_cold_state=True, deployment_installed_tab=True, deployment_no_mutation=True,
                    deployment_remove_submitted=False, deployment_data_preserving=False,
                    deployment_apt_remove=True, deployment_card=True, deployment_detail=True,
                    deployment_remove_button=True, deployment_exact_version=True, deployment_version_bound=False)
        report.update(old={"install_verified": True}, reopen={"guest":cold}, installation_verified=True)
        runner["deployment_result"](report)
        self.assertTrue(report["cold_installation_verified"])
        self.assertEqual(report["remove"]["reasons"],
                         ["pinned-postrm-cross-account-cleanup", "unbound-catalog-version"])
        for key in ("passed", "deployment_cycle_verified", "launch_attempted", "renderer_verified",
                    "normal_exit_verified", "uninstall_verified", "reopened_after_cold_boot"):
            self.assertIs(report[key], False)
        for flag in ("deployment_card", "deployment_remove_button", "deployment_apt_remove"):
            unsupported = dict(report, reopen={"guest":dict(cold, **{flag: False})})
            runner["deployment_result"](unsupported)
            self.assertFalse(unsupported["deployment_preflight_verified"])
            self.assertFalse(unsupported["deployment_cycle_verified"])
        for invalid in ({"submitted": True}, {"guest": dict(cold, deployment_remove_submitted=True)}):
            with self.assertRaises(RuntimeError):
                runner["deployment_result"](dict(report, reopen=dict(report["reopen"], **invalid)))

    def test_sensitive_changes_or_user_metadata_drift_block_followup(self):
        g = Mock()
        g.is_file.return_value = False
        vm = SimpleNamespace(original_user={"synthetic": (1000, 1000, 0o100600, "digest")},
                             original_config={}, before_sensitive={"startup": "before"})
        for changed, files in (("after", vm.original_user), ("before", {}), ("before", {
                "synthetic": (1000, 1000, 0o100644, "digest")})):
            row = {"guest": {}}
            with patch.dict(runner["deployment_readback"].__globals__,
                            sensitive_inventory=lambda _: {"startup":changed},
                            deployment_files=lambda _: (files, {}), changes=lambda _: {}, save=Mock()), \
                    self.assertRaises(RuntimeError):
                runner["deployment_readback"](vm, g, "old", row)
            self.assertNotIn("digest", json.dumps(row))

    def test_payload_size_and_host_allowlist(self):
        record = dict.fromkeys(base.FLAGS, False)
        record.update(dict.fromkeys(base.COUNTS, 100000))
        record.update(mentioned_libraries=list(base.LIBS), outcome="deployment-review-timeout")
        self.assertLess(len(json.dumps(record).encode()), 8192)
        runner["lab"].checked(record)
        with self.assertRaises(RuntimeError):
            runner["lab"].checked(dict(record, deployment_detail="raw untrusted data"))
