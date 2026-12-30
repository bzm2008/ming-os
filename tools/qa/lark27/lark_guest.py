"""Drive only the installed GTK Store. No input or screenshots inside a vendor window."""
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lark_scope as cases
import ding_observe as observer
import feishu_tray
import feishu_exit
import guest_tx as desktop
from guest_tx import base, daily, local, quiet, require

STEPS = cases.STEPS
ENTRY = base.ROOT / "lark_guest.py"


def configure():
    desktop.configure("fresh")
    # The desktop transport replaces the brand observer's WebKit categories.
    # brands27.renderer uses its "wps" branch to inspect out-of-package
    # descendants in addition to the package-owned Chromium renderers.
    # Restore the observer's dispatch, not its list of eligible test apps.
    base.ELECTRON = {"workbuddy"}
    base.WEBKIT = local.BRANDS - base.ELECTRON
    require("wps" in base.WEBKIT and "wps" not in cases.TITLES, "renderer")
    daily.STEPS = STEPS
    daily.TITLES = cases.TITLES
    daily.notice_matches = cases.notice
    desktop.tx.TITLES = cases.TITLES
    base.PROBE = ENTRY
    base.PHASES = tuple(STEPS)
    base.EVENTS = tuple(dict.fromkeys(s for seq in STEPS.values() for s in seq))
    base.FLAGS += ("open_clicked", "window_elf", "single_visible_entry", "launch_without_agent")
    base.ERRORS += ("launch-identity", "no-launch", "shadow-entry", "receipt-changed", "helper-scope",
                    "helper-count", "helper-mode", "helper-owner", "helper-file", "helper-process", "helper-exit")
    base.FLAGS += feishu_tray.FLAGS + feishu_exit.FLAGS
    base.COUNTS += feishu_exit.COUNTS
    base.ERRORS += ("tray-scope", "tray-changed", "tray-exit")
    base.FLAGS += ("observation_identity", "ordinary_window_owner", "owner_clean_exit")


def guarded(build, app):
    configure()
    dmi = Path("/sys/class/dmi/id")
    uid = os.getuid()
    require(__debug__ and sys.platform == "linux" and sys.flags.isolated and uid == os.geteuid()
            and 1000 <= uid < 60000 and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path(pwd.getpwuid(uid).pw_dir) == base.HOME and app in cases.TITLES
            and Path(__file__) == ENTRY == ENTRY.resolve()
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and Path("/etc/ming-ota-slot").read_text().strip() == "A" and not Path("/run/live").exists(), "identity")
    for path in (daily.CORE, Path(base.STORE), Path(base.CONTROL), base.ROOT, *base.ROOT.iterdir()):
        require(path.resolve() == path and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022
                and (path == base.ROOT or path.is_file()), "identity")
    phase = (dmi / "product_version").read_text().strip()
    plan = json.loads((base.ROOT / "plan.json").read_bytes())
    machine = (dmi / "product_name").read_text().strip()
    if cases.GUI_EXIT in plan:
        feishu_exit.scope(plan, build)
    if cases.OBSERVE in plan:
        require(machine == cases.OBSERVATION_DMI and build == observer.BUILD and observer.helper(plan), "helper-scope")
    else:
        require(machine == cases.PRODUCT, "identity")
    rec = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(phase in STEPS and app == plan["app"] and plan["mode"] == "fresh" and not plan["legacy"]
            and plan["new"] == plan["old"] and not plan.get("dependencies")
            and rec["profile"] == "release-candidate" and rec["version"] == "27.0.0"
            and rec["architecture"] == "amd64" and rec["release_eligible"] is True
            and rec["xiahai_included"] is False and rec["build_id"] == build
            and rec["source_commit"] == plan["commit"] and re.fullmatch("[a-f0-9]{40}", plan["commit"])
            and re.fullmatch("2700-release-" + plan["commit"][:12] + r"-[0-9]{8}T[0-9]{6}Z", build), "identity")
    if phase == "new":
        for _ in range(40):
            if any(p.name != "lo" for p in Path("/sys/class/net").iterdir()):
                break
            time.sleep(.2)
    require(not daily.network(phase), "unexpected-network")
    return phase, plan


def catalog(plan, core):
    app, new = plan["app"], plan["new"]
    pin = core["BRAND_DEB_PINS"][app]
    store = core["VendorOfficialProvider"]()
    item, resolved = store.get(app), store.resolve(app)
    require(pin["selector"] == plan["selector"] and pin["url"] == plan["url"]
            and item["name"] == cases.TITLES[app] and item["install_method"] == "vendor-deb"
            and pin["package"] == plan["package"] and pin["desktop"] == plan["desktop"]
            and pin["desktop_sha256"] == new["payload"]["desktop"]["sha256"]
            and not item.get("requires_remote_service_consent") and not resolved.get("requires_user_artifact")
            and all(core["matches_brand_deb"](app, row) and base.reviewed_removal_entry(row, plan)
                    and row["download_url"] == plan["url"] and row["download_size"] == new["size"]
                    for row in (item, resolved))
            and resolved["resolved_architecture"] == "amd64" and resolved["resolved_version"] == new["version"]
            and resolved["sha256"] == new["sha256"], "untrusted-provider")
    if app == "feishu":
        require(core["FEISHU_HOSTS"] == set(cases.HOSTS[app][1:]) and "测试版" in item["installation_note"],
                "untrusted-provider")
    return item


