"""Case adapters around the existing daily upgrade KVM transport and GTK witnesses."""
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
DAILY=HERE.parent/"daily-upgrade27"
BRANDS=HERE.parent/"brands27"
ROOT=HERE.parents[2]
sys.path[:0]=[str(HERE),str(DAILY),str(BRANDS),str(ROOT/"tools/vm27")]
import runner as lab
import guest_tx as guest
import desktop_quit
import tx
from update_fixture import appliance,require

base=lab.base
common=lab.branded
evidence=lab.evidence
DEPS=lab.lab.DEPS
save=lab.save


def parent_paths(plan):
    result=set()
    for key in ("desktop","program"):
        result.update(map(str,Path(plan["new"]["payload"][key]["path"]).parents))
    return sorted(result)


def parents(g,plan):
    for path in parent_paths(plan):
        info=g.lstatns(path)
        if not (g.realpath(path)==path and stat.S_ISDIR(info["st_mode"]) and not info["st_mode"]&0o7022
                and info["st_uid"]==info["st_gid"]==0):
            return False
    return True


def profile(g,vm):
    # Track a bounded sample of app-specific user configuration and local
    # app state, including Tauri's reverse-domain directory names.
    result={}
    app=re.sub("[^a-z0-9]","",vm.plan["app"])
    for sub in (".config",".local/share",".local/state"):
        root=lab.UID_HOME+"/"+sub
        if not g.is_dir(root):
            continue
        require(g.realpath(root)==root,"profile root")
        for name in g.ls(root):
            if app not in re.sub("[^a-z0-9]","",name.lower()):
                continue
            directory=root+"/"+name
            if not g.is_dir(directory):
                continue
            require(g.realpath(directory)==directory,"profile parent")
            entries=g.find(directory)
            require(len(entries)<5000,"profile size")
            for rel in sorted(entries):
                if any(v in rel.casefold() for v in ("log","cache","cookie","credential","token","secret",
                        "password","vault","session","lock","history","crash","-wal","-shm")):
                    continue
                file=directory+"/"+rel.lstrip("/")
                if not g.is_file(file) or g.realpath(file)!=file:
                    continue
                info=g.statns(file)
                if not 0<info["st_size"]<=2*1024**2:
                    continue
                require(info["st_uid"]==vm.user_id and info["st_nlink"]==1,"private file")
                result[file]=(info["st_uid"],info["st_gid"],info["st_mode"],info["st_size"],g.checksum("sha256",file))
                if len(result)==64:
                    return result
    return result


def shell_identity(vm,g):
    for path,digest in desktop_quit.SHELL.items():
        src=vm.source/"desktop/shell"
        src=src/"ming-shell" if path=="/usr/bin/ming-shell" else src/"ming_shell"/Path(path).name
        require(src.is_file() and src.resolve()==src and tx.digest(src)==digest
                and g.is_file(path) and g.realpath(path)==path and g.statns(path)["st_uid"]==0
                and not g.statns(path)["st_mode"]&0o022 and g.checksum("sha256",path)==digest,"shell identity")
    return True


