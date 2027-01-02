"""Desktop Store QA contract. Synthetic only, no GUI, network or privileged subprocess."""
import json
from pathlib import Path
import runpy
import shutil
import subprocess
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
                 "desktop_quit","prepare_tx","vm_scope","vendor_forward","update_fixture"):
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


def context_plan(app="inknote"):
    return dict(tx.plan(app,"fresh",tx.IMAGE08.split()[1],experiment=True),dependencies=[dict(tx.WEBKIT08)])


def context_request(app="inknote"):
    return dict(apps=[app],mode="fresh",image=tx.IMAGE08,attempt=1,explicit_context_experiment=True)


class ContextTest(unittest.TestCase):
    def test_only_single_case_on_exact_08(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp).resolve()/"sample"
            for app in ("inknote","noteboard"):
                f.write_text(json.dumps(context_request(app)))
                self.assertEqual(tx.request(f),context_request(app))
                self.assertEqual(len(tx.cases(tx.request(f))),1)
                tx.validate(context_plan(app))
            for change in (dict(apps=["note-gen"]),dict(apps=["inknote","noteboard"]),
                           dict(mode="upgrade"),dict(mode="both"),dict(image=PIN),dict(extra_env="bad"),
                           dict(explicit_context_experiment=1),dict(explicit_context_experiment=False)):
                f.write_text(json.dumps(dict(context_request(),**change)))
                with self.assertRaises(RuntimeError):
                    tx.request(f)
        for change in (dict(commit="e"*40),dict(mode="upgrade"),dict(app="handy"),dict(dependencies=[]),
                       dict(context_image=PIN),dict(explicit_context_experiment=1),
                       dict(dependencies=[dict(tx.WEBKIT08,version="2.0")])):
            with self.assertRaises(RuntimeError):
                tx.validate(dict(context_plan(),**change))
        with patch.dict(tx.PINS["inknote"],command="other"),self.assertRaises(RuntimeError):
            context_plan()

    def test_context_has_no_global_effect_and_no_launch_retry(self):
        for app in ("inknote","noteboard"):
            case=context_plan(app)
            case["reopen"]=case["new"]
            data={}
            gio=Mock()
            context=gio.AppLaunchContext.new.return_value
            context.get_environment.return_value=["PRIVATE=synthetic",guest.FORCE+"=1"]
            def state(pkg):
                self.assertEqual(pkg,tx.WEBKIT08["package"])
                return dict(installed=True,version=tx.WEBKIT08["version"],architecture="amd64")
            with patch.object(base,"Gio",gio,create=True),patch.object(base,"phase","reopen",create=True), \
                 patch.object(base,"check",dict(package_state=state),create=True), \
                 patch.object(guest.daily,"network",return_value=False) as network, \
                 patch.object(guest.os,"getuid",return_value=1000),patch.object(guest.os,"geteuid",return_value=1000), \
                 patch.object(guest.pwd,"getpwuid",return_value=SimpleNamespace(pw_name="mingtester")), \
                 patch.object(guest,"original_launch",side_effect=RuntimeError("no-window")) as launch:
                before=(guest.os.environ.get(guest.FORCE),guest.os.environ.get(guest.DISABLE))
                network.return_value=True
                with self.assertRaisesRegex(RuntimeError,"context-scope"):
                    guest.context_launch(data,case)
                network.return_value=False
                with self.assertRaisesRegex(RuntimeError,"no-window"):
                    guest.context_launch(data,case)
                with self.assertRaisesRegex(RuntimeError,"context-scope"):
                    guest.context_launch(data,case)
                launch.assert_called_once_with(data,case,launch_context=context)
                context.setenv.assert_called_once_with("WEBKIT_FORCE_SANDBOX","1")
                context.unsetenv.assert_called_once_with("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS")
                self.assertEqual(before,(guest.os.environ.get(guest.FORCE),guest.os.environ.get(guest.DISABLE)))
                self.assertTrue(data["context_checked"] and data["context_local"] and data["runtime_matched"])
                self.assertNotIn("PRIVATE",json.dumps(data))
                context.get_environment.return_value=[guest.DISABLE+"=1",guest.FORCE+"=1"]
                with self.assertRaisesRegex(RuntimeError,"context-invalid"):
                    guest.webkit_context(gio)

    def test_default_gio_launch_and_one_shot_context(self):
        case=context_plan()
        case["reopen"]=case["new"]
        for value in (None,object()):
            info=Mock()
            info.launch.return_value=False
            checks=dict(run=lambda *_:"",vendor_processes=lambda _:[])
            with patch.object(base,"launcher",return_value=(info,case["executable"])), \
                 patch.object(base,"check",checks,create=True),patch.object(base,"owner",dict(focused_agent=lambda:False),create=True), \
                 patch.object(base,"phase","reopen",create=True),self.assertRaisesRegex(RuntimeError,"process"):
                if value is None:
                    guest.original_launch({},case)
                else:
                    guest.original_launch({},case,launch_context=value)
            info.launch.assert_called_once_with([],value)

    def test_ordinary_and_context_pass_cannot_be_cross_counted(self):
        guest.configure("fresh")
        case=context_plan()
        row=receipt("reopen",case)
        self.assertFalse(host["core_checks"]("reopen",row,case))
        row["guest"].update(explicit_context_experiment=True,context_checked=True,context_local=True,runtime_matched=True)
        lab.lab.checked(row["guest"])
        self.assertTrue(host["core_checks"]("reopen",row,case))
        self.assertFalse(host["core_checks"]("reopen",row,plan("fresh")))
        self.assertFalse(host["core_checks"]("reopen",dict(row,network="restricted"),case))
        result={phase:dict(operation_verified=True,profile_verified=True) for phase in tx.steps("fresh")}
        result["reopen"].update(normal_exit=True,renderer_verified=True)
        result.update(explicit_context_experiment=True,product_verified=False,release_hold=True,
                      release_approved=False,new_application_count=0)
        self.assertEqual(host["conclude"](result,case),"context-verified")
        self.assertTrue(result["experiment_passed"])
        self.assertFalse(result["passed"] or result["product_verified"])
        for phase,field in (("reopen","renderer_verified"),("reopen","normal_exit"),
                            ("remove","profile_verified"),("cancel","operation_verified")):
            with patch.dict(result[phase],{field:False}):
                self.assertEqual(host["conclude"](result,case),"context-partial")
                self.assertFalse(result["experiment_passed"] or result["passed"])

    @unittest.skipUnless(shutil.which("jq"),"requires the workflow's jq")
    def test_workflow_uses_request_and_renderer_readback(self):
        workflow=WORKFLOW.read_text()
        self.assertIn("不计产品准入",workflow)
        program=workflow.split("""jq -e --slurpfile request "$request" '""",1)[1].split("'",1)[0]
        common=dict(release_hold=True,release_approved=False,store_transaction_verified=True,
                    cancellation_verified=True,cold_reopen_verified=True,normal_exit=True,renderer_verified=True,
                    profile_preserved=True,uninstall_verified=True,agreement_accepted=False,
                    new=dict(root_journal=True,dpkg_verified=True,enabled_after_claim=True,link_down=True,
                             guest=dict(rx_covers_object=True)),remove=dict(root_journal=True))
        number,commit,digest,size=tx.IMAGE08.split()
        status=dict(explicit_context_experiment=True,context_local=True,context_checked=True,
                    runtime_matched=True,renderer_count=1,filtered=1,no_new_privs=1)
        ordinary=dict(common,passed=True,stage="verified")
        exp=dict(common,passed=False,product_verified=False,experiment_passed=True,explicit_context_experiment=True,
                 app="inknote",mode="fresh",iso_run=number,source_commit=commit,iso_sha256=digest,iso_size=int(size),
                 new_application_count=0,stage="context-verified",context_phase="reopen",
                 reopen=dict(network="none",guest=status))
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"input"
            def accepted(report):
                proc=subprocess.run(["jq","-e","--slurpfile","request",str(f),program],
                         input=json.dumps(report),text=True,capture_output=True,timeout=5)
                self.assertIn(proc.returncode,(0,1))
                return proc.returncode==0
            f.write_text(json.dumps(context_request()))
            self.assertTrue(accepted(exp))
            self.assertFalse(accepted(ordinary))
            for change in (dict(filtered=0),dict(no_new_privs=0),dict(renderer_count=0),dict(context_local=False)):
                with patch.dict(status,change):
                    self.assertFalse(accepted(exp))
            request=context_request()
            request.pop(tx.EXPERIMENT)
            f.write_text(json.dumps(request))
            self.assertTrue(accepted(ordinary))
            self.assertFalse(accepted(exp))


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


