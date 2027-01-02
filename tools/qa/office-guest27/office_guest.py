"""SiYuan only, installed synthetic owner, isolated interpreter and no network device."""
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import time
import runpy

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import contract as case
import domestic_guest as base
import vm_guest as local

require = base.require
ENTRY = base.ROOT / "office_guest.py"
PROMPT = base.prompt_message
REMOVE_LABEL = "卸载思源笔记"
REMOVE_TITLE = "仅移除思源笔记 3.9.1"
REMOVE_NOTE = "这是隔离验收操作。保留本地资料和其他软件，不执行自动清理。"
ISOLATED = ("old","new")
CACHE_STEPS = ("home_root","home","cache","ming_os","store","local_deb")
RUNTIME_STEPS = ("run_root","run_users","runtime","ming_os","store","local_deb")
LEVELS = tuple(dict.fromkeys(CACHE_STEPS+RUNTIME_STEPS))
PROBE_FLAGS = ("chain_checked","chain_owner_ok","chain_group_writable","chain_other_writable",
               "chain_not_directory","chain_leaf_private","stage_private_source_ok","stage_refused",
               "stage_refused_changed","stage_refused_location","stage_os_error","stage_unavailable",
               "stage_approval_match","stage_same_stamp","stage_uid_match","stage_nlink_one","stage_size_match",
               "ui_stage_changed","ui_stage_location","ui_stage_io","ui_dependency_changed")


# No command lines, window titles or PIDs leave the isolated machine.
DENIED = {b"--no-sandbox":"disabled_all", b"--disable-seccomp-filter-sandbox":"disabled_seccomp",
          b"--disable-setuid-sandbox":"disabled_suid", b"--disable-gpu-sandbox":"disabled_gpu"}
ROLES = {b"--type=renderer":"issue_renderer", b"--type=gpu-process":"issue_gpu",
         b"--type=utility":"issue_utility", b"--type=zygote":"issue_zygote"}


def check_restrictions(args, data, unsafe):
    if not unsafe(args) and b"--disable-gpu-sandbox" not in args:
        return
    parts = re.split(rb"[\x00 \t]+", args)
    data.update({key: True for token, key in DENIED.items() if token in args})
    data[next((value for token,value in ROLES.items() if token in parts), "issue_other")] = True
    data["disabled_embedded"] = not any(token in parts for token in DENIED)
    require(False, "sandbox-disabled")


def configure():
    local.configure()
    # Keep old/new first in the shared local journal's version prefix.
    base.PHASES = ("old","new","first","reopen","remove")
    base.ELECTRON = {case.APP}
    base.MARKER = base.HOME / "office-sample.md"
    base.CONTENT = "# 迁移验证\n\n只存在于一次性虚拟机中的合成测试数据 2026。\n".encode()
    base.FLAGS += tuple(DENIED.values())+tuple(ROLES.values())+("issue_other","disabled_embedded")
    base.FLAGS += PROBE_FLAGS+tuple("chain_"+level+suffix for level in LEVELS
            for suffix in ("_root","_self","_safe","_user_group"))
    base.COUNTS += tuple("chain_"+level+"_mode" for level in LEVELS)+("chain_first_denial","stage_file_mode")
    base.ERRORS += ("alias","occupied","user-files","helper","no-userns","remove-confirm",
                    "remove-request","remove-failed","remove-timeout","policy-shape","scope")
    base.FLAGS += ("alias_verified","helper_verified","helper_4755","userns_checked","userns_usable",
                   "userns_restricted_sysctl","apparmor_enabled","profile_seen","marker_confirmed","ui_removed",
                   "remove_simulation","fixed_request","app_ever_visible","window_closed","normal_exit",
                   "command_exact","renderer_disabled","prior_program","workspace_empty","no_vendor_interaction")


def guarded(build, app):
    require(app == case.APP and Path(__file__) == ENTRY == Path(__file__).resolve()
            and base.PROBE==base.ROOT/"domestic_guest.py", "identity")
    for file in (ENTRY,base.PROBE,base.ROOT/"plan.json",base.ROOT/"contract.py",base.ROOT/"vm_guest.py"):
        require(file.resolve()==file and file.is_file() and file.stat().st_uid==0
                and not file.stat().st_mode & 0o022, "identity")
    stage, plan = base.guarded(build,app)
    receipt=json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(receipt["source_commit"]==plan["commit"] and stage in case.PHASES,"identity")
    case.valid_plan(plan)
    return stage,plan


