"""Private daily upgrade contracts. All UI, media and authorization inputs are synthetic."""
import copy
import json
from pathlib import Path
import runpy
import ssl
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/daily-upgrade27"
WORKFLOW = ROOT / ".github/workflows/ming-27-daily-upgrade.yml"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    for name in ("scope","daily_guest","https_relay","domestic_guest","domestic_probe","vm_guest",
                 "vm_evidence","vm_run","vm_scope","vendor_forward","vendor_probe"):
        sys.modules.pop(name, None)
    run = runpy.run_path(str(QA/"runner.py"))
scope, guest, base, relay = [run[key] for key in ("scope","guest","base","https_relay")]
PIN = "52560000001 " + "a"*40 + " " + "4"*64 + " 1800000000"


def make_item(app):
    plan = scope.plan(app)
    entry = next(item for item in json.loads((ROOT/"assets/ming-store-catalog/vendor-official.json").read_bytes())
                 ["applications"] if item["app_id"] == app)
    plan["vendor"] = entry
    return plan


def valid_row(phase):
    data = dict.fromkeys(base.ENTRY_FLAGS, True)
    data.update(outcome="done", entry_verified=True, binary_is_link=False, desktop_sandbox_disabled=False, gio_dbus=False,
                input_verified=True, media_readonly=True, exact_provider=True, audit_clean=True, marker_retained=True,
                staging_clean=True, store_journal=True, authenticated=True, package_readback=True, offline=phase!="new",
                window_stable=True, exited_after_close=True, sandbox_disabled=False, renderer_restricted=True,
                renderer_count=2, filtered=2, no_new_privs=2, renderer_unreadable=0, width=900,height=500,process_count=9,
                apt_actions=1 if phase=="remove" else 2, apt_only_target=True, request_digest=True, uid_verified=True,
                cached_stage=True, preview_matches=True, approval_exact=True, ui_plan_matches=True, state_matches=True,
                cold_reopen=True, request_bound=True, profile_retained=True, profile_files=4, updates_page=True,
                localized_card=True, update_clicked=True, vendor_notice=True, version_changed=True, disconnected=True,
                previous_launcher_verified=True, no_app_while_downloading=True, removed=True,catalog_hit=True)
    return dict(app="marktext", events=list(guest.STEPS[phase]), guest=data, readonly_input=True, marker=True,
                exact_packages=True, policy_unchanged=True, profile_verified=True, dpkg_verified=True,files_verified=True,
                root_journal=True,submitted=phase!="reopen",network="restricted" if phase=="new" else "none",
                enabled_after_claim=True, link_down=True, transfers={scope.HOSTS[0]:{"received":1},
                                                                    scope.HOSTS[1]:{"received":1,"bulk":1}})


