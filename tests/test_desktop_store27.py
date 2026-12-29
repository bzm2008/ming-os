"""Desktop Store QA contract. Synthetic only, no GUI, network or privileged subprocess."""
import json
from pathlib import Path
import runpy
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
HERE=ROOT/"tools/qa/desktop-store27"
WORKFLOW=ROOT/".github/workflows/ming-27-desktop-store.yml"
with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
    for name in ("tx","runner","scope","guest_tx","daily_guest","domestic_guest","domestic_probe","vm_guest",
                 "vm_run","vm_evidence","vendor_probe","vendor_guest","https_relay","catalog","review",
                 "prepare_tx","vm_scope","vendor_forward","update_fixture"):
        sys.modules.pop(name,None)
    host=runpy.run_path(str(HERE/"host_tx.py"))
    prepare=runpy.run_path(str(HERE/"prepare_tx.py"))
tx,guest,base,lab=[host[k] for k in ("tx","guest","base","lab")]
PIN="52570000001 "+"c"*40+" "+"b"*64+" 1834000000"
DEB=dict(package="libtest",version="1.5",architecture="amd64",size=100,sha256="a"*64)


def plan(mode="upgrade",app="inknote"):
    return tx.plan(app,mode,"c"*40)


def receipt(phase,case):
    fresh=case["mode"]=="fresh"
    launch=phase in ("old","reopen")
    row=dict.fromkeys(base.ENTRY_FLAGS,True) if launch else {}
    row.update(outcome="done",input_verified=True,media_readonly=True,exact_provider=True,
               audit_clean=True,marker_retained=True,staging_clean=True,ancestors_verified=True,no_capture_device=True,
               fresh_without_deb=fresh,offline=phase!="new",authenticated=True,package_readback=True,
               store_journal=True,request_bound=True,localized_card=True,vendor_notice=True,
               cancelled=True,declined_no_write=True,aliases_verified=True,preview_matches=True,
               approval_exact=True,ui_plan_matches=True,state_matches=True,request_digest=True,
               uid_verified=True,install_clicked=fresh,update_clicked=not fresh,
               version_changed=not fresh,updates_page=not fresh,no_app_while_downloading=True,disconnected=True,
               guest_rx_mib=case["new"]["size"]//1024**2,rx_covers_object=True,removed=True,
               catalog_hit=True,apt_only_target=True,apt_actions=1 if phase=="remove" else 2)
    if launch:
        row.update(gio_dbus=False,binary_is_link=False,desktop_sandbox_disabled=False,
                   window_stable=True,entry_verified=True,sandbox_disabled=False,cold_reopen=True,
                   width=600,height=400,process_count=2)
    return dict(events=list(tx.steps(case["mode"])[phase]),guest=row,readonly_input=True,marker=True,
                exact_packages=True,ancestors_verified=True,policy_unchanged=True,files_verified=True,
                dpkg_verified=True,signed_indexes_unchanged=True,no_unexpected_profile_change=True,
                network="restricted" if phase=="new" else "none",submitted=phase not in ("cancel","reopen"),
                no_write=True,root_journal=True,enabled_after_claim=True,link_down=True,
                transfers={h:dict(received=1) for h in tx.HOSTS})


