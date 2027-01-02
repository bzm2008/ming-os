"""Guarded UI extension for daily-upgrade27. No account, app content or permission interaction."""
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import sys
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import tx
import daily_guest as daily
from daily_guest import base,local,require,quiet

ENTRY=base.ROOT/"guest_tx.py"
STEPS={}
PAGE_FLAGS={
    "desk_loading":"正在读取",
    "desk_timeout":"页面加载超时",
    "desk_unavailable":"页面暂不可用",
    "desk_center":"统一更新中心",
    "desk_partial":"部分软件未能检查更新",
    "desk_no_update":"本机目录未发现新版本",
    "desk_slow":"来源响应较慢",
    "desk_empty":"来源暂不可用",
}


def configure(mode,gtk_quit=False):
    global STEPS
    STEPS=tx.steps(mode)
    daily.TITLES=tx.TITLES
    daily.STEPS=STEPS
    daily.configure()
    base.PROBE=ENTRY
    base.ELECTRON=set()
    base.WEBKIT=set(tx.PINS)
    base.ERRORS+=("provider-mismatch","unexpected-cost","cancel-failed","startup-drift","display","parent",
                  "cache-dialog","profile-changed","document-changed","no-install",
                  "dep-untrusted","dep-missing","dep-protected","dep-architecture","dep-archive","dep-refused")
    base.FLAGS+=("app_absent","no_capture_device","ancestors_verified","aliases_verified","cancelled","declined_no_write",
                 "install_clicked","cached_consent","cost_exact","fresh_without_deb","relaunch_closed",
                 "rx_covers_object","profile_observed","closed_after_grace")
    base.ERRORS+=("context-scope","context-runtime","context-invalid")
    base.FLAGS+=(tx.EXPERIMENT,"context_checked","context_local","runtime_matched","installed_store_launch")
    base.ERRORS+=("no-product","page-timeout","page-unavailable","home-busy")
    base.FLAGS+=tuple(PAGE_FLAGS)+("desk_home_ready","desk_home_loading","desk_row_selected",
                                   "desk_title_seen","desk_result_seen","desk_meta_seen")
    if gtk_quit:
        import desktop_quit
        base.FLAGS+=desktop_quit.FLAGS
        base.COUNTS+=desktop_quit.COUNTS
    base.COUNTS+=("residual_processes","guest_rx_mib","cache_resolved","desk_cards")


def guarded(build,app):
    uid=os.getuid()
    dmi=Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform=="linux" and app in tx.PINS and 1000<=uid<60000
            and uid==os.geteuid() and pwd.getpwuid(uid).pw_name=="mingtester" and Path(pwd.getpwuid(uid).pw_dir)==base.HOME
            and Path(__file__)==ENTRY==ENTRY.resolve() and not Path("/run/live").exists()
            and Path("/etc/ming-ota-slot").read_text().strip()=="A"
            and (dmi/"sys_vendor").read_text().strip()=="QEMU"
            and (dmi/"product_name").read_text().strip()=="MingDesktopStore","identity")
    for p in (ENTRY,base.ROOT/"plan.json",base.ROOT/"domestic_guest.py",base.ROOT/"vm_guest.py",
              base.ROOT/"daily_guest.py",base.ROOT/"pins.json",base.ROOT/"tx.py",daily.CORE,Path(base.STORE)):
        require(p.resolve()==p and p.is_file() and p.stat().st_uid==0 and not p.stat().st_mode&0o022,"identity")
    plan=tx.validate(tx.read(base.ROOT/"plan.json"))
    if plan.get(tx.GTK_QUIT):
        module=base.ROOT/"desktop_quit.py"
        require(build==tx.QUIT_BUILD and module.resolve()==module and module.is_file()
                and module.stat().st_uid==0 and not module.stat().st_mode&0o022,"identity")
    configure(plan["mode"],plan.get(tx.GTK_QUIT,False))
    if plan.get(tx.EXPERIMENT):
        require(build==tx.BUILD08,"context-scope")
    rec=tx.read(Path("/etc/ming-os-build.json"))
    phase=(dmi/"product_version").read_text().strip()
    require(app==plan["app"] and phase in STEPS and rec["profile"]=="release-candidate" and rec["version"]=="27.0.0"
            and rec["architecture"]=="amd64" and rec["release_eligible"] is True and rec["xiahai_included"] is False
            and rec["build_id"]==build and rec["source_commit"]==plan["commit"]
            and re.fullmatch("2700-release-"+plan["commit"][:12]+r"-[0-9]{8}T[0-9]{6}Z",build),"identity")
    if phase=="new":
        for _ in range(40):
            if any(p.name!="lo" for p in Path("/sys/class/net").iterdir()):
                break
            time.sleep(.2)
    require(not daily.network(phase),"unexpected-network")
    return phase,plan


