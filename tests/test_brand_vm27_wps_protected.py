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
           helper="c"*64, control="d"*64, store="e"*64, installer="f"*64)
REQUEST = dict(brands=["wps"], image=PIN["image"], attempt=1, wps_protected_remove=True)


def build():
    return dict(source_commit="a"*40, build_id=PIN["build"], architecture="amd64",
                profile="release-candidate", release_eligible=True, xiahai_included=False,
                version="27.0.0", iso_size=1882212352, iso_sha256="b"*64)


def plan():
    old = dict(version=guard.VERSION, size=574534378, sha256=guard.DEB)
    return dict(app="wps", package="wps-office", legacy=False, old=old, new=dict(old))


class Guard(unittest.TestCase):
    def test_retained_detail_requires_exact_product_and_unambiguous_actions(self):
        item = dict(app_id="wps", source_id="vendor-official", package_name="wps-office",
                    installation_mode="user-provided", vendor_homepage="https://linux.wps.cn/",
                    _installed_state={"installed":False})
        labels = ["已卸载", "已保留原有目录"]
        actions = [None, "检查软件包"]
        self.assertTrue(guest.retained_detail([item],labels,actions))
        for fields in (dict(app_id="other"),dict(_installed_state={}),dict(_installed_state={"installed":True})):
            self.assertFalse(guest.retained_detail([dict(item,**fields)],labels,actions))
        for invalid in ([None], actions+["获取 WPS"]*2, actions+["卸载"]*2, actions+actions):
            self.assertFalse(guest.retained_detail([item],labels,invalid))
        self.assertFalse(guest.retained_detail([item,item],labels,actions))
        self.assertFalse(guest.retained_detail([item],labels[:1],actions))

    def test_terminal_error_never_exports_text_or_confuses_an_old_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp).resolve() / "transactions"
            record = dict(app_id="wps", provider="vendor-official", action="remove", ok=False)
            self.assertIsNone(guest.removal_error(log))
            for change in (dict(app_id="other"),dict(provider="local-deb"),dict(action="install"),dict(ok=True)):
                log.write_text(json.dumps(dict(record,**change)))
                self.assertIsNone(guest.removal_error(log))
            for text,reason in guest.REMOVE_MESSAGES.items():
                log.write_text(json.dumps(dict(record,message="private "+text)))
                self.assertIn(reason,base.ERRORS)
                self.assertRegex(reason,"^[a-z-]{1,40}$")
                self.assertEqual(guest.removal_error(log),reason)
            log.write_text(json.dumps(dict(record,message="private")))
            self.assertEqual(guest.removal_error(log),"wps-remove-failed")
            alias=log.with_name("other")
            alias.symlink_to(log)
            with self.assertRaises(RuntimeError):
                guest.removal_error(alias)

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

    def test_protection_readback_uses_the_exact_owner_bound_fixture(self):
        fresh = cycle.protection_script(SimpleNamespace(fresh_owner=True))
        prior = cycle.protection_script(SimpleNamespace(fresh_owner=False))
        exact = (HERE / "wps_protection.py").read_bytes()
        self.assertEqual(prior, exact)
        self.assertEqual(fresh, exact.replace(b"mingtester", b"ming"))
        self.assertIn(b'/home/ming', fresh)
        self.assertNotIn(b'mingtester', fresh)
        self.assertNotEqual(guard.digest(prior), guard.digest(fresh))

    def test_only_fixed_check_command(self):
        props = ("ProtectHome=tmpfs", "PrivatePIDs=yes", "PrivateNetwork=yes", "PrivateMounts=yes",
                 "NoNewPrivileges=yes", "RestrictNamespaces=yes", guard.MASKED, guard.HOME_MASK)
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
        vm.private_meta = vm.samples_before = vm.installer_log = vm.wps_root_journal = (1,)
        vm.report["reopen"].update(guarded_install_verified=True, preinstall_samples_verified=True)
        with patch.object(guard, "PIN", PIN), patch.object(cycle, "product"), \
                patch.object(cycle, "check_installed_marker"), patch.object(cycle, "verify_samples", return_value=(1,)), \
                patch.object(cycle, "private_directory", return_value=(1,)), \
                patch.object(cycle, "root_journal", return_value=(1,)), patch.object(cycle, "file_identity", return_value=(1,)):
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
            report[phase] = dict(protected_readback=True, no_home_created=True, events=cycle.order(phase), guest={"outcome":"done"},
                                 guarded_install_verified=True, root_samples_retained=True,
                                 user_samples_retained=True, preinstall_samples_verified=True,
                                 private_directory_safe=True, private_directory_preserved=True,
                                 guarded_install_log_preserved=True)
        with self.assertRaises(RuntimeError):
            cycle.finish(report)
        report["old"]["install_journal_permissions"] = dict(root_owner=True, mode="0o600")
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


