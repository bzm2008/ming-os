"""Pure contract tests. No KVM, network, authorization, vendor installer or program."""
from copy import deepcopy
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/meeting-transition27"
sys.path.insert(0, str(HERE))
import meeting_host as host
import meeting_scope as case


def synthetic():
    pair = {}
    for stage, (version, size, digest) in case.ARCHIVES.items():
        pair[stage] = dict(package=case.PKG, version=version, size=size, sha256=digest, architecture="amd64",
                           desktop=dict(mode=420, size=300, sha256=case.DESKTOP_SHA),
                           launcher=dict(mode=493, size=400, sha256="2"*64),
                           main=dict(mode=493, size=500, sha256="3"*64),
                           scripts={k: dict(mode=493, size=600, sha256=v) for k, v in case.PRIOR_SCRIPTS.items()})
    return pair


def success(phase):
    data = dict(outcome="done", input_verified=True, media_readonly=True, exact_provider=True,
                audit_clean=True, marker_retained=True, staging_clean=True, no_capture_device=True,
                ancestors_verified=True, launch_chain=True, scripts_verified=True, unplanned_process=False,
                offline=phase != "new")
    row = dict(events=list(case.STEPS[phase]), guest=data, readonly_input=True, marker=True, exact_packages=True,
               dpkg_verified=True, policy_unchanged=True, files_verified=True, root_journal=True,
               fixture_unchanged=True, profile_consistent=True, empty_greeter_verified=True,
               network="restricted" if phase == "new" else "none")
    if phase in ("old", "new", "remove"):
        row["submitted"] = True
        data.update(authenticated=True, package_readback=True, store_journal=True, request_bound=phase != "old")
    if phase in ("cancel", "new"):
        data.update(updates_page=True, desk_row_selected=True, localized_card=True, update_clicked=True, vendor_notice=True,
                    install_clicked=False)
    if phase == "cancel":
        row.update(no_write=True)
        data.update(cancelled=True, declined_no_write=True)
    if phase in case.OPEN:
        data.update(entry_verified=True, window_stable=True, owner_executable=True, width=378, height=670, process_count=1,
                    sandbox_disabled=False, single_visible_entry=True, window_title_exact=True, window_elf=True,
                    ordinary_owner=True, stable_exit=True, exited_after_close=True, window_closed=True, close_remaining=0,
                    title_id=0, cold_reopen=phase == "reopen", descendant_unsafe=False, descendants_without_exe=0,
                    descendants_unreadable=0, renderer_unreadable=0, no_renderer_observed=True, sandbox_observed=False,
                    renderer_restricted=False, renderer_comm=0, renderer_count=0, webkit_count=0)
    if phase == "old":
        data.update(apt_actions=2, desktop_activated=True, apt_only_target=True, preview_matches=True, approval_exact=True,
                    ui_plan_matches=True, request_digest=True, uid_verified=True, state_matches=True, cached_stage=True)
        row["disk"] = dict(store_results=[dict(state="installed", pkg_match=True, version_match=False)])
    if phase in ("old", "new"):
        row.update(installed=[case.ARCHIVES[phase][0],"amd64"],version_masked_in_store=True)
        row.setdefault("disk",{})["dpkg_target"]=dict(amd64=True,healthy=True,version_matches=True,state="installed")
    if phase == "reopen":
        data.update(open_clicked=True, desk_title_seen=True, desk_result_seen=True)
    if phase == "new":
        data.update(disconnected=True, version_changed=True, no_app_while_downloading=True, rx_covers_object=True,
                    guest_rx_mib=189)
        row.update(enabled_after_claim=True, link_down=True, receipt=list(case.RECEIPT),
                   transfers={case.HOSTS[0]: dict.fromkeys(("started", "hello", "origin", "connected",
                                                             "sent", "received", "mib", "bulk"), 1)})
    if phase == "remove":
        data.update(apt_actions=1, apt_only_target=True, removed=True, catalog_hit=True)
    return row