def parents(plan,stage=None):
    for key in ("desktop","program"):
        meta=plan[stage or "new"]["payload"][key]
        path=Path(meta["path"])
        for p in path.parents:
            info=p.lstat()
            require(stat.S_ISDIR(info.st_mode) and p.resolve()==p and info.st_uid==info.st_gid==0
                    and not info.st_mode&0o7022,"parent")
        if stage is None:
            require(not os.path.lexists(path),"not-pristine")
        else:
            info=path.lstat()
            require(path.resolve()==path and info.st_uid==info.st_gid==0 and info.st_nlink==1
                    and stat.S_IMODE(info.st_mode)==(0o644 if key=="desktop" else 0o755)
                    and base.payload_matches(path,meta) and base.single_owner(path,plan["package"]),"binary-owner")
    for p in (base.HOME/".local/share/applications"/plan["desktop"],Path("/usr/local/share/applications")/plan["desktop"],
              base.HOME/".local/bin"/Path(plan["executable"]).name,Path("/usr/local/bin")/Path(plan["executable"]).name):
        require(not os.path.lexists(p),"desktop-shadow")


def matches_rows(expected,actual):
    return (len(expected)==len(actual) and {d["package"] for d in expected}=={r["name"] for r in actual}
            and all(row["cached"] is True and row["download_bytes"]==0 and row["previous_version"] is None
              and any(row["name"]==item["package"] and row["archive_bytes"]==item["size"]
                      and all(row[k]==item[k] for k in ("version","sha256","architecture")) for item in expected)
              for row in actual))


def providers_available(app,stage,available):
    return all(any(name in available for name in group) for group in tx.declared(app,stage))


def resolve_cached(review,apt_pkg,cache,package,rows,data):
    # _source_rows yields a one-shot iterator. Each _candidate needs the
    # complete set of signed origins, including the second and later rows.
    data["cache_resolved"]=0
    try:
        review["_check_config"](apt_pkg.config,package)
        origins=tuple(review["_source_rows"](apt_pkg)) if rows else ()
        resolved=[]
        for row in rows:
            item=review["_candidate"](cache[row["package"]],row["package"],row["version"],row["architecture"],origins)
            item["previous_version"]=None
            resolved.append(item)
            data["cache_resolved"]+=1
        require(matches_rows(rows,resolved),"cache")
        return resolved
    except review["_Refused"] as exc:
        reason={"untrusted":"dep-untrusted","missing":"dep-missing","protected":"dep-protected",
                "architecture":"dep-architecture","cache_invalid":"dep-archive"}.get(exc.code,"dep-refused")
        raise RuntimeError(reason) from None


def cache_details(plan):
    import apt
    import apt_pkg
    rows=plan.get("dependencies",[])
    if rows:
        base.cache_preflight(base.data,rows)
    review=runpy.run_path(str(local.APPROVAL))
    policy=runpy.run_path(str(local.APPROVAL.with_name("ming_install_review.py")))
    cache=apt.Cache(memonly=True)
    try:
        resolved=resolve_cached(review,apt_pkg,cache,plan["package"],rows,base.data)
        available=set()
        app=plan["app"]
        stage="old" if plan["mode"]=="upgrade" else "new"
        for name in ("libgtk-3-0t64",*tx.PINS[app]["roots"],
                     *(tx.PINS[app].get("previous_only",()) if stage=="old" else ())):
            if name not in cache:
                continue
            selected=cache[name].installed
            if selected is None and any(d["package"]==name for d in rows):
                selected=cache[name].candidate
            if selected is not None:
                available.add(name)
                for provide in selected.record.get("Provides","").split(","):
                    available.add(provide.strip().split(" ")[0].split(":")[0])
        require(providers_available(app,stage,available) and providers_available(app,"new",available),"provider-mismatch")
        base.data["aliases_verified"]=True
        summary=review["_plan"](dict(download_bytes=0,installed_bytes=plan["new"]["installed_bytes"],size_known=True),resolved)
        plan["expected_summary"]=policy["summary"](summary)
        plan["expected_details"]=policy["detail_lines"](summary)
    finally:
        cache.close()