class ProtectedBoundary(unittest.TestCase):
    def test_installer_required_and_old_failure_cannot_be_repinned(self):
        self.assertEqual(str(guard.PRODUCT["installer"]), "/usr/local/sbin/ming-package-installer")
        bad = dict(PIN)
        del bad["installer"]
        for invalid in (bad, dict(PIN, image=PIN["image"].replace("98765432100", "52677348764")),
                        dict(PIN, installer="not-a-hash")):
            with patch.object(guard, "PIN", invalid), self.assertRaises(RuntimeError):
                guard.pin()

    def test_only_lstat_for_private_directory(self):
        disk = Mock()
        path = "/opt/kingsoft/.auth"
        def info(name):
            self.assertIn(name, ("/opt", "/opt/kingsoft", path))
            return dict(st_uid=0, st_gid=0, st_ino=71928, st_mode=0o40750 if name == path else 0o40755)
        disk.lstatns.side_effect = info
        self.assertEqual(cycle.private_directory(disk), (71928, 0o750))
        self.assertEqual([call[0] for call in disk.method_calls], ["lstatns"]*3)
        for changed in (dict(st_uid=1000), dict(st_gid=1000), dict(st_mode=0o40701),
                        dict(st_ino=0), dict(st_mode=0o120700), dict(st_mode=0o100600)):
            disk.lstatns.side_effect = lambda name: dict(info(name), **changed) if name == path else info(name)
            with self.assertRaises(RuntimeError):
                cycle.private_directory(disk)
        self.assertEqual(set(call[0] for call in disk.method_calls), {"lstatns"})
        disk.lstatns.side_effect = lambda _: dict(info(path), st_mode=0o120777)
        disk.reset_mock()
        with self.assertRaises(RuntimeError):
            cycle.private_directory(disk)
        disk.lstatns.assert_called_once_with("/opt")

    def test_mask_must_be_exact_unique_and_not_combined_with_a_bind(self):
        props = ("ProtectHome=tmpfs", "PrivatePIDs=yes", "PrivateNetwork=yes", "PrivateMounts=yes",
                 "NoNewPrivileges=yes", "RestrictNamespaces=yes")
        for suffix in ((), (guard.READ_ONLY,), (guard.MASKED, guard.MASKED), (guard.MASKED,),
                       (guard.MASKED, guard.HOME_MASK.replace(":ro",":rw")),
                       (guard.MASKED, guard.HOME_MASK.replace("mode=0700","mode=0777")),
                       (guard.READ_ONLY, guard.MASKED, guard.HOME_MASK),
                       ("BindReadOnlyPaths=/home", guard.MASKED, guard.HOME_MASK),
                       (guard.MASKED.replace(":ro", ":rw"),), (guard.MASKED, guard.READ_ONLY),
                       (guard.READ_ONLY, guard.MASKED), ("ReadOnlyPaths=-/opt/kingsoft/.auth", guard.MASKED),
                       ("NoExecPaths=/opt/kingsoft/.auth", guard.MASKED),
                       ("BindReadOnlyPaths=/opt", guard.MASKED), (guard.MASKED, "PrivateIPC=yes")):
            command = ("/usr/bin/systemd-run", "--wait", "--quiet", "--pipe", "--collect",
                       "--no-ask-password", "--service-type=exec", "--expand-environment=no",
                       *("--property=" + p for p in props + suffix), "--", "/usr/bin/python3",
                       "-IB", str(guard.HELPER), "--check-only")
            with self.assertRaises(RuntimeError):
                guard.runner_command(dict(PROPERTIES=props + suffix, service_command=Mock(return_value=command)))

    def test_fixture_nodes_match_before_and_after_in_both_readers(self):
        self.assertTrue(all(not any(key in name.lower() for key in (
            "encrypt", "license", "account", "auth", "password", "credential")) for name in guard.SAMPLES))
        key = "ROOT_HOME" if os.getuid() == 0 else "USER_HOME"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            disk = Mock()
            def synthetic_meta(name):
                info = Path(name).lstat()
                result = {field: getattr(info, field) for field in
                          ("st_uid", "st_gid", "st_ino", "st_size", "st_nlink", "st_mode")}
                if 0 < result["st_uid"] < 1000:
                    result["st_uid"] = 1001
                return result
            disk.lstatns.side_effect = synthetic_meta
            disk.statns.side_effect = disk.lstatns.side_effect
            disk.ls.side_effect = os.listdir
            disk.is_symlink.side_effect = os.path.islink
            disk.realpath.side_effect = os.path.realpath
            # The guest's ext4 lookup is case sensitive even on a macOS host.
            disk.exists.side_effect = lambda name: os.path.exists(name) and Path(name).name in os.listdir(Path(name).parent)
            disk.is_file.side_effect = os.path.isfile
            disk.checksum.side_effect = lambda _, name: guard.digest(Path(name).read_bytes())
            uid, gid = os.getuid(), os.getgid()
            with patch.object(guard, key, home):
                guard.seed(home, uid, gid, True)
                baseline = guard.sample_manifest(home, uid, gid)
                self.assertEqual(cycle.sentinel_state(disk, home), baseline)
                target = home / guard.SAMPLES[1]
                replacement = home / "replacement"
                replacement.write_bytes(target.read_bytes())
                replacement.chmod(0o600)
                replacement.replace(target)
                self.assertNotEqual(guard.sample_manifest(home, uid, gid), baseline)
                target.write_bytes(b"other bytes")
                with self.assertRaises(RuntimeError):
                    guard.sample_manifest(home, uid, gid)
                target.write_bytes(guard.sample_bytes(home, 1))
                (target.parent / "extra").mkdir()
                with self.assertRaises(RuntimeError):
                    guard.sample_manifest(home, uid, gid)
                with self.assertRaises(RuntimeError):
                    cycle.sentinel_state(disk, home)

    def test_postinstallation_marker_and_installer_log_must_survive(self):
        vm = SimpleNamespace(installer_prefix=(0, guard.digest(b"")))
        disk = Mock()
        before = (41, 0o750)
        log = (0, 0, 0o600, "synthetic")
        def identity(_, path):
            if path == guard.DEPLOY:
                return (0, 0, 0o644, guard.digest(PIN["build"].encode()))
            return log
        with patch.object(guard, "PIN", PIN), patch.object(cycle, "private_directory", return_value=before), \
                patch.object(cycle, "verify_samples", return_value=b"test"), \
                patch.object(cycle, "file_identity", side_effect=identity), \
                patch.object(cycle, "guarded_install", return_value=True), \
                patch.object(cycle, "check_installed_marker"), patch.object(cycle, "root_journal", return_value="after"):
            cycle.boundary(vm, disk, "old", {})
            self.assertEqual(vm.wps_root_journal, "after")
            row = {}
            cycle.boundary(vm, disk, "reopen", row)
            self.assertTrue(row["private_directory_preserved"])
            self.assertNotIn("41", json.dumps(row))
            for bad in ((42, before[1]), (41, 0o700)):
                with patch.object(cycle, "private_directory", return_value=bad), self.assertRaises(RuntimeError):
                    cycle.boundary(vm, disk, "remove", {})
            vm.installer_log = None
            with self.assertRaises(RuntimeError):
                cycle.boundary(vm, disk, "remove", {})


