"""Pure synthetic checks. No service, VM, GTK session, credential or installer."""
import json
import os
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
    for name in ("vm_guest", "vm_scope", "vm_evidence", "wps_cycle", "wps_protection",
                 "domestic_probe", "domestic_guest", "picker"):
        sys.modules.pop(name, None)
    runner = runpy.run_path(str(HERE / "vm_run.py"))
scope, guest, cycle = runner["scope"], runner["vm_guest"], runner["cycle"]
base, guard = guest.base, cycle.guard
guest.configure()
PIN = dict(image="98765432100 " + "a"*40 + " " + "b"*64 + " 1882212352",
           build="2700-release-aaaaaaaaaaaa-20261230T065959Z",
           helper="c"*64, control="d"*64, store="e"*64)
REQUEST = dict(brands=["wps"], image=PIN["image"], attempt=1, wps_protected_remove=True)


def build():
    return dict(source_commit="a"*40, build_id=PIN["build"], architecture="amd64",
                profile="release-candidate", release_eligible=True, xiahai_included=False,
                version="27.0.0", iso_size=1882212352, iso_sha256="b"*64)


def plan():
    old = dict(version=guard.VERSION, size=574534378, sha256=guard.DEB)
    return dict(app="wps", package="wps-office", legacy=False, old=old, new=dict(old))


