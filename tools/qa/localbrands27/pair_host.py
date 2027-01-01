"""Read back changes on one fresh disposable disk, never a real owner."""
import configparser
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
TEMPLATE=HERE.parent/"office-guest27"
sys.path[:0]=[str(HERE),str(TEMPLATE)]
import pair_contract as case
import office_host as template
import pair_guest as guest
from office_host import HOME, base, lab, common, evidence, exists, appliance, require
from initial_owner import bind_fixture, path_for

MIME_ROOTS=("/etc/xdg","/usr/share/applications","/usr/local/share/applications",
            "/root/.config","/root/.local/share/applications",HOME+"/.config",HOME+"/.local/share/applications")
ALIASES=("/etc/alternatives/","/var/lib/dpkg/alternatives/")


_checkpoint=lab.save


def save(vm,stage):
    # The shared helper checkpoints before returning a verified cache proof.
    # Keep its index and archive filenames private even on partial failure.
    proof=vm.report.pop("dependency_cache",None)
    try:
        _checkpoint(vm,stage)
    finally:
        if proof is not None:
            vm.report["dependency_cache"]=proof


def state(g,path):
    if not exists(g,path):
        return None
    info=g.lstatns(path)
    record=[info[k] for k in ("st_uid","st_gid","st_mode")]
    if g.is_symlink(path):
        record.append(g.readlink(path))
    elif g.is_file(path):
        require(info["st_size"]<=8*1024**2 and g.realpath(path)==path,"unsafe file")
        record.append(g.checksum("sha256",path))
    return record


def tree(g,root,exclude=()):
    if not exists(g,root):
        return {}
    require(g.realpath(root)==root and g.is_dir(root),"tree")
    paths=[root]+[root+"/"+item.lstrip("/") for item in g.find(root)]
    require(len(paths)<5000,"tree limit")
    return {p:state(g,p) for p in paths if p not in exclude}


def policies(g):
    exceptions=[d+case.APP for d in ALIASES] if case.APP=="wolai" else []
    return {root:tree(g,root,exceptions) for root in (
        "/etc/apparmor.d","/root/.config/autostart","/usr/local/etc/xdg/autostart",
        "/etc/alternatives","/var/lib/dpkg/alternatives")}


def mime(g):
    out={}
    for root in MIME_ROOTS:
        if not g.is_dir(root):
            continue
        require(g.realpath(root)==root,"xdg parent")
        for name in g.ls(root):
            if not name.endswith("mimeapps.list") and name!="defaults.list":
                continue
            path=root+"/"+name
            meta=state(g,path)
            if g.is_symlink(path):
                out[path]=(meta,{})
                continue
            require(g.is_file(path) and g.filesize(path)<=256*1024,"xdg metadata")
            parser=configparser.RawConfigParser(strict=True,delimiters=("=",))
            parser.optionxform=str
            parser.read_string(g.read_file(path).decode())
            out[path]=(meta,{(s,k):v for s in parser.sections() for k,v in parser.items(s)})
    return out


def mime_delta(before,after,app):
    changed={path for path in set(before)|set(after) if before.get(path)!=after.get(path)}
    unsafe=entries=0
    for path in changed:
        old_meta,old=before.get(path,(None,{}))
        new_meta,new=after.get(path,(None,{}))
        if not new_meta or new_meta[2]&0o7022 or (old_meta and old_meta[:3]!=new_meta[:3]):
            unsafe+=1
        diff=[key for key in set(new)|set(old) if new.get(key)!=old.get(key)]
        unsafe+=int(not diff)
        for key in diff:
            entries+=1
            allowed=(app=="115life" and key not in old and key[0] in ("Default Applications","Added Associations")
                     and key[1]=="x-scheme-handler/life115"
                     and new.get(key,"").rstrip(";")=="life115.desktop")
            unsafe+=int(not allowed)
    return dict(changed_lists=len(changed), changed_entries=entries, unrelated_or_modified=unsafe,
                original_restored=not changed)


def profile(g,uid):
    files={}
    for root in (HOME+"/.config",HOME+"/.local/share"):
        if g.is_dir(root):
            require(g.realpath(root)==root,"profile root")
            for name in g.ls(root):
                if name.casefold() in case.NAMES[case.APP]:
                    files.update(template.file_snapshot(g,uid,root+"/"+name,True))
    return files