class InstallerEvidence(unittest.TestCase):
    def setUp(self):
        self.prefix = b"[old] ignored\n"
        self.baseline = len(self.prefix), guard.digest(self.prefix)
        self.disk = Mock()
        self.disk.is_symlink.return_value = False
        self.disk.exists.return_value = True
        self.disk.is_file.return_value = True
        self.disk.realpath.side_effect = lambda path: path
        self.disk.filesize.side_effect = lambda _: len(self.data)
        self.disk.statns.side_effect = lambda _: dict(st_uid=0, st_gid=0, st_nlink=1,
                                                       st_mode=0o100644, st_size=len(self.data))
        self.disk.checksum.side_effect = lambda *_: guard.digest(self.data)
        self.disk.read_file.side_effect = lambda _: self.data
        self.good = b"[2026-12-30 12:42:02] wps guarded install verified\n"
        self.stop = b"[2026-12-30 12:42:02] wps guarded install stopped phase="

    def test_bad_install_log_permissions_described_without_sensitive_details(self):
        self.data = self.prefix + self.good
        vm = SimpleNamespace(installer_prefix=self.baseline)
        sample = "not-for-export"
        for uid,gid,mode in ((0,0,0o664),(0,0,0o644),(0,52,0o666),(18765,91,0o600)):
            row = {}
            def metadata(g,path):
                if path == guard.DEPLOY:
                    return (0,0,0o644,guard.digest(PIN["build"].encode()))
                self.assertEqual(path,cycle.INSTALL_LOG)
                return uid,gid,mode,sample
            with patch.object(guard,"PIN",PIN), patch.object(cycle,"verify_samples",return_value=b"test"), \
                    patch.object(cycle,"file_identity",side_effect=metadata), \
                    patch.object(cycle,"private_directory",return_value=(41,0o750)), self.assertRaises(RuntimeError):
                cycle.boundary(vm,self.disk,"old",row)
            self.assertEqual(row["install_journal_permissions"],dict(root_owner=uid==0, root_group=gid==0,
                                                                      mode=oct(mode), new=False))
            self.assertNotIn(sample,json.dumps(row))
            self.assertNotIn("18765",json.dumps(row))
            self.disk.read_file.assert_not_called()

    def test_stale_duplicate_and_mixed_status_rejected(self):
        self.data = self.prefix + self.good
        self.assertTrue(cycle.guarded_install(self.disk, self.baseline))
        for suffix in (self.good*2, b"other message wps guarded install verified\n",
                       self.good + self.stop + b"directory\n"):
            self.data = self.prefix + suffix
            self.assertFalse(cycle.guarded_install(self.disk, self.baseline))
        for content in (self.good, self.prefix, self.prefix + self.good.rstrip()):
            self.data = content
            with self.assertRaises(RuntimeError):
                cycle.guarded_install(self.disk, self.baseline)

    def test_only_fixed_new_failure_enum(self):
        for phase in cycle.STOP_PHASES:
            self.data = self.prefix + self.stop + phase.encode() + b"\n"
            self.assertEqual(cycle.stopped(self.disk, self.baseline), phase)
        for suffix in (b"secret\n", b"input /other\n", b"install\n" + self.stop + b"audit\n",
                       b"simulation\n", b"input\n" + self.good):
            self.data = self.prefix + self.stop + suffix
            self.assertIsNone(cycle.stopped(self.disk, self.baseline))
        self.data = self.stop + b"install\n"
        self.assertIsNone(cycle.stopped(self.disk, self.baseline))

    def test_failed_install_no_vendor_directory_access(self):
        self.data = self.prefix + self.stop + b"prior-state\n"
        vm = SimpleNamespace(before_sensitive={}, installer_prefix=self.baseline)
        expected = guard.digest(Path(guard.__file__).read_bytes())
        row = dict(guest={}, submitted=True, events=["session", "review", "authorization"])
        check = cycle.file_identity
        with patch.object(cycle, "product"), patch.object(cycle, "boundary") as boundary, \
                patch.object(cycle, "verify_samples", side_effect=RuntimeError("test")) as samples, \
                patch.object(cycle, "file_identity", side_effect=lambda disk, name:
                             (0, 0, 0o644, expected) if name == guard.SCRIPT else check(disk, name)):
            cycle.readback(vm, self.disk, "old", row, {}, {})
            self.assertEqual(row["guarded_install_stop_phase"], "prior-state")
            self.assertFalse(row["guarded_install_verified"])
            boundary.assert_not_called()
            samples.assert_called_once_with(self.disk)
            self.assertFalse(row["preinstall_samples_verified"])
            self.disk.read_file.reset_mock()
            cycle.readback(vm, self.disk, "old", dict(guest={}, submitted=False, events=[]), {}, {})
            self.disk.read_file.assert_not_called()
