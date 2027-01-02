"""GTK callback delivery in a private software display, never physical presentation."""
import json
import math
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch


HOME = Path("/home/mingmotion")
OUTPUT = HOME / "proof/motion.json"
ROOT = Path(__file__).resolve().parents[3]
MODES = ("normal", "interrupt", "reopen", "switch_off", "reduced", "lightweight", "restored")


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def isolation():
    require(sys.flags.isolated and sys.platform == "linux" and Path("/.dockerenv").is_file()
            and os.getuid() == os.geteuid() != 0 and pwd.getpwuid(os.getuid()).pw_name == "mingmotion"
            and os.environ.get("MING_DISPOSABLE_MOTION") == "1"
            and os.environ.get("MING_SESSION_DISABLE_POWER_SYSCALL") == "1"
            and not os.environ.get("WAYLAND_DISPLAY") and not Path("/usr/bin/ming-session").exists()
            and OUTPUT.parent.resolve(strict=True) == OUTPUT.parent
            and OUTPUT.parent.stat().st_uid == os.getuid(), "requires the isolated Debian CI account")


def launch():
    isolation()
    require(Path.home() == HOME and not sys.argv[1:]
            and not any(os.getenv(k) for k in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")),
            "ambient desktop disallowed")
    with tempfile.TemporaryDirectory(dir=str(HOME), prefix="motion-") as folder:
        env = dict(os.environ, HOME=folder, XDG_RUNTIME_DIR=folder, GSETTINGS_BACKEND="keyfile",
                   GTK_A11Y="none", GSK_RENDERER="cairo", GDK_BACKEND="x11", GDK_SCALE="1")
        for name in ("DATA", "STATE", "CONFIG", "CACHE"):
            path = Path(folder) / name.lower()
            path.mkdir(mode=0o700)
            env["XDG_" + name + "_HOME"] = str(path)
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x800x24 -dpi 96 -nolisten tcp -noreset",
                        "dbus-run-session", "--", sys.executable, "-IB", __file__, "--private"],
                       env=env, check=True, timeout=165)


def check_display():
    isolation()
    home = Path.home()
    match = re.fullmatch(r":([0-9]+)(?:\.0)?", os.environ.get("DISPLAY", ""))
    require(match and home.parent == HOME and home.name.startswith("motion-")
            and home.resolve(strict=True) == home and os.environ["XDG_RUNTIME_DIR"] == str(home)
            and os.getenv("GSK_RENDERER") == "cairo" and os.getenv("GDK_BACKEND") == "x11"
            and os.getenv("GSETTINGS_BACKEND") == "keyfile" and os.getenv("GDK_SCALE") == "1"
            and all(Path(os.environ["XDG_" + key + "_HOME"]) == home / key.lower()
                    for key in ("DATA", "STATE", "CONFIG", "CACHE")), "wrong private session")
    pid = int(Path("/tmp/.X" + match.group(1) + "-lock").read_text().strip())
    process = Path("/proc") / str(pid)
    require(process.stat().st_uid == os.getuid() and (process / "comm").read_text().strip() == "Xvfb",
            "the virtual display must belong to the test account")


def catalog():
    directory = Path(os.environ["XDG_DATA_HOME"]) / "applications"
    directory.mkdir(mode=0o700)
    names = ["ming-files", "ming-browser", "ming-store", "ming-assistant", "papyrus-workbench",
             "ming-photos", "ming-recorder", "ming-terminal", "ming-settings", "ming-calculator"]
    for i in range(60):
        name = names[i] if i < len(names) else "fixture-%02d" % i
        (directory / (name + ".desktop")).write_text(
            "[Desktop Entry]\nType=Application\nName=测试应用 %02d\nExec=/usr/bin/false\n"
            "Icon=accessories-text-editor\n" % i)
    return directory


def stats(values):
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    n = len(ordered)
    return dict(n=n, min_us=ordered[0], p50_us=ordered[math.ceil(n * .50)-1],
                p95_us=ordered[math.ceil(n * .95)-1], max_us=ordered[-1])


