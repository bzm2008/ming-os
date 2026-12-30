"""Exercise GTK Store only. No vendor dialog interaction, account, media or screenshots."""
import json
import os
from pathlib import Path
import pwd
import runpy
import stat
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import meeting_scope as case
import guest_tx as desktop
from guest_tx import base, daily, local, quiet, require

ENTRY = base.ROOT / "meeting_guest.py"
STEPS = case.STEPS
ORIGINAL_JOURNAL = base.journal
TITLES = ("腾讯会议", "WemeetApp", "Tencent Meeting")
FLAGS = ("single_visible_entry", "open_clicked", "desktop_activated", "window_elf", "window_title_exact",
         "scripts_verified", "launch_chain", "stable_exit", "ordinary_owner", "no_renderer_observed")


def configure():
    desktop.configure("upgrade")
    daily.TITLES = desktop.tx.TITLES = {case.APP: case.NAME}
    daily.notice_matches = case.notice
    # The shared update readback rechecks parents after dpkg completes.
    desktop.parents = checked_paths
    desktop.success = successful_update
    base.journal = operation_log
    base.WEBKIT = {"wps"}  # brands27.renderer dispatch for observed WebKit descendants
    base.PROBE = ENTRY
    base.PHASES = tuple(STEPS)
    base.EVENTS = tuple(dict.fromkeys(e for events in STEPS.values() for e in events))
    base.FLAGS += FLAGS
    base.COUNTS += ("title_id",)
    base.ERRORS += ("title-changed", "launch-identity", "no-launch", "bad-script", "resident", "unknown-renderer")


def confirmed(rows, plan, stage):
    # A redacted event alone cannot distinguish these two versions.
    return (case.journal_record(rows, stage) and plan["app"] == case.APP and plan["package"] == case.PKG
            and plan[stage]["version"] == case.ARCHIVES[stage][0] and daily.same_version(plan, stage))


def operation_log(plan, phase):
    if phase == "remove":
        return ORIGINAL_JOURNAL(plan, phase)
    path = base.JOURNAL
    if phase != "old" or not path.is_file():
        return False
    statinfo = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(statinfo.st_mode) and statinfo.st_uid == os.getuid()
            and statinfo.st_nlink == 1 and 0 < statinfo.st_size < 1024**2, "readback")
    rows = [json.loads(line, object_pairs_hook=case.unique) for line in path.read_bytes().splitlines() if line]
    hits = [r for r in rows if r.get("provider") == "local-deb" and r.get("app_id") == case.PKG]
    if not hits:
        return False
    require(confirmed(hits, plan, "old"), "readback")
    return True


def successful_update(rows, plan):
    return confirmed(rows, plan, "new")


def guarded(build, app):
    configure()
    dmi = Path("/sys/class/dmi/id")
    uid = os.getuid()
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and 1000 <= uid < 60000
            and uid == os.geteuid() and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path(pwd.getpwuid(uid).pw_dir) == base.HOME and not Path("/run/live").exists()
            and Path("/etc/ming-ota-slot").read_text().strip() == "A"
            and Path(__file__) == ENTRY == ENTRY.resolve() and app == case.APP and build == case.BUILD
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == case.PRODUCT, "identity")
    for p in (daily.CORE, Path(base.STORE), Path(base.CONTROL), Path(base.INSTALLER), base.ROOT, *base.ROOT.iterdir()):
        require(p.resolve() == p and p.stat().st_uid == 0 and not p.stat().st_mode & 0o022
                and (p == base.ROOT or p.is_file() and p.stat().st_nlink == 1), "identity")
    plan = case.validated(base.ROOT / "plan.json")
    rec = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    phase = (dmi / "product_version").read_text().strip()
    require(phase in STEPS and rec["profile"] == "release-candidate" and rec["version"] == "27.0.0"
            and rec["architecture"] == "amd64" and rec["release_eligible"] is True
            and rec["xiahai_included"] is False and rec["build_id"] == build
            and rec["source_commit"] == plan["commit"], "identity")
    if phase == "new":
        for _ in range(40):
            if any(p.name != "lo" for p in Path("/sys/class/net").iterdir()):
                break
            time.sleep(.2)
    require(not daily.network(phase) and desktop.no_capture(), "unexpected-network")
    return phase, plan