class DailyUpgrade(unittest.TestCase):
    def test_removal_after_update_expects_successor_even_with_old_medium(self):
        for app in ("motrix", "marktext"):
            plan = dict(make_item(app), legacy=False)
            self.assertNotEqual(plan["old"]["version"], plan["new"]["version"])
            check = guest.local.preflight_version
            self.assertEqual(check(plan, "remove"), plan["old"]["version"])
            self.assertEqual(check(plan, "remove", after_update=True), plan["new"]["version"])
            for change, stage in (({}, "old"), ({}, "reopen"), ({"legacy":True}, "remove"),
                                  ({"app":"unknown"}, "remove"), ({"old":plan["new"]}, "remove"),
                                  ({"vendor":dict(plan["vendor"], version=plan["old"]["version"])}, "remove")):
                with self.assertRaisesRegex(RuntimeError, "bad-catalog"):
                    check(dict(plan, **change), stage, after_update=True)

    def test_update_page_evidence_has_no_untrusted_text(self):
        data, plan = {}, make_item("motrix")
        guest.visible_page(["other-secret","统一更新中心","motrix · "+plan["new"]["version"]+" · 厂商官方"], plan, data)
        self.assertEqual(data, dict(daily_center=True, daily_meta=True))
        for text,code in (("页面暂不可用","page-unavailable"),("页面加载超时","page-timeout")):
            with self.assertRaisesRegex(RuntimeError, code):
                guest.visible_page([text],plan,data)

    def test_only_exact_two_targets_and_fresh_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp)/"scope"
            obj = dict(apps=["marktext","motrix"],image=PIN,attempt=2)
            file.write_text(json.dumps(obj))
            self.assertEqual(scope.request(file), obj)
            for change in (dict(apps=[]), dict(apps=["uuyc"]), dict(apps=["marktext","marktext"]),
                           dict(image=PIN.replace("52560000001","52546966744")), dict(image=PIN+"\nX=oops"),
                           dict(attempt=True),dict(host="other.invalid"),dict(allow_extra=True)):
                file.write_text(json.dumps(dict(obj, **change)))
                with self.assertRaises(ValueError):
                    scope.request(file)

    def test_prior_official_assets_and_catalog(self):
        cases = {"marktext":(661407616,818609255), "motrix":(904831632,925586446)}
        for app, pair in cases.items():
            proof = scope.prior(app)
            self.assertEqual(tuple(proof[k]["asset_id"] for k in ("old","new")), pair)
            self.assertTrue(proof["static_only"] and proof["metadata_verified"] and proof["source_license_hashes_verified"])
            self.assertFalse(proof["installed"] or proof["publisher_signature_verified"])
            plan = make_item(app)
            self.assertTrue(base.reviewed_removal_entry(plan["vendor"], plan))
            self.assertEqual(plan["vendor"]["download_url"], plan["url"])
            self.assertEqual(plan["vendor"]["download_size"], plan["new"]["size"])
            self.assertNotEqual(plan["new"]["payload"]["program"]["sha256"], plan["old"]["payload"]["program"]["sha256"])
            self.assertEqual(plan["new"]["payload"]["desktop"]["exact_entry"], True)

    def test_scoped_fresh_metadata_preserves_the_original_release_checks(self):
        workflow = WORKFLOW.read_text()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            folder.chmod(0o700)
            for app in scope.REVIEWS:
                item, releases, _ = scope.MEDIA["plan"](app)
                self.assertIn("%s) repo=%s; old=%s; new=%s" % (
                    app, item["repository"], releases[0]["tag"], releases[1]["tag"]), workflow)
                for stage, release in zip(("old", "new"), releases):
                    path = folder / (stage + ".json")
                    meta = dict(tag_name=release["tag"], draft=False, prerelease=False, published_at="test",
                                assets=[dict(id=release["asset_id"], name=release["name"], size=release["bytes"],
                                             browser_download_url=release["url"], digest="sha256:"+release["sha256"])])
                    path.write_text(json.dumps(meta))
                    self.assertEqual(scope.verified_metadata(folder, stage, item, release)["sha256"], release["sha256"])
                    for change in [dict(draft=True), dict(prerelease=True), dict(tag_name="wrong"),
                                   dict(assets=meta["assets"]*2),
                                   dict(assets=[dict(meta["assets"][0], digest="sha256:"+"0"*64)])]:
                        path.write_text(json.dumps(dict(meta, **change)))
                        with self.assertRaises(ValueError):
                            scope.verified_metadata(folder, stage, item, release)
            with self.assertRaises(ValueError):
                scope.verified_metadata(folder, "../other", item, release)
            with self.assertRaises(ValueError):
                scope.verified_metadata(folder, "old", item, release)

    def test_no_preseeded_new_archive_or_drift(self):
        app = "motrix"
        good = dict(scope.prior(app), static_only=False, static_run=scope.STATIC_RUN,
                    static_sha256=scope.REVIEWS[app],media_entries=["old.deb"])
        self.assertEqual(scope.validate(good,app),good)
        for change in (dict(media_entries=["old.deb","new.deb"]),dict(static_sha256="a"*64),
                       dict(static_run=1),dict(metadata_verified=False),dict(source_license_hashes_verified=False)):
            with self.assertRaises(ValueError):
                scope.validate(dict(good, **change),app)
        for stage in ("old","new"):
            row = copy.deepcopy(good)
            row[stage]["payload"]["program"]["sha256"] = "1"*64
            with self.assertRaises(ValueError):
                scope.validate(row,app)

    def test_real_card_host_version_and_dialog(self):
        for app in scope.REVIEWS:
            plan = make_item(app)
            title, version = guest.TITLES[app], plan["new"]["version"]
            labels = [title, app+" · "+version+" · 厂商官方"]
            self.assertTrue(guest.card_matches(labels,plan))
            self.assertFalse(guest.card_matches([title, labels[1].replace("厂商官方","星火")],plan))
            self.assertFalse(guest.card_matches([app,labels[1]],plan))
            heading = "从厂商下载并安装%s？" % plan["vendor"]["name"]
            body = version + " · amd64 · 100 MB\ngithub.com\n\n商店通过 HTTPS 下载并核对项目记录的 SHA256，未验证厂商签名。"
            self.assertTrue(guest.notice_matches(heading,body,plan,"cancel","cancel"))
            for invalid in (body.replace("github.com","github.com.invalid"),body.replace("amd64","arm64"),
                            body.replace(version,"1.2.3"),body.replace("SHA256","MD5"),body.replace("未验证","")):
                self.assertFalse(guest.notice_matches(heading,invalid,plan,"cancel","cancel"))
            self.assertFalse(guest.notice_matches(heading,body,plan,"accept","cancel"))

    def test_gtk_update_card_selection(self):
        plan = make_item("motrix")
        events, data = [], {}
        class Row:
            page_name = "updates"
            def is_selected(self):
                return "selected" in events
            def get_parent(self):
                return SimpleNamespace(select_row=lambda _:events.append("selected"))
            def has_css_class(self, name):
                return False
        card = SimpleNamespace(has_css_class=lambda name:name=="ming-store-app-card")
        row, main = Row(), object()
        button = SimpleNamespace(store_action="update")
        def labels(widget):
            if widget is main:
                return ["其他已安装软件"]
            if widget is row:
                return ["更新"]
            return [guest.TITLES["motrix"], "motrix · 2.7.2 · 厂商官方"]
        ui = {"labels":labels,"mapped":lambda _:[row,card],
              "button":lambda obj,name:button if obj is card and name=="更新" else None,
              "activate":lambda obj:events.append("clicked" if obj is button else "wrong")}
        state = guest.Session.__new__(guest.Session)
        state.search, state.bus = False, object()
        owner = {"session":lambda _:(None,False)}
        with patch.dict(vars(base), plan=plan,phase="new",ui=ui,data=data,owner=owner,
                        mark=events.append,Gtk=SimpleNamespace(ListBoxRow=Row)), \
                patch.object(guest,"quiet"),patch.object(guest,"same_version",return_value=True):
            state.review(main)
            state.review(main)
            self.assertEqual(events,["selected","updates","card","clicked"])
            self.assertTrue(data["daily_selected"])
            self.assertTrue(data["update_clicked"])
            button.store_action = "install"
            with self.assertRaises(RuntimeError):
                state.review(main)

    def test_pkexec_action_binding(self):
        plan = make_item("motrix")
        key = "a"*32
        packet = dict(provider="vendor-official",app_id="motrix",action="update",uid=1234,
                      expected_version=plan["new"]["version"],request_id=key)
        self.assertTrue(guest.request_identity(packet,1234,key,plan,"update"))
        for change in (dict(uid=1235),dict(action="install"),dict(app_id="marktext"),dict(provider="local-deb"),
                       dict(request_id="b"*32),dict(expected_version=plan["old"]["version"])):
            self.assertFalse(guest.request_identity(dict(packet,**change),1234,key,plan,"update"))
        self.assertNotIn("authorization",guest.STEPS["reopen"])

    def test_release_update_readback(self):
        plan = make_item("marktext")
        state = {"installed":True,"version":plan["new"]["version"],"architecture":"amd64"}
        row = dict(provider="vendor-official",app_id="marktext",action="update",state="succeeded",ok=True,installed_state=state)
        self.assertTrue(guest.successful_update([row],plan))
        for bad in ([],[row,row],[dict(row,action="install")],[dict(row,installed_state=dict(state,version="0.23.0"))],
                    [dict(row,state="refresh_warning")],[dict(row,provider="local-deb")]):
            self.assertFalse(guest.successful_update(bad,plan))

    def test_root_journal_exact_order_and_separate_request(self):
        def batch(action,key):
            return [dict(uid=1001,app_id="motrix",action=action,provider="vendor-official",request_id=key,state=v)
                    for v in run["INSTALL" if action=="update" else "REMOVE"]]
        update, remove = batch("update","1"*32), batch("remove","2"*32)
        check = run["journal"]
        self.assertTrue(check(update,"motrix",1001,False))
        self.assertTrue(check(update+remove,"motrix",1001,True))
        for bad in (update[:2]+update[3:], update+[update[-1]], update[::-1],
                    [dict(v,uid=1002) for v in update], [dict(v,action="install") for v in update]):
            self.assertFalse(check(bad,"motrix",1001,False))
        self.assertFalse(check(update+batch("remove","1"*32),"motrix",1001,True))

    def test_dpkg_requires_real_upgrade_not_fresh_install(self):
        plan = make_item("marktext")
        raw = b"2026-12-29 18:00:00 upgrade marktext:amd64 0.23.0 0.24.0\n"
        self.assertTrue(run["disk_action"](raw,plan,"new"))
        for bad in (b"", raw+raw, raw.replace(b"upgrade",b"install"),raw.replace(b"0.23.0",b"<none>")):
            self.assertFalse(run["disk_action"](bad,plan,"new"))
        self.assertTrue(run["disk_action"](b"",plan,"reopen"))
        self.assertTrue(run["disk_action"](b"2026-12-29 18:00:00 remove marktext:amd64 0.24.0 <none>\n",plan,"remove"))

    def test_validated_guest_metrics_and_coverage(self):
        with patch.dict(vars(base)):
            guest.configure()
            for phase in run["PHASES"]:
                row = valid_row(phase)
                self.assertTrue(run["accepted"](phase,row),phase)
                with self.assertRaises(RuntimeError):
                    run["lab"].checked(dict(row["guest"], credentials="never"))
                for field in ("exact_packages","profile_verified","policy_unchanged","marker","files_verified"):
                    self.assertFalse(run["accepted"](phase,dict(row, **{field:False})))
                for field in ("marker_retained","audit_clean","exact_provider","media_readonly","staging_clean"):
                    self.assertFalse(run["accepted"](phase,dict(row,guest=dict(row["guest"],**{field:False}))))
                if phase in ("old","reopen"):
                    for field in ("renderer_restricted","exited_after_close","window_stable"):
                        self.assertFalse(run["accepted"](phase,dict(row,guest=dict(row["guest"],**{field:False}))))
        update = valid_row("new")
        for field in ("enabled_after_claim","link_down","root_journal","submitted"):
            self.assertFalse(run["accepted"]("new", dict(update,**{field:False})))
        self.assertFalse(run["accepted"]("new",dict(update,transfers={})))
        self.assertFalse(run["accepted"]("new",dict(update,guest=dict(update["guest"],update_clicked=False))))

    def test_qemu_host_allowlist(self):
        permit = Path("/tmp/ming27-abcdefgh/vendor-access")
        targets = dict(zip(scope.HOSTS,("1.1.1.1","8.8.8.8")))
        args, hosts = run["nic"](targets,permit)
        self.assertIn("restrict=on",args[1])
        self.assertIn("ipv6=off",args[1])
        self.assertEqual(args[1].count("guestfwd="),2)
        self.assertEqual(hosts,"10.0.2.100 github.com\n10.0.2.101 release-assets.githubusercontent.com\n")
        for bad in ("127.0.0.1","172.16.0.1","192.0.2.1","0.0.0.0","::1","224.0.0.1"):
            with self.assertRaises(ValueError):
                relay.address("github.com",bad,str(permit))
        with self.assertRaises(ValueError):
            relay.address("github.com.invalid","1.1.1.1",str(permit))
        with self.assertRaises(RuntimeError):
            run["nic"](dict(targets,extra="1.1.1.1"),permit)
        with self.assertRaises(ValueError):
            relay.address("github.com","1.1.1.1","/tmp/other")

    def test_tls_sni_parser_without_network(self):
        for host in (*scope.HOSTS,"unrelated.invalid"):
            context = ssl.create_default_context()
            inbound, outbound = ssl.MemoryBIO(),ssl.MemoryBIO()
            tls = context.wrap_bio(inbound,outbound,server_hostname=host)
            with self.assertRaises(ssl.SSLWantReadError):
                tls.do_handshake()
            record = outbound.read()
            self.assertEqual(relay.offered_name(record[5:5+int.from_bytes(record[3:5],"big")]), host)

    def test_closed_until_claim_and_revoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            row = dict(submitted=True,events=list(guest.STEPS["new"][:5]))
            links = []
            vm = SimpleNamespace(phase="new", report={"new":row},permit=work/"permit",pending=work/"pending",
                                 stats=work/"stats",addresses={"github.com":"1.1.1.1"},proc=SimpleNamespace(poll=lambda:None),
                                 call=lambda *args,**kwargs:links.append(kwargs.get("up")))
            vm.pending.touch()
            with patch.dict(run["grant"].__globals__,bound=lambda *_:None):
                with self.assertRaises(RuntimeError):
                    run["grant"](vm)
                self.assertFalse(vm.permit.exists())
                row["events"].append("claimed")
                run["grant"](vm)
            self.assertTrue(vm.permit.exists())
            run["disconnect"](vm)
            self.assertFalse(vm.permit.exists())
            self.assertEqual(links,[False])

    def test_app_configuration_bytes_modes_and_symlinks(self):
        uid = 1001
        info = dict(st_uid=uid,st_gid=uid,st_size=8,st_mode=0o100600,st_nlink=1)
        g = SimpleNamespace(is_dir=lambda _:True, realpath=lambda s:s,
                            ls=lambda _:["Mark Text","other-app"],
                            find=lambda _:["/Preferences","cache/privacy.json","Cookies","token.json"],
                            is_file=lambda _:True,statns=lambda _:info,checksum=lambda *_:"a"*64)
        vm = SimpleNamespace(user_id=uid,plan={"app":"marktext"})
        original = run["profile"](g,vm)
        self.assertEqual(len(original),1)
        self.assertTrue(next(iter(original)).endswith("/Mark Text/Preferences"))
        info["st_mode"]=0o100644
        self.assertNotEqual(original,run["profile"](g,vm))
        info["st_mode"]=0o100600
        g.checksum=lambda *_:"b"*64
        self.assertNotEqual(original,run["profile"](g,vm))
        info["st_uid"]=0
        with self.assertRaises(RuntimeError):
            run["profile"](g,vm)
        g.realpath=lambda s: "/elsewhere" if s.endswith("Preferences") else s
        self.assertFalse(run["profile"](g,vm))

    def test_workflow_explicit_request_and_safe_exports(self):
        text = WORKFLOW.read_text()
        self.assertIn("branches: [codex/ming-os-27-release]",text)
        self.assertIn("paths: ['tools/qa/daily-upgrade27/request.json']",text)
        self.assertNotIn("workflow_dispatch",text)
        self.assertEqual(text.count("persist-credentials: false"),text.count("uses: actions/checkout@"))
        self.assertEqual(text.count("GH_TOKEN:"),1)
        self.assertIn("1880s env -i",text)
        self.assertIn("52522352495/jobs",text)
        export = text.split("uses: actions/upload-artifact@")[1]
        self.assertIn("/daily-report.json",export)
        self.assertIn("/objects/audit.json",export)
        for name in (".deb",".iso",".qcow",".png",".log",".serial",".part","token"):
            self.assertNotIn(name,export)


if __name__ == "__main__":
    unittest.main()