def prepare(vm):
    guest.configure(vm.plan["mode"],vm.plan.get(tx.GTK_QUIT,False))
    app=vm.plan["app"]
    with appliance(vm,True) as (g,_):
        vm.initial=DEPS["inventory"](g.read_file(common.DPKG))
        if vm.plan["commit"] != tx.IMAGE08.split()[1]:
            for module in ("catalog27", "web_launch27"):
                path = "/usr/lib/ming-os/ming_shell/" + module + ".py"
                code = vm.source / "desktop/shell/ming_shell" / (module + ".py")
                require(g.is_file(path) and g.realpath(path)==path and g.statns(path)["st_uid"]==0
                        and not g.statns(path)["st_mode"]&0o022 and g.read_file(path)==code.read_bytes(),
                        "installed launch policy mismatch")
            vm.report["installed_launch_policy"]=True
        roots=tx.roots(app,vm.plan["mode"],vm.initial)
        vm.report["dependency_roots_missing"]=list(roots)
        require(parents(g,vm.plan),"unsafe ancestors")
        for key in ("desktop","program"):
            entry=vm.plan["new"]["payload"][key]
            require(not g.exists(entry["path"]) and not g.is_symlink(entry["path"]),"prior entry")
        require(vm.plan["package"] not in vm.initial,"preinstalled")
        if not roots:
            prior=tx.read(vm.cache/"already-present.json")
            require(prior==dict(app=app,baseline=DEPS["fingerprint"](vm.initial),iso=vm.report["iso_sha256"]),"wrong cache")
            vm.cache=None
    with patch.dict(DEPS["TARGETS"],{app:roots}):
        lab.lab.prepare(vm)
    if vm.plan.get(tx.EXPERIMENT):
        tx.context_dependency(vm.plan)
    with appliance(vm,False) as (g,_):
        require(vm.report["catalog_present"] and not g.exists("/etc/apt/sources.list.d/ming-qa-update.list"),"catalog")
        approved=[v for v in json.loads(g.read_file(base.CATALOG))["applications"] if base.reviewed_removal_entry(v,vm.plan)]
        require(len(approved)==1 and approved[0]["download_url"]==vm.plan["url"]
                and approved[0]["download_size"]==vm.plan["new"]["size"]
                and approved[0]["name"]==tx.PINS[app]["name"],"publisher")
        scripts=[HERE/"tx.py",HERE/"pins.json",HERE/"guest_tx.py",DAILY/"daily_guest.py",BRANDS/"vm_guest.py"]
        if vm.plan.get(tx.GTK_QUIT):
            vm.report["shell_verified"]=shell_identity(vm,g)
            scripts.append(HERE/"desktop_quit.py")
            for name,digest in desktop_quit.TOOLS.items():
                require(tx.digest(BRANDS/name)==digest,"tray tooling")
                scripts.append(BRANDS/name)
        if hasattr(guest.local,"picker"):
            scripts.append(BRANDS.parent/"wps27/picker.py")
        for src in scripts:
            dest=str(base.ROOT/src.name)
            require(not g.exists(dest) and not g.is_symlink(dest),"fixture collision")
            g.write(dest,src.read_bytes())
            g.chmod(0o644,dest)
            require(g.read_file(dest)==src.read_bytes() and g.statns(dest)["st_uid"]==0,"fixture hash")
        prior=g.read_file("/etc/hosts")
        require(g.realpath("/etc/hosts")=="/etc/hosts" and not any(h.encode() in prior for h in tx.HOSTS),"hosts")
        g.write("/etc/hosts",prior+("\n"+lab.nic(vm.addresses,vm.permit)[1]).encode())
        vm.protected=common.protected(vm,g)
        vm.sensitive=common.sensitive_inventory(g)
        vm.logs=evidence.snapshot(g)
        vm.snapshot=common.changes(g)
        vm.user_id=g.statns(lab.UID_HOME)["st_uid"]
        require(1000<=vm.user_id<60000 and not g.exists(str(base.MARKER)) and not g.is_symlink(str(base.MARKER))
                and not profile(g,vm),"not pristine")
        vm.before={}
        vm.report.update(ancestors_verified_before=True,initial_set_sha256=DEPS["fingerprint"](vm.initial))


def expectations(initial,plan,phase):
    mode=plan["mode"]
    first=(mode=="fresh" and phase=="new") or phase=="old"
    installed=dict(initial)
    actions=[]
    if phase!="cancel" or mode=="upgrade":
        for row in plan.get("dependencies",[]):
            name=row["package"]
            require(name not in installed and name!=plan["package"],"nonadditive")
            installed[name]=[row["version"],row["architecture"]]
            if first:
                actions.append(("install",name,"<none>",row["version"]))
    name=plan["package"]
    old=plan["old"]["version"]
    new=plan["new"]["version"]
    if phase=="old":
        actions.append(("install",name,"<none>",old))
    elif phase=="new":
        actions.append(("install",name,"<none>",new) if first else ("upgrade",name,old,new))
    elif phase=="remove":
        actions.append(("remove",name,new,"<none>"))
    if phase!="remove" and (mode=="upgrade" or phase!="cancel"):
        installed[name]=[old if phase in ("old","cancel") else new,"amd64"]
    return installed,sorted(actions)


def actions_exact(lines,actions):
    if lines is None:
        return False
    actual=[]
    for line in lines.splitlines():
        parts=line.decode("ascii","ignore").split()
        if len(parts)>=3 and parts[2] in ("install","upgrade","remove","purge","disappear"):
            if len(parts)!=6:
                return False
            name,_,arch=parts[3].partition(":")
            if arch not in ("amd64","all",""):
                return False
            actual.append((parts[2],name,parts[4],parts[5]))
    return sorted(actual)==actions