def reserved():
    return (case.ALIAS,case.ENTRY,case.POLICY,str(Path(case.EXECUTABLE).parent),
            *(root+case.APP for root in ALIASES),"/usr/local/bin/"+case.APP,HOME+"/.local/bin/"+case.APP,
            HOME+"/.local/share/applications/"+case.DESKTOP,"/usr/local/share/applications/"+case.DESKTOP)


def prepare(vm):
    guest.configure()
    lab.DEPS["TARGETS"].update(case.ROOTS)
    with patch.object(base,"PROBE",guest.ENTRY), patch.object(lab,"save",save):
        lab.prepare(vm)
    case.valid_plan(vm.plan)
    # Keep dependency metadata in the private VM plan only.
    if vm.cache:
        proof=vm.report.pop("dependency_cache")
        vm.proof=proof
        vm.report.update(prefetch_only=True,indexes_verified=True,dependency_count=len(proof["archives"]),
                         dependency_sha256=[r["sha256"] for r in proof["archives"]])
    with appliance(vm,False) as (g,_):
        vm.uid=g.statns(HOME)["st_uid"]
        require(1000<=vm.uid<60000 and not profile(g,vm.uid) and not exists(g,str(base.MARKER))
                and not any(exists(g,path) for path in reserved()),"prior app")
        scripts=[TEMPLATE/"office_guest.py",TEMPLATE/"contract.py",HERE.parent/"brands27/vm_guest.py",
                 HERE.parent/"wps27/picker.py",HERE/"pair_guest.py",HERE/"pair_contract.py",
                 HERE/"pins.json",HERE/"guest-pins.json"]
        for script in scripts:
            path=str(base.ROOT/script.name)
            require(not exists(g,path),"fixture exists")
            body=bind_fixture(vm,script.read_bytes()) if script.suffix==".py" else script.read_bytes()
            g.write(path,body)
            g.chmod(0o644,path)
            require(g.read_file(path)==body and g.statns(path)["st_uid"]==0,"fixture readback")
        vm.baseline=lab.DEPS["inventory"](g.read_file(common.DPKG))
        vm.logs=evidence.snapshot(g)
        vm.documents=template.personal(g,vm.uid)
        vm.sensitive=common.sensitive_inventory(g)
        vm.protected=common.protected(vm,g)
        vm.policies=policies(g)
        vm.mime=mime(g)
        vm.report.update(pristine=True,baseline_packages=len(vm.baseline),
                         baseline_fingerprint=lab.DEPS["fingerprint"](vm.baseline))


def exact_actions(raw,phase,plan):
    if raw is None:
        return False
    found=[]
    for line in raw.splitlines():
        fields=line.decode("ascii","strict").split()
        if len(fields)>=3 and fields[2] in ("install","upgrade","remove","purge","disappear"):
            found.append(tuple(fields[2:]))
    pkg=plan["package"]+":amd64"
    old,new=plan["old"]["version"],plan["new"]["version"]
    expected={"old":[("install",pkg,"<none>",old)],"new":[("upgrade",pkg,old,new)],
              "remove":[("remove",pkg,new,"<none>")]}.get(phase,[])
    if phase=="old":
        expected.extend(("install",r["package"]+":"+r["architecture"],"<none>",r["version"])
                        for r in plan.get("dependencies",[]))
    return sorted(found)==sorted(expected)