class Guard(unittest.TestCase):
    def test_closed_diagnostics_have_no_guest_strings_or_dynamic_keys(self):
        try:
            guard.need(False)
        except RuntimeError as error:
            error.args = ("/private/guest/never-emit",)
            entries = runner["reviewed_failure"](error)
            self.assertTrue(entries)
            self.assertTrue(all(len(row) == 2 and row[0] == "guard" and type(row[1]) is int for row in entries))
        self.assertEqual(runner["reviewed_failure"](RuntimeError("unknown private value")), [])

    def test_closed_without_full_binding(self):
        with patch.object(guard, "PIN", None), self.assertRaises(RuntimeError):
            guard.request(REQUEST, scope.PINS["wps"])
        with patch.object(guard, "PIN", PIN):
            for change in (dict(wps_protected_remove=False), dict(wps_protected_remove=1),
                           dict(brands=["wps", "workbuddy"]), dict(brands=["workbuddy"]),
                           dict(wps_install_remove_only=True), dict(image=scope.WPS_IMAGE),
                           dict(attempt=False), dict(mode="vm"), dict(helper="fake")):
                with self.assertRaises(RuntimeError):
                    guard.request(dict(REQUEST, **change), scope.PINS["wps"])
            data = plan()
            cycle.bind(REQUEST, scope.PINS["wps"], data, build())
            self.assertIs(data[guard.MODE], True)
            with self.assertRaises(RuntimeError):
                guest.launch({}, data)
            for field in build():
                with self.assertRaises(RuntimeError):
                    cycle.bind(REQUEST, scope.PINS["wps"], plan(), dict(build(), **{field: None}))
            for key in guard.SCRIPTS:
                with patch.dict(scope.PINS["wps"]["maintainers"][key], sha256="a"*64), self.assertRaises(RuntimeError):
                    cycle.bind(REQUEST, scope.PINS["wps"], plan(), build())

    def test_only_fixed_check_command(self):
        props = ("ProtectHome=tmpfs", "PrivatePIDs=yes", "PrivateNetwork=yes", "PrivateMounts=yes",
                 "NoNewPrivileges=yes", "RestrictNamespaces=yes")
        cmd = ("/usr/bin/systemd-run", "--wait", "--quiet", "--pipe", "--collect", "--no-ask-password",
               "--service-type=exec", "--expand-environment=no",
               *("--property=" + v for v in props), "--", "/usr/bin/python3", "-IB",
               str(guard.HELPER), "--check-only")
        factory = Mock(return_value=cmd)
        api = {"service_command": factory, "PROPERTIES": props}
        self.assertEqual(guard.runner_command(api), cmd)
        factory.assert_called_once_with(check_only=True)
        for bad in (cmd[:-1], cmd + ("extra",), cmd[:-1] + ("--remove-reviewed",),
                    cmd[1:], cmd[:8] + cmd[9:], ("/bin/sh",) + cmd[1:]):
            factory.return_value = bad
            with self.assertRaises(RuntimeError):
                guard.runner_command(api)
        self.assertNotIn("dpkg", guard.unit(False).decode())
        self.assertIn("User=mingtester", guard.unit(True).decode())
        self.assertIn("Requires=" + guard.SEED, guard.unit(False).decode())

    def test_current_boot_bound_and_second_boot_requires_prior_cancel(self):
        token = b"b"*64
        current = b"verified " + token
        previous = b"verified " + b"a"*64
        data = {guard.proof_path("reopen"): previous, guard.proof_path("remove"): current,
                guard.CANCEL: previous}
        with patch.object(guard, "check_product"), patch.object(guard, "boot_token", return_value=token), \
                patch.object(guard, "trusted", side_effect=lambda path, _: data[path]):
            guard.check_proof("remove")
            for path, wrong in ((guard.CANCEL, current), (guard.proof_path("remove"), previous),
                                (guard.proof_path("remove"), b"rejected " + token),
                                (guard.proof_path("reopen"), current)):
                with patch.dict(data, {path: wrong}), self.assertRaises(RuntimeError):
                    guard.check_proof("remove")
            with self.assertRaises(RuntimeError):
                guard.check_proof("reopen")

    def test_seeding_only_empty_synthetic_targets_and_no_repair(self):
        uid, gid = os.getuid(), os.getgid()
        key = "ROOT_HOME" if uid == 0 else "USER_HOME"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            with patch.object(guard, key, home):
                guard.seed(home, uid, gid, True)
                guard.seed(home, uid, gid, False)
                self.assertEqual(len({(home / rel).read_bytes() for rel in guard.SAMPLES}), len(guard.SAMPLES))
                with self.assertRaises(RuntimeError):
                    guard.seed(home, uid, gid, True)
                target = home / guard.SAMPLES[3]
                target.chmod(0o644)
                with self.assertRaises(RuntimeError):
                    guard.seed(home, uid, gid, False)
                self.assertEqual(target.stat().st_mode & 0o777, 0o644)
                target.unlink()
                with self.assertRaises(RuntimeError):
                    guard.seed(home, uid, gid, False)
                self.assertFalse(target.exists())

    def test_collision_or_symlink_prevents_writes(self):
        uid = os.getuid()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "private"
            home.mkdir()
            with patch.object(guard, "ROOT_HOME" if uid == 0 else "USER_HOME", home):
                last = home / guard.SAMPLES[-1]
                last.parent.mkdir(parents=True)
                last.write_bytes(b"earlier")
                with self.assertRaises(RuntimeError):
                    guard.seed(home, uid, os.getgid(), True)
                self.assertEqual(last.read_bytes(), b"earlier")
                self.assertFalse((home / guard.SAMPLES[0]).exists())
                last.unlink()
                (home / ".config").symlink_to(root, target_is_directory=True)
                with self.assertRaises(RuntimeError):
                    guard.seed(home, uid, os.getgid(), True)
                self.assertFalse((root / "Kingsoft").exists())

    def test_no_arm_without_shutdown_and_prior_readback(self):
        vm = SimpleNamespace(proc=Mock(), plan=dict(plan(), wps_protected_remove=True),
                             report={"reopen":dict(events=["session", "done"], protected_readback=True,
                                         guest=dict(wps_cancel_unchanged=True)), "cancel_disk_verified":False})
        disk = Mock()
        disk.get_network.return_value = False
        disk.is_symlink.return_value = disk.exists.return_value = False
        with patch.object(guard, "PIN", PIN), patch.object(cycle, "product"):
            for rc in (None, 1, 0):
                vm.proc.poll.return_value = rc
                with self.assertRaises(RuntimeError):
                    cycle.offline_arm(disk, vm, "reopen", build())
            disk.write.assert_not_called()