quit_probe=host["desktop_quit"]


def gtk_plan(app="note-gen",mode="upgrade"):
    return tx.plan(app,mode,tx.QUIT_IMAGE.split()[1],gtk_quit=True)


def gtk_report(case):
    app,mode=case["app"],case["mode"]
    run,commit,digest,size=tx.QUIT_IMAGE.split()
    result=dict(app=app,mode=mode,build_id=tx.QUIT_BUILD,iso_run=run,source_commit=commit,iso_sha256=digest,
                iso_size=int(size),release_hold=True,release_approved=False,new_application_count=0,
                desktop_gtk_quit=True,agreement_accepted=False,real_accounts=False,business_features_tested=False,
                model_download_requested=False,capture_device_attached=False,shell_verified=True,installed_launch_policy=True)
    for phase in tx.steps(mode):
        row=result[phase]=receipt(phase,case)
        row.update(operation_verified=True,shell_verified=True,profile_verified=True)
        if phase in ("old","reopen"):
            row.update(normal_exit=False,tray_action_taken=True,tray_exit_verified=True,renderer_verified=True)
            row["guest"].update(process_count=1,installed_store_launch=True,residual_processes=1,
                exited_after_close=False,closed_after_grace=False,renderer_restricted=True,
                renderer_count=2,filtered=2,no_new_privs=2,tray_quiet_ms=2100,tray_clean_samples=6,tray_remaining=0)
            row["guest"].update({"tray_"+key:True for key in quit_probe.REQUIRED})
    result["stage"]=host["conclude"](result,case)
    return result