def received():
    adapter,=(p for p in Path("/sys/class/net").iterdir() if p.name!="lo")
    return int((adapter/"statistics/rx_bytes").read_text())


def no_capture(root=Path("/dev")):
    # The host separately checks exact QEMU argv: no sound device, USB
    # passthrough, shared path or audio server. Reject even an unexpected
    # capture-only device in the synthetic guest.
    return not any((root/"snd").glob("pcm*c")) and not any(root.glob("dsp*")) and not any(root.glob("video*"))


def preflight(data,plan,phase):
    quiet()
    require(no_capture(),"identity")
    data["no_capture_device"]=True
    mode=plan["mode"]
    if phase=="new":
        plan["rx_before"]=received()
    media=base.check["run"]("findmnt","-rn","-M",str(base.MEDIA),"-o","FSTYPE,OPTIONS").split()
    require(len(media)==2 and media[0]=="iso9660" and {"ro","nosuid","nodev","noexec"}<=set(media[1].split(",")),"media")
    if mode=="fresh":
        require([p.name for p in base.MEDIA.iterdir()]==["empty.txt"]
                and (base.MEDIA/"empty.txt").read_bytes()==tx.FRESH_TOKEN,"media")
        data["fresh_without_deb"]=True
    else:
        require([p.name for p in base.MEDIA.iterdir()]==["old.deb"] and base.verify_file(base.MEDIA/"old.deb",plan["old"]),"media")
    data.update(input_verified=True,media_readonly=True,offline=phase!="new")
    plan["vendor"]=daily.catalog(plan)
    require(plan["vendor"]["name"]==tx.PINS[plan["app"]]["name"],"untrusted-provider")
    data["exact_provider"]=True
    local.staging(data)
    require(data["staging_clean"] and not base.check["run"]("dpkg","--audit") and base.marker(),"not-clean")
    installed="new" if phase in ("reopen","remove") else "old" if mode=="upgrade" and phase!="old" else None
    parents(plan,installed)
    data["ancestors_verified"]=True
    if installed is None:
        require(not base.check["package_state"](plan["package"])["installed"],"not-pristine")
        data["app_absent"]=True
        cache_details(plan)
    else:
        require(daily.same_version(plan,installed),"readback")
    if phase in ("old","cancel","new"):
        require(not base.check["journal"](plan["app"]),"not-pristine")
    else:
        require(success(base.check["journal"](plan["app"]),plan),"readback")
    if phase=="old":
        local.preflight(data,plan,phase)
    elif phase=="remove":
        selected=[item for item in json.loads(Path(base.CATALOG).read_bytes())["applications"] if item["app_id"]==plan["app"]]
        require(len(selected)==1 and base.reviewed_removal_entry(selected[0],plan),"bad-catalog")
        cmd=base.check["run"]("apt-get","-s","--no-download","--no-auto-remove","remove",plan["package"])
        require(base.apt_plan(cmd,plan["package"],None,True),"apt-plan")
        data.update(catalog_hit=True,apt_actions=1,apt_only_target=True)