def provider_log(events,plan,uid,final):
    # Same authorized states, with different action names on a clean install.
    action=tx.ACTION[plan["mode"]]
    if any(item.get("action") not in (action,"remove") for item in events):
        return False
    normalized=[dict(item,action="update") if item["action"]==action else item for item in events]
    return lab.journal(normalized,plan["app"],uid,final)


def require_flags(data,*keys):
    return all(data.get(k) is True for k in keys)


def core_checks(phase,row,plan):
    data=row.get("guest",{})
    fresh=plan["mode"]=="fresh"
    if (not plan.get(tx.GTK_QUIT) or phase not in ("old","reopen")) and any(
            key.startswith("tray_") for key in data):
        return False
    if phase=="reopen" and plan.get(tx.EXPERIMENT) is True:
        if not (fresh and require_flags(data,tx.EXPERIMENT,"context_checked","context_local","runtime_matched")):
            return False
    elif any(k in data for k in (tx.EXPERIMENT,"context_checked","context_local","runtime_matched")):
        return False
    if row["events"]!=list(tx.steps(plan["mode"])[phase]) or data.get("outcome")!="done":
        return False
    if not (require_flags(row,"readonly_input","marker","exact_packages","ancestors_verified","policy_unchanged",
                          "files_verified","dpkg_verified","signed_indexes_unchanged","no_unexpected_profile_change")
            and require_flags(data,"input_verified","media_readonly","exact_provider","audit_clean","marker_retained",
                              "staging_clean","ancestors_verified","no_capture_device") and (not fresh or data.get("fresh_without_deb") is True)):
        return False
    deps=len(plan.get("dependencies",[]))
    if phase=="cancel":
        return (row["network"]=="none" and not row.get("submitted") and row.get("no_write") is True
                and require_flags(data,"cancelled","declined_no_write","vendor_notice","localized_card","offline"))
    if phase in ("old","reopen"):
        try:
            base.entry_checks(data,plan["app"])
        except (KeyError,RuntimeError):
            return False
        if not (row["network"]=="none" and require_flags(data,"window_stable","entry_verified","offline")
                and data.get("sandbox_disabled") is False and 180<=data.get("width",0)<=4096
                and 100<=data.get("height",0)<=4096 and 0<data.get("process_count",0)<512):
            return False
        if phase=="reopen":
            return not row.get("submitted") and data.get("cold_reopen") is True and row.get("root_journal") is True
        if not (data.get("apt_actions")==2*(1+deps) and data.get("apt_only_target") is (not deps)
                and require_flags(data,"preview_matches","approval_exact","ui_plan_matches","state_matches","request_digest",
                                  "uid_verified","aliases_verified")):
            return False
    if not (row.get("submitted") and require_flags(data,"authenticated","package_readback","store_journal")):
        return False
    if deps and (phase=="old" or fresh and phase=="new"):
        if not (data.get("cache_verified") is True and data.get("cache_count")==data.get("cache_resolved")==deps):
            return False
        if phase=="old" and not data.get("dependency_plan_exact"):
            return False
        if fresh and not require_flags(data,"cost_exact","cached_consent","aliases_verified"):
            return False
    if phase=="old":
        return True
    if not row.get("root_journal") or not data.get("request_bound"):
        return False
    if phase=="remove":
        return (row["network"]=="none" and require_flags(data,"removed","catalog_hit","apt_only_target","offline")
                and data.get("apt_actions")==1)
    counts=row.get("transfers",{})
    return (phase=="new" and row["network"]=="restricted" and row.get("enabled_after_claim") is True
            and row.get("link_down") is True and all(counts.get(h,{}).get("received",0)>0 for h in tx.HOSTS)
            and require_flags(data,"localized_card","vendor_notice","disconnected","no_app_while_downloading","rx_covers_object")
            and data.get("guest_rx_mib",-1)>=plan["new"]["size"]//1024**2
            and data.get("install_clicked") is fresh and data.get("update_clicked") is (not fresh)
            and data.get("version_changed") is (not fresh) and (fresh or data.get("updates_page") is True))