class Review(unittest.TestCase):
    def setUp(self):
        self.main = Mock()
        self.dialog = Mock()
        self.dialog.get_heading.return_value = "卸载WPS Office？"
        self.dialog.get_body.return_value = ("版本 " + guard.VERSION +
            "\n\n此版本原有的卸载脚本会清理其他用户的设置。商店将隔离用户目录并检查当前版本。"
            "如无法确认保护已生效，将停止卸载。请先保存文档并完全退出 WPS。")
        self.dialog.get_default_response.return_value = self.dialog.get_close_response.return_value = "cancel"
        self.dialog.get_response_label.side_effect = {"cancel": "取消", "accept": "检查后卸载"}.get
        self.dialog.get_response_appearance.return_value = 1
        self.dialog.get_transient_for.return_value = self.main
        self.button = Mock()
        self.button.get_root.return_value = self.dialog
        self.adw = SimpleNamespace(MessageDialog=Mock, ResponseAppearance=SimpleNamespace(DESTRUCTIVE=1))
        self.ui = {"button":Mock(return_value=self.button), "activate":Mock()}
        self.session = object.__new__(guest.ProtectedSession)
        self.session.main = self.main
        self.session.before = "initial"
        self.session.step = "confirm"
        gtk = SimpleNamespace(Window=SimpleNamespace(list_toplevels=lambda: [self.dialog]))
        self.data = {}
        self.mark = Mock()
        self.pid = Mock(return_value=str(os.getpid()))
        for patcher in (patch.multiple(base, create=True, Gtk=gtk, Adw=self.adw, data=self.data,
                                       ui=self.ui, mark=self.mark, check={"run":self.pid}, phase="reopen"),
                        patch.object(guest, "removal_state", return_value="initial")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_first_boot_cancel_only(self):
        self.session.confirm()
        self.ui["button"].assert_called_once_with(self.dialog, "取消")
        self.ui["activate"].assert_called_once_with(self.button)
        self.mark.assert_not_called()
        self.assertNotIn("wps_explicit_remove", self.data)

    def test_independent_confirmation_does_not_supply_authorization(self):
        base.phase = "remove"
        self.session.confirm()
        self.ui["button"].assert_called_once_with(self.dialog, "检查后卸载")
        self.mark.assert_called_once_with("review")
        self.assertEqual(self.session.step, "prompt")
        self.assertNotIn("authenticated", self.data)

    def test_changed_dialog_identity_focus_or_state_never_submits(self):
        base.phase = "remove"
        for field, value in (("get_heading","unknown"), ("get_body","wrong version"),
                             ("get_default_response","accept"), ("get_close_response","accept"),
                             ("get_transient_for",None), ("get_response_appearance",0)):
            with patch.object(self.dialog, field, return_value=value), self.assertRaises(RuntimeError):
                self.session.confirm()
        self.pid.return_value = "other"
        with self.assertRaises(RuntimeError):
            self.session.confirm()
        self.pid.return_value = str(os.getpid())
        guest.removal_state.return_value = "drift"
        with self.assertRaises(RuntimeError):
            self.session.confirm()
        self.ui["activate"].assert_not_called()
        self.mark.assert_not_called()

    def test_no_click_on_failed_precheck(self):
        base.phase = "remove"
        guest.removal_state.side_effect = RuntimeError("wps-precheck")
        with self.assertRaises(RuntimeError):
            self.session.confirm()
        self.ui["activate"].assert_not_called()


class FinalReadback(unittest.TestCase):
    def test_remove_not_purge(self):
        g = Mock()
        g.is_symlink.return_value = g.exists.return_value = False
        row = dict(installed_on_disk=False, disk_evidence=dict(
            dpkg_target=dict(state="absent"), desktop={"present":False}, program={"present":False}))
        raw = b"date remove wps-office:amd64 " + guard.VERSION.encode() + b" <none>\n"
        cycle.removed(g, row, raw)
        for bad in (None, b"", raw+raw, raw+b"date purge wps-office:amd64 version\n"):
            with self.assertRaises(RuntimeError):
                cycle.removed(g, row, bad)
        g.is_symlink.return_value = True
        with self.assertRaises(RuntimeError):
            cycle.removed(g, row, raw)

    def test_distinct_measure_never_greenlights_launch(self):
        report = cycle.report()
        report.update(installation_verified=True, cancel_disk_verified=True)
        for phase in ("old", "reopen", "remove"):
            report[phase] = dict(protected_readback=True, events=cycle.order(phase), guest={"outcome":"done"})
        report["remove"].update(verified=True, root_journal_confirmed=True, remove_not_purge=True,
                                cold_files_unchanged=True)
        report["remove"]["guest"].update(wps_version_request=True, wps_explicit_remove=True, wps_remove_ui=True)
        cycle.finish(report)
        self.assertTrue(report["protected_remove_verified"])
        for key in ("passed", "launch_attempted", "deployment_cycle_verified", "normal_exit_verified",
                    "long_term_retention_verified", "renderer_verified", "reopened_after_cold_boot"):
            self.assertFalse(report[key])
        report["remove"]["guest"]["wps_version_request"] = False
        with self.assertRaises(RuntimeError):
            cycle.finish(report)

    def test_actual_host_transport_envelope(self):
        all_fields = dict.fromkeys(base.FLAGS, False)
        all_fields.update(dict.fromkeys(base.COUNTS, 100000))
        all_fields.update(outcome="protected-removal-boundary", mentioned_libraries=list(base.LIBS))
        self.assertLess(len(json.dumps(runner["lab"].checked(all_fields)).encode()), 8192)
