"""Closed WPS removal scope. All mutation and authorization calls are synthetic."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "assets" / (name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


service = module("ming_wps_maintenance")
control = module("ming-store-control")
store = module("ming-store")
apt = module("ming_apt_plan")
VER = service.VERSION
PKG = service.PACKAGE
REQ = SimpleNamespace(provider="vendor-official", app_id="wps", action="remove", expected_version=VER)
ITEM = dict(app_id="wps", package_name=PKG, installation_mode="user-provided")
GOOD = "Remv wps-office [" + VER + "]"


class Isolation(unittest.TestCase):
    def test_worker_has_no_caller_selectable_arg_and_is_not_a_launcher(self):
        pins = json.loads((ROOT/"tools/qa/brands27/vm-pins.json").read_bytes())["wps"]
        self.assertEqual((PKG, VER), (pins["package"], pins["version"]))
        self.assertEqual(set(service.CONTROLS), {"prerm", "postrm", "postinst"})
        for key, digest in service.CONTROLS.items():
            self.assertEqual(digest, pins["maintainers"][key]["sha256"])
        cmd = service.service_command(check_only=False)
        self.assertEqual(cmd[0], "/usr/bin/systemd-run")
        self.assertEqual(cmd[-5:], ("--", "/usr/bin/python3", "-IB", service.SCRIPT, "--remove-reviewed"))
        self.assertEqual(service.service_command(check_only=True), cmd[:-1]+("--check-only",))
        with self.assertRaises(service.Refused):
            service.service_command(check_only=0)
        self.assertIn("--wait", cmd)
        for prop in ("PrivatePIDs=yes", "ProtectHome=tmpfs", "PrivateNetwork=yes",
                     "PrivateTmp=yes", "PrivateDevices=yes", "NoNewPrivileges=yes", "RestrictNamespaces=yes"):
            self.assertIn("--property="+prop, cmd)
        with patch.object(service.os, "getpid", return_value=500):
            with self.assertRaises(service.Refused):
                service.protected()

    def test_effective_mount_and_capability_requirements(self):
        info = "\n".join("10 2 0:77 / %s ro,nosuid - tmpfs tmpfs rw" % p
                          for p in ("/home", "/root", "/run/user"))
        status = "NoNewPrivs:\t1\nSeccomp:\t2\nCapEff:\t000000db\nCapBnd:\t000000db\n"
        service.check_namespace(info, status)
        for entry in (info.replace("/home ro", "/home rw"), info.replace("tmpfs", "ext4"),
                      info.replace("/root ", "/root/other "), info.replace("/run/user ", "/tmp ")):
            with self.assertRaises(service.Refused):
                service.check_namespace(entry, status)
        for entry in (status.replace("db", "ff"), status.replace("db", "20db"), status.replace("\t2", "\t0"),
                      status.replace("\t1", "\t0")):
            with self.assertRaises(service.Refused):
                service.check_namespace(info, entry)

    def test_only_one_exact_simulated_removal(self):
        service.check_plan(GOOD)
        service.check_plan(GOOD.replace("wps-office ", "wps-office:amd64 "))
        for row in ("", GOOD + "\nConf other", GOOD + "\nInst libexample",
                    GOOD.replace("Remv", "Purg"), GOOD + "\n" + GOOD,
                    GOOD.replace(VER, "1"), "Remv other [" + VER + "]"):
            with self.assertRaises(service.Refused):
                service.check_plan(row)

    def test_lock_held_across_script_identity_and_real_object_selection(self):
        for refusal in ("identity", "simulation", "failed", "check-only", "missing", None):
            events = []
            def log(name):
                def call():
                    events.append(name)
                    return True
                return call

            lib = SimpleNamespace(init=lambda: None,
                config=SimpleNamespace(find_file=lambda key: "/var/lib/dpkg/status"),
                pkgsystem_lock=log("lock"), pkgsystem_is_locked=log("held"), pkgsystem_unlock=log("unlock"),
                pkgsystem_lock_inner=log("acquire-inner"), pkgsystem_unlock_inner=log("release-inner"))

            def identity():
                events.append("identity")
                if refusal == "identity":
                    raise service.Refused()

            def query(*args):
                if args[0] == "/usr/bin/apt-get":
                    self.assertIn("-s", args)
                    return "Remv other" if refusal == "simulation" else GOOD
                self.assertEqual(args, ("/usr/bin/dpkg", "--audit"))
                return ""

            def command(cmd, **kw):
                events.append("remove")
                self.assertEqual(cmd, ("/usr/bin/dpkg", "--remove", "wps-office"))
                self.assertEqual(kw["env"]["DPKG_FRONTEND_LOCKED"], "1")
                self.assertIs(kw["stdin"], subprocess.DEVNULL)
                self.assertNotIn("timeout", kw)
                self.assertIs(kw["stderr"], subprocess.PIPE)
                self.assertIs(kw["stdout"], subprocess.DEVNULL)
                return contextlib.nullcontext(SimpleNamespace(stderr=io.BytesIO(b"private\n"),
                                                           wait=lambda:int(refusal == "failed")))

            argv = [service.SCRIPT] + ([] if refusal == "missing" else
                    ["--check-only" if refusal == "check-only" else "--remove-reviewed"])
            with patch.object(sys, "argv", argv), patch.dict(sys.modules, {"apt_pkg": lib}), \
                    patch.object(service, "protected", log("isolated")), \
                    patch.object(service, "verify_installed", identity), patch.object(service, "query", query), \
                    patch.object(service.subprocess, "Popen", command):
                if refusal and refusal != "check-only":
                    with self.assertRaises(service.Refused):
                        service.run_reviewed_action()
                else:
                    service.run_reviewed_action()
            expected = ["isolated", "lock", "held", "identity"]
            if refusal in ("failed", None):
                expected += ["release-inner", "remove", "acquire-inner"]
            self.assertEqual(events, expected+["unlock"])


class FreshOnly(unittest.TestCase):
    def approved(self):
        return dict(ok=True, primary=dict(name=PKG, version=VER, archive_bytes=service.SIZE,
                   architecture="amd64", sha256=service.DEB_SHA), digest="f"*64,
                   dependencies=[dict(name="libglu1-mesa", previous_version=None)],
                   needs_network=False,download_bytes=0)

    def test_package_and_all_dependencies_are_bound_to_the_reviewed_file(self):
        plan = self.approved()
        service.verify_plan(plan)
        record = json.loads((ROOT/"tools/qa/brands27/vm-pins.json").read_bytes())["wps"]
        self.assertEqual((service.SIZE, service.DEB_SHA),(record["bytes"],record["sha256"]))
        for changes in (dict(sha256="b"*64),dict(name="another"),dict(architecture="all"),dict(version="99"),
                        dict(previous_version=VER),dict(archive_bytes=service.SIZE+1)):
            with self.assertRaises(service.Refused):
                service.verify_plan(dict(plan,primary=dict(plan["primary"],**changes)))
        for deps in ([dict(name="other")],plan["dependencies"]*2,[dict(name="libglu1-mesa",previous_version="0.8")]):
            with self.assertRaises(service.Refused):
                service.verify_plan(dict(plan, dependencies=deps))

    def test_only_a_short_private_staging_identity_and_admin_uid_cross_the_boundary(self):
        name, uid, receipt = "ming-wps-a01_2345","1000","4"*64
        self.assertEqual(str(service.install_args(name,uid,receipt)), "/var/cache/"+name+"/reviewed.deb")
        for tok in ("../"+name, name+"/../", name+"%", "ming-wps-ABCDEFGH", "ming-install-a01_2345", ""):
            with self.assertRaises(service.Refused):
                service.install_args(tok,uid,receipt)
        for other in ("0", "999", "60000", "1000;other", None, 1000):
            with self.assertRaises(service.Refused):
                service.install_args(name,other,receipt)
        for digest in (None,"40",receipt+" ", "f"*63+"g"):
            with self.assertRaises(service.Refused):
                service.install_args(name,uid,digest)

    def test_existing_state_must_have_a_single_read_only_mount_without_children(self):
        root = service.STATE
        row = "12 1 0:33 /ignored %s ro,nosuid - ext4 /dev/synthetic rw" % root
        service.require_read_only_view(root, row)
        for text in ("", row.replace("ro,nosuid", "rw,nosuid"), row+"\n"+row,
                     row.replace(str(root),str(root)+"-other"), row+"\n"+row.replace(str(root),str(root)+"/nested")):
            with self.assertRaises(service.Refused):
                service.require_read_only_view(root,text)
        for check in (True, False):
            cmd = service.service_command(check_only=check)
            self.assertEqual([arg for arg in cmd if str(root) in arg],
                             ["--property=TemporaryFileSystem=/opt/kingsoft/.auth:ro,nosuid,nodev,noexec,mode=0700"])

    def test_private_view_cannot_be_replaced_by_a_read_only_copy_of_the_real_tree(self):
        root = service.STATE
        row = "12 1 0:33 / %s ro,nosuid,nodev,noexec - tmpfs tmpfs ro,mode=700" % root
        service.require_read_only_view(root, row, masked=True)
        for entry in (row.replace(" - tmpfs", " - ext4"), row.replace(" / ", " /real/ "),
                      row.replace(",nodev", ""), row.replace(",noexec", ""), row.replace(",nosuid", ""),
                      row.replace(" ro,", " rw,"), row+"\n"+row):
            with self.assertRaises(service.Refused):
                service.require_read_only_view(root,entry,masked=True)
        self.assertIn("--property=" + service.EMPTY_STATE, service.service_command(check_only=False))

    def test_host_only_reads_boundary_and_rejects_overmounts_and_unowned_directories(self):
        info=SimpleNamespace(st_mode=0o40770,st_uid=0,st_gid=0,st_dev=44,st_ino=705,st_ctime_ns=17)
        parent=SimpleNamespace(st_mode=0o40755,st_uid=0)
        def metadata(path):
            if path == service.EMPTY_HOME:
                raise FileNotFoundError()
            self.assertIn(path,(service.BASE.parent,service.BASE,service.STATE,service.EMPTY_HOME.parent))
            return info if path == service.STATE else parent
        with patch.object(service.os,"geteuid",return_value=0),patch.object(Path,"lstat",metadata), \
                patch.object(Path,"read_text",autospec=True) as mounts:
            mounts.return_value="12 1 0:33 / / ro - tmpfs tmpfs rw"
            self.assertEqual(service.host_boundary(),(44,705,0o40770,17))
            mounts.assert_called_once_with(Path("/proc/self/mountinfo"))
            for mount in (str(service.STATE),str(service.STATE)+"/sub"):
                mounts.return_value="12 1 0:33 / %s ro - tmpfs tmpfs rw" % mount
                with self.assertRaises(service.Refused):
                    service.host_boundary()
            mounts.return_value="12 1 0:33 / / ro - tmpfs tmpfs rw"
            for change in (dict(st_mode=0o120777),dict(st_mode=0o40777),dict(st_gid=125),dict(st_uid=125)):
                with patch.multiple(info,**change),self.assertRaises(service.Refused):
                    service.host_boundary()

    def test_no_placeholder_collision_or_parent_link_on_the_host(self):
        for mode in (0o40755, 0o120755, 0o40777):
            info = SimpleNamespace(st_mode=mode, st_uid=0)
            with patch.object(Path, "lstat", return_value=info), self.assertRaises(service.Refused):
                service.ensure_placeholder_absent()
        with patch.object(Path, "lstat", side_effect=[
                SimpleNamespace(st_mode=0o40755, st_uid=0), PermissionError()]), self.assertRaises(PermissionError):
            service.ensure_placeholder_absent()

    def test_removal_requires_only_one_inert_private_child_and_install_sees_none(self):
        empty = service.EMPTY_HOME
        row = "99 1 0:11 / %s ro,nosuid,nodev,noexec - tmpfs tmpfs ro" % empty
        listing = {"/root": [], "/home": [empty.name], "/run/user": [], str(empty): []}
        info = SimpleNamespace(st_mode=0o40700, st_uid=0, st_gid=0)
        flags = SimpleNamespace(f_flag=service.os.ST_RDONLY)
        with patch.object(service.os, "listdir", side_effect=lambda p:listing[str(p)]), \
                patch.object(Path, "lstat", return_value=info), \
                patch.object(service.os, "statvfs", return_value=flags):
            service.verify_home_views(row, removing=True)
            for bad in ("", row.replace("tmpfs", "ext4"), row.replace("ro,", "rw,"),
                        row.replace("noexec", "exec"), row+"\n"+row, row.replace(" / ", " /bind "),
                        row+"\n"+row.replace(str(empty), "/root/extra"),
                        row+"\n"+row.replace(str(empty), "/run/user/extra")):
                with self.assertRaises(service.Refused):
                    service.verify_home_views(bad, removing=True)
            with self.assertRaises(service.Refused):
                service.verify_home_views(row, removing=False)
            for key in listing:
                with patch.dict(listing,{key:listing[key]+["unexpected"]}), self.assertRaises(service.Refused):
                    service.verify_home_views(row, removing=True)
            for bad in (dict(st_mode=0o40755),dict(st_mode=0o120700),dict(st_uid=1000),dict(st_gid=1000)):
                with patch.multiple(info,**bad), self.assertRaises(service.Refused):
                    service.verify_home_views(row, removing=True)
            with patch.object(flags,"f_flag",0), self.assertRaises(service.Refused):
                service.verify_home_views(row, removing=True)
            with patch.dict(listing,{"/home":[]}):
                service.verify_home_views("", removing=False)
                with self.assertRaises(service.Refused):
                    service.verify_home_views(row, removing=True)
        self.assertEqual(service.PROPERTIES,service.COMMON+(service.EMPTY_STATE,service.HOME_MASK))
        self.assertFalse(any(str(empty) in prop for prop in service.COMMON))

    def test_failed_dpkg_events_are_only_exported_as_fixed_codes(self):
        for message,tag in ((b"Read-only file system", "readonly"), (b"post-removal script", "postrm"),
                            (b"Operation not permitted","denied"),(b"Device or resource busy", "busy"),
                            (b"unknown","failed")):
            diagnostic = io.BytesIO(b"a"*16384+b"\nprivate-path "+message+b"\n")
            process=SimpleNamespace(stderr=diagnostic,wait=lambda:1)
            with patch.object(service.subprocess,"Popen",return_value=contextlib.nullcontext(process)) as started:
                with self.assertRaises(service.Refused):
                    service.remove_package()
                self.assertEqual(service.PHASE,"removal-"+tag)
                self.assertEqual(diagnostic.tell(),len(diagnostic.getvalue()))
                started.assert_called_once()

    def test_no_missing_permission_or_namespace_proof_can_reach_the_installer(self):
        with patch.object(service, "protected", side_effect=service.Refused), \
                patch.object(service.subprocess,"run") as launch:
            with self.assertRaises(service.Refused):
                service.fresh_install()
            launch.assert_not_called()

    def test_no_touch_to_prior_state_even_after_an_exact_approval(self):
        policy = Mock()
        policy.review.return_value = self.approved()
        loader = Mock()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve()
            base = path / "vendor"
            base.mkdir()
            held = base / "personal"
            held.write_bytes(b"synthetic only")
            script = path / "worker"
            helper = path / "ming_install_review.py"
            helper.write_text("# placeholder")
            original = Path.stat
            def owner(p, *a, **kw):
                if p == helper or p == path:
                    return SimpleNamespace(st_uid=0, st_mode=0o100644 if p==helper else 0o40755)
                return original(p,*a,**kw)
            with patch.object(service, "BASE", base),patch.object(service, "SCRIPT", str(script)), \
                    patch.object(service, "protected"),patch.object(service,"_private_copy"), \
                    patch.object(service, "read_only_mount"),patch.object(Path,"stat",owner), \
                    patch.object(service.importlib.util,"spec_from_file_location",return_value=SimpleNamespace(loader=loader)), \
                    patch.object(service.importlib.util,"module_from_spec",return_value=policy), \
                    patch.object(sys,"argv",["test","--install-reviewed","ming-wps-a01_2345","1000","f"*64]), \
                    patch.object(service.subprocess,"run") as run:
                with self.assertRaises(service.Refused):
                    service.fresh_install()
                run.assert_not_called()
            self.assertEqual(held.read_bytes(),b"synthetic only")

    def test_ordinary_repair_cannot_invoke_this_package_or_global_configuration(self):
        installer = module("ming-package-installer")
        runner=Mock()
        inst=installer.PackageInstaller(runner=runner,uid_getter=lambda:0,environ={})
        self.assertEqual(inst.repair(PKG)["state"],"maintenance_hold")
        runner.assert_not_called()
        runner.return_value=(1,"","sensitive text")
        result=inst.repair("ordinary")
        self.assertFalse(result["ok"])
        runner.assert_called_once()
        self.assertNotIn("sensitive",str(result))

    def test_staging_requires_an_authorized_root_copy_not_an_arbitrary_path(self):
        with patch.object(service.os,"geteuid",return_value=0):
            for path in ("/tmp/other.deb", "/var/tmp/ming-install-12345678/other.deb",
                         "/var/tmp/ming-install-abcd1234/../reviewed.deb", "/home/user/reviewed.deb"):
                with self.assertRaises(service.Refused):
                    with service.staged_install(path,"1000",self.approved()):
                        self.fail("wrong path reached service")

    def test_secondary_root_copy_requires_current_privileged_mount_validation(self):
        source = "/mnt/ming-storage/example/ming-install27-" + "a"*32 + "-" + "1"*16 + "/reviewed.deb"
        with patch.object(service.os, "geteuid", return_value=0), \
                patch.object(service, "_private_copy", side_effect=RuntimeError("checked input")) as check_copy:
            with self.assertRaises(service.Refused):
                with service.staged_install(source, "1000", self.approved(), validate_stage=lambda path: False):
                    self.fail("invalid mount reached protected copy")
            check_copy.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "checked input"):
                with service.staged_install(source, "1000", self.approved(), validate_stage=lambda path: str(path) == source):
                    self.fail("sentinel did not run")
            check_copy.assert_called_once_with(Path(source))


class Binding(unittest.TestCase):
    def test_ui_never_substitutes_another_installed_version_after_review(self):
        ui = store.StoreController()
        provider = ui.catalog.registry.get("vendor-official")
        installed = dict(installed=True, version=VER, architecture="amd64")
        with tempfile.TemporaryDirectory() as tmp, patch.object(provider, "installed_state", return_value=installed):
            root = Path(tmp).resolve()
            for version in (None, "", "3.0"):
                with self.assertRaises(ValueError):
                    ui.create_transaction("remove", "vendor-official", "wps", root, reviewed_removal=version)
            self.assertFalse(list(root.iterdir()))
            ui.create_transaction("remove", "vendor-official", "wps", root, reviewed_removal=VER)
            file, = root.glob("*.json")
            data = json.loads(file.read_text())
            self.assertEqual(data["expected_version"], VER)
            self.assertEqual(data["action"], "remove")
            self.assertNotIn("command", data)

    def test_unverified_local_file_cannot_authorize_another_program_or_service(self):
        ctl = control.StoreControl()
        valid = dict(installed=True, version=VER, architecture="amd64")
        with patch.object(ctl, "_installed", return_value=valid) as current:
            ctl._removal_target(REQ, ITEM)
            for request in (dict(expected_version=None), dict(expected_version=VER+"2"), dict(app_id="other"),
                            dict(provider="spark-public")):
                with self.assertRaises(control.StoreControlError):
                    ctl._removal_target(SimpleNamespace(**dict(vars(REQ),**request)), ITEM)
            for change in (dict(installed=False), dict(architecture="all"), dict(version="0")):
                current.return_value = dict(valid, **change)
                with self.assertRaises(control.StoreControlError):
                    ctl._removal_target(REQ, ITEM)

    def test_private_directory_cannot_disappear_or_be_substituted_during_removal(self):
        for outcomes, calls in (([service.Refused()],0),([1,2],1),([1,OSError()],1)):
            ctl=control.StoreControl(runner=Mock(return_value=(0,"wps-removal-verified","")))
            ctl._office_helper=lambda:service
            with patch.object(service,"host_boundary",side_effect=outcomes), self.assertRaises(control.StoreControlError):
                ctl._remove_with_home_protection()
            self.assertEqual(ctl.runner.call_count,calls)

    def test_authorization_never_falls_back_to_unprotected_removal(self):
        for failure in ("isolation", "identity", "changed", None):
            commands = []
            def run(cmd, timeout):
                commands.append(cmd)
                if cmd[0] == "apt-get":
                    self.assertIn("-s", cmd)
                    return 0, GOOD, ""
                self.assertEqual(cmd, service.service_command(check_only=False))
                if failure:
                    return 1, "wps-removal-unverified-"+failure, "private data"
                return 0, "wps-removal-verified\n", ""
            ctl = control.StoreControl(runner=run)
            ctl._office_helper = lambda: SimpleNamespace(host_boundary=lambda:(55,12,0o40770,17),
                service_command=service.service_command, Refused=service.Refused)
            valid = dict(installed=True, version=VER, architecture="amd64")
            ctl._installed = Mock(side_effect=[valid, dict(valid, version="1") if failure=="changed" else valid])
            ctl._is_protected = lambda name: False
            ctl._provider = lambda req: SimpleNamespace(get=lambda key: ITEM)
            ctl._load_request = lambda *a: (None, REQ)
            ctl._journal = lambda *a: None
            ctl._verify_removed = Mock(return_value={"installed":False})
            ctl._refresh_desktop = lambda *a: {"desktop_database":True}
            if failure:
                with self.assertRaises(control.StoreControlError) as caught:
                    ctl._execute_request(1000, SimpleNamespace(pw_name="fixture"), "remove", "unused")
                self.assertNotIn("private data",str(caught.exception))
                ctl._verify_removed.assert_not_called()
            else:
                self.assertTrue(ctl._execute_request(1000, SimpleNamespace(pw_name="fixture"), "remove", "unused")["ok"])
                ctl._verify_removed.assert_called_once_with(PKG)
            self.assertEqual(len(commands), 1 if failure=="changed" else 2)

    def test_installed_office_is_not_silently_upgraded_by_local_or_repository_request(self):
        class Cache(dict):
            broken_count = 0
        pkg = SimpleNamespace(installed=SimpleNamespace(version=VER))
        library = SimpleNamespace(config=SimpleNamespace(find=lambda key:"amd64"), version_compare=lambda *a:1)
        for local in (True,False):
            with patch.object(apt, "_run", return_value=(0,"")) as run, \
                    patch.object(apt, "_local_info", return_value=({}, "")):
                with self.assertRaises(apt._Refused) as error:
                    apt._resolve("/unused", PKG, "13.1", local, Cache({PKG:pkg}), library)
                self.assertEqual(error.exception.code, "maintenance_hold")
                run.assert_called_once()