def match(plan,phase):
    if phase=="old":
        return local.matching_request(plan,phase)
    require(phase in ("new","remove"),"request")
    uid=os.getuid()
    root=Path("/run/user")/str(uid)
    require(os.environ["XDG_RUNTIME_DIR"]==str(root),"request")
    paths=list((root/"ming-os/store/requests").glob("*.json"))
    if len(paths)!=1:
        return False
    path,=paths
    st=path.lstat()
    action=tx.ACTION[plan["mode"]] if phase=="new" else "remove"
    if not (path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==uid and st.st_nlink==1
            and not st.st_mode&0o077 and 0<st.st_size<16384
            and packet_matches(json.loads(path.read_bytes()),plan,uid,action,path.stem)
            and base.owned_pkexec([base.CONTROL,action,path.stem])):
        return False
    base.data["request_bound"]=True
    return True


def packet_matches(packet,plan,uid,action,stem):
    return (action in (tx.ACTION[plan["mode"]],"remove") and type(packet.get("uid")) is int
            and bool(re.fullmatch("[0-9a-f]{32}",stem))
            and (packet.get("uid"),packet.get("action"),packet.get("request_id"),packet.get("app_id"),
                 packet.get("provider"),packet.get("expected_version"))==
                (uid,action,stem,plan["app"],"vendor-official",plan["new"]["version"]))


def success(rows,plan):
    if len(rows)!=1:
        return False
    row,=rows
    state=row.get("installed_state",{})
    return (row.get("action")==tx.ACTION[plan["mode"]] and row.get("provider")=="vendor-official"
            and row.get("app_id")==plan["app"] and row.get("state")=="succeeded" and row.get("ok") is True
            and state.get("installed") is True and state.get("architecture")=="amd64"
            and state.get("version")==plan["new"]["version"])


def dialog_exact(dialog,plan):
    return (dialog.get_heading()=="补齐依赖并继续安装？"
            and dialog.get_default_response()==dialog.get_close_response()=="cancel"
            and dialog.get_body()==plan["expected_summary"]
            and base.ui["labels"](dialog.get_extra_child())==[plan["expected_details"]]
            and bool(plan["expected_details"]) and plan["mode"]=="fresh")


def page_state(labels,plan,data):
    # Never retain raw application text, error details, filenames or queries.
    for key,value in PAGE_FLAGS.items():
        if value in labels:
            data[key]=True
    if tx.TITLES[plan["app"]] in labels:
        data["desk_title_seen"]=True
    if any(v.startswith("搜索结果 · ") for v in labels):
        data["desk_result_seen"]=True
    if plan["package"]+" · "+plan["new"]["version"]+" · 厂商官方" in labels:
        data["desk_meta_seen"]=True
    require("页面加载超时" not in labels,"page-timeout")
    require("页面暂不可用" not in labels,"page-unavailable")