class DesktopStore(unittest.TestCase):
    def test_disjoint_matrix_and_exact_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp).resolve()/"sample"
            obj=dict(apps=["note-gen","inknote"],mode="both",image=PIN,attempt=1)
            f.write_text(json.dumps(obj))
            self.assertEqual(len(tx.cases(tx.request(f))),4)
            for change in (dict(apps=[]),dict(mode="fake"),dict(apps=["other"]),dict(apps=["note-gen"]*2),
                           dict(attempt=True),dict(host="other"),dict(image=PIN+"\nx"),dict(image=PIN[:70])):
                f.write_text(json.dumps(dict(obj,**change)))
                with self.assertRaises(RuntimeError):
                    tx.request(f)
        self.assertNotIn("old",tx.steps("fresh"))
        self.assertNotIn("authorization",tx.steps("fresh")["cancel"])
        for mode in tx.MODES:
            self.assertEqual(tx.steps(mode)["new"][5:7],("claimed","downloaded"))

    def test_pair_identity_program_and_version_drift(self):
        catalog=prepare["catalog"]
        for app,pin in tx.PINS.items():
            case=plan(app=app)
            self.assertEqual(case,tx.validate(case))
            self.assertEqual(case["command"].split()[0],Path(pin["executable"]).name)
            for stage,lock in zip(("new","old"),catalog.releases(app)):
                for key in ("sha256","url"):
                    self.assertEqual(pin[stage][key],lock[key])
                self.assertEqual(pin[stage]["size"],lock["bytes"])
                self.assertEqual(pin[stage]["fields"]["Package"],case["package"])
                self.assertEqual(set(pin[stage]["control"]),{"control","md5sums"})
                self.assertIn("libwebkit2gtk-4.1-0",pin[stage]["fields"]["Depends"])
                self.assertIn("libwebkit2gtk-4.1-0",pin["roots"])
            for key,value in (("package","wrong"),("url","http://mirror"),("command","bad"),("legacy",True)):
                with self.assertRaises(RuntimeError):
                    tx.validate(dict(case,**{key:value}))
        self.assertEqual(plan()["package"],"ink-note")
        self.assertIn("libayatana-appindicator3-1",tx.PINS["note-gen"]["roots"])

    def test_capture_devices_block_voice_apps(self):
        with tempfile.TemporaryDirectory() as tmp:
            devices=Path(tmp)
            (devices/"snd").mkdir()
            (devices/"snd/pcmC0D0p").touch()
            self.assertTrue(guest.no_capture(devices))
            (devices/"snd/pcmC0D0c").touch()
            self.assertFalse(guest.no_capture(devices))
        for app in ("handy","vibe"):
            case=plan("fresh",app)
            row=receipt("reopen",case)
            self.assertTrue(host["core_checks"]("reopen",row,case))
            self.assertFalse(host["core_checks"]("reopen",dict(row,network="restricted"),case))
            row["guest"]["no_capture_device"]=False
            self.assertFalse(host["core_checks"]("reopen",row,case))

    def test_all_active_versions_check_providers_and_debian_roots(self):
        installed={"libgtk-3-0t64","libssl3t64","ffmpeg"}
        for app in tx.PINS:
            for mode in tx.MODES:
                roots=set(tx.roots(app,mode,installed))
                self.assertFalse(roots & installed)
                self.assertIn("libwebkit2gtk-4.1-0",roots)
                available=roots|installed|{"libgtk-3-0","libappindicator3-1"}
                self.assertTrue(guest.providers_available(app,"new",available))
                if mode=="upgrade":
                    self.assertTrue(guest.providers_available(app,"old",available))
                self.assertFalse(guest.providers_available(app,"new",available-{"libgtk-3-0"}))
            with self.assertRaises(RuntimeError):
                tx.roots(app,"fresh",set())
        for app in ("note-gen","handy"):
            self.assertFalse(guest.providers_available(app,"new",set(tx.PINS[app]["roots"])|{"libgtk-3-0"}))
        self.assertEqual(plan(app="noteboard")["package"],"note-board")
        self.assertEqual(set(tx.roots("handy","upgrade",installed))-set(tx.roots("handy","fresh",installed)),
                         {"libopenblas0"})
        self.assertIn("libgtk-layer-shell0",tx.roots("handy","fresh",installed))
        self.assertNotIn("ffmpeg",tx.roots("vibe","fresh",installed))
        self.assertIn("ffmpeg",tx.roots("vibe","fresh",installed-{"ffmpeg"}))
        self.assertIn("libxdo-dev",tx.roots("vibe","fresh",installed))
        with patch.dict(tx.PINS["vibe"],roots=["libwebkit2gtk-4.1-0","libayatana-appindicator3-1"]):
            with self.assertRaises(RuntimeError):
                tx.roots("vibe","fresh",installed)

    def test_ancestors_include_root_and_absent_archive_parents(self):
        case=plan()
        self.assertEqual(host["parent_paths"](case),["/","/usr","/usr/bin","/usr/share","/usr/share/applications"])
        g=Mock()
        g.realpath.side_effect=lambda p:p
        g.lstatns.return_value=dict(st_uid=0,st_gid=0,st_mode=stat.S_IFDIR|0o755)
        self.assertTrue(host["parents"](g,case))
        g.realpath.side_effect=lambda p:"/other" if p=="/usr" else p
        self.assertFalse(host["parents"](g,case))
        g.realpath.side_effect=lambda p:p
        g.lstatns.return_value["st_mode"] |= 0o020
        self.assertFalse(host["parents"](g,case))

    def test_page_diagnostics_never_record_untrusted_labels(self):
        guest.configure("upgrade")
        case=plan()
        data=dict(outcome="done")
        guest.page_state(["正在读取","PRIVATE"],case,data)
        guest.page_state(["统一更新中心","其他已安装软件","部分软件未能检查更新",
                          tx.TITLES[case["app"]],"ink-note · 0.2.23 · 厂商官方"],case,data)
        self.assertTrue(all(data[key] for key in ("desk_loading","desk_center","desk_partial",
                                                  "desk_title_seen","desk_meta_seen")))
        for label,error in (("页面加载超时","page-timeout"),("页面暂不可用","page-unavailable")):
            with self.assertRaisesRegex(RuntimeError,error):
                guest.page_state([label,"PRIVATE"],case,data)
            self.assertIn(error,base.ERRORS)
        self.assertTrue(data["desk_timeout"] and data["desk_unavailable"])
        self.assertNotIn("PRIVATE",json.dumps(lab.lab.checked(data)))

    def test_each_cached_candidate_receives_all_authenticated_origins(self):
        # Use the actual store origin generator, resolver and trust checks.
        # Simulate only the apt cache, filesystem archives and source text.
        policy=runpy.run_path(str(ROOT/"assets/ming_apt_plan.py"))
        config=Mock()
        config.find_b.return_value=False
        config.find_file.return_value="/etc/apt/sources.list"
        config.find_dir.side_effect={"Dir::Etc::sourceparts":"/etc/apt/sources.list.d/",
                                     "Dir::Cache::archives":"/var/cache/apt/archives/"}.__getitem__
        apt_pkg=SimpleNamespace(config=config)
        rows=[dict(DEB,package=name) for name in ("libayatana-appindicator3-1","libdbusmenu-glib4",
              "libdbusmenu-gtk3-4","libgstreamer-gl1.0-0","libhidapi-hidraw0","libjavascriptcoregtk-4.1-0",
              "libmanette-0.2-0","libwebkit2gtk-4.1-0")]
        cache={}
        for row in rows:
            path="pool/main/f/fixture/"+row["package"]+".deb"
            origin=SimpleNamespace(archive="stable",trusted=True,origin="Debian",label="Debian",
                                   codename="trixie",component="main")
            candidate=SimpleNamespace(origins=[origin],filename=path,uris=["https://deb.debian.org/debian/"+path],
                downloadable=True,record={"SHA256":row["sha256"],"Installed-Size":"1"},
                version=row["version"],architecture=row["architecture"],size=row["size"],installed_size=1024)
            cache[row["package"]]=SimpleNamespace(candidate=candidate)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(policy["_candidate"].__globals__,_archive=Mock(return_value=True)):
            root=Path(tmp)
            (root/"sources.list.d").mkdir()
            source=root/"sources.list"
            source.write_text("deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://deb.debian.org/debian trixie main\n")
            review=dict(policy,_source_rows=lambda apt:policy["_source_rows"](apt,root))
            # Reproduce the pre-fix second-row refusal before checking the repair.
            it=review["_source_rows"](apt_pkg)
            policy["_origin"](cache[rows[0]["package"]].candidate,it,"first")
            with self.assertRaises(policy["_Refused"]) as err:
                policy["_origin"](cache[rows[1]["package"]].candidate,it,"second")
            self.assertEqual(err.exception.code,"untrusted")
            data={}
            result=guest.resolve_cached(review,apt_pkg,cache,"note-gen",rows,data)
            self.assertEqual(data,{"cache_resolved":8})
            self.assertEqual([item["source"] for item in result],["Debian trixie main"]*8)
            self.assertTrue(guest.matches_rows(rows,result))
            candidate=cache[rows[-1]["package"]].candidate
            candidate.uris=["https://deb.debian.org/debian/unknown/"+candidate.filename]
            with self.assertRaisesRegex(RuntimeError,"^dep-untrusted$"):
                guest.resolve_cached(review,apt_pkg,cache,"note-gen",rows,data)
            self.assertEqual(data,{"cache_resolved":7})
            source.write_text("deb [trusted=yes] https://deb.debian.org/debian trixie main\n")
            with self.assertRaisesRegex(RuntimeError,"^dep-untrusted$"):
                guest.resolve_cached(review,apt_pkg,cache,"note-gen",rows,data)
            self.assertEqual(data,{"cache_resolved":0})

    def test_offline_signed_dependency_details(self):
        actual=dict(name=DEB["package"],version=DEB["version"],architecture="amd64",sha256=DEB["sha256"],
                    previous_version=None,download_bytes=0,cached=True,archive_bytes=100)
        self.assertTrue(guest.matches_rows([DEB],[actual]))
        for change in (dict(sha256="c"*64),dict(cached=False),dict(archive_bytes=99),
                       dict(download_bytes=1),dict(previous_version="1")):
            self.assertFalse(guest.matches_rows([DEB],[dict(actual,**change)]))
        dialog=Mock()
        dialog.get_close_response.return_value=dialog.get_default_response.return_value="cancel"
        dialog.get_heading.return_value="补齐依赖并继续安装？"
        dialog.get_body.return_value="1 个依赖，无需联网"
        case=dict(plan("fresh"),expected_summary=dialog.get_body(),expected_details="Debian 主仓库 · 本地已校验")
        with patch.object(base,"ui",dict(labels=lambda _:[case["expected_details"]]),create=True):
            self.assertTrue(guest.dialog_exact(dialog,case))
            self.assertFalse(guest.dialog_exact(dialog,dict(case,mode="upgrade")))
            dialog.get_body.return_value="需联网"
            self.assertFalse(guest.dialog_exact(dialog,case))

    def test_dpkg_additive_set_only(self):
        case=dict(plan(),dependencies=[DEB])
        baseline={"core":["1.0","amd64"]}
        initial,old=host["expectations"](baseline,case,"old")
        self.assertEqual(len(initial),3)
        self.assertEqual(len(old),2)
        self.assertEqual(host["expectations"](baseline,case,"cancel"),(initial,[]))
        _,actions=host["expectations"](baseline,case,"new")
        log=b"2026-12-30 00:00:00 upgrade ink-note:amd64 0.2.22 0.2.23\n"
        self.assertTrue(host["actions_exact"](log,actions))
        self.assertFalse(host["actions_exact"](log+b"2026-12-30 00:00:01 remove core:amd64 1.0 <none>",actions))
        remaining,_=host["expectations"](baseline,case,"remove")
        self.assertEqual(set(remaining),{"core","libtest"})
        case["mode"]="fresh"
        self.assertEqual(host["expectations"](baseline,case,"cancel"),(baseline,[]))
        self.assertEqual(len(host["expectations"](baseline,case,"new")[1]),2)
        with self.assertRaises(RuntimeError):
            host["expectations"](remaining,case,"new")

    def test_uid_scope_and_root_journal(self):
        for mode in tx.MODES:
            case=plan(mode)
            action=tx.ACTION[mode]
            key="c"*32
            packet=dict(uid=1000,action=action,request_id=key,provider="vendor-official",
                        app_id=case["app"],expected_version=case["new"]["version"])
            self.assertTrue(guest.packet_matches(packet,case,1000,action,key))
            for change in (dict(uid=0),dict(request_id="d"*32),dict(expected_version="x"),dict(provider="local-deb")):
                self.assertFalse(guest.packet_matches(dict(packet,**change),case,1000,action,key))
            rows=[dict(packet,state=s) for s in lab.INSTALL]
            self.assertTrue(host["provider_log"](rows,case,1000,False))
            self.assertFalse(host["provider_log"](rows[:-1],case,1000,False))
            removal=[dict(packet,state=s,action="remove",request_id="d"*32) for s in lab.REMOVE]
            self.assertTrue(host["provider_log"](rows+removal,case,1000,True))
            self.assertFalse(host["provider_log"](rows+[dict(r,request_id=key) for r in removal],case,1000,True))

    def test_evidence_must_bind_action_and_connection(self):
        for mode in tx.MODES:
            guest.configure(mode)
            case=plan(mode)
            for phase in guest.STEPS:
                row=receipt(phase,case)
                lab.lab.checked(row["guest"])
                self.assertTrue(host["core_checks"](phase,row,case),phase)
                for field in ("ancestors_verified","marker","policy_unchanged","exact_packages","dpkg_verified"):
                    self.assertFalse(host["core_checks"](phase,dict(row,**{field:False}),case))
            row=receipt("new",case)
            for field in ("enabled_after_claim","link_down","root_journal"):
                self.assertFalse(host["core_checks"]("new",dict(row,**{field:False}),case))
            for change in (dict(guest_rx_mib=0),dict(rx_covers_object=False),dict(request_bound=False),
                           dict(install_clicked=mode=="upgrade"),dict(no_app_while_downloading=False)):
                self.assertFalse(host["core_checks"]("new",dict(row,guest=dict(row["guest"],**change)),case))
            row["transfers"].pop(tx.HOSTS[1])
            self.assertFalse(host["core_checks"]("new",row,case))
            cancelled=receipt("cancel",case)
            self.assertFalse(host["core_checks"]("cancel",dict(cancelled,submitted=True),case))
            self.assertFalse(host["core_checks"]("cancel",dict(cancelled,no_write=False),case))

    def test_full_cache_preview_required(self):
        case=dict(plan("fresh"),dependencies=[DEB])
        row=receipt("new",case)
        self.assertFalse(host["core_checks"]("new",row,case))
        row["guest"].update(cache_verified=True,cache_count=1,cache_resolved=1,cost_exact=True,cached_consent=True)
        self.assertTrue(host["core_checks"]("new",row,case))
        with patch.dict(row["guest"],cache_resolved=0):
            self.assertFalse(host["core_checks"]("new",row,case))
        row["guest"]["cost_exact"]=False
        self.assertFalse(host["core_checks"]("new",row,case))

    def test_workflow_has_one_small_artifact_and_no_checkout_credential(self):
        text=WORKFLOW.read_text()
        self.assertIn("paths: ['tools/qa/desktop-store27/request.json']",text)
        self.assertEqual(text.count("persist-credentials: false"),text.count("actions/checkout@"))
        self.assertIn("--network none --read-only",text)
        self.assertNotIn("workflow_dispatch",text)
        self.assertEqual(text.count("DESKTOP_PAIR_API_TOKEN:"),1)
        self.assertEqual(text.count("actions/upload-artifact@"),1)
        self.assertIn("path: ${{ runner.temp }}/store-report.json",text)
        self.assertNotIn("packets",text.split("actions/upload-artifact@")[-1])
        self.assertEqual(tx.HOSTS,lab.https_relay.HOSTS)