def inspect(vm,phase,done):
    row,plan=vm.report[phase],vm.plan
    version="old" if phase in ("old","cancel") else "new"
    with appliance(vm,True) as (g,_):
        path=str(base.result(phase))
        if g.is_file(path) and g.realpath(path)==path and g.statns(path)["st_uid"]==vm.user_id and 2<g.filesize(path)<8192:
            row["guest"]=lab.lab.checked(json.loads(g.read_file(path)))
        raw=g.read_file(common.DPKG)
        installed=DEPS["inventory"](raw)
        expected,actions=expectations(vm.initial,plan,phase)
        row.update(exact_packages=installed==expected, installed_set_sha256=DEPS["fingerprint"](installed),
                   added=len(installed.keys()-vm.initial.keys()),removed=len(vm.initial.keys()-installed.keys()))
        row["diagnosis"]=evidence.diagnose(g,vm.logs,dict(plan,old=plan[version]),raw)
        row["dpkg_verified"]=actions_exact(evidence.appended(g,vm.logs,"dpkg"),actions)
        vm.logs=evidence.snapshot(g)
        row["ancestors_verified"]=parents(g,plan)
        row["signed_indexes_unchanged"]=False
        if vm.cache:
            lab.lab.verify_indexes(g,vm.report["dependency_cache"])
        row["signed_indexes_unchanged"]=True
        state=common.sensitive_inventory(g)
        row["changed"]={k:state[k]!=value for k,value in vm.sensitive.items()}
        row["policy_unchanged"]=not any(row["changed"].values()) and common.protected(vm,g)==vm.protected
        if plan.get(tx.GTK_QUIT):
            row["shell_verified"]=shell_identity(vm,g)
        marker=str(base.MARKER)
        row["marker"]=(g.is_file(marker) and g.realpath(marker)==marker and g.statns(marker)["st_uid"]==vm.user_id
                       and g.statns(marker)["st_mode"]&0o7777==0o600 and g.statns(marker)["st_nlink"]==1
                       and g.filesize(marker)==len(base.CONTENT) and g.read_file(marker)==base.CONTENT)
        snapshot=common.changes(g)
        row["no_write"]=snapshot==vm.snapshot
        vm.snapshot=snapshot
        current=profile(g,vm)
        row["profile_files"]=len(current)
        row["no_unexpected_profile_change"]=phase in ("old","reopen") or current==vm.before
        if phase in ("old","reopen"):
            vm.before=current
        else:
            row["profile_verified"]=bool(current) and current==vm.before
        row["files_verified"]=row["diagnosis"]["root_staging_left"]==0
        for key in ("desktop","program"):
            item=row["diagnosis"][key]
            path=plan[version]["payload"][key]["path"]
            if plan["package"] not in expected:
                ok=not item["present"] and not g.is_symlink(path)
            else:
                ok=all(item.get(k) is True for k in ("present","canonical","owned_by_root","mode_safe","digest_matches"))
                ok &= key=="desktop" or item["executable"]
            row["files_verified"] &= ok
        if phase in ("new","reopen","remove"):
            log="/var/log/ming-store-transactions.jsonl"
            if g.is_file(log) and g.realpath(log)==log and g.statns(log)["st_uid"]==0 and g.filesize(log)<1024**2:
                rows=[json.loads(line) for line in g.read_file(log).splitlines() if line]
                row["root_journal"]=provider_log(rows,plan,vm.user_id,phase=="remove")
        data=row.get("guest",{})
        if phase in ("old","reopen"):
            row["renderer_verified"]=bool(data.get("renderer_restricted") and data.get("renderer_count",0)>0
                and data["renderer_count"]==data.get("no_new_privs")==data.get("filtered"))
            row["normal_exit"]=data.get("residual_processes")==0 and bool(data.get("exited_after_close") or
                                                                        data.get("closed_after_grace"))
        if phase in ("old","reopen") and vm.report.get("installed_launch_policy") and done:
            require(row["guest"].get("installed_store_launch") is True, "missing installed launch evidence")
        row["operation_verified"]=bool(done and core_checks(phase,row,plan))
        if plan.get(tx.GTK_QUIT) and phase in ("old","reopen"):
            row["tray_action_taken"]=data.get("tray_quit") is True
            row["tray_exit_verified"]=bool(row["operation_verified"] and not row["normal_exit"]
                                            and row["renderer_verified"] and desktop_quit.evidence(data))
        save(vm,phase+"-readback")
        require(row["operation_verified"],"incomplete evidence")


