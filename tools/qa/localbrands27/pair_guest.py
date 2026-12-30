"""Adapter for the office-guest27 synthetic-owner session. Only the QA namespace changes."""
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import pair_contract as case
import office_guest as session
from office_guest import base, local, require

ENTRY=base.ROOT/"pair_guest.py"
template_guard=session.guarded
template_check=session.installed_files
template_configure=session.configure


def configure():
    template_configure()
    base.ELECTRON={"wolai"}
    base.WEBKIT |= {"115life"}
    base.FLAGS+=("no_capture_device","no_unplanned_helper","helper_checked","alias_checked")
    base.FLAGS+=("shadow_home","shadow_local","helper_present","alias_present","alias_from_package",
                 "alias_secure_parents","alias_root_symlink","alias_exact_target","alias_same_file")
    base.MARKER=base.HOME/"localbrands-sample.md"


def guarded(build,app):
    require(Path(__file__).resolve()==ENTRY==Path(__file__) and app==case.APP,"identity")
    for name in ("pair_guest.py","pair_contract.py","guest-pins.json","pins.json","picker.py"):
        path=base.ROOT/name
        require(path.is_file() and path.resolve()==path and path.stat().st_uid==0
                and not path.stat().st_mode&0o022,"identity")
    # The template also checks its own file, DMI, user, slot, isolated
    # interpreter, network, build, root-owned plan and exact package pins.
    phase,plan=template_guard(build,app)
    session.ENTRY=ENTRY  # authenticate the actual relay sender's argv
    return phase,plan


def installed_files(plan,stage,data):
    if case.APP=="wolai":
        owned=template_check(plan,stage,data)
        alt=Path("/etc/alternatives/wolai")
        link=Path(case.ALIAS)
        require(os.readlink(link) in (case.EXECUTABLE,str(alt))
                and (not os.path.lexists(alt) or
                    (alt.is_symlink() and alt.lstat().st_uid==0 and session.safe_parent(alt)
                     and os.readlink(alt)==case.EXECUTABLE)), "alias")
        data.update(helper_checked=True,alias_checked=True)
        return owned
    require(case.APP=="115life" and session.ready(plan[stage]["version"]), "package-state")
    owned=set(base.check["run"]("dpkg-query","-L",case.APP).splitlines())
    for meta in plan[stage]["payload"].values():
        path=Path(meta["path"])
        require(local.secure(path,owned,case.APP) and base.payload_matches(path,meta)
                and path.stat().st_size==meta["bytes"] and path.stat().st_nlink==1
                and stat.S_IMODE(path.stat().st_mode)==int(meta["mode"],8),"binary-owner")
    alias=Path(case.ALIAS)
    target=Path(case.EXECUTABLE)
    data.update(shadow_home=os.path.lexists(base.HOME/".local/share/applications"/case.DESKTOP),
                shadow_local=os.path.lexists(Path("/usr/local/share/applications")/case.DESKTOP),
                helper_present=os.path.lexists(case.HELPER),alias_present=os.path.lexists(alias))
    require(not data["shadow_home"] and not data["shadow_local"],"desktop-shadow")
    require(not data["helper_present"],"helper")
    require(data["alias_present"],"alias")
    link=alias.lstat()
    data.update(alias_from_package=case.ALIAS in owned and base.single_owner(alias,case.APP),
                alias_secure_parents=all(parent.resolve()==parent and parent.is_dir()
                    and parent.stat().st_uid==parent.stat().st_gid==0
                    and not parent.stat().st_mode&0o7022 for parent in (*alias.parents,*target.parents)),
                alias_root_symlink=stat.S_ISLNK(link.st_mode) and stat.S_IMODE(link.st_mode)==0o777
                    and link.st_uid==link.st_gid==0 and link.st_nlink==1)
    require(data["alias_from_package"] and data["alias_secure_parents"] and data["alias_root_symlink"],"alias")
    data["alias_exact_target"]=os.readlink(alias)==case.LIFE_TARGETS[plan["archive_aliases"][stage]]
    require(data["alias_exact_target"],"alias")
    data["alias_same_file"]=(alias.resolve()==target and alias.samefile(target) and
                             base.digest(alias)==plan[stage]["payload"]["program"]["sha256"])
    require(data["alias_same_file"],"alias")
    data.update(no_unplanned_helper=True,prior_program=True,alias_verified=True)
    return owned


def profile(app):
    result={}
    for root in (base.HOME/".config",base.HOME/".local/share"):
        if not root.is_dir():
            continue
        require(root.resolve()==root,"user-files")
        for directory in root.iterdir():
            if directory.name.casefold() not in case.NAMES[app]:
                continue
            require(directory.resolve()==directory and directory.is_dir() and directory.stat().st_uid==os.getuid(),
                    "user-files")
            for name in case.CONFIG:
                file=directory/name
                if not os.path.lexists(file):
                    continue
                info=file.lstat()
                require(file.resolve()==file and stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid()
                        and info.st_nlink==1 and 0<info.st_size<=2*1024**2,"user-files")
                result[file]=(info.st_uid,info.st_gid,info.st_mode,base.digest(file))
    return result