def summarize(rows):
    # Never join timestamps across openings, close/reopen boundaries, or modes.
    gaps = [gap for row in rows for gap in row["interval_us"]]
    return dict(opens=len(rows), ticks=sum(r["ticks"] for r in rows), intervals=stats(gaps),
                intervals_le_20ms=sum(g <= 20000 for g in gaps),
                first_callback=stats([r["first_tick_us"] for r in rows if r["ticks"]]),
                open_to_ready=stats([r["ready_us"] for r in rows if "ready_us" in r]),
                close_to_unmap=stats([r["close_us"] for r in rows]),
                suspended_on_hide=sum(r["suspended"] for r in rows),
                hidden_ticks=sum(r["hidden_ticks"] for r in rows),
                active_interruptions=sum(r.get("interrupted", 0) for r in rows),
                rows=rows)


def pump(ms):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def until(condition):
    end = GLib.get_monotonic_time() + 2500000
    context = GLib.MainContext.default()
    # One guard timer. Do not drive a second frame loop or force a redraw.
    source = GLib.timeout_add(2600, lambda: True)
    try:
        while not condition():
            require(GLib.get_monotonic_time() < end, "widget failed to settle")
            context.iteration(True)
    finally:
        GLib.source_remove(source)


class FadeObserver:
    """Observe the existing tick, preserving its original return and cancellation."""
    def __init__(self, widget):
        self.widget = widget
        self.register = widget.add_tick_callback
        self.unregister = widget.remove_tick_callback
        self.live = set()
        self.peak = self.stale = self.removed = self.total = 0
        self.unmapped = self.unmapped_changes = 0
        self.serial = 0
        self.times = []
        self.levels = []

    def add(self, callback, *args):
        self.serial += 1
        serial = self.serial

        def tick(view, clock, *data):
            now = GLib.get_monotonic_time()
            mapped = view.get_mapped()
            before = view.get_opacity()
            self.total += 1
            if serial != self.serial or handle not in self.live:
                self.stale += 1
            self.times.append(now)
            keep = callback(view, clock, *data)
            if not mapped:
                self.unmapped += 1
                self.unmapped_changes += int(view.get_opacity() != before)
            self.levels.append(round(view.get_opacity() * 1000))
            if not keep:
                self.live.discard(handle)
            return keep

        handle = self.register(tick, *args)
        self.live.add(handle)
        self.peak = max(self.peak, len(self.live))
        return handle

    def remove(self, handle):
        self.unregister(handle)
        self.live.discard(handle)
        self.removed += 1

    def done(self):
        return (not self.live and not getattr(self.widget, "_fade", None)
                and self.widget.get_opacity() >= .999 and self.widget.get_mapped())


