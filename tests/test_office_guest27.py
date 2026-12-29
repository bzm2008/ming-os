"""SiYuan synthetic tests. No network, privileged actions, applications or user profiles."""
import copy
import hashlib
import io
import json
from pathlib import Path
import runpy
import stat
import struct
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
QA=ROOT/"tools/qa/office-guest27"
WORKFLOW=ROOT/".github/workflows/ming-27-office-guest.yml"
with patch.dict(sys.modules), patch.object(sys,"path",sys.path.copy()):
    for name in ("contract","office_guest","domestic_guest","domestic_probe","vm_guest",
                 "vm_run","vm_evidence","vm_scope","vendor_guest","vendor_probe"):
        sys.modules.pop(name,None)
    host=runpy.run_path(str(QA/"office_host.py"))
    media=runpy.run_path(str(QA/"media.py"))
case,guest,base=host["case"],host["office_guest"],host["base"]
IMAGE="52554587805 "+"0"*40+" "+"1"*64+" 1800000000"


def receipt():
    data=dict(app=case.APP,schema="ming.daily-pins.static.v1",stage="inspected",static_only=True,
              pair_static_verified=True,installed=False,launched=False,upgrade_tested=False,
              release_approved=False,new_application_count=0,source_commit=case.SOURCE,
              license=dict(interactive_terms_acceptance_performed=False,redistribution_allowed_by_review=False),
              versions=[],github=[])
    for stage in ("new","old"):
        label,version,asset,size,sha,length=case.PINS[stage]
        source=dict(tag="v"+version,asset_id=asset,size=size,sha256=sha,publisher_release_digest_verified=True,
                    independent_signature_verified=False,source_license=dict(declared="AGPL-3.0",
                    url=f"https://raw.githubusercontent.com/siyuan-note/siyuan/v{version}/LICENSE",
                    sha256=case.LICENSE,complete_binary_licensing_verified=False))
        entry=dict(entry=case.DESKTOP,path=case.ENTRY[1:],type="Application",regular=True,root_owned=True,
                   sha256=case.DESKTOP_SHA,no_display=False,hidden=False,writable_by_nonroot=False,
                   sandbox_disable_in_exec=False,target=dict(resolved_path=case.EXECUTABLE,bytes=length,
                   root_owned=True,mode="0o755",script_features=[],script_sha256=None))
        inspection=dict(primary_entry_passed=True,primary_desktop_ids=[case.DESKTOP],primary_entry_failures=[],
                        sensitive_paths={},special_mode_files=0,nonroot_regular_files=0,nonroot_executables=0,
                        nonroot_writable_root_executables=0,small_wrapper_scripts_read=0,launchers=[entry],
                        maintainer_scripts={k:dict(sha256=v,mode="0o755") for k,v in case.SCRIPTS.items()},
                        license_evidence=dict(file_hashes=[dict(path="opt/SiYuan/LICENSE",sha256=case.LICENSE)]))
        row=dict(label=label,version="v"+version,size=size,sha256=sha,download_verified=True,metadata_read=True,
                 control_fields={"Package":"siyuan","Version":version,"Architecture":"amd64","Pre-Depends":"",
                                 "Breaks":"","Conflicts":"","Replaces":""},control_archive={},payload_archive={},
                 inspection=inspection)
        data["versions"].append(row)
        data["github"].append(source)
    return data


def plan():
    p=dict(app=case.APP,package=case.APP,desktop=case.DESKTOP,executable=case.EXECUTABLE,
           command=case.EXECUTABLE+" %U",iso_sha256="a"*64,commit="e"*40,legacy=False)
    for key,(_,version,_,size,sha,length) in case.PINS.items():
        payload={
            "desktop":dict(path=case.ENTRY,regular=True,mode="0o644",sha256=case.DESKTOP_SHA,bytes=2048),
            "program":dict(path=case.EXECUTABLE,regular=True,mode="0o755",sha256="a"*64,bytes=length,elf=True),
            "helper":dict(path=case.HELPER,regular=True,mode="0o755",sha256="b"*64,bytes=15232,elf=True)}
        p[key]=dict(version=version,size=size,sha256=sha,payload=payload)
    return p