def checked_entry(data, plan):
    owned = set(base.check["run"]("dpkg-query", "-L", plan["package"]).splitlines())
    local.entry(plan, owned, data)
    if cases.OBSERVE in plan:
        require(data["helper_modes"] == 1 and base.phase in (*cases.OPEN, "remove"), "helper-count")
        observer.guest_identity(plan, owned, base.single_owner)
        data["observation_identity"] = True
    else:
        require(not data["helper_modes"], "binary-mode")
    visible = [v.get_id() for v in base.Gio.AppInfo.get_all() if v.should_show()
               and (v.get_executable() == plan["executable"] or v.get_id() == plan["desktop"])]
    require(visible == [plan["desktop"]], "shadow-entry")
    data["single_visible_entry"] = True
    return owned


def preflight(data, plan, phase):
    quiet()
    require(desktop.no_capture(), "identity")
    media = base.check["run"]("findmnt", "-rn", "-M", str(base.MEDIA), "-o", "FSTYPE,OPTIONS").split()
    require(len(media) == 2 and media[0] == "iso9660"
            and {"ro", "nosuid", "nodev", "noexec"} <= set(media[1].split(","))
            and list(base.MEDIA.iterdir()) == [base.MEDIA / "empty.txt"]
            and (base.MEDIA / "empty.txt").read_bytes() == cases.TOKEN, "media")
    data.update(no_capture_device=True, media_readonly=True, input_verified=True, fresh_without_deb=True,
                offline=phase != "new", unplanned_process=False)
    plan["vendor"] = catalog(plan, runpy.run_path(str(daily.CORE)))
    require(runpy.run_path(str(daily.CORE.with_name("ming_market27.py")))["title"](plan["vendor"])
            == cases.TITLES[plan["app"]], "bad-catalog")
    data["exact_provider"] = True
    local.staging(data)
    require(data["staging_clean"] and not base.check["run"]("dpkg", "--audit") and base.marker(), "not-clean")
    rows = base.check["journal"](plan["app"])
    if phase in ("cancel", "new"):
        require(not rows and base.check["package_state"](plan["package"]) == {"installed": False}
                and not any(os.path.lexists(p) for p in (plan["executable"],
                    plan["new"]["payload"]["desktop"]["path"], plan["new"]["payload"]["program"]["path"])),
                "not-pristine")
        data["app_absent"] = True
        if phase == "new":
            plan["rx_before"] = desktop.received()
    else:
        require(desktop.success(rows, plan) and daily.same_version(plan, "new"), "readback")
        checked_entry(data, plan)
    if phase == "remove":
        output = base.check["run"]("apt-get", "-s", "--no-download", "--no-auto-remove", "remove", plan["package"])
        require(base.apt_plan(output, plan["package"], None, True), "apt-plan")
        data.update(catalog_hit=True, apt_actions=1, apt_only_target=True)


def window_identity(plan, owned, path):
    executable = Path(path)
    require(local.secure(executable, owned, plan["package"]), "launch-identity")
    with executable.open("rb") as binary:
        require(binary.read(4) == b"\x7fELF", "launch-identity")
    if plan["app"] == "dingtalk":
        expected = plan["inventory"]["elf"].get(str(executable))
        require(expected and base.digest(executable) == expected, "launch-identity")
    else:
        require(base.payload_matches(executable, plan["new"]["payload"]["main"]), "launch-identity")