def exercise(vm,secret):
    import run
    import owner_probe
    lab.bound(vm,"installed")
    save(vm,"clean-shutdown")
    run.normal_power(vm,"shutdown")
    vm.addresses=lab.endpoints()
    save(vm,"prepare")
    prepare(vm)
    for phase in guest.STEPS:
        row=vm.report[phase]=dict(events=[])
        save(vm,phase+"-boot")
        lab.boot(vm,phase)
        done=False
        try:
            save(vm,phase+"-login")
            owner_probe.login(vm,secret)
            save(vm,phase+"-awaiting-session")
            done=lab.observe(vm,phase,secret)
        except (TimeoutError,RuntimeError):
            row["failure"]="timeout-or-identity"
        finally:
            lab.disconnect(vm)
            if phase=="new":
                row["transfers"]=lab.metrics(vm)
            save(vm,phase+"-powerdown")
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145)==0,"poweroff")
        vm.stream.close()
        vm.sock.close()
        inspect(vm,phase,done)
    save(vm,conclude(vm.report,vm.plan))


def conclude(result,plan):
    opens=("old","reopen") if plan["mode"]=="upgrade" else ("reopen",)
    result.update(store_transaction_verified=result["new"]["operation_verified"],
                  cancellation_verified=result["cancel"]["operation_verified"],
                  cold_reopen_verified=result["reopen"]["operation_verified"],
                  uninstall_verified=result["remove"]["operation_verified"],
                  normal_exit=all(result[p]["normal_exit"] for p in opens),
                  renderer_verified=all(result[p]["renderer_verified"] for p in opens),
                  profile_preserved=all(result[p].get("profile_verified") for p in
                      (("cancel","new","remove") if plan["mode"]=="upgrade" else ("remove",))))
    verified=bool(result["normal_exit"] and result["renderer_verified"]
                  and result["profile_preserved"] and all(result[p]["operation_verified"] for p in tx.steps(plan["mode"])))
    if plan.get(tx.EXPERIMENT):
        require(result.get(tx.EXPERIMENT) is True and result.get("product_verified") is False
                and result["release_hold"] is True and result["release_approved"] is False
                and result["new_application_count"]==0,"context-scope")
        result.update(passed=False,experiment_passed=verified)
        return "context-verified" if verified else "context-partial"
    if plan.get(tx.GTK_QUIT):
        tx.validate(plan)
        require(result.get(tx.GTK_QUIT) is True and result["build_id"]==tx.QUIT_BUILD
                and result["app"]==plan["app"] and result["mode"]==plan["mode"]
                and result["release_hold"] is True and result["release_approved"] is False
                and result["new_application_count"]==0 and result["agreement_accepted"] is False
                and result["real_accounts"] is False and result["business_features_tested"] is False
                and result["capture_device_attached"] is False and result["model_download_requested"] is False,
                "quit-scope")
        result["tray_exit_passed"]=bool(result["renderer_verified"] and result["profile_preserved"]
            and result.get("shell_verified") is True and result.get("installed_launch_policy") is True
            and all(require_flags(result[p],"operation_verified","shell_verified") for p in tx.steps(plan["mode"]))
            and all(result[p]["normal_exit"] is False and require_flags(result[p],"tray_action_taken","tray_exit_verified")
                    and desktop_quit.evidence(result[p]["guest"]) for p in opens))
    result["passed"]=verified
    return "verified" if verified else "partial"