def quiet():
    require(set(os.listdir("/sys/class/net"))=={"lo"} and not base.check["vendor_processes"](case.APP)
            and not base.owner["focused_agent"](),"not-clean")


def ready(version):
    return base.check["package_state"](case.APP)==dict(installed=True,architecture="amd64",version=version)


def safe_parent(path):
    return all(parent.resolve()==parent and parent.stat().st_uid==0 and not parent.stat().st_mode & 0o022
               for parent in path.parents)


def installed_files(plan,stage,data):
    expected=plan[stage]["payload"]
    require(ready(plan[stage]["version"]), "package-state")
    owned=set(base.check["run"]("dpkg-query","-L",case.APP).splitlines())
    for key in ("desktop","program","helper"):
        meta=expected[key]
        path=Path(meta["path"])
        require(str(path) in owned and base.single_owner(path,case.APP) and safe_parent(path)
                and path.resolve()==path and path.is_file() and path.stat().st_uid==path.stat().st_gid==0
                and path.stat().st_nlink==1 and path.stat().st_size==meta["bytes"]
                and base.digest(path)==meta["sha256"],"binary-owner")
        mode=stat.S_IMODE(path.stat().st_mode)
        if key=="helper":
            require(mode in (0o755,0o4755),"helper")
            data.update(helper_verified=True,helper_4755=mode==0o4755)
        else:
            require(mode==int(meta["mode"],8),"binary-mode")
    alias=Path(case.ALIAS)
    require(safe_parent(alias) and alias.is_symlink() and alias.lstat().st_uid==0
            and alias.resolve()==Path(case.EXECUTABLE),"alias")
    for path in (base.HOME/".local/share/applications"/case.DESKTOP,
                 Path("/usr/local/share/applications")/case.DESKTOP):
        require(not os.path.lexists(path),"desktop-shadow")
    data.update(alias_verified=True,prior_program=True)
    return owned


def profile(_app):
    # Exclude note libraries and credentials. Only synthetic desktop configuration.
    root=base.HOME/".config"
    require(root.resolve()==root and root.is_dir(),"user-files")
    result={}
    for directory in root.iterdir():
        if directory.name.lower() not in ("siyuan","siyuan-desktop","org.b3log.siyuan"):
            continue
        require(directory.resolve()==directory and directory.is_dir() and directory.stat().st_uid==os.getuid(),"user-files")
        for name in ("Preferences","Local State","Secure Preferences","config.json","settings.json"):
            file=directory/name
            if not os.path.lexists(file):
                continue
            info=file.lstat()
            require(file.resolve()==file and stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid()
                    and info.st_nlink==1 and 0<info.st_size<=2*1024**2,"user-files")
            result[file]=(info.st_uid,info.st_gid,info.st_mode,base.digest(file))
    return result