class Meeting(unittest.TestCase):
    def test_pair_matches_the_frozen_store_and_reviewed_scripts(self):
        reviewed = case.read(HERE / "approved-pair.json")
        self.assertEqual(case.fingerprint(reviewed), "c2a7b2ac1dbbd08682b7e2d3a60d286b0d2b20c1a0639043374054d6bb8f3b54")
        plan = case.plan(reviewed)
        for key in ("desktop", "main", "launcher", "scripts"):
            self.assertEqual(reviewed["old"][key], reviewed["new"][key])
        core = runpy.run_path(str(ROOT / "assets/ming-store-core.py"))
        provider = core["VendorOfficialProvider"](ROOT / "assets/ming-store-catalog")
        core["VendorOfficialProvider"] = lambda: provider
        self.assertEqual(host.guest.catalog(plan, core)["download_size"], 197268516)
        reviewed["new"]["scripts"]["postrm"]["mode"] = 420
        with self.assertRaises(RuntimeError):
            case.plan(reviewed)

    def test_source_checkout_includes_privacy_assertions_before_boot(self):
        workflow = (ROOT / ".github/workflows/ming-27-meeting-transition.yml").read_text()
        checkout = workflow.split("sparse-checkout: |", 1)[1].split("sparse-checkout-cone-mode:", 1)[0].split()
        for name in ("ming-permissions.py", "ming_permissions27.py", "ming_portal27.py", "ming_wps_handoff.py",
                     "ming-store-core.py", "ming-store-control.py", "ming-store.py", "ming-package-installer.py"):
            self.assertIn("assets/" + name, checkout)
            self.assertTrue((ROOT / "assets" / name).is_file())
        for name in ("catalog27.py", "web_launch27.py"):
            self.assertIn("desktop/shell/ming_shell/" + name, checkout)

    def test_no_dynamic_admission(self):
        with patch.object(case, "REVIEWED_PAIR_SHA256", None), patch.object(host.lab, "ci") as ci:
            with self.assertRaisesRegex(RuntimeError, "review pending"):
                host.main(Path("/no-admission"))
            ci.assert_not_called()
            with self.assertRaises(RuntimeError):
                case.plan(synthetic())
        self.assertNotEqual(case.REVIEWED_PAIR_SHA256, case.fingerprint(synthetic()))

    def test_strict_pair_and_guest_copy(self):
        pair = synthetic()
        with tempfile.TemporaryDirectory() as tmp, patch.object(case, "REVIEWED_PAIR_SHA256", case.fingerprint(pair)):
            path = Path(tmp).resolve() / "plan.json"
            p = case.plan(pair)
            path.write_text(json.dumps(p))
            self.assertEqual(case.validated(path), p)
            for field, value in (("url", "https://localhost/"), ("legacy", 0), ("commit", "b"*40),
                                 ("mode", "fresh"), ("command", "other"), ("dependencies", [])):
                path.write_text(json.dumps(dict(p, **{field: value})))
                with self.assertRaises(RuntimeError):
                    case.validated(path)
            path.write_text('{"legacy":true,"legacy":false}')
            with self.assertRaises(RuntimeError):
                case.read(path)
            pair["new"]["main"]["sha256"] = "a"*64
            with self.assertRaises(RuntimeError):
                case.plan(pair)

    def test_even_repinning_cannot_change_archive_or_introduce_script(self):
        for field, value in (("version", "3.26.10.401"), ("architecture", "arm64"), ("package", "meeting"),
                             ("size", 1), ("sha256", "a"*64), ("command", "no"), ("scripts", {}),
                             ("launcher", dict(mode=0o4755, size=2, sha256="a"*64))):
            pair = synthetic()
            pair["old"][field] = value
            with patch.object(case, "REVIEWED_PAIR_SHA256", case.fingerprint(pair)), self.assertRaises(RuntimeError):
                case.plan(pair)

    def test_installed_provider_logic_on_local_catalog(self):
        core = runpy.run_path(str(ROOT / "assets/ming-store-core.py"))
        provider = core["VendorOfficialProvider"](ROOT / "assets/ming-store-catalog")
        core["VendorOfficialProvider"] = lambda: provider
        with patch.object(case, "REVIEWED_PAIR_SHA256", case.fingerprint(synthetic())):
            p = case.plan(synthetic())
        item = host.guest.catalog(p, core)
        labels = ["腾讯会议", "wemeet · 3.26.10.401 · 厂商官方"]
        with patch.object(host.guest.daily, "TITLES", {case.APP: case.NAME}):
            self.assertTrue(host.guest.daily.card_matches(labels, p))
            self.assertFalse(host.guest.daily.card_matches(["腾讯会议", "wemeet · 3.26.10.401 · 星火"], p))
        self.assertEqual(item["name"], case.NAME)
        self.assertEqual(host.lab.vendor.guest.APPS[case.APP][-2:], (p["new"]["sha256"], case.HOSTS))
        with patch.dict(core["VENDOR_EXACT_REDIRECTS"], {case.APP: case.URL}), self.assertRaises(RuntimeError):
            host.guest.catalog(p, core)

    def test_cancel_default_and_localized_exact_consent(self):
        body = ("3.26.10.401 · amd64 · 197 MB\nupdatecdn.meeting.qq.com\n\n商店通过 HTTPS 下载并核对项目记录的 SHA256，"
                "未验证厂商签名。授权后会安装软件及所需依赖。请阅读并遵守厂商许可，首次启动时由你确认相关协议。")
        def match(text=body, default="cancel"):
            return case.notice("从厂商下载并安装腾讯会议？", text, dict(app=case.APP, url=case.URL), default, "cancel")
        self.assertTrue(match())
        self.assertFalse(match(default="accept"))
        self.assertFalse(match(body.replace("401", "400")))
        self.assertFalse(match(body.replace("qq.com", "qq.com.invalid")))
        self.assertFalse(match(body.replace("未验证", "已验证")))

    def test_relay_single_use_public_ip_and_expected_host_only(self):
        relay, h, ip = host.relay, case.HOSTS[0], "1.1.1.1"
        token = (h + " " + ip + "\n").encode()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for wrong in (token + token, b"", token.replace(b"qq.com", b"qq.com.invalid")):
                with self.assertRaises(RuntimeError):
                    relay["consume"](work, wrong, h, ip)
            with self.assertRaises(ValueError):
                relay["address"](h, "127.0.0.1", "/tmp/ming27-12345678/vendor-access")
            relay["consume"](work, token, h, ip)
            with self.assertRaises(FileExistsError):
                relay["consume"](work, token, h, ip)

    def test_receipt_disconnect_and_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = dict(enabled_after_claim=True)
            vm = SimpleNamespace(work=Path(tmp), report={"new": row})
            log = vm.work / "vendor-session.serial"
            log.write_text("MING_MEETING:received;")
            with patch.object(host.lab, "disconnect") as dis:
                host.guarded_records(vm, "vendor-session")
                dis.assert_called_once_with(vm)
                self.assertEqual(row["receipt"], ["received"])
                log.write_text("MING_MEETING:received;MING_MEETING:installing;")
                with self.assertRaises(RuntimeError):
                    host.guarded_records(vm, "vendor-session")

    def test_dpkg_upgrade_only(self):
        with patch.object(case, "REVIEWED_PAIR_SHA256", case.fingerprint(synthetic())):
            p = case.plan(synthetic())
        packages, actions = host.desk.expectations({}, p, "new")
        self.assertEqual(packages, {"wemeet": ["3.26.10.401", "amd64"]})
        line = b"2026-12-30 00:00:00 upgrade wemeet:amd64 3.26.10.400 3.26.10.401\n"
        self.assertTrue(host.desk.actions_exact(line, actions))
        for wrong in (None, b"", line.replace(b"upgrade", b"install"), line.replace(b"400", b"401"),
                      line + line, line.replace(b"amd64", b"arm64"), line + b"date time remove extra:amd64 1 <none>\n"):
            self.assertFalse(host.desk.actions_exact(wrong, actions))

    def test_real_store_masks_both_versions_but_cannot_authorize_either(self):
        core=runpy.run_path(str(ROOT / "assets/ming-store-core.py"))
        plan=case.plan(case.read(HERE/"approved-pair.json"))
        for stage, other in (("old","new"),("new","old")):
            version = case.ARCHIVES[stage][0]
            stored = (dict(provider="local-deb",app_id=case.PKG,action="install",state="installed",version=version)
                      if stage == "old" else dict(provider="vendor-official",app_id=case.APP,action="update",
                        state="succeeded",ok=True,request_id="a"*32,installed_state=dict(installed=True,
                        version=version,architecture="amd64")))
            # Journal refuses any group/world-writable ancestor, including
            # a shared /tmp. Exercise the real guard under our private home.
            with tempfile.TemporaryDirectory(prefix=".ming-journal-check-",dir=Path.home().resolve()) as tmp:
                path=Path(tmp).resolve()/"entry.jsonl"
                core["TransactionJournal"](path).write(stored)
                record=json.loads(path.read_bytes())
            self.assertTrue(case.journal_record([record],stage))
            for wrong in ([stored],[record,record],[],[dict(record,app_id="other")]):
                self.assertFalse(case.journal_record(wrong,stage))
            with patch.object(host.guest.base,"check",dict(package_state=lambda _:
                    dict(installed=True,architecture="amd64",version=case.ARCHIVES[other][0])),create=True):
                self.assertFalse(host.guest.confirmed([record],plan,stage))
            with patch.object(host.guest.base,"check",dict(package_state=lambda _:
                    dict(installed=True,architecture="amd64",version=version)),create=True):
                self.assertTrue(host.guest.confirmed([record],plan,stage))
            row=success(stage)
            self.assertFalse(host.acceptable(stage,dict(row,installed=[case.ARCHIVES[other][0],"amd64"])))
            self.assertFalse(host.acceptable(stage,dict(row,version_masked_in_store=False)))
            row["disk"]["dpkg_target"]["version_matches"]=False
            self.assertFalse(host.acceptable(stage,row))

    def test_each_stage_requires_independent_evidence(self):
        for phase in case.STEPS:
            row = success(phase)
            self.assertTrue(host.acceptable(phase, row), phase)
            for key in ("dpkg_verified", "files_verified", "exact_packages", "policy_unchanged",
                        "fixture_unchanged", "marker", "root_journal", "profile_consistent", "readonly_input"):
                self.assertFalse(host.acceptable(phase, dict(row, **{key: False})))
            for key in ("no_capture_device", "scripts_verified", "launch_chain", "staging_clean", "audit_clean"):
                self.assertFalse(host.acceptable(phase, dict(row, guest=dict(row["guest"], **{key: False}))))
        self.assertFalse(host.acceptable("cancel", dict(success("cancel"), no_write=False)))
        self.assertFalse(host.acceptable("cancel", dict(success("cancel"), submitted=True)))
        self.assertFalse(host.acceptable("new", dict(success("new"), receipt=["received"])))
        self.assertFalse(host.acceptable("new", dict(success("new"), transfers={})))
        for phase, changes in (("old", {"ui_plan_matches": False}), ("old", {"desktop_activated": False}),
                               ("new", {"version_changed": False}), ("new", {"install_clicked": True}),
                               ("reopen", {"window_title_exact": False}), ("reopen", {"open_clicked": False}),
                               ("reopen", {"stable_exit": False}), ("reopen", {"close_remaining": 1}),
                               ("reopen", {"renderer_count": 1}), ("remove", {"apt_actions": 2})):
            row = success(phase)
            row["guest"].update(changes)
            self.assertFalse(host.acceptable(phase, row))

    def test_incorrect_script_owner_or_mode_fails_readback(self):
        pin = synthetic()["new"]["scripts"]["preinst"]
        path = case.script_path("preinst")
        st = dict(st_uid=0, st_gid=0, st_nlink=1, st_size=pin["size"], st_mode=0o100755)
        g = SimpleNamespace(is_file=lambda p: True, realpath=lambda p: p,
                            lstatns=lambda p: st if p == path else dict(st_mode=0o40755, st_uid=0, st_gid=0),
                            checksum=lambda algo, p: pin["sha256"])
        self.assertTrue(host.trusted(g, path, pin))
        for field, value in (("st_uid", 1000), ("st_gid", 1000), ("st_nlink", 2),
                             ("st_size", 0), ("st_mode", 0o100775), ("st_mode", 0o104755)):
            with patch.dict(st, {field: value}):
                self.assertFalse(host.trusted(g, path, pin))

    def test_guest_and_host_share_checked_vocabulary(self):
        # Isolate module-level fixture selection from other test cases.
        import subprocess
        script = ("import sys;sys.path.insert(0,sys.argv[1]);import meeting_host as h;"
                  "h.guest.configure();assert h.base.PROBE == h.guest.ENTRY;"
                  "assert h.base.PHASES == tuple(h.case.STEPS);"
                  "[h.lab.lab.checked(r) for r in json.loads(sys.argv[2])]")
        subprocess.run([sys.executable, "-IB", "-c", "import json;" + script, str(HERE),
                        json.dumps([success(p)["guest"] for p in case.STEPS])], check=True, timeout=20)

    def test_unobserved_profile_cannot_pass(self):
        report = {p: dict(operation_verified=True, profile_preserved=True, normal_exit=True) for p in case.STEPS}
        self.assertEqual(host.conclude(report), "verified")
        for phase in ("new", "remove", "cancel"):
            partial = deepcopy(report)
            partial[phase]["profile_preserved"] = False
            self.assertEqual(host.conclude(partial), "partial")
            self.assertFalse(partial["update_verified"])


if __name__ == "__main__":
    unittest.main()
