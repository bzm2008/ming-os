"""Static and synthetic negative controls only. Never instantiate a guest or touch a profile."""
from copy import deepcopy
import hashlib
import io
import tarfile
import json
from pathlib import Path
import runpy
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
HERE=ROOT/"tools/qa/localbrands27"
with patch.dict(sys.modules), patch.object(sys,"path",sys.path.copy()):
    for key in ("office_guest","office_host","contract","review","pair_guest","pair_contract","domestic_guest",
                "domestic_probe","vm_guest","vm_run","vm_scope","vm_evidence","vendor_probe","vendor_guest"):
        sys.modules.pop(key,None)
    host=runpy.run_path(str(HERE/"pair_host.py"))
    media=runpy.run_path(str(HERE/"pair_media.py"))

case,guest=host["case"],host["guest"]


def plan(app):
    guest.bind(app)
    p=case.plan(app)
    if app=="115life":
        p["archive_aliases"]={"old":"absolute","new":"absolute"}
        p["dependencies"]=[dict(package="libwebkit2gtk-4.1-0",architecture="amd64",version="1.0",
                                file="libwebkit2gtk-4.1-0_1.0_amd64.deb",sha256="a"*64,size=42)]
    return p


class OfflinePairs(unittest.TestCase):
    def test_runner_checks_current_network_namespace_not_the_host_mount(self):
        source=(HERE/"pair_host.py").read_text()
        self.assertNotIn('os.listdir("/sys/class/net")',source)
        self.assertIn("owner_probe.ci_only()",source)
        verifier=(ROOT/"tools/vm27/owner_probe.py").read_text()
        for term in ("private_network()", "socket.if_nameindex()", '"/proc/self/net/route"',
                     '"/proc/self/ns/net"', '"/proc/1/ns/net"'):
            self.assertIn(term,verifier)
        self.assertIn("unshare --net",(ROOT/".github/workflows/ming-27-localbrands-guest.yml").read_text())

    def test_exact_request(self):
        value=dict(apps=["115life","wolai"],image=case.IMAGE,static_run=52579111441,attempt=1)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder).resolve()/"sample"
            path.write_text(json.dumps(value))
            self.assertEqual(case.request(path),value)
            for extra in (dict(apps=["brave"]),dict(apps=["wolai","wolai"]),dict(image=case.IMAGE+" "),
                          dict(attempt=False),dict(static_run=52576522460),dict(network=True)):
                path.write_text(json.dumps(dict(value,**extra)))
                with self.assertRaises(ValueError):
                    case.request(path)
            with self.assertRaises(ValueError):
                case.check_static("115life",path)

    def test_diagnostic_image_has_only_one_exact_scope(self):
        number,commit,digest,size=case.DIAGNOSTIC_IMAGE.split()
        value=dict(apps=["115life"],image=case.DIAGNOSTIC_IMAGE,static_run=case.RUN,attempt=1)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder).resolve()/"sample"
            path.write_text(json.dumps(value))
            self.assertEqual(case.request(path),value)
            for bad in (dict(apps=["wolai"]),dict(apps=["115life","wolai"]),
                        dict(image=" ".join((number,commit,digest,str(int(size)+1)))),
                        dict(image=case.DIAGNOSTIC_IMAGE+" ")):
                path.write_text(json.dumps(dict(value,**bad)))
                with self.assertRaises(ValueError):
                    case.request(path)
        p=plan("115life")
        p.update(commit=commit,iso_sha256=digest)
        self.assertIs(case.valid_plan(p),p)
        for bad in (dict(commit="a"*40),dict(iso_sha256=case.IMAGE.split()[2])):
            with self.assertRaises(ValueError):
                case.valid_plan(dict(p,**bad))
        with self.assertRaises(ValueError):
            case.plan("wolai",case.DIAGNOSTIC_IMAGE)

    def test_shadow_diagnostic_scope(self):
        p=plan("115life")
        number,commit,digest,size=case.DIAGNOSTIC_IMAGE.split()
        p.update(commit=commit,iso_sha256=digest)
        vm=SimpleNamespace(plan=p,proc=SimpleNamespace(poll=lambda:0),
            report=dict(iso_run=number,network="none",memory_mib=4096,disk_gib=48,
                        pristine=True,old=dict(verified=True)))
        build=dict(source_commit=commit,iso_sha256=digest,iso_size=int(size))
        flags=("offline","input_verified","media_readonly","no_vendor_interaction","no_capture_device",
               "entry_verified","command_exact","window_stable","alias_verified","no_unplanned_helper")
        data=dict.fromkeys(flags,True)
        data.update(outcome="done",descendant_unsafe=False,sandbox_disabled=False,shadow_home=False,
                    shadow_local=False,helper_present=False)
        row=dict.fromkeys(("installed_set_exact","exact_action","marker","product_unchanged",
                           "prior_documents_unchanged","extra_policies_unchanged"),True)
        row.update(events=case.expected_steps("first"),qmp_readonly=True,sensitive_changes={"accounts":False},
                   guest=data,shadow_home=1,shadow_local=0,helper_present=0)
        scope=host["shadow_diagnostic_scope"]
        self.assertTrue(scope(vm,build,"first",True,row))
        for changes in (dict(events=row["events"]+["done"]),dict(qmp_readonly=False),dict(shadow_home=0),
                        dict(shadow_local=1),dict(helper_present=1),dict(submitted=True),
                        dict(sensitive_changes={"accounts":True}),dict(guest=dict(data,offline=False)),
                        dict(guest=dict(data,command_exact=False))):
            self.assertFalse(scope(vm,build,"first",True,dict(row,**changes)))
        self.assertFalse(scope(vm,build,"reopen",True,row))
        self.assertFalse(scope(vm,build,"first",False,row))
        self.assertFalse(scope(vm,dict(build,iso_size=1),"first",True,row))
        vm.proc.poll=lambda:None
        self.assertFalse(scope(vm,build,"first",True,row))

    def test_shadow_checksum_only_and_no_raw_data(self):
        plan("115life")
        known=case.STATIC["115life-previous"]["files"]
        system="/usr/share/applications/life115.desktop"
        program="/opt/115life/Life115"
        shadow=host["HOME"]+"/.local/share/applications/life115.desktop"
        class Tree:
            def __init__(self):
                self.files={}
                for path,meta,uid in ((system,known["desktop"],0),(program,known["program"],0),
                                      (shadow,known["desktop"],1000)):
                    for p in Path(path).parents:
                        user=str(p)==host["HOME"] or str(p).startswith(host["HOME"]+"/")
                        self.files[str(p)]=dict(st_mode=stat.S_IFDIR|0o755,st_uid=1000 if user else 0,
                                                st_gid=1000 if user else 0)
                    self.files[path]=dict(st_mode=stat.S_IFREG|int(meta["mode"],8),st_uid=uid,st_gid=uid,
                                          st_nlink=1,st_size=meta["bytes"],sha256=meta["sha256"])
                self.checks=[]
            def lstatns(self,path):
                return self.files[path]
            def realpath(self,path):
                return path
            def statns(self,path):
                return self.lstatns(path)
            def is_file(self,path):
                return stat.S_ISREG(self.files[path]["st_mode"])
            def checksum(self,algorithm,path):
                self.checks.append((algorithm,path))
                return self.files[path]["sha256"]
        compare=host["shadow_compare"]
        tree=Tree()
        row=compare(tree,1000)
        self.assertEqual(row["status"],"match")
        self.assertTrue(row["shadow_refused"])
        self.assertEqual(tree.checks,[("sha256",system),("sha256",program),("sha256",shadow)])
        for name,digest in case.STATIC["115life"]["scripts"].items():
            tree.files["/var/lib/dpkg/info/115life."+name]=dict(st_uid=0,st_mode=stat.S_IFREG|0o644,sha256=digest)
        original_refusal=dict(alias_present=True,shadow_home=1,shadow_local=0,helper_present=0,
                              shadow_diagnostic=row)
        with self.assertRaisesRegex(RuntimeError,"shadow"):
            host["payload"](tree,SimpleNamespace(plan=plan("115life")),"old",original_refusal)
        for secret in (shadow,known["desktop"]["sha256"],known["program"]["sha256"]):
            self.assertNotIn(secret,json.dumps(row))
        tree=Tree()
        tree.files[shadow]["sha256"]="f"*64
        row=compare(tree,1000)
        self.assertEqual(row["status"],"different")
        self.assertNotIn("f"*64,json.dumps(row))
        tree=Tree()
        tree.files[shadow]["st_size"]+=1
        self.assertEqual(compare(tree,1000)["status"],"different")
        self.assertNotIn(("sha256",shadow),tree.checks)
        for key,value in (("st_mode",stat.S_IFLNK|0o777),("st_mode",stat.S_IFIFO|0o600),
                          ("st_mode",stat.S_IFREG|0o666),("st_nlink",2),("st_uid",0),("st_gid",0)):
            tree=Tree()
            tree.files[shadow][key]=value
            self.assertEqual(compare(tree,1000)["status"],"unknown")
            self.assertNotIn(("sha256",shadow),tree.checks)
        tree=Tree()
        tree.files[str(Path(shadow).parent)]["st_mode"]=stat.S_IFLNK|0o777
        self.assertEqual(compare(tree,1000)["status"],"unknown")
        self.assertNotIn(("sha256",shadow),tree.checks)
        tree=Tree()
        tree.files[system]["sha256"]="f"*64
        self.assertEqual(compare(tree,1000)["status"],"unknown")
        self.assertNotIn(("sha256",shadow),tree.checks)

    def test_immutable_plans(self):
        for app in case.APPS:
            p=plan(app)
            self.assertTrue(case.command_allowed(p["command"]))
            self.assertFalse(case.command_allowed(p["command"]+" --no-sandbox"))
            self.assertIs(case.valid_plan(p),p)
            self.assertNotEqual(p["old"]["sha256"],p["new"]["sha256"])
            bad=deepcopy(p)
            bad["new"]["payload"]["program"]["sha256"]="f"*64
            with self.assertRaises(ValueError):
                case.valid_plan(bad)
            bad=deepcopy(p)
            bad["dependencies"]=[] if app=="115life" else plan("115life")["dependencies"]
            case.bind(app)
            with self.assertRaises(ValueError):
                case.valid_plan(bad)

    def test_archive_alias_receipts(self):
        name="115life"
        target=case.APPS[name][1]
        program=b"synthetic"
        def stream(link=target,uid=0,mode=0o755,extra="",body=program,linkmode=0o755):
            raw=io.BytesIO()
            with tarfile.open(fileobj=raw,mode="w") as archive:
                for parent in (".","usr","usr/bin","opt","opt/115life"):
                    entry=tarfile.TarInfo(parent)
                    entry.type=tarfile.DIRTYPE
                    entry.mode=mode
                    archive.addfile(entry)
                entry=tarfile.TarInfo(target[1:])
                entry.mode=0o755
                entry.size=len(body)
                archive.addfile(entry,io.BytesIO(body))
                if link:
                    entry=tarfile.TarInfo("usr/bin/115life")
                    entry.type=tarfile.SYMTYPE
                    entry.linkname=link
                    entry.uid=uid
                    entry.mode=linkmode
                    archive.addfile(entry)
                if extra:
                    archive.addfile(tarfile.TarInfo(extra))
            raw.seek(0)
            return raw
        records={}
        fake=dict(mode="0o755",sha256=hashlib.sha256(program).hexdigest(),bytes=len(program))
        with patch.dict(case.STATIC[name]["files"],program=fake), patch.dict(case.STATIC[name+"-previous"]["files"],program=fake):
            for stage,suffix in case.SUFFIX.items():
                records[stage]=media["alias_tree"](stream(),name+suffix)
            self.assertEqual(case.life_aliases(records),dict(old="absolute",new="absolute"))
            for kwargs in (dict(link="../../opt/115life/Life115"),dict(linkmode=0o777),
                           dict(linkmode=0o4755),dict(link="/tmp/other"),dict(link="/opt/115life/../115life/Life115"),
                           dict(link=""),dict(uid=1000),dict(mode=0o775),dict(body=b"synthetix"),
                           dict(extra="opt/115life/chrome-sandbox"),dict(extra="usr/bin/115life"),
                           dict(extra="usr/local/share/applications/life115.desktop")):
                with self.assertRaises(ValueError):
                    media["alias_tree"](stream(**kwargs),name)
            records["old"]["shape"]="indirect"
            with self.assertRaises(ValueError):
                case.life_aliases(records)
        p=plan("115life")
        p.pop("archive_aliases")
        with self.assertRaises(ValueError):
            case.valid_plan(p)

    def test_alias_helper_flags_are_checked(self):
        p=plan("115life")
        flags=("alias_from_package","alias_same_file","alias_root_symlink","alias_secure_parents",
               "alias_verified","alias_exact_target","no_unplanned_helper","userns_checked","offline",
               "input_verified","media_readonly","no_vendor_interaction","marker_retained","staging_clean",
               "audit_clean","no_capture_device","window_stable","command_exact","entry_verified")
        data=dict.fromkeys(flags,True)
        data.update(userns_usable=True,outcome="done",sandbox_disabled=False,descendant_unsafe=False,
                    width=500,height=520,process_count=1)
        row=dict(guest=data,events=case.expected_steps("first"),qmp_readonly=True,alias_digest=True,
                 alias_direct=True,alias_ownership=True,alias_root_symlink=True)
        self.assertTrue(host["safe_cycle"](row,"first",p))
        for key in flags[:7]:
            self.assertFalse(host["safe_cycle"](dict(row,guest=dict(data,**{key:False})),"first",p))
        for key in ("alias_digest","alias_direct","alias_ownership","alias_root_symlink"):
            self.assertFalse(host["safe_cycle"](dict(row,**{key:False}),"first",p))

    def test_apt_rejects_extra_changes(self):
        p=plan("115life")
        before="Inst libwebkit2gtk-4.1-0 (1.0)\nConf libwebkit2gtk-4.1-0 (1.0)\n"
        raw=before+"Inst 115life (37.3.2 local)\nConf 115life (37.3.2 local)\n"
        self.assertTrue(guest.apt_exact(raw,"old",p))
        for sample in (raw.replace(before,""),raw+"Remv other [1]\n",raw+"Purg 115life\n",raw.replace("1.0","2.0")):
            self.assertFalse(guest.apt_exact(sample,"old",p))
        upgrade="Inst 115life [37.3.2] (37.3.3 local)\nConf 115life (37.3.3 local)\n"
        self.assertTrue(guest.apt_exact(upgrade,"new",p))
        self.assertFalse(guest.apt_exact(upgrade.replace("37.3.2","37.3.1"),"new",p))
        self.assertTrue(guest.apt_exact("Remv 115life [37.3.3]","remove",p))
        self.assertFalse(guest.apt_exact("Purg 115life [37.3.3]","remove",p))
        self.assertIn("--no-auto-remove",case.REMOVE)
        self.assertIn("--no-download",case.REMOVE)
        self.assertEqual(case.REMOVE[-2:],("remove","115life"))

    def test_dpkg_transaction_is_exact(self):
        p=plan("wolai")
        raw=b"2026-12-29 18:00:00 upgrade wolai:amd64 1.2.12-251121234 1.3.5-261111784\n"
        self.assertTrue(host["exact_actions"](raw,"new",p))
        for row in (raw+raw,raw.replace(b"upgrade",b"purge"),raw.replace(b"amd64",b"arm64"),None):
            self.assertFalse(host["exact_actions"](row,"new",p))
        self.assertTrue(host["exact_actions"](b"","first",p))
        self.assertFalse(host["exact_actions"](raw,"first",p))

    def test_mime_only_fixed_new_handler(self):
        def mapping(name="life115",target="life115.desktop;",mode=0o100644):
            return {"x":([1000,1000,mode,"hash"],{("Default Applications","x-scheme-handler/"+name):target})}
        delta=host["mime_delta"]
        self.assertEqual(delta({},mapping(),"115life")["unrelated_or_modified"],0)
        self.assertFalse(delta({},mapping(),"115life")["original_restored"])
        self.assertTrue(delta(mapping(),mapping(),"115life")["original_restored"])
        for before,after in ((mapping("other"),mapping()),(mapping(target="old"),mapping()),({},mapping("https")),
                             ({},mapping("115")),({},mapping(mode=0o100666)),({},mapping(target="other"))):
            self.assertGreater(delta(before,after,"115life")["unrelated_or_modified"],0)
        self.assertGreater(delta({},mapping(),"wolai")["unrelated_or_modified"],0)

    def test_renderer_and_helper_gate(self):
        p=plan("wolai")
        data=dict.fromkeys(("offline","input_verified","media_readonly","no_vendor_interaction","marker_retained",
            "staging_clean","audit_clean","no_capture_device","userns_checked","helper_checked","alias_checked",
            "helper_verified","alias_verified","window_stable","command_exact","entry_verified"),True)
        data.update(outcome="done",userns_usable=False,height=530,width=960,process_count=2,helper_4755=False,sandbox_disabled=False,
                    descendant_unsafe=False)
        row=dict(guest=data,events=case.expected_steps("first"),qmp_readonly=True,helper_mode="0o755")
        self.assertTrue(host["safe_cycle"](row,"first",p))
        self.assertFalse(host["safe_cycle"](dict(row,helper_mode="0o4755"),"first",p))
        self.assertFalse(host["safe_cycle"](dict(row,submitted=True),"first",p))
        self.assertFalse(host["common"].renderer_evidence(data))
        data.update(sandbox_observed=True,renderer_restricted=True,descendants_without_exe=0,descendants_unreadable=0,
                    renderer_unreadable=0,renderer_count=1,filtered=1,no_new_privs=1,webkit_count=0,webkit_filtered=0,webkit_nnp=0)
        self.assertTrue(host["common"].renderer_evidence(data))
        self.assertFalse(host["common"].renderer_evidence(dict(data,filtered=0)))
        self.assertFalse(host["common"].renderer_evidence(dict(data,no_new_privs=0)))

    def test_interrupted_cache_checkpoint_is_redacted(self):
        with tempfile.TemporaryDirectory() as folder:
            vm=SimpleNamespace(plan={"app":"115life"},report_path=Path(folder)/"report",
                               report={"dependency_cache":{"example":"private"}})
            host["save"](vm,"cache")
            self.assertEqual(json.loads(vm.report_path.read_bytes()),dict(stage="cache"))
            self.assertIn("dependency_cache",vm.report)

    def test_staged_session_and_approval(self):
        p=plan("wolai")
        self.assertEqual(guest.session.case.APP,p["package"])
        self.assertIs(guest.session.guarded,guest.guarded)
        self.assertIs(guest.session.installed_files,guest.installed_files)
        self.assertIs(guest.session.preflight,guest.preflight)
        self.assertNotEqual(guest.ENTRY,guest.session.ENTRY)
        # Neither macOS nor the runner itself can act as the installed QA account.
        with self.assertRaisesRegex(RuntimeError,"identity"):
            guest.guarded("fixture","wolai")
        self.assertEqual(case.expected_steps("first"),["session","launched","done"])
        self.assertEqual(case.expected_steps("new"),["session","review","authorization","transaction","done"])

    def test_workflow(self):
        text=(ROOT/".github/workflows/ming-27-localbrands-guest.yml").read_text()
        for part in ("branches: [codex/ming-os-27-release]","paths: ['tools/qa/localbrands27/guest-request']",
                     "unshare --net -- env -i","--cap-drop=ALL","no-new-privileges","pair-report.json",
                     "max-parallel: 2","--network none --read-only","/objects:ro","inspect-aliases 115life","timeout -k","52579111441","/input:ro","pair_media.py dependencies 115life"):
            self.assertIn(part,text)
        for part in ("workflow_dispatch","pull_request","--privileged","self-hosted","--no-sandbox","purge"):
            self.assertNotIn(part,text)
        self.assertEqual(case.PHASES,("old","first","new","reopen","remove"))


if __name__=="__main__":
    unittest.main()