class Session(daily.Session):
    def review(self,main):
        if base.phase in ("old","remove"):
            return super().review(main)
        quiet()
        ui,plan=base.ui,base.plan
        fresh=plan["mode"]=="fresh"
        labels=ui["labels"](main)
        if not self.search:
            # Do not start a full index load while the home preview still
            # owns the catalog lock. Both waits retain their existing bounds.
            if "正在读取软件目录" in labels:
                base.data["desk_home_loading"]=True
                self.reason="home-busy"
                return None
            base.data["desk_home_ready"]="浏览软件目录" in labels
            if fresh:
                boxes=[w for w in ui["mapped"](main) if isinstance(w,base.Gtk.SearchEntry)]
                require(len(boxes)==1,"no-product")
                boxes[0].set_text(plan["vendor"]["name"])
            else:
                rows=[w for w in ui["mapped"](main) if isinstance(w,base.Gtk.ListBoxRow)
                      and getattr(w,"page_name","")=="updates" and "更新" in ui["labels"](w)]
                if len(rows)!=1:
                    return None
                rows[0].get_parent().select_row(rows[0])
                base.data["desk_row_selected"]=bool(rows[0].is_selected())
            self.search=True
            self.start=time.monotonic()
            self.reason="no-card"
            if base.phase=="new":
                base.mark("search" if fresh else "updates")
            return None
        page_state(labels,plan,base.data)
        if fresh:
            buttons=[w for w in ui["mapped"](main) if isinstance(w,base.Gtk.Button)
                     and w.has_css_class("store-shortcut") and tx.TITLES[plan["app"]] in ui["labels"](w)
                     and ui["button"](w.get_parent(),"安装")]
            if len(buttons)==1:
                ui["activate"](buttons[0])
                return None
            cards=[w for w in ui["mapped"](main) if isinstance(w,base.Adw.ActionRow)
                   and getattr(w,"_detail_item",None)]
            if len(cards)!=1:
                return None
            item=cards[0]._detail_item
            require(item["source_id"]=="vendor-official" and base.reviewed_removal_entry(item,plan)
                    and item.get("download_url")==plan["url"]
                    and item.get("download_size")==plan["new"]["size"],"wrong-card")
        else:
            if "其他已安装软件" not in labels:
                return None
            base.data["updates_page"]=True
            visible=[w for w in ui["mapped"](main) if w.has_css_class("ming-store-app-card")]
            base.data["desk_cards"]=len(visible)
            cards=[w for w in visible if daily.card_matches(ui["labels"](w),plan)]
            if not cards:
                return None
        require(len(cards)==1 and not base.owner["session"](self.bus)[1],"wrong-card")
        button=ui["button"](cards[0],"安装" if fresh else "更新")
        require(button and getattr(button,"store_action","")==tx.ACTION[plan["mode"]],"wrong-card")
        self.card=cards[0]
        self.step,self.reason,self.start="confirm","consent",time.monotonic()
        base.data.update(localized_card=True,update_clicked=not fresh,install_clicked=fresh)
        base.mark("card")
        ui["activate"](button)
        return None

    def confirm(self):
        if base.phase!="cancel":
            return super().confirm()
        require(time.monotonic()-self.start<30,"no-dialog")
        dialogs=[w for w in base.Gtk.Window.list_toplevels() if w.get_mapped() and isinstance(w,base.Adw.MessageDialog)]
        if not dialogs or not dialogs[0].is_active() or time.monotonic()-self.start<.7:
            return True
        require(len(dialogs)==1,"consent")
        dialog,=dialogs
        require(daily.notice_matches(dialog.get_heading(),dialog.get_body(),base.plan,dialog.get_default_response(),
                dialog.get_close_response()) and not base.owner["session"](self.bus)[1],"consent")
        quiet()
        cancel=base.ui["button"](dialog,"取消")
        require(cancel,"cancel-failed")
        base.data.update(vendor_notice=True,cancelled=True)
        base.mark("cancelled")
        base.ui["activate"](cancel)
        self.step,self.start="declined",time.monotonic()
        return True

    def tick(self):
        if self.step!="declined":
            return super().tick()
        try:
            if time.monotonic()-self.start<1.8:
                return True
            quiet()
            require(not any(w.get_mapped() and isinstance(w,base.Adw.MessageDialog) for w in base.Gtk.Window.list_toplevels())
                    and not base.check["journal"](base.plan["app"])
                    and not list((Path(os.environ["XDG_RUNTIME_DIR"])/"ming-os/store/requests").glob("*.json"))
                    and not base.check["run"]("dpkg","--audit") and base.marker()
                    and base.profile(base.plan["app"])==self.initial,"cancel-failed")
            base.data.update(declined_no_write=True,audit_clean=True,marker_retained=True)
            base.finish("done")
        except Exception as exc:
            base.failed(exc)

    def updated(self,age):
        if age<2.9:
            require(base.owner["focused_agent"](),"focus-lost")
            return
        if base.owner["focused_agent"]():
            require(age<16,"authorization-timeout")
            return
        quiet()
        data,plan=base.data,base.plan
        if not getattr(self,"claimed",False):
            requests=Path("/run/user")/str(os.getuid())/"ming-os/store/requests"
            if list(requests.glob("*.json")):
                require(age<24,"request")
                return
            self.claimed=True
            base.mark("claimed")
        windows=[w for w in base.Gtk.Window.list_toplevels() if w.get_mapped()]
        dialogs=[w for w in windows if isinstance(w,base.Adw.MessageDialog)]
        main=next((w for w in windows if isinstance(w,base.Adw.ApplicationWindow)),None)
        labels=base.ui["labels"](main) if main else []
        rows=base.check["journal"](plan["app"])
        if any("正在下载软件包" in v for v in labels):
            data["download_observed"]=True
        done=any(any(t in v for t in ("正在校验软件身份","正在执行软件操作","正在读回安装状态","正在刷新桌面入口"))
                 for v in labels)
        if not getattr(self,"detached",False) and (done or dialogs or rows):
            self.detached=True
            base.mark("downloaded")
        if dialogs:
            require(len(dialogs)==1 and dialogs[0].get_heading()=="补齐依赖并继续安装？","consent")
            dialog,=dialogs
            if not dialog.is_active() or daily.network("new") or data.get("cached_consent"):
                return
            if not dialog_exact(dialog,plan):
                cancel=base.ui["button"](dialog,"取消")
                if cancel:
                    base.ui["activate"](cancel)
                raise RuntimeError("unexpected-cost")
            require(not base.owner["session"](self.bus)[1] and plan["mode"]=="fresh","inactive")
            data.update(cost_exact=True,cached_consent=True)
            base.ui["activate"](base.ui["button"](dialog,"补齐依赖并安装"))
            return
        if not rows:
            return
        reason={"network_failed":"network-failed","integrity_failed":"digest-refused",
                "candidate_changed":"candidate-changed"}.get(rows[-1].get("state"),"no-update")
        require(success(rows,plan),reason)
        if daily.network("new") or not main:
            return
        if plan["mode"]=="fresh":
            if not base.ui["button"](main,"卸载") or not base.ui["button"](main,"打开"):
                return
            require(not plan.get("dependencies") or data.get("cached_consent"),"cache-dialog")
        elif not base.ui["button"](self.card,"卸载"):
            return
        require(daily.same_version(plan,"new") and not base.check["run"]("dpkg","--audit"),"readback")
        parents(plan,"new")
        delta=received()-plan["rx_before"]
        require(delta>=plan["new"]["size"],"network-failed")
        data.update(guest_rx_mib=delta//1024**2,rx_covers_object=True)
        local.staging(data)
        require(data["staging_clean"],"staging-residue")
        require(base.marker() and self.initial==base.profile(plan["app"]),"profile-changed")
        data.update(no_app_while_downloading=True,disconnected=True,version_changed=plan["mode"]=="upgrade",
                    store_journal=True,authenticated=True,package_readback=True,audit_clean=True,
                    marker_retained=True,profile_retained=bool(self.initial),synthetic_readback=True)
        base.mark("transaction")
        base.finish("done")


FORCE="WEBKIT_FORCE_SANDBOX"
DISABLE="WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS"


def webkit_context(gio):
    ctx=gio.AppLaunchContext.new()
    ctx.unsetenv(DISABLE)
    ctx.setenv(FORCE,"1")
    # Inspect only the two flags. Do not persist environment values.
    flags=[item for item in ctx.get_environment() if item.startswith((FORCE+"=",DISABLE+"="))]
    require(flags==[FORCE+"=1"],"context-invalid")
    return ctx


def context_launch(data,plan):
    # guarded() has already checked the installed build, owner, DMI and
    # root-owned plan. Recheck the exact case after Store catalog resolution.
    require(base.phase=="reopen" and plan.get(tx.EXPERIMENT) is True and plan.get("context_image")==tx.IMAGE08
            and not data.get(tx.EXPERIMENT) and os.getuid()==os.geteuid() and 1000<=os.getuid()<60000
            and pwd.getpwuid(os.getuid()).pw_name=="mingtester" and not daily.network("reopen"),"context-scope")
    app=plan["app"]
    expected=tx.plan(app,plan["mode"],plan["commit"],experiment=True)
    require(all(plan.get(k)==v for k,v in expected.items()) and plan["reopen"]==expected["new"],"context-scope")
    tx.context_dependency(plan)
    require(base.check["package_state"](tx.WEBKIT08["package"])==
            dict(installed=True,version=tx.WEBKIT08["version"],architecture="amd64"),"context-runtime")
    data.update(explicit_context_experiment=True,runtime_matched=True)
    before=(os.environ.get(FORCE),os.environ.get(DISABLE))
    ctx=webkit_context(base.Gio)
    data["context_checked"]=True
    try:
        original_launch(data,plan,launch_context=ctx)
    finally:
        data["context_local"]=before==(os.environ.get(FORCE),os.environ.get(DISABLE))
        require(data["context_local"],"context-invalid")


def launch(data,plan):
    stage="old" if base.phase=="old" else "new"
    require(no_capture() and not daily.network(base.phase) and base.phase in ("old","reopen"),"unexpected-network")
    parents(plan,stage)
    plan[base.phase]=plan[stage]
    # Original GIO desktop launch and package-window checks. These are WebKit
    # applications: preserve a missing renderer proof as an explicit hold.
    if tx.EXPERIMENT in plan:
        context_launch(data,plan)
    elif plan["commit"] == tx.IMAGE08.split()[1]:
        original_launch(data,plan)
    else:
        # Use the installed Store's exact activation handler. Never set any
        # environment in this lab path; only observe the actual descendants.
        store = runpy.run_path(str(base.STORE), run_name="ming_store_launch_witness")
        entry = store["launch_from_store"]
        helper = store["_web_launch"]()
        trusted = Path("/usr/lib/ming-os/ming_shell/web_launch27.py")
        require(helper and Path(helper.__file__) == trusted == trusted.resolve()
                and trusted.stat().st_uid == 0 and not trusted.stat().st_mode & 0o022
                and helper.ENTRIES[plan[stage]["payload"]["desktop"]["path"]] == Path(plan["executable"]).name,
                "context-invalid")
        if plan.get(tx.GTK_QUIT):
            import desktop_quit
            window=desktop_quit.Window(plan,base.driver["window"])
            base.driver["window"]=window
            try:
                original_launch(data,plan,product_launch=entry)
            finally:
                base.driver["window"]=window.read
        else:
            original_launch(data,plan,product_launch=entry)
        data["installed_store_launch"]=True
    if not data["exited_after_close"]:
        data["closed_after_grace"]=bool(base.driver["wait_for"](lambda:not base.check["vendor_processes"](plan["app"]),11))
    data["residual_processes"]=len(base.check["vendor_processes"](plan["app"]))
    data["profile_observed"]=bool(base.profile(plan["app"]))
    if plan.get(tx.GTK_QUIT):
        # Never overwrite normal close, grace-period or renderer observations.
        desktop_quit.run(base,window,no_capture,parents,daily)


original_launch=base.launch


def main():
    build,app=sys.argv[1:3]
    base.phase,base.plan=guarded(build,app)
    if sys.argv[3:]==["relay"]:
        return base.relay(build,app)
    require(len(sys.argv)==3)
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
        base.check["OWNED_EXECUTABLE_PACKAGES"][app]=base.plan["package"]
        base.ui=runpy.run_path(str(base.ROOT/"vendor_guest.py"),init_globals={
            "Gtk":Gtk,"Atspi":Atspi,"owner":base.owner,"check":base.check})
        base.preflight,base.matching_request,base.launch=preflight,match,launch
        base.prompt_message=lambda phase:daily.ORIGINAL_PROMPT("old" if phase=="old" else "remove")
        Atspi.init()
        time.sleep(5)
        if base.plan["mode"]=="fresh" and base.phase=="cancel":
            require(base.HOME==Path.home()==base.HOME.resolve() and base.HOME.stat().st_uid==os.getuid(),"session-invalid")
            with os.fdopen(os.open(base.MARKER,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as marker:
                marker.write(base.CONTENT)
        session=Session()
        if base.phase=="reopen":
            launch(base.data,base.plan)
            require(base.marker() and not daily.network("reopen") and not base.check["run"]("dpkg","--audit"),"state")
            base.data.update(cold_reopen=True,synthetic_readback=True,marker_retained=True,audit_clean=True)
            base.finish("done")
        GLib.timeout_add(230,session.tick)
        sys.argv=([base.STORE,"--local-deb",str(base.MEDIA/"old.deb")] if base.phase=="old" else [base.STORE])
        runpy.run_path(base.STORE,run_name="__main__")
    except Exception as exc:
        base.failed(exc)


if __name__=="__main__":
    main()