class Session(desktop.Session):
    def updated(self, age):
        # These exact candidates have an empty dependency delta. Never consent
        # to an unexpected plan or another download.
        if any(w.get_mapped() and isinstance(w, base.Adw.MessageDialog) for w in base.Gtk.Window.list_toplevels()):
            raise RuntimeError("dependency-request")
        super().updated(age)

    def review(self, main):
        if base.phase not in cases.OPEN:
            return super().review(main)
        ui, plan = base.ui, base.plan
        quiet()
        require(not daily.network(base.phase) and not base.owner["session"](self.bus)[1], "inactive")
        labels = ui["labels"](main)
        if not self.search:
            if "正在读取软件目录" in labels:
                return None
            box, = [w for w in ui["mapped"](main) if isinstance(w, base.Gtk.SearchEntry)]
            box.set_text(plan["vendor"]["name"])
            self.search, self.start = True, time.monotonic()
            return None
        desktop.page_state(labels, plan, base.data)
        cards = [w for w in ui["mapped"](main) if isinstance(w, base.Gtk.Button)
                 and w.has_css_class("store-shortcut") and cases.TITLES[plan["app"]] in ui["labels"](w)
                 and ui["button"](w.get_parent(), "打开")]
        if len(cards) == 1 and base.data.get("desk_result_seen"):
            ui["activate"](cards[0])
            return None
        rows = [w for w in ui["mapped"](main) if isinstance(w, base.Adw.ActionRow)
                and getattr(w, "_detail_item", None)]
        if len(rows) != 1:
            return None
        row, = rows
        require(row._detail_item["source_id"] == "vendor-official" and base.reviewed_removal_entry(row._detail_item, plan)
                and base.data.get("desk_result_seen") and base.data.get("desk_title_seen"), "wrong-card")
        launch = ui["button"](row, "打开")
        require(launch and ui["button"](row, "卸载") and daily.same_version(plan, "new"), "no-launch")
        self.owned = checked_entry(base.data, plan)
        self.step, self.start, self.stable = "window", time.monotonic(), None
        base.data["open_clicked"] = True
        base.mark("open")
        ui["activate"](launch)
        return None

    def tick(self):
        if self.step != "window":
            return super().tick()
        try:
            return self.observe_window()
        except Exception as exc:
            base.failed(exc)

    def observe_window(self):
        data, plan, check = base.data, base.plan, base.check
        app = plan["app"]
        require(time.monotonic() - self.start < 55, "no-window")
        require(not daily.network(base.phase) and not base.owner["focused_agent"](), "unsafe-process")
        pids = check["vendor_processes"](app)
        data["process_count"] = max(len(pids), data.get("process_count", 0))
        for pid in pids:
            try:
                cmd = Path("/proc", str(pid), "cmdline").read_bytes()
                require(not base.diagnostics["unsafe_flags"](cmd), "sandbox-disabled")
            except FileNotFoundError:
                continue
        sample = base.driver["window"](app, self.owned)
        if not sample or int(sample[0]) not in pids:
            self.stable = None
            return True
        if self.stable != sample[:2]:
            self.stable, self.since = sample[:2], time.monotonic()
            data["window_ms"] = int(1000 * (self.since - self.start))
            return True
        if time.monotonic() - self.since < 5:
            return True
        pid, wid, size = sample
        window_identity(plan, self.owned, pids[int(pid)])
        data.update(window_stable=True, window_elf=True, owner_executable=True, launch_without_agent=True,
                    width=size[0], height=size[1], sandbox_disabled=False)
        local.renderer(data, pids)
        if app == "feishu":
            stamp = feishu_tray.owner_stamp(int(pid))
        if cases.OBSERVE in plan:
            stamp = observer.process_identity(int(pid), pids[int(pid)], plan)
            data["ordinary_window_owner"] = True
            require(data["renderer_restricted"] and data["renderer_count"] > 0, "renderer")
        require(check["run"]("xdotool", "getwindowpid", wid) == pid and not base.owner["focused_agent"]()
                and not daily.network(base.phase) and check["vendor_processes"](app).get(int(pid)) == pids[int(pid)],
                "launch-identity")
        # Only WM_DELETE_WINDOW on the exact observed XID. No agreement,
        # menu, key, login or kill, including if the window stays open.
        check["run"]("wmctrl", "-i", "-c", wid)
        if cases.OBSERVE in plan:
            data["owner_clean_exit"] = observer.clean_exit(int(pid), stamp)
        data["exited_after_close"] = bool(base.driver["wait_for"](lambda: not check["vendor_processes"](app), 20))
        data["window_closed"] = base.driver["window"](app, self.owned) is None
        data["close_remaining"] = len(check["vendor_processes"](app))
        witness = []
        if app == "feishu" and data["close_remaining"] and data["window_closed"] and data["renderer_restricted"]:
            data.update(feishu_tray.observe(base, int(pid), stamp, self.bus, witness))
        if cases.GUI_EXIT in plan:
            require(feishu_exit.ready(data), "tray-scope")
            feishu_exit.run(base, int(pid), stamp, self.bus, self.owned, witness)
        if cases.OBSERVE in plan:
            require(data["owner_clean_exit"] and data["exited_after_close"] and data["window_closed"]
                    and data["close_remaining"] == 0, "helper-exit")
        require(not daily.network(base.phase) and base.marker() and not check["run"]("dpkg", "--audit"), "state")
        data.update(marker_retained=True, audit_clean=True, cold_reopen=base.phase == "reopen")
        base.mark("launched")
        base.finish("done")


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
        base.check = base.driver["CHECK"]
        base.check["OWNED_EXECUTABLE_PACKAGES"][app] = base.plan["package"]
        base.ui = runpy.run_path(str(base.ROOT / "vendor_guest.py"), init_globals={
            "Gtk": Gtk, "Atspi": Atspi, "owner": base.owner, "check": base.check})
        base.preflight, base.matching_request = preflight, desktop.match
        base.prompt_message = lambda phase: daily.ORIGINAL_PROMPT("remove")
        Atspi.init()
        time.sleep(5)
        if base.phase == "cancel":
            with os.fdopen(os.open(base.MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as marker:
                marker.write(base.CONTENT)
        session = Session()
        GLib.timeout_add(230, session.tick)
        sys.argv = [base.STORE]
        runpy.run_path(base.STORE, run_name="__main__")
    except Exception as exc:
        base.failed(exc)


if __name__ == "__main__":
    main()