def measure(bar, menu, panel, report):
    is_start = panel == "start"
    surface = menu.window if is_start else bar.status.center
    content = menu.panel if is_start else surface.get_child()
    button = bar.left_box.get_first_child() if is_start else bar.status.clock_button
    dismiss = menu.hide if is_start else surface.popdown
    other = bar.status.center if is_start else menu.window
    observer = FadeObserver(content)
    now = GLib.get_monotonic_time
    rows = {mode: [] for mode in MODES}
    settings = Gtk.Settings.get_default()
    require(settings.get_property("gtk-enable-animations"), "normal GTK animations unavailable")

    def preferences(mode):
        appearance = dict(animations=mode != "reduced", lightweight=mode == "lightweight")
        bar.apply_preferences({"appearance": appearance, "dock": {"size_mode": "normal"}})
        require(bool(bar.reduced) == (mode in ("reduced", "lightweight")), "preference readback")

    def cycle(mode):
        require(not surface.get_mapped() and not other.get_mapped(), "overlay left visible")
        observer.times = []
        observer.levels = []
        previous_serial = observer.serial
        start = now()
        button.emit("clicked")
        returned = now() - start
        until(lambda: surface.get_mapped() and content.get_mapped())
        row = dict(dispatch_us=returned, mapped_observed_us=now() - start,
                   opening_opacity_permille=round(content.get_opacity() * 1000))
        if mode in ("interrupt", "switch_off"):
            until(lambda: len(observer.times) >= 2 or observer.done())
            row["interrupted"] = int(bool(observer.live) and content.get_opacity() < .999)
            row["action_us"] = now() - start
            if mode == "switch_off":
                preferences("reduced")
                # Mirror the in-process GTK preference in ShellApplication.
                # No XSETTINGS daemon or user preference store is involved.
                settings.set_property("gtk-enable-animations", False)
                row["synchronous_finish"] = int(observer.done())
                require(row["synchronous_finish"], "disabled fade still scheduled")
        if mode == "reopen":
            require(abs(row["opening_opacity_permille"] - 350) <= 3, "stale initial opacity")
        if mode != "interrupt":
            until(observer.done)
            row["ready_us"] = now() - start
        require(not other.get_mapped(), "overlapping surfaces")
        if is_start:
            require(menu.visible and menu._rows and menu.window.get_focus()
                    in (menu.search_entry, menu.search_entry.get_delegate()), "launcher focus or rows")
        row["opacity_permille"] = round(content.get_opacity() * 1000)
        row["ticks"] = len(observer.times)
        row["interval_us"] = [b - a for a, b in zip(observer.times, observer.times[1:])]
        if observer.times:
            row["first_tick_us"] = observer.times[0] - start
            row["last_tick_us"] = observer.times[-1] - start
        require(all(a <= b for a, b in zip(observer.levels, observer.levels[1:])), "backwards fade")
        if mode in ("reduced", "lightweight"):
            require(observer.serial == previous_serial and not row["ticks"]
                    and row["opening_opacity_permille"] == 1000, "motion disabled but still animated")
        else:
            require(observer.serial == previous_serial + 1 and row["ticks"], "missing animation tick")
        closing = now()
        dismiss()
        until(lambda: not surface.get_mapped() and not content.get_mapped())
        row["close_us"] = now() - closing
        row["suspended"] = int(bool(observer.live or getattr(content, "_fade", None)))
        row["settings_listener"] = int(bool(getattr(content, "_fade_preference", None)))
        opacity = content.get_opacity()
        count = observer.total
        pump(42 if mode == "interrupt" else 25)
        row["hidden_ticks"] = observer.total - count
        row["hidden_opacity_changed"] = int(content.get_opacity() != opacity)
        rows[mode].append(row)
        require(not surface.get_mapped() and not other.get_mapped(), "overlay returned after close")
        require(not is_start or not menu.visible, "launcher remained visible")

    start = now()
    with patch.object(content, "add_tick_callback", new=observer.add), \
            patch.object(content, "remove_tick_callback", new=observer.remove):
        try:
            # XTEST smoke through the real hit target. Keep process launch and
            # physical key timings out of the in-process frame statistics.
            xy = bar.plan.start if is_start else bar.plan.control
            subprocess.run(["xdotool", "mousemove", str(xy[0]), str(xy[1]), "click", "1",
                            "mousemove", "2", "2"], check=True, timeout=4)
            until(observer.done)
            require(observer.total > 0, "missing XTEST animation")
            dismiss()
            until(lambda: not surface.get_mapped())
            pump(100)
            report["xtest_warmup"] = 1
            for _ in range(30):
                cycle("normal")
            for _ in range(15):
                cycle("interrupt")
                cycle("reopen")
            for _ in range(5):
                cycle("switch_off")
                settings.reset_property("gtk-enable-animations")
                require(settings.get_property("gtk-enable-animations"), "GTK did not restore animations")
                preferences("normal")
            for mode, count in (("reduced", 15), ("lightweight", 10), ("restored", 10)):
                preferences(mode)
                for _ in range(count):
                    cycle(mode)
            require(not observer.live and not observer.stale and observer.peak == 1, "stacked callbacks")
            require(all(any(r["interrupted"] for r in rows[mode])
                        for mode in ("interrupt", "switch_off")), "no mid-transition sample")
            require(sum(len(items) for items in rows.values()) == 100, "incomplete openings")
            require(not any(r["hidden_ticks"] for group in rows.values() for r in group),
                    "tick observed after unmap")
            require(not observer.unmapped and not any(
                r["suspended"] or r["settings_listener"] or r["hidden_opacity_changed"]
                for group in rows.values() for r in group), "animation state retained after unmap")
        finally:
            report.update(elapsed_us=now() - start, peak_live=observer.peak, stale_ticks=observer.stale,
                          unmapped_ticks=observer.unmapped, unmapped_changes=observer.unmapped_changes,
                          removed=observer.removed, remaining=len(observer.live),
                          modes={key: summarize(value) for key, value in rows.items()})