class DesktopGtkQuit(unittest.TestCase):
    def test_refusal_observation_never_rewrites_the_quit_menu(self):
        item=SimpleNamespace(name="NoteGen",identity="PRIVATE")
        query=("peer","/menu","interface","GetLayout")
        reply=(3,[(12,dict(label="退出 NoteGen"),0),(17,dict(label="Private file"),0)])
        outcome=object()
        def source():
            answer=yield query
            self.assertIs(answer, reply)
            return outcome
        data={}
        watch=quit_probe.observe_menu(source(),item,"note-gen",data)
        self.assertIs(next(watch),query)
        with self.assertRaises(StopIteration) as stop:
            watch.send(reply)
        self.assertIs(stop.exception.value,outcome)
        self.assertEqual(set(data),set(quit_probe.MENU_SIGNALS))
        self.assertTrue(data["tray_exact_brand_label"] and data["tray_brand_in_title"])
        self.assertFalse(data["tray_brand_in_id"])
        self.assertTrue(all(type(v) is bool for v in data.values()))
        self.assertNotIn("private",json.dumps(data).lower())
        self.assertFalse(quit_probe.hints("vibe",item,reply)["tray_exact_brand_label"])
        self.assertFalse(quit_probe.hints("note-gen",item,(4,[(12,dict(label="退出 NoteGen 账户"),0)]))["tray_exact_brand_label"])


    def test_opt_in_only_exact_14_and_fixed_deb_pairs(self):
        req=dict(apps=["note-gen","vibe"],image=tx.QUIT_IMAGE,attempt=22,mode="both",desktop_gtk_quit=True)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()/"selection"
            path.write_text(json.dumps(req))
            self.assertEqual(len(tx.cases(tx.request(path))),4)
            for change in (dict(image=PIN),dict(image=tx.QUIT_IMAGE[:-1]+"9"),dict(apps=["handy"]),
                           dict(desktop_gtk_quit=1),dict(desktop_gtk_quit=False),dict(explicit_context_experiment=True)):
                path.write_text(json.dumps(dict(req,**change)))
                with self.assertRaises(RuntimeError):
                    tx.request(path)
            path.write_text('{"desktop_gtk_quit":false,'+json.dumps(req)[1:])
            with self.assertRaisesRegex(RuntimeError,"duplicate-key"):
                tx.request(path)
            (Path(tmp)/"video0").touch()
            self.assertFalse(guest.no_capture(Path(tmp)))
        for app in req["apps"]:
            case=gtk_plan(app)
            tx.validate(case)
            for change in (dict(quit_image=PIN),dict(commit="e"*40),dict(executable="/usr/bin/other"),
                           dict(old=case["new"]),dict(new=case["old"]),dict(mode="both")):
                with self.assertRaises(RuntimeError):
                    tx.validate(dict(case,**change))
            with patch.dict(tx.PINS[app]["old"],elf_sha256="e"*64),self.assertRaises(RuntimeError):
                gtk_plan(app)
        for file,digest in quit_probe.TOOLS.items():
            self.assertEqual(tx.digest(HERE.parent/"brands27"/file),digest)

    def test_before_close_samples_and_birth_must_match(self):
        case=gtk_plan()
        read=Mock(return_value=("42","0x123",[600,400]))
        window=quit_probe.Window(case,read)
        with patch.object(quit_probe,"stamp",side_effect=[111,111,112]):
            for same in (False,True,False):
                self.assertEqual(window(case["app"],{case["executable"]}),read.return_value)
                self.assertIs(window.same,same)
        read.return_value=None
        self.assertIsNone(window(case["app"],{case["executable"]}))
        self.assertFalse(window.same)

    def test_notegen_exit_requires_the_tested_app_and_exact_sni(self):
        title=SimpleNamespace(name="NoteGen",identity="fixture",menu="/Menu")
        stats=dict(state="eligible",recognized=1,eligible=1,malformed=0)
        def allowed(label, app="note-gen", item=title, **changes):
            button=SimpleNamespace(kind="quit",node=12,revision=3,label=label)
            return quit_probe.permitted(item,button,dict(stats,**changes),app)
        self.assertTrue(allowed("退出 NoteGen"))
        self.assertTrue(allowed("Quit NoteGen"))
        for app in ("vibe", "notegen", None):
            self.assertFalse(allowed("Quit NoteGen",app))
        for name in ("Vibe", "Note Gen", "note-gen-beta", "tauri"):
            self.assertFalse(allowed("退出 NoteGen",item=SimpleNamespace(name=name,identity="NoteGen",menu="/Menu")))
        for label in ("退出登录", "退出 NoteGen 登录", "Quit NoteGen (Q)", "退出 Vibe", "Exit NoteGen\n"):
            self.assertFalse(allowed(label))
        for patch in (dict(malformed=1),dict(recognized=2),dict(eligible=0),dict(state="ineligible")):
            self.assertFalse(allowed("Quit NoteGen",**patch))

    def test_only_exact_quit_and_stable_unique_registration(self):
        item=SimpleNamespace(name="SYNTHETIC",identity="fixture",menu="/Menu")
        choice=SimpleNamespace(kind="quit",node=1,revision=1,label="Quit")
        stats=dict(state="eligible",recognized=1,eligible=1,malformed=0)
        self.assertTrue(quit_probe.permitted(item,choice,stats))
        for label in ("退出登录","Close","Quit meeting","退出并删除","退出\n","Exit other"):
            self.assertFalse(quit_probe.permitted(item,SimpleNamespace(**dict(vars(choice),label=label)),stats))
        for change in (dict(recognized=2),dict(eligible=0),dict(malformed=1)):
            self.assertFalse(quit_probe.permitted(item,choice,dict(stats,**change)))
        snapshot=("shell",("synthetic",),"source",item,choice)
        reg=Mock(menu_stats=stats)
        reg.watcher.return_value=snapshot[:2]
        live=Mock(return_value={42:"/usr/bin/vibe"})
        action=Mock()
        owners=Mock(return_value=({42},2))
        result=dict(steps=[])
        def submit():
            return quit_probe.submit(action,reg,owners,42,live,lambda _:None,1e12,result,{})
        with patch.object(quit_probe.time,"sleep"):
            with self.assertRaisesRegex(RuntimeError,"registry"):
                submit()
            owners.return_value=({42},1)
            reg.snapshot.side_effect=[snapshot,snapshot,(*snapshot[:4],SimpleNamespace(**dict(vars(choice),revision=2)))]
            def navigate(first,result,validate,deadline):
                validate()
                self.fail("changed menu must not get clicked")
            action._navigate.side_effect=navigate
            with self.assertRaisesRegex(RuntimeError,"changed"):
                submit()
        self.assertEqual(result["steps"],["verified"])
        action._observe.assert_not_called()

    def test_renderer_and_original_residence_required_before_action(self):
        data=gtk_report(gtk_plan())["reopen"]["guest"]
        original={k:v for k,v in data.items() if not k.startswith("tray_")}
        self.assertTrue(quit_probe.ready(original))
        for change in (dict(no_new_privs=0),dict(renderer_count=0),dict(filtered=1),dict(offline=False),
                       dict(window_stable=False),dict(exact_provider=False),dict(installed_store_launch=False),
                       dict(no_capture_device=False),dict(residual_processes=0),dict(exited_after_close=True)):
            row=dict(original,**change)
            fake=SimpleNamespace(data=row,plan={},phase="reopen")
            with patch.object(quit_probe,"scope") as scope:
                quit_probe.run(fake,SimpleNamespace(same=True,last=()),None,None,None)
                scope.assert_not_called()
            self.assertTrue(row["tray_error_not_resident"])
            self.assertNotIn("tray_quit",row)
            self.assertFalse(quit_probe.evidence(row))

    def test_active_exit_never_relabels_close_or_weakens_uninstall(self):
        with patch.dict(sys.modules,desktop_quit=quit_probe):
            guest.configure("upgrade",True)
        for app in ("note-gen","vibe"):
            for mode in tx.MODES:
                case=gtk_plan(app,mode)
                report=gtk_report(case)
                self.assertTrue(report["tray_exit_passed"])
                self.assertFalse(report["passed"] or report["normal_exit"] or report["release_approved"])
                self.assertEqual(report["stage"],"partial")
                data=report["reopen"]["guest"]
                lab.lab.checked(data)
                with self.assertRaises(RuntimeError):
                    lab.lab.checked(dict(data,tray_secret="private"))
                self.assertFalse(host["core_checks"]("reopen",report["reopen"],plan(mode,app)))
                for key in ("tray_session","tray_window_owner","tray_stable_menu","tray_registry_clear",
                            "tray_quit","tray_processes_gone","tray_window_closed","tray_exact_quit"):
                    with patch.dict(data,{key:False}):
                        host["conclude"](report,case)
                        self.assertFalse(report["tray_exit_passed"])
                for phase,key in (("remove","profile_verified"),("cancel","operation_verified"),
                                  ("new","shell_verified"),("old" if mode=="upgrade" else "reopen","renderer_verified")):
                    with patch.dict(report[phase],{key:False}):
                        host["conclude"](report,case)
                        self.assertFalse(report["tray_exit_passed"])
                for change in (dict(tray_quiet_ms=1999),dict(tray_clean_samples=2),
                               dict(tray_error_changed=True),dict(tray_remaining=1)):
                    self.assertFalse(quit_probe.evidence(dict(data,**change)))

    @unittest.skipUnless(shutil.which("jq"),"requires the workflow's jq")
    def test_gtk_gate_requires_the_request_and_both_launches(self):
        program=WORKFLOW.read_text().split("""jq -e --slurpfile request "$request" '""",1)[1].split("'",1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"request"
            req=dict(apps=["note-gen","vibe"],image=tx.QUIT_IMAGE,attempt=22,mode="both",desktop_gtk_quit=True)
            def accepted(report):
                proc=subprocess.run(["jq","-e","--slurpfile","request",str(path),program],
                         input=json.dumps(report),text=True,capture_output=True,timeout=5)
                self.assertIn(proc.returncode,(0,1),proc.stderr)
                return proc.returncode==0
            for mode in tx.MODES:
                report=gtk_report(gtk_plan(mode=mode))
                path.write_text(json.dumps(req))
                self.assertTrue(accepted(report))
                for key in ("passed","normal_exit","agreement_accepted","model_download_requested"):
                    self.assertFalse(accepted(dict(report,**{key:True})))
                for row in [report["reopen"]]+([report["old"]] if mode=="upgrade" else []):
                    for key in ("tray_quit","tray_registry_clear","no_new_privs"):
                        with patch.dict(row["guest"],{key:False}):
                            self.assertFalse(accepted(report))
                path.write_text(json.dumps(dict(req,desktop_gtk_quit=False)))
                self.assertFalse(accepted(report))

    def test_synthetic_session_locks_identity_and_post_click_observation(self):
        # A fake Shell and registry, no real desktop, process, device or D-Bus.
        shared=runpy.run_path(str(HERE.parent/"brands27/tray_action.py"))
        session=runpy.run_path(str(HERE.parent/"brands27/session_probe.py"))
        def exercise(*,locked=False,birth=111,clear=True,survivor=False,network=False):
            case=gtk_plan("vibe","fresh")
            data={k:v for k,v in gtk_report(case)["reopen"]["guest"].items() if not k.startswith("tray_")}
            case["vendor"]={"test":"synthetic"}
            daily=SimpleNamespace(same_version=lambda *_:True,catalog=lambda p:p["vendor"])
            touches=[]
            window=SimpleNamespace(last=(42,"PRIVATE",111),same=True)
            owner=dict(connect=Mock(),session=lambda _:("PRIVATE",locked),focused_agent=lambda:None)
            def processes(app):
                return {42:case["executable"]} if survivor or "quit" not in touches else {}
            def read_only(tool,*args,**opts):
                if tool=="/usr/bin/xprop":
                    return "_NET_CLIENT_LIST(WINDOW)"
                if tool=="/usr/bin/xdotool" and args==("search","--onlyvisible","--pid","42") and opts==dict(allowed=(1,)):
                    return ""
                raise RuntimeError("PRIVATE")
            fake=SimpleNamespace(plan=case,data=data,phase="reopen",owner=owner,entry_checks=Mock(),
                                 check=dict(vendor_processes=processes,run=read_only))
            item=SimpleNamespace(identity="PRIVATE",name="PRIVATE",menu="/Menu")
            choice=SimpleNamespace(kind="quit",node=5,revision=2,label="Quit")
            snap=(("watcher",41,21),("org.test.App/StatusNotifierItem",),"PRIVATE",item,choice)
            registry=Mock(menu_stats=dict(state="eligible",recognized=1,eligible=1,malformed=0))
            registry.watcher.return_value=snap[:2]
            registry.snapshot.return_value=snap
            registry.resolve.return_value=("PRIVATE",42)
            registry.cleared.return_value=clear
            def navigate(first,result,validate,deadline):
                for step in quit_probe.STEPS[1:]:
                    validate()
                    touches.append(step)
                    result["steps"].append(step)
            def module(name,folder,**values):
                return SimpleNamespace(__name__=name,__file__=str(folder/(name+".py")),**values)
            action=module("tray_action",quit_probe.ROOT,STEPS=shared["STEPS"],Registry=Mock(return_value=registry),
                          _navigate=navigate,_observe=shared["_observe"],_tree=lambda _,members:len(members))
            mod=module("session_probe",quit_probe.ROOT,_tray_owners=session["_tray_owners"])
            shell=SimpleNamespace(**{name:module(name,quit_probe.LIB/"ming_shell") for name in ("tray27","tray27_bus")})
            clock=[0.]
            with patch.dict(sys.modules,tray_action=action,session_probe=mod,ming_shell=shell), \
                 patch.object(quit_probe,"scope"),patch.object(quit_probe,"stamp",return_value=birth), \
                 patch.object(quit_probe.os,"listdir",return_value=["eth0","lo"] if network else ["lo"]), \
                 patch.object(quit_probe.time,"sleep",lambda delta:clock.__setitem__(0,clock[0]+delta)), \
                 patch.object(quit_probe.time,"monotonic",lambda:clock[0]):
                quit_probe.run(fake,window,lambda:True,Mock(),daily)
            self.assertNotIn("PRIVATE",json.dumps(data))
            self.assertEqual(data["residual_processes"],1)
            return touches,data
        log,data=exercise()
        self.assertEqual(log,list(quit_probe.STEPS[1:]))
        self.assertTrue(quit_probe.evidence(data))
        for change in (dict(locked=True),dict(birth=222),dict(network=True)):
            log,data=exercise(**change)
            self.assertEqual(log,[])
            self.assertFalse(quit_probe.evidence(data))
        for change in (dict(clear=False),dict(survivor=True)):
            log,data=exercise(**change)
            self.assertEqual(log.count("quit"),1)
            self.assertFalse(quit_probe.evidence(data))