def elf():
    body=bytearray(1024)
    body[:7]=b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHIQQ",body,16,3,62,1,512,64)
    struct.pack_into("<HHH",body,52,64,56,2)
    struct.pack_into("<IIQQQQQQ",body,64,1,5,0,0,0,1024,1024,4096)
    struct.pack_into("<IIQQQQQQ",body,120,0x6474e551,6,0,0,0,0,0,8)
    return bytes(body)


def archive(rows):
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode="w") as out:
        for name,body,mode in rows:
            item=tarfile.TarInfo(name)
            item.mode=mode
            if type(body) is str:
                item.type=tarfile.SYMTYPE
                item.linkname=body
                out.addfile(item)
            else:
                item.size=len(body)
                out.addfile(item,io.BytesIO(body))
    stream.seek(0)
    return stream


def records(stage):
    data=dict(offline=True,input_verified=True,media_readonly=True,no_vendor_interaction=True,
              marker_retained=True,staging_clean=True,audit_clean=True,authenticated=True,package_readback=True,
              apt_only_target=True,apt_actions=1 if stage=="remove" else 2,remove_simulation=True,fixed_request=True,
              ui_removed=True,removed=True,store_journal=True,request_digest=True,uid_verified=True,cached_stage=True,
              preview_matches=True,ui_plan_matches=True,approval_exact=True,alias_verified=True,helper_verified=True,
              outcome="done",window_stable=True,command_exact=True,sandbox_disabled=False,descendant_unsafe=False,
              width=980,height=580,process_count=4)
    return dict(guest=data,events=list(case.expected_steps(stage)),qmp_readonly=True,
                submitted=stage not in ("first","reopen"))


