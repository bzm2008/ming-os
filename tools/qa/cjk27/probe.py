"""One case, one X server and one GTK process. Never invoke installed applications."""
import faulthandler
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch


LABELS = ("蓝牙管理器", "设置中心", "软件安装", "输入法")


def command(*argv):
    return subprocess.check_output(list(map(str, argv)), timeout=5, universal_newlines=True).strip()


def pump(ms=320):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()
    Gdk.Display.get_default().sync()


def shot(name):
    from PIL import Image
    path = OUT / (name + ".png")
    command("scrot", path)
    with Image.open(path) as image:
        if image.size != SCREEN or image.format != "PNG":
            raise RuntimeError("wrong capture")
        return image.convert("RGB")


def describe(label, window, origin, page, background):
    def rect(widget):
        ok, bounds = widget.compute_bounds(window)
        if not ok:
            raise RuntimeError("unallocated widget")
        return [round(origin[0] + bounds.get_x()), round(origin[1] + bounds.get_y()),
                round(bounds.get_width()), round(bounds.get_height())]

    area = rect(label)
    layout = label.get_layout()
    offset_x, offset_y = label.get_layout_offsets()
    lx, ly = area[0] + offset_x, area[1] + offset_y
    ink, logical = layout.get_pixel_extents()
    value = label.get_text()
    # Use Pango's own debug output. Never dereference the borrowed nested
    # GlyphItem.item.analysis.font through GI during native layout inspection.
    runs, baselines, cells = [], [], []
    save_id = LABELS.index(value)
    metrics.save_zoom(page, area, OUT / f"zoom-{save_id}.png")
    raw = layout.serialize(Pango.LayoutSerializeFlags.OUTPUT).get_data()
    (OUT / f"layout-{save_id}.json").write_bytes(raw)
    shaped = json.loads(raw)
    for line in shaped["output"]["lines"]:
        for run in line["runs"]:
            font = run["font"]
            desc = Pango.FontDescription.from_string(font["description"])
            # pango_font_describe() serializes points. The lab fixes 96 dpi.
            unit = 1 if desc.get_size_is_absolute() else 96 / 72
            runs.append({"font": font["description"], "family": desc.get_family(),
                         "weight": int(desc.get_weight()), "px": desc.get_size() * unit / Pango.SCALE,
                         "byte_offset": run["offset"], "byte_length": run["length"],
                         "checksum": font.get("checksum")})
    iterator = layout.get_iter()
    while True:
        baselines.append(offset_y + iterator.get_baseline() / Pango.SCALE)
        if not iterator.next_line():
            break
    for index, char in enumerate(value):
        cell = layout.index_to_pos(len(value[:index].encode()))
        coords = [lx + round(cell.x / Pango.SCALE), ly + round(cell.y / Pango.SCALE),
                  round(cell.width / Pango.SCALE), round(cell.height / Pango.SCALE)]
        cells.append({"char": char, "box": coords, **metrics.ink_samples(page, background, coords)})
    return {"text": value, "allocation": area, "mapped": label.get_mapped(), "runs": runs,
            "context": label.get_pango_context().get_font_description().to_string(),
            "baselines": baselines, "layout_origin": [lx, ly],
            "raster": metrics.raster_bounds(page, background, area),
            "ink": [lx + ink.x, ly + ink.y, ink.width, ink.height],
            "logical": [lx + logical.x, ly + logical.y, logical.width, logical.height],
            "unknown": layout.get_unknown_glyphs_count(), "ellipsized": layout.is_ellipsized(),
            "cells": cells}