def payload(g,vm,stage,row):
    for role,item in vm.plan[stage]["payload"].items():
        path=item["path"]
        for parent in Path(path).parents:
            name=str(parent)
            info=g.lstatns(name)
            require(g.realpath(name)==name and stat.S_ISDIR(info["st_mode"])
                    and info["st_uid"]==info["st_gid"]==0 and not info["st_mode"]&0o7022,"unsafe parent")
        require(g.is_file(path) and g.realpath(path)==path,"unsafe file")
        info=g.statns(path)
        mode=stat.S_IMODE(info["st_mode"])
        same=g.checksum("sha256",path)==item["sha256"]
        if role=="helper":
            row.update(helper_archive_mode=item["mode"],helper_mode=oct(mode),helper_hash_matches=same)
        require(info["st_uid"]==info["st_gid"]==0 and info["st_nlink"]==1 and info["st_size"]==item["bytes"]
                and same and (mode in (0o755,0o4755) if role=="helper" else mode==int(item["mode"],8)),"payload")
    for name,expected in case.STATIC[case.APP]["scripts"].items():
        path="/var/lib/dpkg/info/"+case.APP+"."+name
        require(g.is_file(path) and g.realpath(path)==path and g.statns(path)["st_uid"]==0
                and not g.statns(path)["st_mode"]&0o022 and g.checksum("sha256",path)==expected,"control")
    if case.APP=="wolai":
        alt,db=[p+case.APP for p in ALIASES]
        link=g.readlink(case.ALIAS)
        row.update(alias_direct=link==case.EXECUTABLE,alternative_present=exists(g,alt),
                   alternative_database=exists(g,db))
        require(g.is_symlink(case.ALIAS) and g.lstatns(case.ALIAS)["st_uid"]==0
                and g.realpath(case.ALIAS)==case.EXECUTABLE and link in (case.EXECUTABLE,alt),"alias")
        if link==alt or exists(g,alt) or exists(g,db):
            require(g.is_symlink(alt) and g.lstatns(alt)["st_uid"]==0 and g.readlink(alt)==case.EXECUTABLE
                    and g.is_file(db) and g.realpath(db)==db and g.statns(db)["st_uid"]==0
                    and not g.statns(db)["st_mode"]&0o022 and g.filesize(db)<8192
                    and case.EXECUTABLE.encode() in g.read_file(db).splitlines(),"alternative")
    else:
        path=case.ALIAS
        require(row["alias_present"] and not any(row[k] for k in ("shadow_home","shadow_local","helper_present")),
                "shadow")
        for parent in Path(path).parents:
            info=g.lstatns(str(parent))
            require(g.realpath(str(parent))==str(parent) and stat.S_ISDIR(info["st_mode"])
                    and info["st_uid"]==info["st_gid"]==0 and not info["st_mode"]&0o7022,"unsafe alias parent")
        info=g.lstatns(path)
        row["alias_root_symlink"]=(stat.S_ISLNK(info["st_mode"]) and info["st_uid"]==info["st_gid"]==0
                                   and info["st_nlink"]==1 and stat.S_IMODE(info["st_mode"])==0o777)
        require(row["alias_root_symlink"],"alias metadata")
        row["alias_direct"]=g.readlink(path)==case.LIFE_TARGETS[vm.plan["archive_aliases"][stage]]
        require(row["alias_direct"] and g.realpath(path)==case.EXECUTABLE,"alias target")
        owned="/var/lib/dpkg/info/115life.list"
        require(g.is_file(owned) and g.realpath(owned)==owned and g.statns(owned)["st_uid"]==0
                and not g.statns(owned)["st_mode"]&0o022 and g.filesize(owned)<4*1024**2,"ownership list")
        files=g.read_file(owned).splitlines()
        row["alias_ownership"]=all(files.count(p.encode())==1 for p in (path,case.EXECUTABLE))
        row["alias_digest"]=g.checksum("sha256",path)==vm.plan[stage]["payload"]["program"]["sha256"]
        require(row["alias_ownership"] and row["alias_digest"],"alias identity")
    row["payload_verified"]=True


def safe_cycle(row,phase,plan):
    data=row.get("guest",{})
    def flags(*keys):
        return all(data.get(k) is True for k in keys)
    if (type(data.get("userns_usable")) is not bool or row["events"]!=case.expected_steps(phase) or not row.get("qmp_readonly") or data.get("outcome")!="done"
            or not flags("offline","input_verified","media_readonly","no_vendor_interaction","marker_retained",
                         "staging_clean","audit_clean","no_capture_device","userns_checked")):
        return False
    if phase!="remove":
        if plan["app"]=="wolai":
            if not flags("helper_checked","alias_checked","helper_verified","alias_verified"):
                return False
            if data.get("helper_4755") is not (row.get("helper_mode")=="0o4755"):
                return False
        elif not (flags("no_unplanned_helper","alias_verified","alias_exact_target","alias_same_file",
                        "alias_root_symlink","alias_from_package","alias_secure_parents")
                  and all(row.get(k) is True for k in ("alias_root_symlink","alias_ownership","alias_digest","alias_direct"))):
            return False
    if phase in ("first","reopen"):
        return (not row.get("submitted") and flags("window_stable","command_exact","entry_verified")
                and data.get("sandbox_disabled") is data.get("descendant_unsafe") is False
                and 180<=data.get("width",0)<=4096 and 100<=data.get("height",0)<=4096 and data.get("process_count",0)>0)
    if not row.get("submitted") or not flags("authenticated","package_readback"):
        return False
    if phase=="remove":
        return data.get("apt_actions")==1 and flags("apt_only_target","remove_simulation","fixed_request","ui_removed","removed")
    count=len(plan.get("dependencies",[])) if phase=="old" else 0
    return (data.get("apt_actions")==2*(1+count) and
            ((flags("cache_verified","dependency_plan_exact") and data.get("cache_count")==count) if count
             else flags("apt_only_target")) and
            flags("store_journal","request_digest","uid_verified","preview_matches","ui_plan_matches","approval_exact",
                  "chain_checked","stage_private_source_ok","stage_same_stamp","stage_approval_match"))