def catalog(plan, core):
    require(all(core["redact"](v[0]) == "[REDACTED]" for v in case.ARCHIVES.values()), "bad-catalog")
    provider = core["VendorOfficialProvider"]()
    item, resolved = provider.get(case.APP), provider.resolve(case.APP)
    require(core["VENDOR_AMD64_DEBS"][case.APP] == (case.PKG, plan["new"]["version"], case.URL)
            and case.APP not in core["VENDOR_EXACT_REDIRECTS"] and resolved["sha256"] == plan["new"]["sha256"]
            and resolved["resolved_version"] == plan["new"]["version"]
            and resolved["artifact_filename"] == case.URL.rsplit("/", 1)[1] and resolved["resolved_architecture"] == "amd64"
            and all(base.reviewed_removal_entry(v, plan) and v["name"] == case.NAME and v["download_url"] == case.URL
                    and v["download_size"] == plan["new"]["size"] and v["dependencies"] == case.DEPENDS
                    and v["install_method"] == "vendor-deb" for v in (item, resolved)), "bad-catalog")
    return item


def trusted(path, pin):
    for p in path.parents:
        meta = p.lstat()
        require(p == p.resolve() and stat.S_ISDIR(meta.st_mode) and meta.st_uid == meta.st_gid == 0
                and not meta.st_mode & 0o7022, "parent")
    st = path.lstat()
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == st.st_gid == 0
            and stat.S_IMODE(st.st_mode) == pin["mode"] and base.verify_file(path, pin))


def checked_paths(plan, stage):
    row = plan["pair"][stage]
    require(daily.same_version(plan, stage), "readback")
    for key in case.SCRIPTS:
        path = Path(case.script_path(key))
        pin = row["scripts"].get(key)
        require(trusted(path, pin) if pin else not os.path.lexists(path), "bad-script")
    base.data["scripts_verified"] = True
    owned = set(base.check["run"]("dpkg-query", "-L", case.PKG).splitlines())
    for key, name in case.PATHS.items():
        require(trusted(Path(name), row[key]) and name in owned and base.single_owner(Path(name), case.PKG),
                "binary-owner")
    for path in (base.HOME / ".local/share/applications" / case.DESKTOP, Path("/usr/local/share/applications") / case.DESKTOP,
                 base.HOME / ".local/bin/wemeetapp.sh", Path("/usr/local/bin/wemeetapp.sh")):
        require(not os.path.lexists(path), "desktop-shadow")
    with Path(case.PATHS["main"]).open("rb") as binary:
        require(binary.read(6) == b"\x7fELF\x02\x01", "binary-path")
    require(not any(Path(p).stat().st_mode & 0o6000 for p in owned if Path(p).is_file() and not Path(p).is_symlink()),
            "binary-mode")
    base.data.update(launch_chain=True, ancestors_verified=True)
    return owned


def entry(plan, stage):
    owned = checked_paths(plan, stage)
    info = base.Gio.DesktopAppInfo.new(case.DESKTOP)
    require(info and info.get_filename() == case.PATHS["desktop"] and info.should_show()
            and info.get_executable() == case.PATHS["launcher"] and info.get_commandline() == case.COMMAND
            and not info.get_boolean("DBusActivatable") and not base.diagnostics["unsafe_flags"](case.COMMAND.encode()),
            "desktop-command")
    visible = [v.get_id() for v in base.Gio.AppInfo.get_all() if v.should_show()
               and (v.get_executable() == case.PATHS["launcher"] or v.get_id() == case.DESKTOP)]
    require(visible == [case.DESKTOP], "desktop-shadow")
    base.data.update(entry_verified=True, single_visible_entry=True)
    return info, owned


def preflight(data, plan, phase):
    quiet()
    media = base.check["run"]("findmnt", "-rn", "-M", str(base.MEDIA), "-o", "FSTYPE,OPTIONS").split()
    require(len(media) == 2 and media[0] == "iso9660" and {"ro", "nosuid", "nodev", "noexec"} <= set(media[1].split(","))
            and list(base.MEDIA.iterdir()) == [base.MEDIA / "old.deb"]
            and base.verify_file(base.MEDIA / "old.deb", plan["old"]), "media")
    require(desktop.no_capture() and not daily.network(phase), "unexpected-network")
    data.update(no_capture_device=True, input_verified=True, media_readonly=True, offline=phase != "new",
                unplanned_process=False)
    plan["vendor"] = catalog(plan, runpy.run_path(str(daily.CORE)))
    require(runpy.run_path(str(daily.CORE.with_name("ming_market27.py")))["title"](plan["vendor"]) == case.NAME,
            "bad-catalog")
    data["exact_provider"] = True
    local.staging(data)
    require(data["staging_clean"] and base.marker() and not base.check["run"]("dpkg", "--audit"), "not-clean")
    rows = base.check["journal"](case.APP)
    if phase in ("reopen", "remove"):
        require(desktop.success(rows, plan), "readback")
    else:
        require(not rows, "not-pristine")
    if phase == "old":
        require(not any(os.path.lexists(p) for p in (*case.PATHS.values(), "/opt/wemeet",
                *(case.script_path(s) for s in case.SCRIPTS))), "not-pristine")
        local.preflight(data, plan, phase)
    else:
        checked_paths(plan, "new" if phase in ("reopen", "remove") else "old")
    if phase == "new":
        plan["rx_before"] = desktop.received()
    if phase == "remove":
        output = base.check["run"]("apt-get", "-s", "--no-download", "--no-auto-remove", "remove", case.PKG)
        require(base.apt_plan(output, case.PKG, None, True), "apt-plan")
        data.update(catalog_hit=True, apt_actions=1, apt_only_target=True)