def namespace_observation(data):
    restrict=Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    enabled=Path("/sys/module/apparmor/parameters/enabled")
    data.update(userns_checked=False,apparmor_enabled=enabled.is_file() and enabled.read_text().strip()=="Y",
                userns_restricted_sysctl=restrict.is_file() and restrict.read_text().strip()=="1")
    # One ordinary, unprivileged user-namespace capability test in a short-lived
    # process. Do not change sysctls, capabilities, kernel policy or app flags.
    try:
        trial=subprocess.run(["/usr/bin/unshare","--user","--","/usr/bin/true"], timeout=3,
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        data.update(userns_checked=True,userns_usable=trial.returncode==0)
    except (OSError,subprocess.TimeoutExpired):
        pass


def exact_apt(text,stage):
    actions=[line for line in text.splitlines() if line.startswith(("Inst ","Conf ","Remv ","Purg "))]
    if stage=="remove":
        return len(actions)==1 and re.fullmatch(r"Remv siyuan(?::amd64)? \[3\.9\.1\](?: .*)?",actions[0]) is not None
    ver=re.escape(case.PINS[stage][1])
    old=r" \[3\.9\.0\]" if stage=="new" else ""
    return (len(actions)==2 and re.fullmatch(r"Inst siyuan(?::amd64)?"+old+r" \("+ver+r"(?: .*)?\)",actions[0]) is not None
            and re.fullmatch(r"Conf siyuan(?::amd64)? \("+ver+r"(?: .*)?\)",actions[1]) is not None)


def simulate(stage):
    args=([case.REMOVE[0],"-s",*case.REMOVE[1:]] if stage=="remove" else
          ["/usr/bin/apt-get","-s","--no-download","--no-remove","--no-install-recommends",
           "install",str(base.MEDIA/(stage+".deb"))])
    result=subprocess.run(args,timeout=40,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,universal_newlines=True,
                          errors="replace",env=dict(os.environ,LC_ALL="C"))
    require(result.returncode==0 and exact_apt(result.stdout,stage),base.apt_error(result.stdout))


def preflight(data,plan,stage):
    quiet()
    media=base.check["run"]("findmnt","-rn","-M",str(base.MEDIA),"-o","FSTYPE,OPTIONS").split()
    require(len(media)==2 and media[0]=="iso9660" and {"ro","nosuid","nodev","noexec"}<=set(media[1].split(","))
            and {p.name for p in base.MEDIA.iterdir()}=={"old.deb","new.deb"} and
            all(base.verify_file(base.MEDIA/(s+".deb"),plan[s]) for s in ISOLATED),"media")
    data.update(offline=True,input_verified=True,media_readonly=True,no_vendor_interaction=True)
    local.staging(data)
    require(data["staging_clean"] and not base.check["run"]("dpkg","--audit") and base.marker(),"not-clean")
    namespace_observation(data)
    if stage=="old":
        require(base.check["package_state"](case.APP)=={"installed":False} and not profile(case.APP)
                and not any(os.path.lexists(p) for p in (case.ALIAS,case.POLICY,case.ENTRY,"/opt/SiYuan")),"occupied")
        data["workspace_empty"]=True
    else:
        installed_files(plan,"old" if stage in ("first","new") else "new",data)
    if stage in ("first","reopen"):
        return
    simulate(stage)
    data.update(apt_only_target=True,apt_actions=1 if stage=="remove" else 2)
    if stage=="remove":
        data["remove_simulation"]=True
        return
    target=base.MEDIA/(stage+".deb")
    receipt=runpy.run_path(str(local.APPROVAL))["preview"](target,case.APP,plan[stage]["version"],local=True)
    if receipt.get("code") in local.REFUSALS:
        data["preview_"+receipt["code"]]=True
    require(receipt.get("ok") and local.plan_matches(receipt,dict(plan,old=plan[stage]))
            and receipt["primary"]["previous_version"]==("3.9.0" if stage=="new" else None)
            and receipt["dependencies"]==[],"preview")
    policy=runpy.run_path(str(local.APPROVAL.with_name("ming_install_review.py")))
    plan.update(approval=policy["approval"](receipt),summary=policy["summary"](receipt),details="")
    data.update(preview_matches=True,approval_exact=True)


def directory_evidence(levels, records, uid, gid):
    # Match the product's root-or-caller and write-bit checks. Return only
    # fixed level names, booleans, and Unix modes, never a path, uid or gid.
    require(levels in (CACHE_STEPS,RUNTIME_STEPS,CACHE_STEPS[:3]+("local_deb",),
                       RUNTIME_STEPS[:3]+("local_deb",)) and len(records)==len(levels),"scope")
    data=dict(chain_first_denial=0,chain_owner_ok=True,chain_group_writable=False,
              chain_other_writable=False,chain_not_directory=False)
    for index,(level,st) in enumerate(zip(levels,records),1):
        prefix="chain_"+level
        mode=stat.S_IMODE(st.st_mode)
        safe=(stat.S_ISDIR(st.st_mode) and st.st_uid in (0,uid) and not mode&0o022)
        data[prefix+"_mode"]=mode
        data[prefix+"_root"]=st.st_uid==0
        data[prefix+"_self"]=st.st_uid==uid
        data[prefix+"_user_group"]=st.st_gid==gid
        data[prefix+"_safe"]=safe
        data["chain_group_writable"] |= bool(mode&0o020)
        data["chain_other_writable"] |= bool(mode&0o002)
        data["chain_not_directory"] |= not stat.S_ISDIR(st.st_mode)
        data["chain_owner_ok"] &= st.st_uid in (0,uid)
        if level=="local_deb":
            data["chain_leaf_private"]=st.st_uid==uid and not mode&0o077
            safe &= data["chain_leaf_private"]
        if not safe and not data["chain_first_denial"]:
            data["chain_first_denial"]=index
    data["chain_checked"]=True
    return data


def staged_evidence(data, plan, stage):
    # Observe the actual unprivileged staging file once, only while its
    # exact pkexec child is blocked in authorization. No owner or mode fixes.
    if data.get("chain_checked") or data.get("stage_unavailable"):
        return
    uid=os.getuid()
    path,before=plan["approved_file"]
    runtime=Path("/run/user") / str(uid)
    options={base.HOME/".cache/ming-os/store/local-deb":CACHE_STEPS,
             runtime/"ming-os/store/local-deb":RUNTIME_STEPS,
             runtime/local.PRIVATE:RUNTIME_STEPS[:3]+("local_deb",),
             base.HOME/".cache"/local.PRIVATE:CACHE_STEPS[:3]+("local_deb",)}
    require(path.parent in options and path.resolve()==path,"request")
    steps=options[path.parent]
    try:
        directories=list(reversed(path.parents))[1:]
        data.update(directory_evidence(steps,[item.lstat() for item in directories],uid,os.getgid()))
        st=path.lstat()
        data.update(stage_file_mode=stat.S_IMODE(st.st_mode),stage_uid_match=st.st_uid==uid,
                    stage_nlink_one=st.st_nlink==1,stage_size_match=st.st_size==plan[stage]["size"],
                    stage_private_source_ok=False)
        policy=runpy.run_path(str(local.APPROVAL.with_name("ming_install_review.py")))
        try:
            # The product checks its O_NOFOLLOW directory chain and returns
            # a read-only descriptor. Never call authorized_copy or install.
            fd,info,approval=policy["private_source"](path,uid,base.HOME)
            try:
                data.update(stage_approval_match=approval==plan["approval"],
                            stage_private_source_ok=info.st_dev==st.st_dev and info.st_ino==st.st_ino)
            finally:
                os.close(fd)
        except policy["Refused"] as exc:
            data.update(stage_refused=True,stage_refused_changed=str(exc)==policy["CHANGED"],
                        stage_refused_location="暂存位置无效" in str(exc))
        except OSError:
            data["stage_os_error"]=True
        data["stage_same_stamp"]=local.stamp(path)==before
        require(data["stage_same_stamp"],"file-changed")
    except (OSError,KeyError,ValueError):
        data["stage_unavailable"]=True


def matching_request(plan,stage):
    if stage=="remove":
        ok=base.owned_pkexec(list(case.REMOVE))
        base.data["fixed_request"]=ok
        return ok
    require(stage in ISOLATED,"request")
    # Keep the checked inode and SHA bound to this stage across prompt polls.
    bound=dict(plan,old=plan[stage])
    ok=local.matching_request(bound,stage)
    if ok:
        plan["approved_file"]=bound["approved_file"]
        staged_evidence(base.data,plan,stage)
    return ok


def prompt_message(stage):
    if stage!="remove":
        return PROMPT("old")
    # Reuse the generic pkexec label filter with only this fixed executable.
    original=base.INSTALLER
    try:
        base.INSTALLER=case.REMOVE[0]
        return PROMPT("old")
    finally:
        base.INSTALLER=original


def open_offline(data,plan,stage):
    quiet()
    owned=installed_files(plan,stage,data)
    info=base.Gio.DesktopAppInfo.new(case.DESKTOP)
    require(info and info.get_filename()==case.ENTRY and info.should_show() and not info.get_boolean("DBusActivatable")
            and info.get_commandline()==plan["command"] and case.command_allowed(info.get_commandline())
            and shlex.split(info.get_executable())==[case.EXECUTABLE],"desktop-command")
    data.update(entry_verified=True, command_exact=True)
    started=time.monotonic()
    require(info.launch([],None),"process")
    stable=None
    while time.monotonic()-started<65:
        time.sleep(.4)
        require(not base.owner["focused_agent"]() and set(os.listdir("/sys/class/net"))=={"lo"},"agent")
        pids=base.check["vendor_processes"](case.APP)
        data["process_count"]=max(data.get("process_count",0),len(pids))
        for pid in pids:
            try:
                args=Path(f"/proc/{pid}/cmdline").read_bytes()
                check_restrictions(args, data, base.diagnostics["unsafe_flags"])
            except FileNotFoundError:
                continue
        sample=base.driver["window"](case.APP,owned)
        if not sample or pids.get(int(sample[0]))!=case.EXECUTABLE:
            stable=None
            continue
        data["app_ever_visible"]=True
        if stable!=sample[:2]:
            stable=sample[:2]
            since=time.monotonic()
            data["window_ms"]=int((since-started)*1000)
            continue
        if time.monotonic()-since<5:
            continue
        pid,wid,size=sample
        data.update(window_stable=True,width=size[0],height=size[1],sandbox_disabled=False)
        local.renderer(data,pids)
        require(base.check["run"]("xdotool","getwindowpid",wid)==pid,"process")
        base.check["run"]("wmctrl","-i","-c",wid)
        data["normal_exit"]=bool(base.driver["wait_for"](lambda:not base.check["vendor_processes"](case.APP),15))
        data["window_closed"]=base.driver["window"](case.APP,owned) is None
        data["close_remaining"]=len(base.check["vendor_processes"](case.APP))
        data["audit_clean"]=not base.check["run"]("dpkg","--audit")
        data["marker_retained"]=base.marker()
        data["profile_seen"]=bool(profile(case.APP))
        require(data["audit_clean"] and data["marker_retained"],"state")
        base.mark("launched")
        base.finish("done")
    raise RuntimeError("no-window")


class Session(local.Session):
    remover=None

    def review(self,main):
        if base.phase!="remove":
            return super().review(main)
        require(main is self.window and {REMOVE_TITLE,REMOVE_NOTE}.issubset(base.ui["labels"](main))
                and self.remover is None and base.ui["button"](main,"取消"),"remove-confirm")
        quiet()
        return base.ui["button"](main,REMOVE_LABEL)

    def start_remove(self,button):
        try:
            require(base.phase=="remove" and self.step=="prompt" and self.remover is None
                    and self.window.is_active() and button is self.button and button.get_label()==REMOVE_LABEL
                    and not base.owner["session"](self.bus)[1],"remove-confirm")
            quiet()
            installed_files(base.plan,"new",base.data)
            require(base.marker() and self.initial==profile(case.APP),"state")
            simulate("remove")
            button.set_sensitive(False)
            self.remover=subprocess.Popen(["/usr/bin/pkexec",*case.REMOVE],cwd="/",
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except Exception as exc:
            base.failed(exc)

    def remove_dialog(self,app):
        require(base.phase=="remove","scope")
        self.window=base.Adw.ApplicationWindow(application=app,title="隔离验收")
        box=base.Gtk.Box(orientation=base.Gtk.Orientation.VERTICAL,spacing=14)
        for edge in ("top","bottom","start","end"):
            getattr(box,"set_margin_"+edge)(24)
        for text in (REMOVE_TITLE,REMOVE_NOTE):
            box.append(base.Gtk.Label(label=text,xalign=0,wrap=True))
        cancel=base.Gtk.Button(label="取消")
        cancel.connect("clicked",lambda *_:base.finish("remove-confirm"))
        box.append(cancel)
        self.button=base.Gtk.Button(label=REMOVE_LABEL)
        self.button.connect("clicked",self.start_remove)
        box.append(self.button)
        self.window.set_content(box)
        self.window.set_default_widget(cancel)
        self.window.present()
        cancel.grab_focus()

    def readback(self,main,age):
        if age<2.9:
            require(base.owner["focused_agent"](),"focus-lost")
            return
        if base.owner["focused_agent"]():
            require(age<16,"authorization-timeout")
            return
        data,plan,stage=base.data,base.plan,base.phase
        if stage=="remove":
            require(self.remover is not None,"remove-request")
            if self.remover.poll() is None:
                return
            require(self.remover.returncode==0 and not base.check["package_state"](case.APP)["installed"]
                    and not any(os.path.lexists(p) for p in (case.ALIAS,case.ENTRY,case.EXECUTABLE,case.HELPER)),
                    "remove-failed")
            data.update(removed=True,ui_removed=True)
        else:
            if not main:
                return
            current=local.visible_result(main)
            if not any(current[k] for k in ("ui_done","ui_retry","ui_reread")):
                return
            data.update(current)
            shown="\n".join(base.ui["labels"](main))
            data.update(ui_stage_changed="安装包、依赖、来源或下载量已变化" in shown,
                        ui_stage_location="暂存位置无效" in shown,ui_stage_io="暂存文件或依赖信息不可用" in shown,
                        ui_dependency_changed="依赖或安装计划" in shown)
            local.staging(data)
            data.update(audit_clean=not base.check["run"]("dpkg","--audit"),marker_retained=base.marker())
            require(current["ui_done"] and "软件已安装。" in base.ui["labels"](main),"install-failed")
            if not base.journal(plan,stage):
                return
            data["store_journal"]=True
            installed_files(plan,stage,data)
        quiet()
        local.staging(data)
        data.update(authenticated=True,package_readback=True,marker_retained=base.marker(),
                    audit_clean=not base.check["run"]("dpkg","--audit"))
        require(data["marker_retained"] and data["audit_clean"] and data["staging_clean"],"readback")
        if stage!="old":
            data["profile_retained"]=bool(self.initial) and self.initial==profile(case.APP)
            require(self.initial==profile(case.APP),"user-files")
        base.mark("transaction")
        base.finish("done")


def main():
    configure()
    build,app=sys.argv[1:3]
    base.phase,base.plan=guarded(build,app)
    if sys.argv[3:]==["relay"]:
        base.PROBE=ENTRY
        return base.relay(build,app)
    require(len(sys.argv)==3,"scope")
    base.data={}
    try:
        import gi
        gi.require_version("Gtk","4.0")
        gi.require_version("Adw","1")
        gi.require_version("Atspi","2.0")
        from gi.repository import Gtk,Adw,Gio,GLib,Atspi
        base.Gtk,base.Adw,base.Gio,base.Atspi=Gtk,Adw,Gio,Atspi
        base.owner=runpy.run_path(str(base.ROOT/"owner_guest.py"))
        base.driver=runpy.run_path(str(base.ROOT/"fixture_user.py"))
        base.diagnostics=runpy.run_path(str(base.ROOT/"launch_diagnostics.py"))
        base.check=base.driver["CHECK"]
        base.check["OWNED_EXECUTABLE_PACKAGES"][case.APP]=case.APP
        base.ui=runpy.run_path(str(base.ROOT/"vendor_guest.py"),init_globals={
            "Gtk":Gtk,"Atspi":Atspi,"owner":base.owner,"check":base.check})
        base.preflight,base.profile=preflight,profile
        base.matching_request,base.prompt_message=matching_request,prompt_message
        Atspi.init()
        time.sleep(5)
        session=Session()
        if base.phase in ("first","reopen"):
            open_offline(base.data,base.plan,"old" if base.phase=="first" else "new")
            return
        GLib.timeout_add(230,session.tick)
        if base.phase=="remove":
            viewer=Adw.Application(application_id="org.mingos.QA.OfficeRemove")
            viewer.connect("activate",session.remove_dialog)
            viewer.run(["office-guest-review"])
            return
        require(base.phase in ISOLATED,"scope")
        sys.argv=[base.STORE,"--local-deb",str(base.MEDIA/(base.phase+".deb"))]
        runpy.run_path(base.STORE,run_name="__main__")
    except Exception as exc:
        base.failed(exc)


if __name__=="__main__":
    main()