def capture(window, viewport, labels, result):
    from ming_shell import x11
    if window.get_scale_factor() != 1 or sorted(x.get_text() for x in labels) != sorted(LABELS):
        raise RuntimeError("expected all four fixture labels at X11 pixel scale 1")
    origin = x11.get_geometry(GdkX11.X11Surface.get_xid(window.get_surface()))
    ok, view = viewport.compute_bounds(window)
    if not ok or not origin:
        raise RuntimeError("window or viewport missing")
    result["window"] = origin
    # GTK window content coordinates can start inside the client-side frame.
    tx, ty = window.get_surface_transform()
    result["native_transform"] = [tx, ty]
    origin = [origin[0] + tx, origin[1] + ty]
    visible = [round(origin[0] + view.get_x()), round(origin[1] + view.get_y()),
               round(view.get_width()), round(view.get_height())]
    result["viewport"] = visible
    page = shot("page")
    for label in labels:
        label.set_opacity(0)
    pump()
    background = shot("text-hidden")
    for label in labels:
        label.set_opacity(1)
    pump()
    for label in sorted(labels, key=lambda item: LABELS.index(item.get_text())):
        row = describe(label, window, origin, page, background)
        result["labels"].append(row)
        errors = metrics.violations(row, visible)
        if not metrics.inside([0, 0, *SCREEN], row["allocation"]):
            errors.append("outside display")
        result["errors"].extend(row["text"] + " " + error for error in errors)


def start_menu(result):
    from ming_shell import launcher_model, notify_model, status_model, taskbar27
    from ming_shell.menus27 import StartMenu
    directory = Path(os.environ["XDG_DATA_HOME"]) / "applications"
    directory.mkdir()
    icons = ("bluetooth", "preferences-system", "system-software-install", "input-keyboard")
    for i, (label, icon) in enumerate(zip(LABELS, icons)):
        (directory / f"cjk{i}.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName={label}\nExec=/usr/bin/false\nIcon={icon}\n")
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_toggle_launcher = lambda: app.launcher.toggle(debounce=False)
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_show_desktop = lambda: False
    config = {"appearance": {"wallpaper": str(ROOT / "desktop/design/wallpapers/terrace.png")}}
    bar = app.dock = taskbar27.Taskbar(app, None, config)
    menu = app.launcher = StartMenu(application=app, launcher=Mock(return_value=False),
                                    entries_provider=lambda: launcher_model.scan_entries([str(directory)]))
    service = bar.status.collector
    service.dispatch = Mock(return_value=(False, "fixture"))
    service.snapshot = lambda _: status_model.build_snapshot(
        {"kind": "wired"}, {"available": True, "level": 42, "muted": False},
        {"present": False}, {"reachable": False})
    with patch.object(taskbar27.dock, "launch_argv", return_value=False) as launch, \
            patch.object(taskbar27.status_collect, "write_control") as write:
        try:
            bar.present()
            bar.status.refresh_status()
            if not menu.build():
                raise RuntimeError("menu build failed")
            pump()
            command("xdotool", "mousemove", *bar.plan.start, "click", 1, "mousemove", 2, 2)
            pump(450)
            if not menu.visible or not menu._rows:
                raise RuntimeError("start button did not open GTK launcher")
            result["applied_scale"] = bar.text_factor
            capture(menu.window, menu.viewport,
                    [row.get_child().get_last_child() for row in menu._rows], result)
            launch.assert_not_called()
            write.assert_not_called()
            service.dispatch.assert_not_called()
            menu._launcher.assert_not_called()
        finally:
            menu.stop()
            bar.stop()