def owner_stamp(pid):
    root = Path("/proc") / str(pid)
    uid = next(s for s in (root / "status").read_text().splitlines() if s.startswith("Uid:"))
    require(set(uid.split()[1:]) == {str(os.getuid())} and os.readlink(root / "exe") == case.PATHS["main"]
            and os.path.samefile(root / "exe", case.PATHS["main"]), "launch-identity")
    return (root / "stat").read_text().rsplit(")", 1)[1].split()[19]


def track(tracked, pids):
    # Include helpers outside /opt and watched descendants even if they
    # reparent before WM close. Keep only PIDs in this disposable session.
    pending = set(pids) | tracked
    tracked.update(pending)
    while pending:
        require(len(tracked) <= 512, "process")
        pid = pending.pop()
        for path in Path(f"/proc/{pid}/task").glob("*/children"):
            try:
                children = set(map(int, path.read_text().split()))
            except (FileNotFoundError, ProcessLookupError):
                continue
            pending.update(children - tracked)
            tracked.update(children)


def observe(owned):
    check, data = base.check, base.data
    start, stable, tracked = time.monotonic(), None, set()
    while time.monotonic() - start < 52:
        require(not daily.network(base.phase) and desktop.no_capture() and not base.owner["focused_agent"](), "unsafe-process")
        pids = check["vendor_processes"](case.APP)
        track(tracked, pids)
        for pid, exe in pids.items():
            try:
                require(exe in owned and not base.diagnostics["unsafe_flags"](Path(f"/proc/{pid}/cmdline").read_bytes()),
                        "sandbox-disabled")
            except (FileNotFoundError, ProcessLookupError):
                continue
        data["process_count"] = max(len(pids), data.get("process_count", 0))
        sample = base.driver["window"](case.APP, owned)
        if sample and pids.get(int(sample[0])) == case.PATHS["main"]:
            pid, wid, size = sample
            identity = pid, wid, owner_stamp(pid)
            if stable != identity:
                stable, since = identity, time.monotonic()
                data["window_ms"] = int(1000 * (since - start))
            elif time.monotonic() - since >= 5:
                break
        else:
            stable = None
        time.sleep(.3)
    else:
        raise RuntimeError("no-window")
    title = check["run"]("xdotool", "getwindowname", wid)
    require(title in TITLES, "title-changed")
    local.renderer(data, pids)
    require(not any(data[k] for k in ("descendants_without_exe", "descendants_unreadable", "renderer_unreadable"))
            and (data["renderer_restricted"] if data["sandbox_observed"] else not data["renderer_comm"]),
            "unknown-renderer")
    data.update(window_stable=True, window_title_exact=True, title_id=TITLES.index(title), ordinary_owner=True,
                no_renderer_observed=not data["sandbox_observed"], window_elf=True, owner_executable=True,
                width=size[0], height=size[1], cold_reopen=base.phase == "reopen", sandbox_disabled=False)
    require(check["run"]("xdotool", "getwindowpid", wid) == pid and stable == (pid, wid, owner_stamp(pid))
            and check["run"]("xdotool", "getwindowname", wid) == title and not base.owner["focused_agent"]()
            and not daily.network(base.phase), "launch-identity")
    # Only request normal window close on the observed user window. No
    # keystroke, menu selection, agreement acceptance, login or kill.
    check["run"]("wmctrl", "-i", "-c", wid)
    clear = None
    end = time.monotonic() + 22
    while time.monotonic() < end:
        remaining = check["vendor_processes"](case.APP)
        track(tracked, remaining)
        if remaining or any(Path(f"/proc/{p}").exists() for p in tracked):
            clear = None
        elif clear is None:
            clear = time.monotonic()
        elif time.monotonic() - clear >= 2:
            break
        time.sleep(.35)
    data["close_remaining"] = len(check["vendor_processes"](case.APP))
    data["window_closed"] = str(int(wid, 16)) not in check["run"]("xdotool", "search", "--onlyvisible",
                                                                  "--pid", pid, allowed=(0, 1)).splitlines()
    data["stable_exit"] = bool(clear and time.monotonic() - clear >= 2 and not data["close_remaining"]
                               and not any(Path(f"/proc/{p}").exists() for p in tracked))
    data["exited_after_close"] = data["stable_exit"] and data["window_closed"]
    require(data["exited_after_close"], "resident")
    require(not daily.network(base.phase) and desktop.no_capture() and base.marker()
            and not check["run"]("dpkg", "--audit"), "state")
    data.update(marker_retained=True, audit_clean=True)
    base.mark("launched")


