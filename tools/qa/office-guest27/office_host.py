"""Read only a fresh, disconnected QA disk after every SiYuan operation."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
BRANDS=HERE.parent/"brands27"
sys.path[:0]=[str(HERE),str(ROOT/"tools/vm27"),str(BRANDS)]
import contract as case
import office_guest
import domestic_guest as base
import domestic_probe as lab
import vm_run as common
import vm_evidence as evidence
from update_fixture import appliance,require
from initial_owner import bind_fixture, fixture_paths, path_for

save=lab.save
HOME=str(base.HOME)
POLICY_ROOT="/etc/apparmor.d"
ALIASES=(case.ALIAS,"/etc/alternatives/siyuan","/var/lib/dpkg/alternatives/siyuan")
ABSENT=(*ALIASES,case.ENTRY,case.POLICY,"/opt/SiYuan","/usr/local/bin/siyuan",
        "/usr/local/share/applications/"+case.DESKTOP,HOME+"/.local/bin/siyuan",
        HOME+"/.local/share/applications/"+case.DESKTOP)


def exists(g,path):
    return g.is_symlink(path) or g.exists(path)


def protected_policy(g, baseline=False):
    # Exclude only the vendor's one newly generated profile. Reject all
    # collisions before the first package is authorized, including broken links.
    result={}
    if not exists(g,POLICY_ROOT):
        return result
    require(g.is_dir(POLICY_ROOT) and g.realpath(POLICY_ROOT)==POLICY_ROOT
            and g.statns(POLICY_ROOT)["st_uid"]==0 and not g.statns(POLICY_ROOT)["st_mode"] & 0o022,"policy directory")
    paths=g.find(POLICY_ROOT)
    require(len(paths)<5000,"policy limit")
    for entry in paths:
        path=POLICY_ROOT+"/"+entry.lstrip("/")
        if path==case.POLICY:
            require(not baseline,"preexisting policy")
            continue
        info=g.lstatns(path)
        record=[info[k] for k in ("st_uid","st_gid","st_mode","st_nlink")]
        if g.is_symlink(path):
            link=g.readlink(path)
            require(not baseline or "siyuan" not in link.lower(),"policy alias")
            record.append(link)
        elif g.is_file(path):
            require(info["st_size"] < 8*1024**2,"policy size")
            if baseline:
                require("siyuan" not in path.lower() and b"siyuan" not in g.read_file(path).lower(),"preexisting rules")
            record.append(g.checksum("sha256",path))
        result[path]=record
    return result


def dedicated(g):
    if not exists(g,case.POLICY):
        return None
    path=case.POLICY
    require(g.is_file(path) and not g.is_symlink(path) and g.realpath(path)==path,"unexpected policy path")
    info=g.statns(path)
    require(info["st_uid"]==info["st_gid"]==0 and info["st_nlink"]==1 and not info["st_mode"]&0o7022
            and 0<info["st_size"]<32768,"policy metadata")
    body=g.read_file(path)
    active=b"\n".join(line for line in body.splitlines() if line.strip() and not line.strip().startswith(b"#"))
    require(b"siyuan" in active.lower() and b"userns" in active and
            (case.EXECUTABLE.encode() in active or case.ALIAS.encode() in active),"not dedicated")
    return (hashlib.sha256(body).hexdigest(),info["st_mode"],info["st_uid"],info["st_gid"])


def file_snapshot(g,uid,root,configs=False):
    if not exists(g,root):
        return {}
    require(g.is_dir(root) and g.realpath(root)==root,"private directory")
    files=g.find(root)
    require(len(files)<5000,"private file count")
    result={}
    for rel in files:
        path=root+"/"+rel.lstrip("/")
        if configs and Path(path).name not in ("Preferences","Local State","Secure Preferences","config.json","settings.json"):
            continue
        info=g.lstatns(path)
        require(info["st_uid"]==uid and not g.is_symlink(path) and g.realpath(path)==path,"unsafe user entry")
        value=[info[k] for k in ("st_mode","st_uid","st_gid")]
        if g.is_file(path):
            require(info["st_nlink"]==1 and info["st_size"]<=2*1024**2,"user data limit")
            value.append(g.checksum("sha256",path))
        result[path]=value
    return result


def personal(g,uid):
    # No inspection of any notebook or external user library.
    folders=("Documents","文档","Desktop","桌面","Downloads","下载")
    return {name:file_snapshot(g,uid,HOME+"/"+name) for name in folders}


def profile(g,uid):
    base_dir=HOME+"/.config"
    require(g.is_dir(base_dir) and g.realpath(base_dir)==base_dir,"profile")
    files={}
    for name in g.ls(base_dir):
        if name.lower() in ("siyuan","siyuan-desktop","org.b3log.siyuan"):
            files.update(file_snapshot(g,uid,base_dir+"/"+name,True))
    return files


def pristine(g):
    require(not any(exists(g,p) for p in ABSENT),"occupied path")
    for folder in ("/opt","/usr/local/bin","/usr/bin","/usr/share/applications","/etc/alternatives",
                   HOME,HOME+"/.config",HOME+"/.local/share",HOME+"/.cache",HOME+"/.local/bin"):
        if g.is_dir(folder):
            require(not any("siyuan" in n.casefold() for n in g.ls(folder)),"prior application")
    return protected_policy(g,True)


def prepare(vm):
    office_guest.configure()
    vm.cache=None
    with patch.object(base,"PROBE",office_guest.ENTRY):
        lab.prepare(vm)
    with appliance(vm,False) as (g,_):
        vm.profiles=pristine(g)
        vm.uid=g.statns(HOME)["st_uid"]
        require(1000<=vm.uid<60000 and not exists(g,str(base.MARKER)),"private account")
        scripts=[HERE/"office_guest.py",HERE/"contract.py",BRANDS/"vm_guest.py"]
        if hasattr(office_guest.local,"picker"):
            scripts.append(BRANDS.parent/"wps27/picker.py")
        for script in scripts:
            path=str(base.ROOT/script.name)
            require(not exists(g,path),"fixture exists")
            body=bind_fixture(vm,script.read_bytes()) if script.suffix==".py" else script.read_bytes()
            g.write(path,body)
            g.chmod(0o644,path)
            require(g.read_file(path)==body and g.statns(path)["st_uid"]==0,"fixture mismatch")
        vm.sensitive=common.sensitive_inventory(g)
        vm.protected=common.protected(vm,g)
        vm.baseline=lab.DEPS["inventory"](g.read_file(common.DPKG))
        vm.logs=evidence.snapshot(g)
        vm.documents=personal(g,vm.uid)
        vm.report.update(pristine=True,baseline_packages=len(vm.baseline),
                         baseline_fingerprint=lab.DEPS["fingerprint"](vm.baseline),
                         protected_apparmor_entries=len(vm.profiles))


def dpkg_action(lines,phase):
    if lines is None:
        return False
    expected={"old":("install","siyuan:amd64","<none>","3.9.0"),
              "new":("upgrade","siyuan:amd64","3.9.0","3.9.1"),
              "remove":("remove","siyuan:amd64","3.9.1","<none>")}
    observed=[]
    for raw in lines.splitlines():
        keys=raw.decode("ascii","ignore").split()
        if len(keys)>=3 and keys[2] in ("install","upgrade","remove","purge","disappear"):
            observed.append(tuple(keys[2:]))
    return observed==([expected[phase]] if phase in expected else [])


def payload_files(g,vm,stage):
    files=vm.plan[stage]["payload"]
    for key,meta in files.items():
        path=meta["path"]
        require(g.is_file(path) and not g.is_symlink(path) and g.realpath(path)==path,"payload path")
        info=g.statns(path)
        mode=stat.S_IMODE(info["st_mode"])
        require(info["st_uid"]==info["st_gid"]==0 and info["st_nlink"]==1 and info["st_size"]==meta["bytes"]
                and g.checksum("sha256",path)==meta["sha256"],"payload identity")
        if key=="helper":
            require(mode in (0o755,0o4755),"unsafe sandbox mode")
            helper=mode
        else:
            require(mode==int(meta["mode"],8),"changed file mode")
    require(g.is_symlink(case.ALIAS) and g.lstatns(case.ALIAS)["st_uid"]==0 and g.realpath(case.ALIAS)==case.EXECUTABLE,
            "wrong alias")
    link=g.readlink(case.ALIAS)
    require(os.path.normpath(os.path.join("/usr/bin",link)) in (case.EXECUTABLE,ALIASES[1]),"indirect alias")
    if exists(g,ALIASES[1]):
        require(g.is_symlink(ALIASES[1]) and g.lstatns(ALIASES[1])["st_uid"]==0
                and g.realpath(ALIASES[1])==case.EXECUTABLE,"ambiguous alternative")
    for name,expected in case.SCRIPTS.items():
        path="/var/lib/dpkg/info/siyuan."+name
        require(g.is_file(path) and g.realpath(path)==path and g.statns(path)["st_uid"]==0
                and not g.statns(path)["st_mode"]&0o022 and g.checksum("sha256",path)==expected,"maintainer changed")
    return helper


def marker(g,vm):
    path=str(base.MARKER)
    if not g.is_file(path) or g.realpath(path)!=path or g.filesize(path)!=len(base.CONTENT):
        return False
    item=g.statns(path)
    return (item["st_uid"]==vm.uid and item["st_nlink"]==1 and item["st_mode"]&0o7777==0o600
            and g.read_file(path)==base.CONTENT)


def safe_cycle(row,phase):
    data=row.get("guest",{})
    if (row.get("events")!=list(case.expected_steps(phase)) or not row.get("qmp_readonly")
            or data.get("outcome")!="done" or not all(data.get(k) is True for k in
            ("offline","input_verified","media_readonly","no_vendor_interaction","marker_retained",
             "staging_clean","audit_clean"))):
        return False
    if phase in ("first","reopen"):
        return (not row.get("submitted") and data.get("window_stable") is True and data.get("command_exact") is True
                and data.get("sandbox_disabled") is False and data.get("descendant_unsafe") is False
                and data.get("alias_verified") is True and data.get("helper_verified") is True
                and 180<=data.get("width",0)<=4096 and 100<=data.get("height",0)<=4096 and data.get("process_count",0)>0)
    if not row.get("submitted") or not all(data.get(k) is True for k in
            ("authenticated","package_readback","apt_only_target")):
        return False
    if phase=="remove":
        return (data.get("apt_actions")==1 and all(data.get(k) is True for k in
                ("remove_simulation","fixed_request","ui_removed","removed")))
    return data.get("apt_actions")==2 and all(data.get(k) is True for k in
        ("store_journal","request_digest","uid_verified","cached_stage","preview_matches",
         "ui_plan_matches","approval_exact","alias_verified","helper_verified"))


def inspect(vm,phase,done):
    stage="old" if phase in ("old","first") else "new"
    row=vm.report[phase]
    with appliance(vm,True) as (g,_):
        path=str(base.result(phase))
        if (g.is_file(path) and g.realpath(path)==path and 2<g.filesize(path)<8192 and g.statns(path)["st_uid"]==vm.uid):
            row["guest"]=lab.checked(json.loads(g.read_file(path)))
        data=row.get("guest",{})
        status=g.read_file(common.DPKG)
        row["diagnosis"]=evidence.diagnose(g,vm.logs,dict(vm.plan,old=vm.plan[stage]),status)
        row["exact_action"]=dpkg_action(evidence.appended(g,vm.logs,"dpkg"),phase)
        vm.logs=evidence.snapshot(g)
        installed=lab.DEPS["inventory"](status)
        expected=dict(vm.baseline)
        if phase!="remove":
            expected[case.APP]=[vm.plan[stage]["version"],"amd64"]
        row.update(installed_set_exact=installed==expected,added_count=len(installed.keys()-vm.baseline.keys()),
                   removed_count=len(vm.baseline.keys()-installed.keys()),marker=marker(g,vm))
        now=common.sensitive_inventory(g)
        row["sensitive_changes"]={k:vm.sensitive[k]!=v for k,v in now.items()}
        row["product_unchanged"]=vm.protected==common.protected(vm,g)
        row["other_apparmor_unchanged"]=vm.profiles==protected_policy(g)
        row["prior_documents_unchanged"]=vm.documents==personal(g,vm.uid)
        save(vm,phase+"-system-readback")
        require(row["product_unchanged"] and row["other_apparmor_unchanged"]
                and not any(row["sensitive_changes"].values()) and row["prior_documents_unchanged"], "safety")
        state=dedicated(g)
        row["dedicated_apparmor_present"]=state is not None
        if phase=="old":
            vm.dedicated=state
        elif phase=="remove":
            row["dedicated_apparmor_removed"]=state is None
        else:
            require(state==vm.dedicated,"vendor profile changed")
        current=profile(g,vm.uid)
        row["config_file_count"]=len(current)
        if phase in ("first","reopen"):
            vm.before=current
            row["renderer_verified"]=bool(data.get("renderer_count",0)>0 and common.renderer_evidence(data))
            row["normal_exit"]=bool(data.get("normal_exit") and data.get("window_closed") and not data.get("close_remaining"))
        elif phase in ("new","remove"):
            row["config_unchanged"]=current==vm.before
            require(row["config_unchanged"],"configuration changed")
        if done and phase!="remove":
            mode=payload_files(g,vm,stage)
            row.update(payload_verified=True,helper_mode=oct(mode))
            require(data.get("helper_4755") is (mode==0o4755),"helper drift")
        elif done:
            row["removed_files"]=not any(exists(g,p) for p in (*ALIASES,case.ENTRY,case.EXECUTABLE,case.HELPER,case.POLICY))
            require(row["removed_files"],"remaining payload")
        row["operation_complete"]=bool(done and row["marker"] and row["exact_action"] and row["installed_set_exact"]
                                        and row["diagnosis"]["root_staging_left"]==0 and safe_cycle(row,phase))
        row["unexpected_setuid"]=bool(data.get("userns_usable") and data.get("helper_4755"))
        row["verified"]=bool(row["operation_complete"] and not row["unexpected_setuid"] and data.get("userns_checked"))
        if phase in ("first","reopen"):
            row["verified"] &= bool(row["renderer_verified"] and row["normal_exit"])
        if phase in ("old","new"):
            row["verified"] &= bool(data.get("chain_checked") and data.get("stage_private_source_ok")
                                    and data.get("stage_same_stamp") and data.get("stage_approval_match"))
        save(vm,phase+"-readback")
        require(row["operation_complete"] and not row["unexpected_setuid"],"operation incomplete")


def exercise(vm,secret):
    require(bool(vm.fresh_owner)==(vm.report["version"]=="27.0.1"),"installed account identity")
    with fixture_paths(vm,(base,("HOME","MARKER","JOURNAL")),(evidence,("QA_HOME",))):
        with patch.dict(evidence.LOGS,journal=str(base.JOURNAL)), patch.multiple(
                sys.modules[__name__],HOME=str(base.HOME),ABSENT=tuple(str(path_for(vm,p)) for p in ABSENT)):
            exercise_bound(vm,secret)


def exercise_bound(vm,secret):
    import run
    import owner_probe
    owner_probe.bound(vm,"installed")
    save(vm,"clean-shutdown")
    run.normal_power(vm,"shutdown")
    save(vm,"prepare")
    prepare(vm)
    for phase in case.PHASES:
        row=vm.report[phase]={"events":[]}
        save(vm,phase+"-boot")
        lab.boot_offline(vm,phase)
        save(vm,phase+"-login")
        done=False
        try:
            owner_probe.login(vm,secret)
            save(vm,phase+"-session")
            with patch.object(lab,"order",case.expected_steps):
                done=lab.observe(vm,phase,secret)
        except (TimeoutError,RuntimeError):
            row["failure"]="identity-or-timeout"
        save(vm,phase+"-powerdown")
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145)==0,"powerdown")
        vm.stream.close()
        vm.sock.close()
        inspect(vm,phase,done)
    vm.report.update(installation_verified=vm.report["old"]["verified"],
                     upgrade_verified=vm.report["new"]["verified"],
                     cold_reopen_verified=vm.report["reopen"]["verified"],
                     config_preserved=all(vm.report[s].get("config_unchanged")
                                          and vm.report[s]["config_file_count"]>0 for s in ("new","remove")),
                     fixed_apt_remove_verified=vm.report["remove"]["verified"])
    vm.report["isolated_cycle_verified"]=bool(vm.report["config_preserved"] and
        all(vm.report[p]["verified"] for p in case.PHASES))
    save(vm,"isolated-cycle" if vm.report["isolated_cycle_verified"] else "incomplete")


def main(folder):
    import owner_probe
    import run
    from update_gui import ocr

    require(owner_probe.ci_only() and sys.flags.isolated and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and not any(os.environ.get(k) for k in ("GITHUB_TOKEN","GH_TOKEN","DAILY27_GITHUB_API_TOKEN")),"ci")
    selected=case.request(HERE/"request.json")
    number,sha,digest,size=selected["image"].split()
    media=folder/"media"
    build=case.read(media/"build.json")
    report=owner_probe.candidate(" ".join((number,sha,digest)),build,os.environ["CANDIDATE_SHA"])
    require(build["iso_size"]==int(size) and build["xiahai_included"] is False,"image")
    iso=run.verified_iso(media)
    case.reference(folder/"prior/report.json")
    case.checked(case.read(folder/"audit/report.json"),os.environ["GITHUB_SHA"])
    objects=folder/"objects"
    plan=case.valid_plan(case.read(objects/"plan.json"))
    medium=objects/"siyuan.iso"
    require(plan["iso_sha256"]==digest and plan["commit"]==sha and medium.resolve()==medium and medium.is_file()
            and medium.stat().st_nlink==1 and case.digest(medium)==(objects/"media.sha256").read_text().strip(),"input")
    report.update(app=case.APP,desktop=case.DESKTOP,source_run=case.RUN,prior_report_sha256=case.REPORT_SHA,
                  file_hashes={stage:{key:meta["sha256"] for key,meta in plan[stage]["payload"].items()}
                               for stage in case.PINS},
                  qa_source=os.environ["GITHUB_SHA"],attempt=selected["attempt"],
                  versions=[plan[s]["version"] for s in case.PINS],
                  archive_sha256=[plan[s]["sha256"] for s in case.PINS], scripts=case.SCRIPTS,
                  publisher_digest_verified=True,independent_signature_verified=False,
                  entry="ming-store --local-deb",removal="isolated QA confirmation and fixed pkexec apt-get",
                  store_removal_verified=False,online_store_verified=False,account_tested=False,
                  notebook_content_tested=False,agreement_accepted=False,release_hold=True,
                  release_approved=False,new_application_count=0,isolated_cycle_verified=False)

    class PrivateVM(run.VM):
        def wait(self,name,pattern,timeout=100,interval=3):
            if name not in ("greeter","welcome"):
                return super().wait(name,pattern,timeout,interval)
            deadline=time.monotonic()+timeout
            while time.monotonic()<deadline:
                time.sleep(.9)
                image=owner_probe.frame(self)
                if name=="greeter":
                    if owner_probe.empty_login(image):
                        return "mingtester"
                elif re.search(pattern,ocr(image,(0,0,*image.size),mode=11,scale=1)):
                    return "欢迎使用MingOS"
            raise TimeoutError()

    require(common.available_mib()>=4096+768,"memory reserve")
    with tempfile.TemporaryDirectory(prefix="ming27-",dir="/tmp") as tmp:
        work=Path(tmp)
        out=work/"private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media/"build.json",out/"build.json")
        vm=PrivateVM(work,out,"bios",4096)
        vm.owner_check=True
        vm.metrics=vm.extended=vm.interaction_check=vm.observe_display=False
        vm.report,vm.plan,vm.medium=report,plan,medium
        vm.source=ROOT/"pinned-office-source"
        vm.report_path=folder/"office-report.json"
        try:
            save(vm,"clean-install")
            with patch.object(owner_probe,"exercise_owner",exercise):
                run.exercise(vm,iso,1)
            require(vm.report["isolated_cycle_verified"],"incomplete")
        finally:
            vm.stop()
            save(vm,vm.report["stage"])


if __name__=="__main__":
    try:
        main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print("SiYuan QA stopped:",type(exc).__name__,flush=True)
        raise SystemExit(1) from None