def settings(result):
    spec = importlib.util.spec_from_file_location("ming_settings", ROOT / "assets/ming-settings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.Adw.init()
    app = module.Adw.Application(application_id="os.ming.Tests.CJK", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    # Select the installed native navigation path without running a session or device services.
    module.os = SimpleNamespace(**vars(os))
    module.os.path = SimpleNamespace(**vars(os.path))
    module.os.path.isfile = lambda path: str(path) == "/usr/bin/ming-shell" or os.path.isfile(path)
    module.run = module.run_async = module.run_capture_async = module.load_device_control = Mock(
        side_effect=RuntimeError("device request forbidden"))
    window = module.MingSettings(app)
    try:
        window.present()
        pump(440)
        if "常用操作" not in window.page_built:
            raise RuntimeError("settings home failed")
        shot("unmodified-home")
        if window.split.get_collapsed():
            window.split.set_show_content(False)
            pump(420)
        shot("unmodified-navigation")
        titles = ("Ming 账户", "安全", "网络与蓝牙", "存储")
        labels = [window.nav_rows[title].get_child().get_last_child() for title in titles]
        result["original_labels"] = [label.get_text() for label in labels]
        for label, value in zip(labels, LABELS):
            label.set_text(value)
        pump()
        result["applied_scale"] = window._scale_factor_ui
        capture(window, window.nav_scroll, labels, result)
        module.run.assert_not_called()
    finally:
        window.destroy()


def main():
    faulthandler.enable()
    global ROOT, OUT, SCREEN, Gtk, Gdk, GdkX11, GLib, Gio, Pango, metrics
    case = "-".join(sys.argv[1:])
    if not (sys.flags.isolated and Path("/.dockerenv").exists() and os.getuid() != 0
            and pwd.getpwuid(os.getuid()).pw_name == "mingcjk" and Path.home().parent == Path("/tmp")
            and os.environ.get("GSETTINGS_BACKEND") == "keyfile" and not os.getenv("WAYLAND_DISPLAY")
            and re.fullmatch(r":\d+", os.environ.get("DISPLAY", ""))
            and re.fullmatch(r"(1366x768|1920x1080)-(100|125|150|200)-(start|settings)-(c04|current)", case)):
        raise SystemExit("isolated GTK lab only")
    screen, percent, page, source = sys.argv[1:]
    ROOT, OUT = Path("/") / source, Path("/proof") / case
    SCREEN = tuple(map(int, screen.split("x")))
    sys.path[:0] = [str(ROOT / "desktop/shell"), str(Path(__file__).resolve().parent)]
    import metrics
    scale = int(percent) / 100
    schema, key = "org.gnome.desktop.interface", "text-scaling-factor"
    command("gsettings", "set", schema, key, str(scale))
    if float(command("gsettings", "get", schema, key)) != scale:
        raise RuntimeError("private scale readback failed")
    import gi
    for library in ("Gdk", "GdkX11", "Gtk"):
        gi.require_version(library, "4.0")
    from gi.repository import Gtk, Gdk, GdkX11, GLib, Gio, Pango
    Gtk.init()
    config = Gtk.Settings.get_default()
    properties = ("gtk-font-name", "gtk-xft-dpi", "gtk-xft-antialias", "gtk-xft-hinting",
                  "gtk-xft-hintstyle", "gtk-xft-rgba", "gtk-font-rendering")
    paths = ("desktop/shell/ming_shell/app_gtk.py", "desktop/shell/ming_shell/menus27.py",
             "desktop/shell/ming_shell/art27/shell.css", "assets/ming-settings.py",
             "assets/ming-app-drawer.py", "tools/iso27/configure")
    result = {"case": case, "scale": scale, "labels": [], "errors": [],
              "files": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
              "pango": Pango.version_string(), "locale": os.environ["LANG"],
              "gtk": {key: config.get_property(key) for key in properties if config.find_property(key)},
              "fc_match": {query: command("fc-match", "-v", query)
                           for query in ("sans-serif:lang=zh-cn", "Noto Sans CJK SC:lang=zh-cn")}}
    hook = sys.excepthook

    def exception(kind, exc, tb):
        result["errors"].append("GTK callback: " + repr(exc))
        hook(kind, exc, tb)

    sys.excepthook = exception
    try:
        (start_menu if page == "start" else settings)(result)
        if result["applied_scale"] != scale:
            result["errors"].append("application did not read requested text scale")
    finally:
        (OUT / "evidence.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n")


if __name__ == "__main__":
    main()