def launch_old(data, plan):
    require(base.phase == "old" and not daily.network("old") and desktop.no_capture(), "unexpected-network")
    quiet()
    info, owned = entry(plan, "old")
    require(info.launch([], None), "no-launch")
    data["desktop_activated"] = True
    observe(owned)


class Session(desktop.Session):
    def updated(self, age):
        if any(w.get_mapped() and isinstance(w, base.Adw.MessageDialog) for w in base.Gtk.Window.list_toplevels()):
            raise RuntimeError("dependency-request")
        super().updated(age)

    def review(self, main):
        if base.phase != "reopen":
            return super().review(main)
        quiet()
        ui = base.ui
        require(not daily.network("reopen") and desktop.no_capture() and not base.owner["session"](self.bus)[1], "inactive")
        labels = ui["labels"](main)
        if not self.search:
            if "正在读取软件目录" in labels:
                return
            box, = [w for w in ui["mapped"](main) if isinstance(w, base.Gtk.SearchEntry)]
            box.set_text(case.NAME)
            self.search, self.start = True, time.monotonic()
            return
        desktop.page_state(labels, base.plan, base.data)
        cards = [w for w in ui["mapped"](main) if isinstance(w, base.Gtk.Button)
                 and w.has_css_class("store-shortcut") and case.NAME in ui["labels"](w)
                 and ui["button"](w.get_parent(), "打开")]
        if len(cards) == 1 and base.data.get("desk_result_seen"):
            ui["activate"](cards[0])
            return
        rows = [w for w in ui["mapped"](main) if isinstance(w, base.Adw.ActionRow) and getattr(w, "_detail_item", None)]
        if len(rows) != 1:
            return
        row, = rows
        require(row._detail_item["source_id"] == "vendor-official" and base.reviewed_removal_entry(row._detail_item, base.plan)
                and base.data.get("desk_result_seen") and base.data.get("desk_title_seen"), "wrong-card")
        button = ui["button"](row, "打开")
        require(button and ui["button"](row, "卸载"), "no-launch")
        _, owned = entry(base.plan, "new")
        base.mark("open")
        base.data["open_clicked"] = True
        self.step, self.owned, self.start = "opening", owned, time.monotonic()
        ui["activate"](button)

    def tick(self):
        if self.step != "opening":
            return super().tick()
        # GTK Button.activate() may defer "clicked" to the main loop. Yield
        # before observing the new process, without clicking a second time.
        if time.monotonic() - self.start < .8:
            return True
        try:
            observe(self.owned)
            base.finish("done")
        except Exception as exc:
            base.failed(exc)


def main():
    build, app = sys.argv[1:3]
    base.phase, base.plan = guarded(build, app)
    if sys.argv[3:] == ["relay"]:
        return base.relay(build, app)
    require(len(sys.argv) == 3)
    base.data = {}
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("Atspi", "2.0")
        from gi.repository import Gtk, Adw, Gio, GLib, Atspi
        base.Gtk, base.Adw, base.Gio, base.Atspi = Gtk, Adw, Gio, Atspi
        base.owner = runpy.run_path(str(base.ROOT / "owner_guest.py"))
        base.driver = runpy.run_path(str(base.ROOT / "fixture_user.py"))
        base.diagnostics = runpy.run_path(str(base.ROOT / "launch_diagnostics.py"))
        base.check = base.driver["CHECK"]  # Keep prefix checks even for unowned /opt/wemeet executables.
        base.ui = runpy.run_path(str(base.ROOT / "vendor_guest.py"), init_globals={
            "Gtk": Gtk, "Atspi": Atspi, "owner": base.owner, "check": base.check})
        base.preflight, base.matching_request, base.launch = preflight, desktop.match, launch_old
        base.prompt_message = lambda phase: daily.ORIGINAL_PROMPT("old" if phase == "old" else "remove")
        Atspi.init()
        time.sleep(5)
        session = Session()
        GLib.timeout_add(230, session.tick)
        sys.argv = [base.STORE] + (["--local-deb", str(base.MEDIA / "old.deb")] if base.phase == "old" else [])
        runpy.run_path(base.STORE, run_name="__main__")
    except Exception as exc:
        base.failed(exc)


if __name__ == "__main__":
    main()