def apt_exact(text,phase,plan):
    pkg=re.escape(case.APP)+r"(?::amd64)?"
    old,new=(re.escape(plan[k]["version"]) for k in ("old","new"))
    actions=[line for line in text.splitlines() if line.startswith(("Inst ","Conf ","Remv ","Purg "))]
    if phase=="remove":
        return len(actions)==1 and bool(re.fullmatch("Remv "+pkg+r" \["+new+r"\](?: .*)?",actions[0]))
    if phase=="old":
        expected={r["package"]:r["version"] for r in plan.get("dependencies",[])}
        expected[case.APP]=plan["old"]["version"]
        return base.cache_plan(text,expected)
    return (phase=="new" and len(actions)==2
            and bool(re.fullmatch("Inst "+pkg+r" \["+old+r"\] \("+new+r"(?: .*)?\)",actions[0]))
            and bool(re.fullmatch("Conf "+pkg+r" \("+new+r"(?: .*)?\)",actions[1])))


def simulate(phase):
    args=([case.REMOVE[0],"-s",*case.REMOVE[1:]] if phase=="remove" else
          ["/usr/bin/apt-get","-s","--no-download","--no-remove","--no-install-recommends",
           "install",str(base.MEDIA/(phase+".deb"))])
    result=subprocess.run(args,timeout=40,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,universal_newlines=True,
                          errors="replace",env=dict(os.environ,LC_ALL="C"))
    require(result.returncode==0 and apt_exact(result.stdout,phase,base.plan),base.apt_error(result.stdout))


def preflight(data,plan,phase):
    session.quiet()
    require(not any(Path("/dev/snd").glob("pcm*c")) and not any(Path("/dev").glob("dsp*")),"identity")
    media=base.check["run"]("findmnt","-rn","-M",str(base.MEDIA),"-o","FSTYPE,OPTIONS").split()
    require(len(media)==2 and media[0]=="iso9660" and {"ro","nosuid","nodev","noexec"}<=set(media[1].split(","))
            and {p.name for p in base.MEDIA.iterdir()}=={"old.deb","new.deb"} and
            all(base.verify_file(base.MEDIA/(s+".deb"),plan[s]) for s in case.SUFFIX),"media")
    data.update(offline=True,input_verified=True,media_readonly=True,no_vendor_interaction=True,no_capture_device=True)
    local.staging(data)
    require(data["staging_clean"] and not base.check["run"]("dpkg","--audit") and base.marker(),"not-clean")
    session.namespace_observation(data)
    if phase=="old":
        require(base.check["package_state"](case.APP)=={"installed":False} and not profile(case.APP)
                and not any(os.path.lexists(p) for p in (case.ALIAS,case.POLICY,case.ENTRY,Path(case.EXECUTABLE).parent)),
                "occupied")
        data["workspace_empty"]=True
    else:
        installed_files(plan,"old" if phase in ("first","new") else "new",data)
    if phase in ("first","reopen"):
        require(data["userns_checked"] and not (data["userns_usable"] and data.get("helper_4755")),"helper")
        return
    deps=plan.get("dependencies",[]) if phase=="old" else []
    if deps:
        base.cache_preflight(data,deps)
    simulate(phase)
    data.update(apt_only_target=not deps,dependency_plan_exact=bool(deps),
                apt_actions=1 if phase=="remove" else 2*(1+len(deps)))
    if phase=="remove":
        data["remove_simulation"]=True
        return
    target=base.MEDIA/(phase+".deb")
    receipt=runpy.run_path(str(local.APPROVAL))["preview"](target,case.APP,plan[phase]["version"],local=True)
    if receipt.get("code") in local.REFUSALS:
        data["preview_"+receipt["code"]]=True
    require(receipt.get("ok") and local.plan_matches(receipt,dict(plan,old=plan[phase],dependencies=deps))
            and receipt["primary"]["previous_version"]==(plan["old"]["version"] if phase=="new" else None),"preview")
    policy=runpy.run_path(str(local.APPROVAL.with_name("ming_install_review.py")))
    plan.update(approval=policy["approval"](receipt), summary=policy["summary"](receipt),
                details=policy["detail_lines"](receipt))
    data.update(preview_matches=True,approval_exact=True)


def bind(app):
    case.bind(app)
    session.case=case
    session.REMOVE_LABEL="卸载"+case.LABEL
    session.REMOVE_TITLE="仅移除"+case.LABEL+" "+case.PINS[app]["version"]
    session.guarded=guarded
    session.installed_files=installed_files
    session.profile=profile
    session.configure=configure
    session.simulate=simulate
    session.preflight=preflight


if __name__=="__main__":
    bind(sys.argv[2])
    session.main()
