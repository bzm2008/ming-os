"""One isolated Xorg dummy server. No live desktop, hardware or package installation."""
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace
from unittest.mock import Mock, patch


HOME = Path("/home/mingdual")
PROOF = HOME / "proof"
REPORT = PROOF / "dual.json"
ROOT = Path(__file__).resolve().parents[3]
DISPLAY = ":93"
AUTH = HOME / "runtime" / "synthetic.Xauthority"
SERVER = "/usr/lib/xorg/Xorg"
RESULT = dict(version=1, status="incomplete", phases=[], commands=[], callbacks=[],
              scope="One Xorg dummy screen, virtual RandR outputs and real GDK X11 widgets. "
                    "Synthetic applications and status. No physical hotplug or mixed-DPI claim.")


class Unsupported(Exception):
    """The private backend could not expose the requested virtual topology."""


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def guard(child=False):
    require(sys.flags.isolated and Path("/.dockerenv").is_file() and
            os.getuid() == os.geteuid() != 0 and pwd.getpwuid(os.getuid()).pw_name == "mingdual" and
            Path.home() == HOME and Path.cwd() == ROOT == Path("/opt/ming-lab") and
            os.getenv("MING_DUMMY_ONLY") == "1" and os.getenv("MING_SESSION_DISABLE_POWER_SYSCALL") == "1"
            and os.getenv("GSETTINGS_BACKEND") == "keyfile" and PROOF.is_dir() and not PROOF.is_symlink(),
            "requires the dedicated unprivileged dual27 container")
    require(not os.getenv("WAYLAND_DISPLAY") and not any(
        any(Path("/dev").glob(name))
        for name in ("dri", "input", "kvm", "nvidia*", "fb*", "tty0", "mem")),
        "physical device paths exposed")
    require(all(not any(Path(name).iterdir()) for name in ("/sys/class", "/sys/devices", "/sys/bus")),
            "unmasked hardware discovery paths")
    process = Path("/proc/self/status").read_text()
    require(re.search(r"^CapEff:\s+0+$", process, re.M) and
            re.search(r"^NoNewPrivs:\s+1$", process, re.M), "unexpected container permissions")
    interfaces = [line.partition(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    require(interfaces == ["lo"], "network is not isolated")
    config = Path("/etc/X11/xorg.conf").read_text()
    require(re.findall(r'^\s*Driver\s+"([^"]+)"', config, re.M) == ["dummy"] and
            'Option "AutoAddDevices" "false"' in config and 'Option "AutoAddGPU" "false"' in config,
            "only a dummy device is allowed")
    if child:
        pid = int(os.environ["MING_DUMMY_PID"])
        require(os.environ["DISPLAY"] == DISPLAY and Path(os.environ["XAUTHORITY"]) == AUTH
                and Path(f"/proc/{pid}/exe").resolve() == Path(SERVER)
                and Path(f"/proc/{pid}").stat().st_uid == os.getuid(), "not the isolated Xorg")
    else:
        require(not os.getenv("DISPLAY") and not os.getenv("DBUS_SESSION_BUS_ADDRESS"),
                "refusing an inherited session")


def publish():
    REPORT.write_text(json.dumps(RESULT, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("dual27", RESULT["status"], RESULT.get("reason", ""), flush=True)


def checked(*args):
    return subprocess.check_output(args, universal_newlines=True, timeout=8).strip()


def randr(*args):
    p = subprocess.run(["xrandr", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, timeout=8)
    RESULT["commands"].append({"args": args, "code": p.returncode, "diagnostic": p.stderr[:600]})
    if p.returncode:
        raise Unsupported("RandR rejected " + " ".join(args) + ": " + p.stderr[:240])


def topology():
    listing = checked("xrandr", "--query")
    monitors = checked("xrandr", "--listactivemonitors")
    boxes = {}
    primary = None
    for name, flag, w, h, x, y in re.findall(
            r"^(DUMMY\d+) connected (primary )?(\d+)x(\d+)\+(\d+)\+(\d+)", listing, re.M):
        boxes[name] = tuple(map(int, (x, y, w, h)))
        if flag:
            primary = name
    return {"outputs": boxes, "primary": primary, "active": monitors}


def configure():
    raw = checked("xrandr", "--query")
    names = re.findall(r"^(\S+)\s+(?:dis)?connected\b", raw, re.M)
    RESULT["initial_outputs"] = names
    if any(not re.fullmatch(r"DUMMY\d+", name) for name in names):
        raise RuntimeError("non-dummy output rejected")
    if not {"DUMMY0", "DUMMY1"}.issubset(names):
        raise Unsupported("dummy driver did not expose a second connector")
    # Explicit mode names avoid any ambiguity between refresh rates or preferred modes.
    definitions = [("QA1280", "83.50 1280 1352 1480 1680 800 803 809 831 -hsync +vsync"),
                   ("QA1024", "65.00 1024 1048 1184 1344 768 771 777 806 -hsync -vsync")]
    for index, (mode, timing) in enumerate(definitions):
        randr("--newmode", mode, *timing.split())
        randr("--addmode", f"DUMMY{index}", mode)
    # The dummy driver discovers an output when it first gets a CRTC. Exercise
    # both connectors, force a full RandR poll and then turn DUMMY1 back off.
    # This is setup only. No preflight geometry can satisfy a live phase.
    randr("--output", "DUMMY0", "--mode", "QA1280", "--primary", "--pos", "1024x0",
          "--output", "DUMMY1", "--mode", "QA1024", "--pos", "0x0")
    RESULT["discovery"] = {"randr": topology(), "fresh_gdk": fresh_gdk()}
    randr("--output", "DUMMY0", "--mode", "QA1280", "--primary", "--pos", "0x0",
          "--output", "DUMMY1", "--off")
    RESULT["prestart"] = topology()


def gdk_layout(display):
    def geometry(monitor):
        area = monitor.get_geometry()
        return area.x, area.y, area.width, area.height
    monitors = display.get_monitors()
    boxes = [geometry(monitors.get_item(i)) for i in range(monitors.get_n_items())]
    primary = getattr(display, "get_primary_monitor", lambda: None)()
    return {"outputs": boxes, "primary": geometry(primary) if primary else None}


def inspect_display():
    guard(child=True)
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gtk, Gdk, GdkX11
    Gtk.init()
    print(json.dumps(gdk_layout(Gdk.Display.get_default())))
    return 0


def fresh_gdk():
    # Diagnostic client only, independent of the persistent GTK/Ming Shell client.
    return json.loads(checked(sys.executable, "-IB", str(Path(__file__).resolve()), "--inspect"))


def phase(name, bar, menu, expected, primary, ids):
    target = expected[primary]
    info = dict(name=name, expected=expected, expected_primary=primary, violations=[],
                screenshots={}, fonts={}, mode="compact" if target[2] < 1160 else "normal")
    RESULT["phases"].append(info)
    display = bar.window.get_display()
    start = time.monotonic()
    info["gdk_events"], info["observations"] = [], []

    def elapsed():
        return round(1000 * (time.monotonic() - start))

    def changed(_model, position, removed, added):
        info["gdk_events"].append(dict(ms=elapsed(), position=position, removed=removed, added=added))

    model = display.get_monitors()
    watcher = model.connect("items-changed", changed)
    try:
        # Poll *before* dispatching pending GDK events. A full --query updates
        # the dummy driver's connected state; --current can return stale data.
        info["randr_initial"] = topology()
        previous = None
        while elapsed() < 6000:
            current = (gdk_layout(display), tuple(bar.monitor))
            if current != previous:
                info["observations"].append(dict(ms=elapsed(), gdk=current[0], shell=current[1]))
                previous = current
            if (sorted(current[0]["outputs"]) == sorted(expected.values()) and
                    current[0]["primary"] in (None, target) and current[1] == target):
                info["converged_ms"] = elapsed()
                break
            if elapsed() >= 1400 and "randr_repoll" not in info:
                info["randr_repoll"] = dict(ms=elapsed(), state=topology())
            qa.pump(80)
        qa.pump(240)
    finally:
        model.disconnect(watcher)
    info["randr"] = topology()
    info["gdk"] = gdk_layout(display)
    info["shell_monitor"] = bar.monitor
    info["xids"] = [surface.ming_xid for surface in bar.surfaces]
    print("dual27", name, info["randr"], info["gdk"], bar.monitor, flush=True)
    if (sorted(info["gdk"]["outputs"]) != sorted(expected.values()) or
            info["gdk"]["primary"] not in (None, target) or bar.monitor != target):
        info["fresh_gdk_diagnostic"] = fresh_gdk()
        qa.save_shot(PROOF, info, name + "-not-converged")
    if info["randr"]["outputs"] != expected or info["randr"]["primary"] != primary:
        raise Unsupported(name + ": requested output geometry not confirmed by RandR")
    if sorted(info["gdk"]["outputs"]) != sorted(expected.values()):
        raise Unsupported(name + ": GDK did not enumerate the requested monitor rectangles")
    if info["gdk"]["primary"] not in (None, target):
        raise Unsupported(name + ": GDK did not propagate the RandR primary change")
    require(bar.monitor == target, name + ": shell stayed on the wrong monitor")
    require(ids == info["xids"], name + ": shell surfaces were replaced")
    if len(expected) == 2:
        require(qa.separate(*expected.values()), "mirrored outputs cannot count as dual")
    info["desktop"] = x11.get_geometry(bar.desktop.window.ming_xid)
    info["workarea_reservation"] = x11.read_cardinal_array("_NET_WM_STRUT_PARTIAL", bar._xid)
    qa.check(info, info["desktop"] == target, "desktop surface outside primary")
    qa.check(info, info["workarea_reservation"] == bar.plan.strut(), "stale dock reservation")
    qa.check_dock(info, bar)
    require(all(qa.contains(target, segment) for segment in info["dock"]), "unsafe test click location")
    if menu.visible:
        # No restart or manual reflow: the production display watcher must refit this window.
        info["menu_after_detach"] = x11.get_geometry(menu.window.ming_xid)
        qa.check(info, info["menu_after_detach"] == target, "open menu did not follow the primary")
        qa.check(info, menu.query == "Papyrus", "query lost on output removal")
        qa.check(info, menu.window.get_focus() in (menu.search_entry, menu.search_entry.get_delegate()),
                 "keyboard focus lost on output removal")
        qa.save_shot(PROOF, info, name + "-live-menu")
        menu.search_entry.set_text("")
        qa.pump()
        checked("xdotool", "key", "Escape")
        qa.pump()
        require(not menu.visible, "previous menu did not close")
    def capture(which):
        if which != "scroll":
            qa.save_shot(PROOF, info, name + "-" + which)
    qa.check_menu(info, bar, menu, capture)
    qa.check_center(info, bar, capture)
    # Popup shadows may cross a monitor edge, the clickable surface may not.
    for key, area in expected.items():
        if key != primary:
            qa.check(info, qa.separate(area, info["control"]["visual"]), "control overlaps secondary")
            qa.check(info, all(qa.separate(area, part) for part in info["dock"]), "dock overlaps secondary")
    require(not info["violations"], f"{name}: {info['violations']}")
    info["verified"] = True
    publish()


def exercise():
    global qa, x11
    configure()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gdk, GdkX11, Gio, GLib, Gtk
    sys.path.insert(0, str(ROOT / "desktop/shell"))
    sys.path.insert(0, str(ROOT / "tools/qa/scaling27"))
    from ming_shell import notify_model, status_model, launcher_model, taskbar27, x11
    from ming_shell.menus27 import StartMenu
    import probe as qa
    # Reuse the existing assertions, with this container's independent runtime guard.
    qa.Gtk, qa.Gdk, qa.GLib, qa.x11 = Gtk, Gdk, GLib, x11
    Gtk.init()
    directory = qa.catalog()
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.shell_service = None
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.apply_toggle_launcher = lambda: app.launcher.toggle(debounce=False)
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_show_desktop = lambda: False
    config = {"appearance": {"wallpaper": str(ROOT / "desktop/design/wallpapers/terrace.png")}}
    bar = app.dock = taskbar27.Taskbar(app, None, config)
    menu = app.launcher = StartMenu(application=app, launcher=Mock(return_value=False),
                                    entries_provider=lambda: launcher_model.scan_entries([str(directory)]))
    collector = bar.status.collector
    collector.dispatch = Mock(return_value=(False, "unavailable"))
    # check_center measures the battery label. Exercise the visible state using
    # the same synthetic supply as scaling27; never query a physical device.
    battery = {"present": True, "percent": 86, "state": "discharging"}
    RESULT["synthetic_battery"] = battery
    collector.snapshot = lambda _: status_model.build_snapshot(
        {"kind": "disconnected"}, {"available": False}, battery, {"reachable": False})
    with patch.object(taskbar27.status_collect, "read_control", return_value={"ok": False}), \
            patch.object(taskbar27.status_collect, "write_control") as write, \
            patch.object(taskbar27.dock, "launch_argv", return_value=False) as launch:
        try:
            bar.present()
            bar.status.refresh_status()
            require(bar.status.battery_line.get_visible() and bool(bar.status.remaining.get_text()),
                    "synthetic battery status not applied")
            require(menu.build(), "launcher did not build")
            ids = [surface.ming_xid for surface in bar.surfaces]
            single = {"DUMMY0": (0, 0, 1280, 800)}
            dual = {"DUMMY0": (1024, 0, 1280, 800), "DUMMY1": (0, 0, 1024, 768)}
            phase("single", bar, menu, single, "DUMMY0", ids)
            randr("--output", "DUMMY0", "--mode", "QA1280", "--primary", "--pos", "1024x0",
                  "--output", "DUMMY1", "--mode", "QA1024", "--pos", "0x0")
            phase("attach-left", bar, menu, dual, "DUMMY0", ids)
            randr("--output", "DUMMY1", "--primary")
            phase("switch-primary", bar, menu, dual, "DUMMY1", ids)
            randr("--output", "DUMMY0", "--primary")
            phase("restore-primary", bar, menu, dual, "DUMMY0", ids)

            # Keep the launcher open during the output change. No manual GTK layout calls.
            checked("xdotool", "mousemove", *map(str, bar.plan.start), "click", "1")
            qa.pump(320)
            checked("xdotool", "type", "Papyrus")
            qa.pump()
            require(menu.visible and menu.query == "Papyrus", "pre-detach search not ready")
            randr("--output", "DUMMY1", "--off", "--output", "DUMMY0",
                  "--mode", "QA1280", "--primary", "--pos", "0x0")
            phase("detach-left", bar, menu, single, "DUMMY0", ids)
            require("menu_after_detach" in RESULT["phases"][-1], "open menu was lost on detach")
            menu._launcher.assert_not_called()
            launch.assert_not_called()
            write.assert_not_called()
            collector.dispatch.assert_not_called()
        finally:
            menu.stop()
            bar.stop()
    require(not RESULT["callbacks"], "unhandled GTK callbacks")
    RESULT["status"] = "verified"
    publish()


def session():
    guard(child=True)
    original = sys.excepthook

    def record(kind, value, tb):
        RESULT["callbacks"].append(kind.__name__)
        original(kind, value, tb)

    sys.excepthook = record
    try:
        exercise()
    except Unsupported as exc:
        RESULT["status"] = "unsupported"
        RESULT["reason"] = str(exc)
        publish()
        return 77
    except Exception as exc:
        RESULT["status"] = "failed"
        RESULT["reason"] = str(exc)
        publish()
        traceback.print_exc()
        return 1
    finally:
        sys.excepthook = original
    return 0


def run():
    guard()
    os.umask(0o077)
    for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        Path(os.environ[key]).mkdir(mode=0o700, parents=True, exist_ok=True)
    # Private authentication for this container's one Unix-domain X server.
    AUTH.touch(mode=0o600, exist_ok=False)
    subprocess.run(["xauth", "-q", "-f", str(AUTH)], check=True, timeout=5,
                   input=f"add {DISPLAY} . {os.urandom(16).hex()}\n", universal_newlines=True)
    env = dict(os.environ, DISPLAY=DISPLAY, XAUTHORITY=str(AUTH))
    output = HOME / "runtime" / "xorg-output.log"
    with output.open("w") as stream:
        server = subprocess.Popen([SERVER, DISPLAY, "-nolisten", "tcp", "-noreset",
                                   "-novtswitch", "-sharevts", "-extension", "GLX",
                                   "-auth", str(AUTH)], env=env, stdout=stream, stderr=stream)
    try:
        for _ in range(100):
            if server.poll() is not None:
                break
            probe = subprocess.run(["xrandr", "--query"], env=env, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=5)
            if not probe.returncode:
                return subprocess.run(["dbus-run-session", "--", sys.executable, "-IB",
                                       str(Path(__file__).resolve()), "--session"],
                                      env=dict(env, MING_DUMMY_PID=str(server.pid)), timeout=140).returncode
            time.sleep(.1)
        RESULT.update(status="unsupported", reason="Unprivileged dummy Xorg not available")
        publish()
        return 77
    finally:
        if server.poll() is None:
            server.terminate()
            server.wait(timeout=10)
        messages = []
        for path in (output, HOME / ".local/share/xorg/Xorg.93.log"):
            if path.is_file():
                messages.extend(line for line in path.read_text(errors="replace").splitlines()
                                if "(EE)" in line or "(WW)" in line or "DUMMY(0)" in line
                                or "Fatal server error" in line or "Using config file" in line)
        (PROOF / "xorg-summary.txt").write_text("\n".join(messages[:120]) + "\n")
        print("\n".join(line for line in messages if "(EE)" in line)[:2000], flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--inspect"]:
        sys.exit(inspect_display())
    sys.exit(session() if sys.argv[1:] == ["--session"] else run())