def shadow_diagnostic_scope(vm, build, phase, done, row):
    # The supplemental check applies only after the original, exact first-launch
    # events on integration 17. It cannot authorize another guest action.
    run,commit,digest,size=case.DIAGNOSTIC_IMAGE.split()
    data=row.get("guest",{})
    return (case.APP=="115life" and phase=="first" and done is True
            and vm.report.get("iso_run")==run and vm.report.get("network")=="none"
            and vm.report.get("memory_mib")==4096 and vm.report.get("disk_gib")==48
            and build.get("source_commit")==vm.plan.get("commit")==commit
            and build.get("iso_sha256")==vm.plan.get("iso_sha256")==digest
            and build.get("iso_size")==int(size) and vm.proc.poll()==0
            and vm.report.get("pristine") is True and vm.report.get("old",{}).get("verified") is True
            and data.get("outcome")=="done" and row.get("events")==case.expected_steps("first")
            and row.get("qmp_readonly") is True and not row.get("submitted")
            and all(data.get(k) is True for k in ("offline","input_verified","media_readonly",
                "no_vendor_interaction","no_capture_device","entry_verified","command_exact","window_stable",
                "alias_verified","no_unplanned_helper"))
            and all(row.get(k) is True for k in ("installed_set_exact","exact_action","marker",
                "product_unchanged","prior_documents_unchanged","extra_policies_unchanged"))
            and all(v is False for v in row["sensitive_changes"].values())
            and data.get("descendant_unsafe") is data.get("sandbox_disabled") is False
            and data.get("shadow_home") is data.get("shadow_local") is data.get("helper_present") is False
            and row["shadow_home"]==1 and row["shadow_local"]==row["helper_present"]==0)


def shadow_compare(g, uid):
    """Only checksum the one fixed desktop entry in the disconnected appliance.

    No file contents or home-side digest appear in the report. Matching a SHA256
    and length is evidence of identical bytes, not a literal byte-by-byte read.
    The existing desktop-shadow refusal remains independent of this result.
    """
    result=dict(status="unknown", method="sha256-and-length", shadow_refused=True)
    known=case.STATIC["115life-previous"]["files"]
    shadow=HOME+"/.local/share/applications/life115.desktop"
    for path,meta in (("/usr/share/applications/life115.desktop",known["desktop"]),
                      ("/opt/115life/Life115",known["program"])):
        for parent in reversed(Path(path).parents):
            info=g.lstatns(str(parent))
            if not (stat.S_ISDIR(info["st_mode"]) and info["st_uid"]==info["st_gid"]==0
                    and not info["st_mode"]&0o7022 and g.realpath(str(parent))==str(parent)):
                return result
        info=g.lstatns(path)
        if not (stat.S_ISREG(info["st_mode"]) and info["st_uid"]==info["st_gid"]==0
                and info["st_nlink"]==1 and stat.S_IMODE(info["st_mode"])==int(meta["mode"],8)
                and info["st_size"]==meta["bytes"] and g.realpath(path)==path
                and g.checksum("sha256",path)==meta["sha256"]):
            return result
    result["system_payload_verified"]=True
    home_group=None
    if not 1000<=uid<60000:
        return result
    for parent in reversed(Path(shadow).parents):
        name=str(parent)
        info=g.lstatns(name)
        owner=uid if name==HOME or name.startswith(HOME+"/") else 0
        if name==HOME:
            home_group=info["st_gid"]
            if not 1000<=home_group<60000:
                return result
        if not (stat.S_ISDIR(info["st_mode"]) and info["st_uid"]==owner
                and info["st_gid"]==(home_group if owner==uid else 0)
                and not info["st_mode"]&0o7022 and g.realpath(name)==name):
            return result
    result["parents_verified"]=True
    info=g.lstatns(shadow)
    result.update(regular_file=stat.S_ISREG(info["st_mode"]), owner_matches=info["st_uid"]==uid,
                  group_matches=info["st_gid"]==home_group, single_link=info["st_nlink"]==1,
                  safe_mode=not info["st_mode"]&0o7022, owner_readable=bool(info["st_mode"]&stat.S_IRUSR))
    if not all(result[k] for k in ("regular_file","owner_matches","group_matches","single_link","safe_mode","owner_readable")):
        return result
    if g.realpath(shadow)!=shadow:
        return result
    result["same_length"]=info["st_size"]==known["desktop"]["bytes"]
    if not result["same_length"]:
        result["status"]="different"
        return result
    result["same_sha256"]=g.checksum("sha256",shadow)==known["desktop"]["sha256"]
    result["status"]="match" if result["same_sha256"] else "different"
    return result