class OfficeGuest(unittest.TestCase):
    def test_exact_request(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder).resolve()/"test"
            good=dict(app="siyuan",static_run=52557516413,image=IMAGE,attempt=1)
            path.write_text(json.dumps(good))
            self.assertEqual(case.request(path),good)
            for changes in (dict(app="other"),dict(attempt=True),dict(static_run=52556982240),
                            dict(image=IMAGE+"\nother"),dict(image=IMAGE.replace("52554587805","52546966744")),
                            dict(network=True),dict(package="other"),dict(command="other")):
                path.write_text(json.dumps(dict(good,**changes)))
                with self.assertRaises(RuntimeError):
                    case.request(path)

    def test_approved_tag_digest_and_launcher(self):
        doc=receipt()
        self.assertEqual(case.checked(doc,case.SOURCE),doc)
        self.assertEqual(case.DESKTOP,"org.b3log.siyuan.desktop")
        self.assertEqual([x["asset_id"] for x in doc["github"]],[935660675,858248962])
        for bad in (dict(release_approved=True),dict(pair_static_verified=False),dict(installed=True),dict(versions=[])):
            with self.assertRaises(RuntimeError):
                case.checked(dict(doc,**bad),case.SOURCE)
        for loc,key,value in ((doc["github"][1],"asset_id",123),
                (doc["versions"][0]["inspection"]["launchers"][0],"writable_by_nonroot",True),
                (doc["versions"][1]["inspection"]["launchers"][0],"sandbox_disable_in_exec",True),
                (doc["versions"][0]["inspection"]["maintainer_scripts"]["postinst"],"sha256","0"*64),
                (doc["versions"][1]["inspection"]["maintainer_scripts"]["postrm"],"mode","0o775"),
                (doc["github"][0]["source_license"],"sha256","f"*64),
                (doc["versions"][0]["control_fields"],"Architecture","arm64")):
            with patch.dict(loc,{key:value}),self.assertRaises(RuntimeError):
                case.checked(doc,case.SOURCE)

    def test_retrieval_and_reference_must_agree(self):
        old=receipt()
        fresh=copy.deepcopy(old)
        media["compare"](old,fresh)
        fresh["versions"][1]["control_fields"]["Depends"]="extra"
        with self.assertRaises(RuntimeError):
            media["compare"](old,fresh)

    def test_command_cannot_enable_other_arguments(self):
        for cmd in (case.EXECUTABLE,case.EXECUTABLE+" %U",'"'+case.EXECUTABLE+'" %f'):
            self.assertTrue(case.command_allowed(cmd))
        for cmd in ("other %U",case.EXECUTABLE+" --no-sandbox",case.EXECUTABLE+" %U %U",
                    case.EXECUTABLE+" --user-data-dir=/home/test",case.EXECUTABLE+" %U ;", "'"):
            self.assertFalse(case.command_allowed(cmd))

    def test_real_paths_and_elf_only(self):
        desktop=b"[Desktop Entry]\nType=Application\nName=SiYuan\nExec=/opt/SiYuan/siyuan %U\n"
        files=[("."+case.ENTRY,desktop,0o644),("."+case.EXECUTABLE,elf(),0o755),("."+case.HELPER,elf(),0o755)]
        with patch.object(case,"DESKTOP_SHA",hashlib.sha256(desktop).hexdigest()):
            command,objects=media["inventory"](archive(files))
            self.assertTrue(case.command_allowed(command))
            self.assertTrue(objects["helper"]["elf"])
            for bad in (files[:-1],files+[files[0]],files+[("../x",b"x",0o644)],
                        files+[("."+case.POLICY,b"not allowed",0o644)],
                        files+[("."+case.ALIAS,"/tmp/other",0o777)],
                        files[:2]+[("."+case.HELPER,b"not ELF",0o755)],
                        files[:2]+[("."+case.HELPER,elf(),0o4755)]):
                with self.assertRaises(RuntimeError):
                    media["inventory"](archive(bad))

    def test_plan_identity(self):
        p=plan()
        self.assertEqual(case.valid_plan(p),p)
        with patch.dict(p["new"]["payload"]["program"],path="/tmp/untrusted"),self.assertRaises(RuntimeError):
            case.valid_plan(p)
        with patch.dict(p["old"],sha256="f"*64),self.assertRaises(RuntimeError):
            case.valid_plan(p)
        with patch.dict(p["new"]["payload"]["helper"],mode="0o4755"),self.assertRaises(RuntimeError):
            case.valid_plan(p)

    def test_exact_operations_only(self):
        old="Inst siyuan (3.9.0 local-deb [amd64])\nConf siyuan (3.9.0 local-deb [amd64])"
        new="Inst siyuan [3.9.0] (3.9.1 local-deb [amd64])\nConf siyuan (3.9.1 local-deb [amd64])"
        self.assertTrue(guest.exact_apt(old,"old"))
        self.assertTrue(guest.exact_apt(new,"new"))
        self.assertTrue(guest.exact_apt("Remv siyuan [3.9.1]","remove"))
        self.assertFalse(guest.exact_apt(new+"\nRemv another [1]","new"))
        self.assertFalse(guest.exact_apt(new.replace("[3.9.0] ",""),"new"))
        self.assertFalse(guest.exact_apt(old+"\nInst extra (1 [amd64])","old"))
        self.assertFalse(guest.exact_apt("Remv siyuan [3.9.1]\nPurg other","remove"))
        self.assertEqual(case.REMOVE,("/usr/bin/apt-get","-y","--no-auto-remove","--no-download",
                                      "-o","Dpkg::Use-Pty=0","remove","siyuan"))

    def test_upgrade_and_removal_log_independent_of_gui(self):
        record=b"2026-12-30 01:00:00 upgrade siyuan:amd64 3.9.0 3.9.1\n"
        self.assertTrue(host["dpkg_action"](record,"new"))
        self.assertFalse(host["dpkg_action"](record.replace(b"upgrade",b"install"),"new"))
        self.assertFalse(host["dpkg_action"](record+record,"new"))
        self.assertTrue(host["dpkg_action"](b"","reopen"))
        self.assertFalse(host["dpkg_action"](None,"reopen"))
        self.assertTrue(host["dpkg_action"](b"2026-12-30 01:00:00 remove siyuan:amd64 3.9.1 <none>\n","remove"))

    def test_no_reuse_of_an_existing_vendor_alias_or_profile(self):
        for path in host["ABSENT"]:
            fixture=SimpleNamespace(is_symlink=lambda name:name==path,exists=lambda _:False)
            with self.assertRaises(RuntimeError):
                host["pristine"](fixture)

    def test_immutable_apparmor_except_single_new_owner_profile(self):
        root="/etc/apparmor.d"
        info=dict(st_uid=0,st_gid=0,st_mode=stat.S_IFREG|0o644,st_nlink=1,st_size=122)
        entries=["original"]
        fixture=SimpleNamespace(exists=lambda _:True,is_symlink=lambda _:False,is_dir=lambda _:True,
                is_file=lambda _:True,statns=lambda _:info,lstatns=lambda _:info,realpath=lambda s:s,
                find=lambda _:entries,read_file=lambda _:b"profile other {}",checksum=lambda *_:"1"*64)
        baseline=host["protected_policy"](fixture,True)
        entries.append("siyuan")
        self.assertEqual(host["protected_policy"](fixture),baseline)
        with self.assertRaises(RuntimeError):
            host["protected_policy"](fixture,True)
        with self.assertRaises(RuntimeError):
            host["dedicated"](fixture)
        fixture.read_file=lambda _:b"profile siyuan /opt/SiYuan/siyuan { userns, }"
        self.assertTrue(host["dedicated"](fixture))
        fixture.checksum=lambda *_:"2"*64
        self.assertNotEqual(host["protected_policy"](fixture),baseline)
        info["st_mode"] |= 0o002
        with self.assertRaises(RuntimeError):
            host["dedicated"](fixture)

    def test_bound_distinct_prompts_and_no_sandbox_shortcut(self):
        with patch.dict(vars(base)):
            guest.configure()
            self.assertEqual(base.PHASES[:2],("old","new"))
            self.assertEqual(base.ELECTRON,{"siyuan"})
            for stage in case.PHASES:
                row=records(stage)
                self.assertTrue(host["safe_cycle"](row,stage),stage)
                self.assertFalse(host["safe_cycle"](dict(row,qmp_readonly=False),stage))
                self.assertFalse(host["safe_cycle"](dict(row,events=[]),stage))
                self.assertFalse(host["safe_cycle"](dict(row,guest=dict(row["guest"],offline=False)),stage))
                if stage in ("first","reopen"):
                    self.assertFalse(host["safe_cycle"](dict(row,submitted=True),stage))
                    self.assertFalse(host["safe_cycle"](dict(row,guest=dict(row["guest"],sandbox_disabled=True)),stage))
                else:
                    self.assertFalse(host["safe_cycle"](dict(row,submitted=False),stage))
                with self.assertRaises(RuntimeError):
                    host["lab"].checked(dict(row["guest"],token="do-not-emit"))

    def test_boot_events_match_the_shared_qa_authorization_gate(self):
        for phase in ("old","new","remove"):
            self.assertEqual(case.expected_steps(phase)[:3], ["session","review","authorization"])
        for phase in ("first","reopen"):
            self.assertNotIn("authorization",case.expected_steps(phase))
        with self.assertRaises(RuntimeError):
            case.expected_steps("install-other")

    def test_remove_authorization_exact_child_and_prompt(self):
        with patch.dict(vars(base),data={}),patch.object(base,"owned_pkexec",return_value=True) as child:
            self.assertTrue(guest.matching_request(plan(),"remove"))
            child.assert_called_once_with(list(case.REMOVE))
        with patch.dict(vars(base),data={}),patch.object(base,"owned_pkexec",return_value=False):
            self.assertFalse(guest.matching_request(plan(),"remove"))
        before=base.INSTALLER
        with patch.object(guest,"PROMPT",side_effect=lambda _:base.INSTALLER):
            self.assertEqual(guest.prompt_message("remove"),"/usr/bin/apt-get")
            self.assertEqual(guest.prompt_message("new"),before)
        self.assertEqual(base.INSTALLER,before)

    def test_approval_hash_uses_current_input_and_remembers_stamp(self):
        p=plan()
        def checked(target,stage):
            self.assertEqual(stage,"new")
            self.assertEqual(target["old"]["sha256"],p["new"]["sha256"])
            target["approved_file"]="fixed"
            return True
        with patch.object(guest.local,"matching_request",side_effect=checked), patch.dict(vars(base),data={}), \
                patch.object(guest,"staged_evidence") as check:

            self.assertTrue(guest.matching_request(p,"new"))
            check.assert_called_once()
        self.assertEqual(p["approved_file"],"fixed")

    def test_read_only_cache_chain_isolates_which_level_rejects(self):
        for levels in (guest.CACHE_STEPS,guest.RUNTIME_STEPS):
            uid,gid=1001,1002
            records=[SimpleNamespace(st_mode=stat.S_IFDIR|0o755,st_uid=0,st_gid=0)]
            records.extend(SimpleNamespace(st_mode=stat.S_IFDIR|0o700,st_uid=uid,st_gid=gid) for _ in levels[1:])
            self.assertEqual(guest.directory_evidence(levels,records,uid,gid)["chain_first_denial"],0)
            for index,name in enumerate(levels):
                changed=copy.deepcopy(records)
                changed[index].st_mode=stat.S_IFDIR|0o775
                data=guest.directory_evidence(levels,changed,uid,gid)
                self.assertEqual(data["chain_first_denial"],index+1)
                self.assertTrue(data["chain_group_writable"])
                self.assertFalse(data["chain_other_writable"])
                self.assertEqual(data["chain_"+name+"_mode"],0o775)
                self.assertFalse(data["chain_"+name+"_safe"])
                self.assertNotIn(str(uid),json.dumps(data))
            records[-1].st_mode=stat.S_IFDIR|0o750
            self.assertFalse(guest.directory_evidence(levels,records,uid,gid)["chain_leaf_private"])

    def test_untrusted_owner_and_symlink(self):
        records=[SimpleNamespace(st_mode=stat.S_IFDIR|0o700,st_uid=1000,st_gid=1000) for _ in guest.CACHE_STEPS]
        records[3].st_mode=stat.S_IFLNK|0o777
        records[1].st_uid=1002
        result=guest.directory_evidence(guest.CACHE_STEPS,records,1000,1000)
        self.assertFalse(result["chain_owner_ok"])
        self.assertTrue(result["chain_not_directory"])
        self.assertEqual(result["chain_first_denial"],2)
        with patch.dict(vars(base)):
            guest.configure()
            host["lab"].checked(dict(result,outcome="request"))

    def test_host_cannot_execute_media_inspection_or_the_guest(self):
        with self.assertRaises(RuntimeError):
            media["inspect"]("a"*40)
        with self.assertRaises(RuntimeError):
            guest.guarded("test","siyuan")

    def test_isolated_workflow(self):
        text=WORKFLOW.read_text()
        self.assertIn("paths: ['tools/qa/office-guest27/request.json']",text)
        self.assertIn("branches: [codex/ming-os-27-release]",text)
        self.assertIn('review (siyuan)',text)
        self.assertIn('unshare --net -- env -i',text)
        self.assertIn('--network none --read-only',text)
        self.assertIn('/pins_source.py retrieve siyuan',text)
        self.assertIn('/pins_inspect.py siyuan',text)
        self.assertNotIn("workflow_dispatch",text)
        self.assertIn(".release_hold and .release_approved==false",text)
        exported=text.split("uses: actions/upload-artifact@")[1]
        for name in (".iso",".deb",".png",".log",".serial",".qcow","plan.json","token","/packets"):
            self.assertNotIn(name,exported)


if __name__=="__main__":
    unittest.main()


class RestrictionClassification(unittest.TestCase):
    def test_classification_does_not_suppress_any_failure(self):
        denied = runpy.run_path(str(ROOT/"tools/qa/vendor27/launch_diagnostics.py"))["unsafe_flags"]
        for token,key in guest.DENIED.items():
            for role,label in guest.ROLES.items():
                for sep in (b" ",bytes([0])):
                    data={}
                    with self.assertRaisesRegex(RuntimeError, "sandbox-disabled"):
                        guest.check_restrictions(sep.join((b"test-private",role,token)),data,denied)
                    self.assertEqual(data, {key:True,label:True,"disabled_embedded":False})
        data={}
        guest.check_restrictions(b"test-private --type=renderer",data,denied)
        self.assertEqual(data,{})
        with self.assertRaisesRegex(RuntimeError,"sandbox-disabled"):
            guest.check_restrictions(b"--value=--no-sandbox",data,denied)
        self.assertEqual(data,dict(disabled_all=True,issue_other=True,disabled_embedded=True))