def exercise(result):
    from ming_shell import launcher_model, notify_model, status_model, taskbar27
    from ming_shell.menus27 import StartMenu

    directory = catalog()
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    require(app.register(None), "registration failed")
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_toggle_launcher = lambda: app.launcher.toggle(notify=False, debounce=False)
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_show_desktop = lambda: False
    config = {"appearance": {"wallpaper": str(ROOT / "desktop/design/wallpapers/terrace.png")},
              "dock": {"size_mode": "normal"}}

    def read_control(name, **_):
        return dict(ok=True, target="fixture-" + name, level=42 if name == "volume" else 76,
                    label="测试输出" if name == "volume" else "测试显示器", muted=False, minimum=0)

    entries = taskbar27.dock.read_desktop_entries([str(directory)])
    with patch.object(taskbar27.dock, "read_desktop_entries", return_value=entries), \
            patch.object(launcher_model, "applications_dirs", return_value=[str(directory)]), \
            patch.object(taskbar27.status_collect, "read_control", side_effect=read_control), \
            patch.object(taskbar27.status_collect, "write_control") as write, \
            patch.object(taskbar27.dock, "launch_argv", return_value=False) as launch_app:
        bar = app.dock = taskbar27.Taskbar(app, None, config)
        menu = app.launcher = StartMenu(application=app, launcher=Mock(return_value=False))
        service = bar.status.collector
        service.dispatch = Mock(return_value=(False, "blocked"))
        service.snapshot = lambda _: status_model.build_snapshot(
            {"kind": "wired"}, {"available": True, "level": 42, "muted": False},
            {"present": True, "percent": 86, "state": "discharging"}, {"reachable": False})
        try:
            bar.present()
            bar.status.refresh_status()
            require(menu.build(), "launcher unavailable")
            pump(380)
            require(tuple(bar.monitor) == (0, 0, 1280, 800), "unexpected screen")
            result["scale"] = bar.window.get_scale_factor()
            result["cairo"] = int(isinstance(bar.window.get_renderer(), Gsk.CairoRenderer))
            require(result["cairo"] and result["scale"] == 1, "unexpected renderer or scale")
            for control in ("start", "center"):
                report = result[control] = {}
                measure(bar, menu, control, report)
            menu._launcher.assert_not_called()
            launch_app.assert_not_called()
            write.assert_not_called()
            service.dispatch.assert_not_called()
        finally:
            menu.stop()
            bar.stop()


def private_main():
    global GLib, Gio, Gtk, Gsk
    check_display()
    import gi
    for package in ("Gtk", "Gdk", "GdkX11", "Gsk"):
        gi.require_version(package, "4.0")
    from gi.repository import GdkX11, Gio, GLib, Gsk, Gtk
    sys.path.insert(0, str(ROOT / "desktop/shell"))
    Gtk.init()
    start = GLib.get_monotonic_time()
    result = dict(schema=1, passed=0, debian=13, xvfb=1, width=1280, height=800, dpi=96,
                  gtk=[Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version()],
                  callback_errors=0, observed_presentations=0, measured_hardware_refresh=0,
                  synthetic_devices=1, synthetic_apps=60, gesture_to_pixel_measured=0,
                  native_reverse_fade_measured=0)
    previous = sys.excepthook

    def callback_error(kind, value, traceback):
        result["callback_errors"] += 1
        previous(kind, value, traceback)

    sys.excepthook = callback_error
    try:
        exercise(result)
        require(result["callback_errors"] == 0, "uncaught GTK callback")
        result["passed"] = 1
    finally:
        sys.excepthook = previous
        result["elapsed_us"] = GLib.get_monotonic_time() - start
        OUTPUT.write_text(json.dumps(result, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["--private"]:
        private_main()
    else:
        launch()
