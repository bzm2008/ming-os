"""Closed WPS removal scope. All mutation and authorization calls are synthetic."""
import importlib.util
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
                return SimpleNamespace(returncode=int(refusal == "failed"))

            argv = [service.SCRIPT] + ([] if refusal == "missing" else
                    ["--check-only" if refusal == "check-only" else "--remove-reviewed"])
            with patch.object(sys, "argv", argv), patch.dict(sys.modules, {"apt_pkg": lib}), \
                    patch.object(service, "protected", log("isolated")), \
                    patch.object(service, "verify_installed", identity), patch.object(service, "query", query), \
                    patch.object(service.subprocess, "run", command):
                if refusal and refusal != "check-only":
                    with self.assertRaises(service.Refused):
                        service.run_reviewed_action()
                else:
                    service.run_reviewed_action()
            expected = ["isolated", "lock", "held", "identity"]
            if refusal in ("failed", None):
                expected += ["release-inner", "remove", "acquire-inner"]
            self.assertEqual(events, expected+["unlock"])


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
