"""Unprivileged, offline brand session. Never click, type into or capture a vendor window."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import domestic_guest as base

require = base.require
ENTRY_SCRIPT = base.ROOT / "vm_guest.py"
ORIGINAL_MATCH = base.matching_request
ORIGINAL_RESULT = base.result
CACHE = base.HOME / ".cache/ming-os/store/local-deb"
APPROVAL = Path("/usr/local/lib/ming-os/ming_apt_plan.py")
BRANDS = {"workbuddy", "dingtalk", "wps", "uuyc"}


def configure():
    # Extend only the QA fixture. No modifications to the Store, desktop or policy.
    base.PHASES = ("old", "retry", "reopen", "remove")
    base.ERRORS += ("runtime-full", "preview", "auto-started", "wrapper", "active-window", "file-changed")
    base.FLAGS += ("relay_active", "mount_active", "staging_clean", "cached_stage", "approval_exact", "request_digest", "uid_verified",
                   "service_active", "socket_active", "service_enabled", "socket_enabled",
                   "window_closed", "launcher_wrapper", "observed_runtime_error",
                   "unplanned_process", "owner_executable", "sandbox_observed")
    base.COUNTS += ("runtime_free_mib", "disk_free_mib", "helper_modes",
                    "webkit_count", "webkit_filtered", "webkit_nnp", "close_remaining")
    base.ELECTRON = {"workbuddy"}
    base.WEBKIT = BRANDS - base.ELECTRON


def approved_name(stem, legacy, approval):
    return bool(re.fullmatch("[a-f0-9]{32}", stem) if legacy else
                re.fullmatch("[a-f0-9]{64}", approval) and re.fullmatch("[a-f0-9]{32}-" + approval, stem))


def stamp(path):
    s = path.lstat()
    return (s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_uid, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def matching_request(plan, phase):
    if phase == "remove":
        return ORIGINAL_MATCH(plan, phase)
    uid = os.getuid()
    runtime = Path("/run/user") / str(uid)
    require(os.environ.get("XDG_RUNTIME_DIR") == str(runtime), "request")
    folders = [runtime / "ming-os/store/local-deb"]
    if not plan["legacy"]:
        folders.append(CACHE)
    paths = [item for folder in folders for item in folder.glob("*.deb")]
    if len(paths) != 1:
        return False
    path, = paths
    if not (path.resolve() == path and path.is_file() and path.stat().st_uid == uid
            and path.stat().st_nlink == 1 and path.stat().st_mode & 0o7777 == 0o600
            and path.parent.stat().st_uid == uid and not path.parent.stat().st_mode & 0o077
            and approved_name(path.stem, plan["legacy"], plan.get("approval", ""))
            and base.owned_pkexec([base.INSTALLER, "install", path])):
        return False
    location = (path, stamp(path))
    if "approved_file" not in plan:
        require(base.verify_file(path, plan["old"]) and location[1] == stamp(path), "file-changed")
        plan["approved_file"] = location
        base.data.update(request_digest=True, cached_stage=path.parent == CACHE, uid_verified=True)
    require(plan["approved_file"] == location, "file-changed")
    return True


def services():
    if base.plan["app"] != "uuyc":
        return
    for kind in ("service", "socket"):
        for attr in ("active", "enabled"):
            value = base.check["run"]("systemctl", "is-" + attr, "uuyc." + kind, allowed=(0, 1, 3, 4))
            base.data[kind + "_" + attr] = value in ("active", "enabled", "enabled-runtime")


def preflight(data, plan, phase):
    check = base.check
    media = check["run"]("findmnt", "-rn", "-M", str(base.MEDIA), "-o", "FSTYPE,OPTIONS").split()
    require(len(media) == 2 and media[0] == "iso9660"
            and {"ro", "nosuid", "nodev", "noexec"} <= set(media[1].split(",")), "media")
    file = base.MEDIA / "old.deb"
    require(base.verify_file(file, plan["old"]), "media")
    data.update(media_readonly=True, offline=True, input_verified=True,
                runtime_free_mib=shutil.disk_usage(os.environ["XDG_RUNTIME_DIR"]).free // 1024**2,
                disk_free_mib=min(100000, shutil.disk_usage("/").free // 1024**2))
    pkg = plan["package"]
    version = plan["old"]["version"]
    expected = (dict(installed=True, architecture="amd64", version=version)
                if phase != "old" else dict(installed=False))
    require(check["package_state"](pkg) == expected and not check["run"]("dpkg", "--audit")
            and not base.owner["focused_agent"](), "not-clean")
    data["unplanned_process"] = bool(check["vendor_processes"](plan["app"]))
    require(not data["unplanned_process"], "auto-started")
    if phase == "reopen":
        return
    removing = phase == "remove"
    if removing:
        selected = [i for i in json.loads(Path(base.CATALOG).read_bytes())["applications"]
                    if i["app_id"] == plan["app"]]
        require(len(selected) == 1 and base.reviewed_removal_entry(selected[0], plan), "bad-catalog")
        plan["name"] = selected[0]["name"]
        data["catalog_hit"] = True
    rows = [] if removing else plan.get("dependencies", [])
    if rows:
        base.cache_preflight(data, rows)
    args = (["--no-auto-remove", "remove", pkg] if removing else
            ["--no-remove", "--no-install-recommends", "install", str(file)])
    sim = subprocess.run(["/usr/bin/apt-get", "-s", "--no-download", *args], timeout=30,
                         env=dict(os.environ, LC_ALL="C"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, errors="replace")
    data["apt_actions"] = len(re.findall(r"^(?:Inst|Remv|Purg|Conf) ", sim.stdout, re.M))
    data["mentioned_libraries"] = [lib for lib in base.LIBS if lib in set(re.findall(r"[\w.+-]+", sim.stdout))]
    require(sim.returncode == 0, base.apt_error(sim.stdout))
    if rows:
        expected = {row["package"]: row["version"] for row in rows}
        expected[pkg] = version
        require(base.cache_plan(sim.stdout, expected), "apt-plan")
        data.update(apt_only_target=False, dependency_plan_exact=True)
    else:
        require(base.apt_plan(sim.stdout, pkg, version, removing), "apt-plan")
        data["apt_only_target"] = True
    if not plan["legacy"] and not removing:
        receipt = runpy.run_path(str(APPROVAL))["preview"](file, pkg, version, local=True)
        require(receipt["ok"] and receipt["download_bytes"] == 0 and not receipt["needs_network"]
                and receipt["primary"]["sha256"] == plan["old"]["sha256"]
                and re.fullmatch("[a-f0-9]{64}", receipt["digest"]), "preview")
        plan["approval"] = hashlib.sha256((receipt["digest"] + ":" + str(receipt["download_bytes"])).encode("ascii")).hexdigest()
        data["approval_exact"] = True


def secure(path, owned, package):
    return (str(path) in owned and path.resolve() == path and path.is_file()
            and path.stat().st_uid == path.stat().st_gid == 0 and not path.stat().st_mode & 0o7022
            and all(p.stat().st_uid == 0 and not p.stat().st_mode & 0o022 for p in path.parents)
            and base.single_owner(path, package))


def entry(plan, owned, data):
    package = plan["package"]
    payload = plan["old"]["payload"]
    desktop = Path("/usr/share/applications") / plan["desktop"]
    program = Path(plan["executable"])
    require(secure(desktop, owned, package) and base.payload_matches(desktop, payload["desktop"])
            and not any(os.path.lexists(root / plan["desktop"]) for root in
                        [Path("/usr/local/share/applications"), base.HOME / ".local/share/applications"]), "desktop-owner")
    require(str(program) in owned and base.single_owner(program, package)
            and program.lstat().st_uid == 0 and os.access(program, os.X_OK)
            and secure(program.resolve(), owned, package)
            and base.payload_matches(program.resolve(), payload["program"]), "binary-owner")
    data["launcher_wrapper"] = payload["program"]["wrapper"]
    require(not payload["program"]["unsafe"], "wrapper")
    info = base.Gio.DesktopAppInfo.new(plan["desktop"])
    require(info and info.get_filename() == str(desktop) and info.should_show()
            and not info.get_boolean("DBusActivatable") and info.get_commandline() == plan["command"]
            and info.get_executable() == str(program)
            and not base.diagnostics["unsafe_flags"](info.get_commandline().encode()), "desktop-command")
    data.update(entry_verified=True, helper_modes=sum(bool(Path(p).stat().st_mode & 0o6000)
                for p in owned if Path(p).is_file() and not Path(p).is_symlink()))
    return info


def renderer(data, pids):
    info = base.driver["renderer_status"](pids, details=True)
    counters = info["process_diagnostics"]
    data.update(renderer_count=info["renderer_count"], filtered=counters["filtered"],
                no_new_privs=counters["no_new_privs"], renderer_unreadable=counters["unreadable"])
    web = base.status_counts(pids, "uuyc")  # descendant WebKitGTK helpers, even outside the vendor tree
    data.update(webkit_count=web["renderer_count"], webkit_filtered=web["filtered"], webkit_nnp=web["no_new_privs"])
    data["sandbox_observed"] = bool(info["renderer_count"] or web["renderer_count"])
    data["renderer_restricted"] = bool(data["sandbox_observed"] and not counters["disabled"]
        and not counters["unreadable"] and counters["renderer_comm"] <= info["renderer_count"]
        and (not info["renderer_count"] or info["renderer_restricted"])
        and (not web["renderer_count"] or web["renderer_restricted"]))


def launch(data, plan):
    app = plan["app"]
    services()
    data["staging_clean"] = not any(list(p.glob("*.deb")) for p in (
        Path(os.environ["XDG_RUNTIME_DIR"]) / "ming-os/store/local-deb", CACHE))
    require(data["staging_clean"], "state")
    owned = set(base.check["run"]("dpkg-query", "-L", plan["package"]).splitlines())
    info = entry(plan, owned, data)
    require(not base.owner["focused_agent"]() and not base.check["vendor_processes"](app), "auto-started")
    start = time.monotonic()
    require(info.launch([], None), "process")
    stable = None
    while time.monotonic() - start < 55:
        time.sleep(.45)
        pids = base.check["vendor_processes"](app)
        data["process_count"] = max(data.get("process_count", 0), len(pids))
        require(not base.owner["focused_agent"](), "agent")
        for pid in pids:
            try:
                require(not base.diagnostics["unsafe_flags"](Path(f"/proc/{pid}/cmdline").read_bytes()), "sandbox-disabled")
            except FileNotFoundError:
                continue
        sample = base.driver["window"](app, owned)
        if not sample or int(sample[0]) not in pids:
            stable = None
            continue
        if stable != sample[:2]:
            stable = sample[:2]
            since = time.monotonic()
            data["window_ms"] = int((since-start)*1000)
            continue
        if time.monotonic() - since < 5:
            continue
        pid, wid, size = sample
        exe = Path(pids[int(pid)])
        require(secure(exe, owned, plan["package"]) and
                (data["launcher_wrapper"] or exe == Path(plan["executable"]).resolve()), "process")
        data.update(owner_executable=True, window_stable=True, width=size[0], height=size[1], sandbox_disabled=False)
        renderer(data, pids)
        require(base.check["run"]("xdotool", "getwindowpid", wid) == pid, "process")
        # WM_DELETE_WINDOW only. Never click a login, agreement or confirmation.
        base.check["run"]("wmctrl", "-i", "-c", wid)
        data["exited_after_close"] = bool(base.driver["wait_for"](lambda: not base.check["vendor_processes"](app), 9))
        data["window_closed"] = base.driver["window"](app, owned) is None
        data["close_remaining"] = len(base.check["vendor_processes"](app))
        base.mark("launched")
        return
    raise RuntimeError("no-window")


class Session(base.Session):
    def readback(self, main, age):
        if age > 2.9 and not base.owner["focused_agent"]() and "service_active" not in base.data:
            services()
        super().readback(main, age)

    def challenge(self, age):
        main = next((w for w in base.Gtk.Window.list_toplevels() if w.get_mapped()
                     and isinstance(w, base.Adw.ApplicationWindow)), None)
        if main and base.phase == "old" and any("运行目录空间不足" in text for text in base.ui["labels"](main)):
            require(not base.owner["focused_agent"]() and not base.check["package_state"](base.plan["package"])["installed"]
                    and not base.check["run"]("dpkg", "--audit") and base.marker(), "state")
            base.data.update(observed_runtime_error=True, audit_clean=True, marker_retained=True)
            raise RuntimeError("runtime-full")
        super().challenge(age)


def guarded(build, app):
    # The imported module must authenticate its own file. The relay separately
    # authenticates the entry script that actually appears in the sender argv.
    require(base.PROBE == base.ROOT / "domestic_guest.py" and app in BRANDS, "identity")
    for source, expected in ((Path(__file__), ENTRY_SCRIPT), (Path(base.__file__), base.PROBE)):
        require(source == source.resolve() == expected and source.is_file() and source.stat().st_uid == 0
                and not source.stat().st_mode & 0o022, "identity")
    return base.guarded(build, app)


def main():
    configure()
    build, app = sys.argv[1:3]
    relay = sys.argv[3:] == ["relay"]
    try:
        observed, base.plan = guarded(build, app)
    except Exception:
        if relay:
            print("MING_BRAND_BOOT:guard-rejected;", flush=True)
        raise SystemExit(1) from None
    base.phase = "old" if observed == "retry" else observed
    if relay:
        base.PROBE = ENTRY_SCRIPT
        print("MING_BRAND_BOOT:guard-verified;", flush=True)
        return base.relay(build, app)
    require(len(sys.argv) == 3 and app in BRANDS)
    base.result = lambda _: ORIGINAL_RESULT(observed)
    if observed == "retry":
        require(base.marker() and app in {"wps", "workbuddy"} and base.plan["legacy"], "state")
        base.MARKER = base.HOME / "brand-retry-document.txt"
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
        for key, unit in (("relay_active", "ming-qa-domestic.service"), ("mount_active", "run-mingdom27.mount")):
            base.data[key] = base.check["run"]("systemctl", "is-active", unit, allowed=(0, 1, 3, 4)) == "active"
        base.check["OWNED_EXECUTABLE_PACKAGES"][app] = base.plan["package"]
        base.ui = runpy.run_path(str(base.ROOT / "vendor_guest.py"), init_globals={
            "Gtk": Gtk, "Atspi": Atspi, "owner": base.owner, "check": base.check})
        base.preflight, base.matching_request, base.launch = preflight, matching_request, launch
        Atspi.init()
        time.sleep(5)
        session = Session()
        if observed == "reopen":
            launch(base.data, base.plan)
            require(base.marker() and set(os.listdir("/sys/class/net")) == {"lo"}, "state")
            base.data.update(marker_retained=True, audit_clean=not base.check["run"]("dpkg", "--audit"))
            base.finish("done")
        GLib.timeout_add(230, session.tick)
        sys.argv = ([base.STORE, "--search=" + base.plan["package"]] if observed == "remove" else
                    [base.STORE, "--local-deb", str(base.MEDIA / "old.deb")])
        runpy.run_path(base.STORE, run_name="__main__")
    except Exception as error:
        base.failed(error)


if __name__ == "__main__":
    main()