def main(folder,app,mode):
    import run
    import owner_probe
    from update_gui import ocr

    require(lab.ci() and "DESKTOP_PAIR_API_TOKEN" not in os.environ,"CI only")
    req=tx.request()
    require(any(v["app"]==app and v["mode"]==mode for v in tx.cases(req)),"selection")
    number,commit,digest,size=req["image"].split()
    media=folder/"media"
    iso=run.verified_iso(media)
    build=tx.read(media/"build.json")
    require(build["iso_size"]==int(size) and build["xiahai_included"] is False,"image")
    report=owner_probe.candidate(" ".join((number,commit,digest)),build,os.environ["CANDIDATE_SHA"])
    tx.original(app,folder/"prior/report.json")
    require(tx.read(folder/"pair.json")==dict(app=app,mode=mode,prior=tx.REVIEWS[app],
                                             static_rechecked=True,approved_for_release=False,installed=False),"static")
    experiment=req.get(tx.EXPERIMENT,False)
    gtk_quit=req.get(tx.GTK_QUIT,False)
    plan=tx.plan(app,mode,commit,experiment=experiment,gtk_quit=gtk_quit)
    if gtk_quit:
        require(build["build_id"]==tx.QUIT_BUILD and req["image"]==tx.QUIT_IMAGE,"quit-scope")
        report.update(desktop_gtk_quit=True,tray_exit_passed=False)
    if experiment:
        require(build["build_id"]==tx.BUILD08,"context-scope")
        report.update(explicit_context_experiment=True,experiment_passed=False,
                      product_verified=False,context_phase="reopen",runtime=tx.WEBKIT08)
    medium=folder/"source.iso"
    require(medium.resolve()==medium and medium.is_file() and medium.stat().st_nlink==1
            and tx.digest(medium)==(folder/"media.sha256").read_text().strip(),"input")
    report.update(app=app,package=plan["package"],mode=mode,title=tx.TITLES[app],attempt=req["attempt"],
                  qa_source=os.environ["GITHUB_SHA"],prior_run=tx.PINS[app]["static_run"],prior_hash=tx.REVIEWS[app],
                  versions=[plan[k]["version"] for k in ("old","new")],
                  archive_sha256=[plan[k]["sha256"] for k in ("old","new")],
                  prior_install=mode=="upgrade",vendor_files_on_guest_media=["old.deb"] if mode=="upgrade" else [],
                  network="publisher TLS after request claim only, all other boots no NIC",
                  network_counts="relay event counts plus guest NIC total reception, not HTTP content lengths",store_action=tx.ACTION[mode],
                  store_transaction_verified=False,release_hold=True,release_approved=False,
                  real_accounts=False,agreement_accepted=False,business_features_tested=False,
                  capture_device_attached=False,model_download_requested=False,
                  independent_signature_verified=False,new_application_count=0,profile=build["profile"])

    class PrivateVM(run.VM):
        def wait(self,name,pattern,timeout=100,interval=3):
            if name not in ("greeter","welcome"):
                return super().wait(name,pattern,timeout,interval)
            end=time.monotonic()+timeout
            while time.monotonic()<end:
                time.sleep(.9)
                image=owner_probe.frame(self)
                if name=="greeter":
                    if owner_probe.empty_login(image):
                        return "mingtester"
                elif re.search(pattern,ocr(image,(0,0,*image.size),mode=11,scale=1)):
                    return "欢迎使用MingOS"
            raise TimeoutError()

    require(common.available_mib()>=4096+768,"runner memory reserve")
    with tempfile.TemporaryDirectory(prefix="ming27-",dir="/tmp") as tmp:
        work=Path(tmp)
        out=work/"private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media/"build.json",out/"build.json")
        vm=PrivateVM(work,out,"bios",4096)
        vm.vendor_check=app
        vm.metrics=vm.extended=vm.interaction_check=vm.observe_display=False
        vm.plan,vm.report,vm.medium=plan,report,medium
        vm.source=ROOT/"pinned-store-source"
        vm.cache=folder/"deps"
        vm.report_path=folder/"store-report.json"
        vm.permit=work/"vendor-access"
        vm.pending=work/"vendor-access.pending"
        vm.stats=work/"vendor-access.stats"
        try:
            save(vm,"clean-install")
            # Bind only the private test harness's case parameters. No change
            # to Store source, provider metadata, authority or product policy.
            with patch.object(lab,"scope",tx),patch.object(lab,"guest",guest), \
                 patch.object(lab,"PHASES",tuple(tx.steps(mode))), \
                 patch.object(lab,"DMI","type=1,manufacturer=QEMU,product=MingDesktopStore,version="), \
                 patch.object(lab.vendor,"exercise_vendor",exercise):
                run.exercise(vm,iso,1)
            gate="tray_exit_passed" if gtk_quit else "experiment_passed" if experiment else "passed"
            require(report[gate],"partial cycle")
        finally:
            vm.permit.unlink(missing_ok=True)
            vm.pending.unlink(missing_ok=True)
            vm.stop()
            save(vm,report["stage"])


if __name__=="__main__":
    try:
        main(Path(sys.argv[1]).resolve(),sys.argv[2],sys.argv[3])
    except Exception as exc:
        print("Isolated desktop Store observation stopped:",type(exc).__name__)
        raise SystemExit(1) from None
