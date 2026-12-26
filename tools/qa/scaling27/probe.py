"""One synthetic display. The only controls operated are the real taskbar and launcher."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch


def check_session():
    home = Path.home()
    if not (sys.flags.isolated and Path("/.dockerenv").is_file()
            and os.getuid() == os.geteuid() != 0
            and pwd.getpwuid(os.getuid()).pw_name == "mingscale"
            and home.parent == Path("/home/mingscale") and home.name.startswith("scale-")
            and Path(os.environ["XDG_RUNTIME_DIR"]) == home
            and os.environ.get("MING_DISPOSABLE_SCALE") == "1"
            and os.environ.get("MING_SESSION_DISABLE_POWER_SYSCALL") == "1"
            and os.environ.get("GSETTINGS_BACKEND") == "keyfile"
            and re.fullmatch(r":\d+", os.environ.get("DISPLAY", ""))
            and not os.getenv("WAYLAND_DISPLAY") and not os.getenv("GDK_DPI_SCALE")
            and os.environ.get("GDK_SCALE") == "1"
            and not Path("/usr/bin/ming-session").exists()):
        raise SystemExit("private Xvfb sessions only")


def command(*args):
    return subprocess.check_output([str(s) for s in args], timeout=8, universal_newlines=True).strip()


def dual_setup():
    # RandR virtual monitors are optional. A large root window alone proves nothing.
    result = []
    for name, shape, output in (("LEFT", "1024/271x768/203+0+0", "screen"),
                                ("RIGHT", "1280/339x800/212+1024+0", "none")):
        proc = subprocess.run(["xrandr", "--setmonitor", name, shape, output],
                              universal_newlines=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=5)
        result.append({"monitor": name, "code": proc.returncode, "diagnostic": proc.stderr[:300]})
    return {"requests": result, "randr": command("xrandr", "--listmonitors")}


def pump(ms=240):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def point(rect):
    x, y, w, h = rect
    return round(x + w / 2), round(y + h / 2)


def rect(widget, parent):
    ok, box = widget.compute_bounds(parent)
    if not ok or min(box.get_width(), box.get_height()) <= 0:
        raise RuntimeError(f"unallocated {widget.get_css_name()} in {parent.get_css_name()}")
    return [round(v) for v in (box.get_x(), box.get_y(), box.get_width(), box.get_height())]


def contains(outer, inner, gap=0):
    x, y, w, h = outer
    a, b, c, d = inner
    return (a >= x + gap and b >= y + gap and a + c <= x + w - gap and b + d <= y + h - gap)


def separate(left, right):
    x, y, w, h = left
    a, b, c, d = right
    return x + w <= a or a + c <= x or y + h <= b or b + d <= y


def save_shot(folder, row, name):
    destination = folder / (row["mode"] + "-" + name + ".png")
    command("scrot", str(destination))
    row["screenshots"][name] = {"file": destination.name,
                                "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()}


def catalog():
    directory = Path(os.environ["XDG_DATA_HOME"]) / "applications"
    directory.mkdir(mode=0o700)
    entries = [
        ("ming-files", "Ming 文件"), ("ming-browser", "若蘅浏览器"), ("ming-store", "应用商店"),
        ("ming-assistant", "铭荼"), ("papyrus-workbench", "Papyrus 文档工作台"),
        ("ming-photos", "照片"), ("ming-recorder", "铭录"), ("ming-terminal", "终端"),
        ("ming-settings", "设置中心"), ("ming-calculator", "铭算"),
    ]
    entries.extend((f"fixture-{i}", f"测试工具 {i:02}") for i in range(50))
    for stem, label in entries:
        (directory / (stem + ".desktop")).write_text(
            f"[Desktop Entry]\nType=Application\nName={label}\nExec=/usr/bin/false\nIcon=accessories-text-editor\n")
    return directory


def check(row, passed, problem):
    if not passed:
        row["violations"].append(problem)


def sample(row, name, widget):
    # Same glyphs in the actual widget's current Pango context for all percentages.
    layout = widget.create_pango_layout("界面文字 Ming 27")
    pixels = tuple(layout.get_pixel_size())
    if min(pixels) <= 0:
        raise RuntimeError("Pango did not measure " + name)
    row["fonts"][name] = {
        "sample_px": pixels, "font": widget.get_pango_context().get_font_description().to_string(),
        "allocation": [widget.get_width(), widget.get_height()]}
    check(row, layout.get_unknown_glyphs_count() == 0, name + " missing glyphs")


def check_label(row, name, widget):
    layout = widget.get_layout()
    width, height = layout.get_pixel_size()
    check(row, not layout.is_ellipsized(), name + " ellipsized")
    check(row, width <= widget.get_width() + 2 and height <= widget.get_height() + 2,
          name + " text clipped")
    check(row, layout.get_unknown_glyphs_count() == 0, name + " missing glyphs")


def check_dock(row, bar):
    plan = bar.plan
    check(row, plan.left[3] == (52 if row["mode"] == "compact" else 60), "wrong dock height")
    raw = [x11.get_geometry(surface.ming_xid) for surface in bar.surfaces]
    row["dock"] = raw
    for segment, expected in zip(raw, [plan.left, plan.middle, plan.right]):
        check(row, segment == expected, "X11 dock geometry differs from layout")
        check(row, contains(bar.monitor, segment), "dock outside monitor")
    check(row, raw[0][0] + raw[0][2] < raw[1][0] and raw[1][0] + raw[1][2] < raw[2][0],
          "dock segments touch")
    check(row, len(bar._buttons) == 10, "ten-item layout missing")
    for item in bar._buttons:
        x, y, w, h = rect(item, bar.window)
        check(row, min(w, h) >= 44 and contains((0, 0, *raw[1][2:]), (x, y, w, h)),
              "dock application hit area clipped")
    sample(row, "tray_clock", bar.status._clock_label)
    check_label(row, "tray clock", bar.status._clock_label)


def check_menu(row, bar, menu, shot):
    command("xdotool", "mousemove", *bar.plan.start, "click", 1, "mousemove", 2, 2)
    pump(320)
    if not menu.visible or not menu._rows:
        raise RuntimeError("start button did not open launcher")
    shot("start")
    window = x11.get_geometry(menu.window.ming_xid)
    panel = rect(menu.panel, menu.window)
    search = rect(menu.search_entry, menu.window)
    viewport = rect(menu.viewport, menu.window)
    footer = rect(menu.footer, menu.window)
    focused = menu.window.get_focus() in (menu.search_entry, menu.search_entry.get_delegate())
    focused_xid = int(command("xdotool", "getwindowfocus", "-f"))
    row["start"] = dict(window=window, panel=panel, search=search, viewport=viewport, footer=footer,
                        gtk_focus=focused, x11_focus=focused_xid == menu.window.ming_xid)
    check(row, focused and row["start"]["x11_focus"], "search field lacks keyboard focus")
    check(row, window == bar.monitor, "launcher on wrong monitor")
    check(row, contains((0, 0, *window[2:]), panel, 12), "start panel outside safe area")
    check(row, window[1] + panel[1] + panel[3] <= bar.plan.left[1] - 10, "launcher overlaps dock")
    check(row, contains(panel, search, 20) and search[3] >= 44, "search focus ring margins")
    check(row, search[1] + search[3] + 6 <= viewport[1] and viewport[1] + viewport[3] <= footer[1],
          "search or footer overlaps content")
    check(row, contains(panel, footer), "launcher footer clipped")
    text = menu.search_entry.get_delegate()
    hint = menu.search_hint
    if hint.get_visible():
        hint_box = rect(hint, menu.window)
        row["start"]["shortcut"] = hint_box
        placeholder = text.create_pango_layout(menu.search_entry.get_property("placeholder-text"))
        check(row, contains(search, hint_box, 5) and not hint.get_can_target(),
              "search shortcut intercepts input or extends past the field")
        check(row, search[0] + 54 + placeholder.get_pixel_size()[0] < hint_box[0],
              "placeholder and shortcut overlap")
    elif bar.plan.text_scale == 1 and bar.plan.panel_width >= 460:
        check(row, False, "missing normal size empty entry hint")
    sample(row, "start_search", text)
    sample(row, "start_heading", menu.app_heading)
    sample(row, "start_app", menu._rows[0].get_child().get_last_child())
    for index, item in enumerate(menu._rows):
        label = item.get_child().get_last_child()
        check_label(row, f"app {index}", label)
        check(row, contains(viewport, rect(item, menu.window)), f"app {index} outside initial viewport")
    # Test the actual input path. Never dispatch an application or a session operation.
    command("xdotool", "type", "Papyrus")
    pump()
    check(row, not hint.get_visible(), "shortcut covers typed text")
    check(row, menu.query == "Papyrus" and len(menu.apps) == 1, "typing did not filter to Papyrus")
    menu.search_entry.set_text("")
    pump()
    menu.apps_link.emit("clicked")
    pump()
    check(row, len(menu._rows) == 60, "fixture registry incomplete")
    adj = menu.viewport.get_vadjustment()
    before = adj.get_value()
    keys_seen = []

    def observe(_controller, key, *_):
        if key in (Gdk.KEY_End, Gdk.KEY_Home):
            keys_seen.append({"name": Gdk.keyval_name(key), "keysym": key})
        return False

    observer = Gtk.EventControllerKey()
    observer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    observer.connect("key-pressed", observe)
    menu.window.add_controller(observer)
    command("xdotool", "key", "End")
    pump()
    last = rect(menu._rows[-1], menu.window)
    row["scroll"] = dict(before=before, after=adj.get_value(), page=adj.get_page_size(),
                         upper=adj.get_upper(), final_row=last, selected=menu.selected_index)
    check(row, adj.get_value() > before and adj.get_upper() > adj.get_page_size(),
          "no vertical scrolling")
    check(row, menu.selected_index == len(menu._rows) - 1 and contains(viewport, last, -1),
          "last app cannot be fully reached")
    check(row, rect(menu.search_entry, menu.window) == search and rect(menu.footer, menu.window) == footer,
          "search or footer moved while scrolling")
    check(row, menu.viewport.get_hadjustment().get_upper() <= viewport[2] + 1,
          "horizontal overflow in app grid")
    for index, item in enumerate(menu._rows):
        check_label(row, f"all apps {index}", item.get_child().get_last_child())
    shot("scroll")
    command("xdotool", "key", "Home")
    pump(140)
    menu.window.remove_controller(observer)
    row["scroll"].update(keys=keys_seen, after_home=adj.get_value(),
                         first_row=rect(menu._rows[0], menu.window), home_selected=menu.selected_index)
    check(row, [key["keysym"] for key in keys_seen] == [Gdk.KEY_End, Gdk.KEY_Home],
          "real End/Home key events did not reach GTK")
    check(row, menu.selected_index == 0 and contains(viewport, rect(menu._rows[0], menu.window), -1),
          "first app cannot be reached after scrolling")
    command("xdotool", "key", "Escape")
    pump(180)
    check(row, not menu.visible, "Escape did not close menu")
    menu.all_apps = False


def check_center(row, bar, shot):
    status = bar.status
    command("xdotool", "mousemove", *bar.plan.control, "click", 1, "mousemove", 2, 2)
    pump(340)
    if not status.center.get_mapped():
        raise RuntimeError("tray did not open control center")
    shot("control")
    popup = status.center.get_surface()
    tray = row["dock"][2]
    px = tray[0] + popup.get_position_x()
    py = tray[1] + popup.get_position_y()
    content = rect(status.center_scroll, status.center)
    # CSS contents have 20px padding + a 1px border. Shadows are not controls.
    x, y, w, h = content
    visual = [px + x - 21, py + y - 21, w + 42, h + 42]
    display_x, display_y, monitor_w, _ = bar.monitor
    row["control"] = dict(surface=x11.get_geometry(popup.get_xid()), content=content, visual=visual,
                          right_gap=display_x + monitor_w - (visual[0] + visual[2]),
                          dock_gap=tray[1] - (visual[1] + visual[3]))
    check(row, contains(bar.monitor, visual, 16), "control center violates monitor margins")
    check(row, row["control"]["dock_gap"] >= 10, "control center overlaps dock")
    check(row, status.center_scroll.get_hadjustment().get_upper() <= w + 1,
          "horizontal overflow in control center")
    check(row, status.center_scroll.get_vadjustment().get_upper() <= h + 1,
          "control center requires outer scrolling")
    sample(row, "control_edit", status.edit.get_child())
    sample(row, "control_tile", status.tile_labels["network"])
    sample(row, "control_battery", status.remaining)
    for field, widget in (("edit", status.edit), ("power", status.power_button), ("battery", status.remaining)):
        check(row, contains(content, rect(widget, status.center), -1), field + " out of view")
    check_label(row, "control edit", status.edit.get_child())
    check_label(row, "battery status", status.remaining)
    check(row, len(status.chosen) == 6, "quick settings missing")
    tiles = {}
    for name in status.chosen:
        widget = status.tiles[name]
        tiles[name] = rect(widget, status.center)
        check(row, contains(content, tiles[name], -1), name + " tile clipped")
        title = status.tile_labels[name].get_parent().get_first_child()
        check_label(row, name + " title", title)
        check_label(row, name + " status", status.tile_labels[name])
    row["control"]["tiles"] = tiles
    for name, (slider, value, handler) in status.sliders.items():
        box = rect(slider, status.center)
        device = rect(status.devices[name], status.center)
        check(row, contains(content, box, -1) and contains(content, device, -1) and separate(box, device),
              name + " slider or output selector clipped")
        check_label(row, name + " readback", value)
        row["control"][name] = dict(slider=box, device=device, value=value.get_text())
    status.center.popdown()
    pump(160)


def check_live(bar, menu, info):
    """Keep the same mapped launcher and query throughout an external settings round trip."""
    sequence = info["live_changes"] = []
    schema, key = "org.gnome.desktop.interface", "text-scaling-factor"
    observer = Gio.Settings.new(schema)
    pump(250)
    command("xdotool", "mousemove", *bar.plan.start, "click", 1, "mousemove", 2, 2)
    pump(300)
    if not menu.visible:
        raise RuntimeError("live switch could not open launcher")
    command("xdotool", "type", "Papyrus")
    pump()
    xid = menu.window.ming_xid
    for i, percent in enumerate((100, 125, 150, 200, 100)):
        row = {"mode": "normal", "percent": percent, "fonts": {}, "violations": [], "screenshots": {}}
        sequence.append(row)
        if i:
            command("gsettings", "set", schema, key, str(percent / 100))
            # The private keyfile backend sends an asynchronous change notification.
            for _ in range(20):
                pump(100)
                if observer.get_double(key) == percent / 100:
                    break
            pump(400)
        row["external_readback"] = float(command("gsettings", "get", schema, key))
        row["process_readback"] = observer.get_double(key)
        check(row, row["external_readback"] == row["process_readback"] == percent / 100,
              "live GSettings readback mismatch")
        check(row, menu.visible and menu.window.get_mapped() and menu.window.ming_xid == xid,
              "launcher was closed or replaced by a settings change")
        check(row, menu.query == "Papyrus" and len(menu.apps) == 1, "live query lost")
        check(row, menu.window.get_focus() in (menu.search_entry, menu.search_entry.get_delegate())
              and int(command("xdotool", "getwindowfocus", "-f")) == xid, "live focus lost")
        check_dock(row, bar)
        first = menu._rows[0]
        title = first.get_child().get_last_child()
        sample(row, "start_heading", menu.app_heading)
        sample(row, "start_search", menu.search_entry.get_delegate())
        sample(row, "start_app", title)
        check_label(row, "live app title", title)
        panel = rect(menu.panel, menu.window)
        search = rect(menu.search_entry, menu.window)
        view = rect(menu.viewport, menu.window)
        footer = rect(menu.footer, menu.window)
        row["geometry"] = dict(panel=panel, search=search, viewport=view, footer=footer,
                               heading=rect(menu.app_heading, menu.window), title=rect(title, menu.window),
                               first_row=rect(first, menu.window))
        monitor = (0, 0, *bar.monitor[2:])
        check(row, contains(monitor, panel, 12) and contains(panel, search, 20)
              and contains(view, row["geometry"]["first_row"], -1) and contains(panel, footer)
              and view[1] + view[3] <= footer[1] and search[1] + search[3] + 6 <= view[1]
              and panel[1] + panel[3] + 10 <= bar.plan.left[1] - bar.monitor[1], "live layout clipped")
        if i:
            start = sequence[0]
            names = ("start_heading", "start_search", "start_app")
            row["larger_labels"] = [name for name in names if
                row["fonts"][name]["sample_px"][1] > start["fonts"][name]["sample_px"][1]]
            row["reflow"] = row["geometry"] != start["geometry"]
            if percent != 100:
                check(row, bool(row["larger_labels"]), "larger text was not measured in the open menu")
                check(row, row["reflow"], "no live reallocation of the open menu")
            else:
                check(row, all(row["fonts"][name]["sample_px"] == start["fonts"][name]["sample_px"]
                               for name in names), "return to baseline font failed")
                check(row, not row["reflow"], "return to baseline geometry failed")
        save_shot(OUTPUT, row, f"live-{i}-{percent}")
    command("xdotool", "key", "Escape")
    pump(180)
    check(sequence[-1], not menu.visible, "Escape failed after live changes")


def exercise(root, info):
    from ming_shell import notify_model, status_model, launcher_model, taskbar27
    from ming_shell.menus27 import StartMenu

    directory = catalog()
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_toggle_launcher = lambda: app.launcher.toggle(debounce=False)
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_show_desktop = lambda: False
    config = {"appearance": {"wallpaper": str(root / "desktop/design/wallpapers/terrace.png")},
              "dock": {"size_mode": "normal" if info["lane"] == "live" else "compact"}}
    settings = Gtk.Settings.get_default()
    if info["lane"] == "gtk-font":
        # This is an explicit intra-process control, never a system preference test.
        settings.set_property("gtk-xft-dpi", round(info["percent"] / 100 * 96 * 1024))
    info["gtk_xft_dpi_1024"] = settings.get_property("gtk-xft-dpi")
    bar = app.dock = taskbar27.Taskbar(app, None, config)
    menu = app.launcher = StartMenu(application=app, launcher=Mock(return_value=False),
                                    entries_provider=lambda: launcher_model.scan_entries([str(directory)]))
    service = bar.status.collector
    service.dispatch = Mock(return_value=(False, "test only"))
    service.snapshot = lambda _: status_model.build_snapshot(
        {"kind": "wired"}, {"available": True, "level": 42, "muted": False},
        {"present": True, "percent": 86, "state": "discharging"}, {"reachable": False})

    def read_control(name, **_):
        return dict(ok=True, target="fixture-" + name, level=42 if name == "volume" else 76,
                    label="测试输出" if name == "volume" else "测试显示器", muted=False, minimum=0)

    with patch.object(taskbar27.status_collect, "read_control", side_effect=read_control), \
            patch.object(taskbar27.status_collect, "write_control") as write, \
            patch.object(taskbar27.dock, "launch_argv", return_value=False) as launch:
        try:
            bar.present()
            bar.status.refresh_status()
            if not menu.build():
                raise RuntimeError("launcher build failed")
            info["monitor"] = bar.monitor
            info["gtk_scale"] = bar.window.get_scale_factor()
            if info["gtk_scale"] != 1:
                raise RuntimeError("unexpected integral window scaling")
            if info["lane"] == "live":
                check_live(bar, menu, info)
            for mode in (() if info["lane"] == "live" else ("compact", "normal")):
                bar.apply_preferences({**config, "dock": {"size_mode": mode}})
                pump(220)
                row = info["dock"][mode] = {"mode": mode, "fonts": {}, "screenshots": {}, "violations": []}

                def shot(name):
                    subset = ((info["percent"], mode) in ((125, "compact"), (150, "normal")) or
                              info["screen"] == "1024x768" and info["percent"] == 200 or
                              info["screen"] == "1280x800" and info["percent"] == 100 or
                              info["lane"] == "dual")
                    if row["violations"] or (subset and (name != "scroll" or info["screen"] == "1024x768")):
                        save_shot(OUTPUT, row, name)

                try:
                    check_dock(row, bar)
                    check_menu(row, bar, menu, shot)
                    check_center(row, bar, shot)
                except Exception:
                    save_shot(OUTPUT, row, "failure")
                    raise
            menu._launcher.assert_not_called()
            launch.assert_not_called()
            write.assert_not_called()
            service.dispatch.assert_not_called()
        finally:
            menu.stop()
            bar.stop()


def main():
    global Gdk, Gtk, GLib, Gio, x11, OUTPUT
    check_session()
    screen, requested, lane = sys.argv[1:]
    identifier = f"{screen}-{lane}-{requested}"
    if not re.fullmatch(r"\d+x\d+-(system|gtk-font|dual|live)-(100|125|150|200)", identifier):
        raise SystemExit("invalid matrix request")
    if identifier != os.environ["MING_SCALE_CASE"]:
        raise SystemExit("case mismatch")
    OUTPUT = Path("/home/mingscale/proof") / identifier
    info = dict(case=identifier, screen=screen, lane=lane, percent=int(requested), dock={}, callbacks=[])
    if lane == "dual":
        info["virtual_monitors"] = dual_setup()
    schema, key = "org.gnome.desktop.interface", "text-scaling-factor"
    command("gsettings", "set", schema, key, str(int(requested) / 100))
    actual = float(command("gsettings", "get", schema, key))
    info["preference"] = actual
    if actual != int(requested) / 100:
        raise RuntimeError("GSettings readback mismatch")
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gdk, GdkX11, Gio, GLib, Gtk
    root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(root / "desktop" / "shell"))
    from ming_shell import x11
    Gtk.init()
    display = Gdk.Display.get_default()
    monitors = display.get_monitors()
    boxes = []
    for i in range(monitors.get_n_items()):
        area = monitors.get_item(i).get_geometry()
        boxes.append([area.x, area.y, area.width, area.height])
    info["monitors"] = boxes
    info["gtk_version"] = [Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version()]
    report = OUTPUT / "measurements.json"

    def record():
        report.write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n")

    if lane == "dual":
        if len(boxes) != 2 or not separate(*boxes) or sorted(boxes) != [[0, 0, 1024, 768], [1024, 0, 1280, 800]]:
            info["dual_status"] = "unsupported: GDK did not expose two separate requested monitors"
            record()
            return
        info["dual_status"] = "two non-overlapping virtual RandR monitors, primary shell only"
    elif boxes != [[0, 0, *map(int, screen.split("x"))]]:
        raise RuntimeError("wrong display geometry " + str(boxes))
    original = sys.excepthook

    def capture(kind, value, tb):
        info["callbacks"].append(kind.__name__)
        original(kind, value, tb)

    sys.excepthook = capture
    try:
        exercise(root, info)
        if info["callbacks"]:
            raise RuntimeError("unhandled GTK callbacks")
    finally:
        sys.excepthook = original
        record()


if __name__ == "__main__":
    main()