def inspect(vm,phase,done):
    stage="old" if phase in ("old","first") else "new"
    row=vm.report[phase]
    with appliance(vm,True) as (g,build):
        path=str(base.result(phase))
        if g.is_file(path) and g.realpath(path)==path and 2<g.filesize(path)<8192 and g.statns(path)["st_uid"]==vm.uid:
            row["guest"]=lab.checked(json.loads(g.read_file(path)))
        data=row.get("guest",{})
        status=g.read_file(common.DPKG)
        row["diagnosis"]=evidence.diagnose(g,vm.logs,dict(vm.plan,old=vm.plan[stage]),status)
        row["exact_action"]=exact_actions(evidence.appended(g,vm.logs,"dpkg"),phase,vm.plan)
        vm.logs=evidence.snapshot(g)
        installed=lab.DEPS["inventory"](status)
        expected=dict(vm.baseline)
        if vm.cache:
            lab.verify_indexes(g,vm.proof)
            expected.update({r["package"]:[r["version"],r["architecture"]] for r in vm.plan["dependencies"]})
        if phase!="remove":
            expected[case.APP]=[vm.plan[stage]["version"],"amd64"]
        row.update(installed_set_exact=installed==expected, added_count=len(installed.keys()-vm.baseline.keys()),
                   removed_count=len(vm.baseline.keys()-installed.keys()), marker=template.marker(g,vm))
        row["sensitive_changes"]={k:vm.sensitive[k]!=v for k,v in common.sensitive_inventory(g).items()}
        row["product_unchanged"]=vm.protected==common.protected(vm,g)
        row["prior_documents_unchanged"]=vm.documents==template.personal(g,vm.uid)
        row["extra_policies_unchanged"]=vm.policies==policies(g)
        row["mime"]=mime_delta(vm.mime,mime(g),case.APP)
        if case.APP=="115life":
            row.update(alias_present=exists(g,case.ALIAS),helper_present=exists(g,case.HELPER),
                       shadow_home=exists(g,HOME+"/.local/share/applications/"+case.DESKTOP),
                       shadow_local=exists(g,"/usr/local/share/applications/"+case.DESKTOP))
            if shadow_diagnostic_scope(vm,build,phase,done,row):
                try:
                    if lab.records(vm,phase)==row["events"]:
                        row["shadow_diagnostic"]=shadow_compare(g,vm.uid)
                except RuntimeError:
                    row["shadow_diagnostic"]=dict(status="unknown", method="sha256-and-length", shadow_refused=True)
        if phase=="remove":
            row.update(removed_files=not any(exists(g,p) for p in reserved()),
                       alias_left=exists(g,case.ALIAS),helper_left=exists(g,case.HELPER),
                       alternative_left=exists(g,ALIASES[0]+case.APP),alternative_database_left=exists(g,ALIASES[1]+case.APP))
        save(vm,phase+"-system-readback")
        require(row["product_unchanged"] and row["extra_policies_unchanged"] and row["prior_documents_unchanged"]
                and not any(row["sensitive_changes"].values()) and not row["mime"]["unrelated_or_modified"],"safety")
        current=profile(g,vm.uid)
        row["config_file_count"]=len(current)
        if phase in ("first","reopen"):
            vm.before=current
            row["renderer_verified"]=bool(common.renderer_evidence(data) and
                data.get("renderer_count" if case.APP=="wolai" else "webkit_count",0)>0)
            row["normal_exit"]=bool(data.get("normal_exit") and data.get("window_closed") and not data.get("close_remaining"))
        elif phase in ("new","remove"):
            row["config_unchanged"]=current==vm.before
            require(row["config_unchanged"],"configuration changed")
        if phase!="remove" and row["installed_set_exact"]:
            payload(g,vm,stage,row)
        row["operation_complete"]=bool(done and row["marker"] and row["exact_action"] and row["installed_set_exact"]
                                        and row["diagnosis"]["root_staging_left"]==0 and safe_cycle(row,phase,vm.plan))
        row["unexpected_setuid"]=bool(data.get("userns_usable") is not False and row.get("helper_mode")=="0o4755")
        row["verified"]=bool(row["operation_complete"] and not row["unexpected_setuid"])
        if phase in ("first","reopen"):
            row["verified"] &= bool(row["renderer_verified"] and row["normal_exit"])
        if phase=="remove":
            row["verified"] &= bool(row["removed_files"] and row["mime"]["original_restored"])
        save(vm,phase+"-readback")
        require(row["operation_complete"] and not row["unexpected_setuid"],"operation incomplete")
        if phase=="first" and [vm.plan["commit"],vm.plan["iso_sha256"]]==case.DIAGNOSTIC_IMAGE.split()[1:3]:
            # The supplemental candidate has no authority for further upgrade,
            # reopen or removal events, even if this first phase did not refuse.
            save(vm,"first-diagnostic-ended")
            require(False,"diagnostic-only scope")


def exercise(vm,secret):
    # Reuse the authenticated login, bounded phases, QMP, shutdown and
    # aggregate evidence gates. No changes to the installer or its policies.
    with patch.multiple(sys.modules[__name__],HOME=str(path_for(vm,HOME)),
                        MIME_ROOTS=tuple(str(path_for(vm,p)) for p in MIME_ROOTS)), patch.multiple(
                        template,case=case,prepare=prepare,inspect=inspect):
        template.exercise(vm,secret)
        vm.report["passed"]=vm.report["isolated_cycle_verified"]


def main(folder,app):
    import owner_probe
    import run
    from update_gui import ocr

    # The runner's sysfs mount still describes its original network namespace.
    # ci_only verifies the invoking process namespace inode, rtnetlink device
    # set and kernel routes. Keep the no-NIC check inside each actual guest.
    require(owner_probe.ci_only() and sys.flags.isolated and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and not any(os.environ.get(k) for k in ("GITHUB_TOKEN","GH_TOKEN","DAILY27_GITHUB_API_TOKEN")), "ci")
    selected=case.request(HERE/"guest-request")
    require(app in selected["apps"],"scope")
    number,sha,digest,size=selected["image"].split()
    media=folder/"media"
    build=case.read(media/"build.json")
    report=owner_probe.candidate(" ".join((number,sha,digest)),build,os.environ["CANDIDATE_SHA"])
    require(build["iso_size"]==int(size) and build["xiahai_included"] is False,"image")
    iso=run.verified_iso(media)
    for stage,suffix in case.SUFFIX.items():
        case.check_static(app+suffix,folder/stage/"static.json")
    guest.bind(app)
    plan=case.plan(app, selected["image"])
    if app=="115life":
        plan["archive_aliases"]=case.life_aliases(case.read(folder/"archive-aliases.json"))
        report["archive_aliases"]=plan["archive_aliases"]
    objects=folder/"objects"
    medium=objects/"pair.iso"
    require(medium.resolve()==medium and medium.is_file() and medium.stat().st_nlink==1
            and case.digest(medium)==(objects/"media.sha256").read_text().strip(),"media")
    report.update(app=app,source_run=case.RUN,
                  static_sha256=[case.STATIC[app+k]["static_sha256"] for k in case.SUFFIX.values()],
                  file_hashes={stage:{k:m["sha256"] for k,m in plan[stage]["payload"].items()} for stage in case.SUFFIX},
                  qa_source=os.environ["GITHUB_SHA"],attempt=selected["attempt"],
                  versions=[plan[s]["version"] for s in case.SUFFIX],
                  archive_sha256=[plan[s]["sha256"] for s in case.SUFFIX],scripts=case.STATIC[app]["scripts"],
                  publisher_digest_verified=False,independent_signature_verified=False,entry="local-deb",
                  removal="fixed-apt-remove",store_removal_verified=False,online_store_verified=False,
                  account_tested=False,vendor_functionality_verified=False,agreement_accepted=False,
                  release_hold=True,release_approved=False,new_application_count=0,isolated_cycle_verified=False)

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
        vm.source=ROOT/"pinned-pair-source"
        vm.cache=folder/"deps" if app in case.ROOTS else None
        vm.report_path=folder/"pair-report.json"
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
        main(Path(sys.argv[1]).resolve(),sys.argv[2])
    except Exception as exc:
        trace = exc.__traceback__
        line = 0
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                line = trace.tb_lineno
            trace = trace.tb_next
        print("Pair QA stopped:", type(exc).__name__, "host line", line, flush=True)
        raise SystemExit(1) from None
