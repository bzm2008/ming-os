"""Actual GTK4 Dock, XTEST pointer and X11 pixels on a disposable software display."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

if not (__debug__ and sys.flags.isolated and os.getuid() and Path("/.dockerenv").is_file()
        and os.environ.get("MING_DISPOSABLE_DOCK") == "1" and os.environ["DISPLAY"].startswith(":")
        and os.environ.get("GSK_RENDERER") == "cairo" and Path.home().parent == Path("/home/docklab")):
    raise SystemExit("Use the isolated Dock workflow only.")

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from PIL import Image
from Xlib import X, display
from Xlib.ext import xtest

repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "desktop/shell"))
from ming_shell import dock_model, dock_settings27, notify_model, oobe_launch, status_model, taskbar27, x11


def pump(ms):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def wait_for(check):
    deadline = time.monotonic() + 3
    while not check():
        assert time.monotonic() < deadline, "timed out"
        pump(10)


def zoom_row():
    # Isolate the actual Settings switch and its async file backend from other
    # pages. No installed shell or real user session is contacted here.
    spec = importlib.util.spec_from_file_location("settings_ui", repo / "assets/ming-settings.py")
    ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui)

    class Owner:
        native_shell = True
        backend_get_async = ui.MingSettings.backend_get_async
        backend_set_async = ui.MingSettings.backend_set_async
        backend_switch_row = ui.MingSettings.backend_switch_row

    row = Owner().backend_switch_row("悬停放大图标", "", "dock.zoom", True)
    wait_for(row.get_sensitive)
    return row


def memory_limit():
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        if Path(path).exists():
            return int(Path(path).read_text())
    raise RuntimeError("missing cgroup memory limit")


def run(layout):
    assert layout in ("split", "classic", "unified")
    Adw.init()
    app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register(None)
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_toggle_launcher = app.apply_show_launcher = app.apply_show_desktop = lambda: False
    ram = int(os.environ["TEST_GIB"])
    assert memory_limit() == ram * 1024**3
    scale = int(os.environ["GDK_SCALE"])
    name = f"{layout}-{ram}GiB-{scale}x"
    proof = Path.home().parent / "proof" / name
    proof.mkdir()
    assert Path.home() in Path(oobe_launch.settings_path()).parents
    dock_settings27.write_dock_options({"layout": layout})
    row = zoom_row()
    assert row.get_active()
    bar = app.dock = taskbar27.Taskbar(app, None, oobe_launch.read_settings())
    bar.status.collector.dispatch = Mock(return_value=(True, "synthetic"))
    bar.status.collector.probe_session = lambda: None
    bar.status.collector._session_raw = {"reachable": True, "methods": list(status_model.CONTRACT_SESSION_METHODS)}
    bus = display.Display()
    root = bus.screen().root
    glyphs = ["app-files", "app-terminal", "app-terminal", "app-terminal", "tea", "app-store"]
    windows = [root.create_window(0, 0, 24, 24, 0, X.CopyFromParent) for _ in glyphs]
    atom = bus.intern_atom("_NET_WM_ICON_GEOMETRY")
    bus.sync()

    def move(x, y):
        xtest.fake_input(bus, X.MotionNotify, x=x, y=y)
        bus.sync()

    def allocations():
        result = []
        for button in bar._buttons:
            ok, box = button.compute_bounds(bar.window)
            assert ok
            result.append((round((box.get_x() + bar.plan.surface[0]) * scale),
                           round((box.get_y() + bar.plan.surface[1]) * scale),
                           round(box.get_width() * scale), round(box.get_height() * scale)))
        return result

    def anchors():
        return [tuple(w.get_full_property(atom, X.AnyPropertyType).value) for w in windows]

    def capture():
        Gdk.Display.get_default().sync()
        data = root.get_image(x, y, width, height, X.ZPixmap, 0xffffff).data
        return Image.frombytes("RGB", (width, height), data, "raw", "BGRX")

    def spans(frame):
        # Only the three terminal glyphs have dark fills. Exclude the green
        # running markers by testing the green channel and cutting the bottom.
        # The terminal title bar's green is 114, its body is darker still.
        # Keep opaque ink, not the antialias fringe that blends differently
        # on the normal and hovered *button* backgrounds in classic mode.
        widths = []
        for xx, yy, ww, hh in stable[1:4]:
            sub = frame.crop((xx - x, 0, xx - x + ww, yy - y + hh - 4 * scale))
            # Detect the terminal's blue body (#344f65 to #1b3346) and
            # title (#547286), excluding both black and white care themes.
            mask = Image.new("L", sub.size)
            mask.putdata([255 if 40<=g<128 and b-g>=12 and g-r>=14 else 0
                          for r,g,b in sub.getdata()])
            box = mask.getbbox()
            assert box and box[1] > 0, ("empty or clipped", box)
            widths.append(box[2] - box[0])
        return widths

    try:
        move(8, 8)
        bar.present()
        pump(660)
        bar.catalog_watch.close()
        bar.art = {f"fixture{i}": glyph for i, glyph in enumerate(glyphs)}
        items = [dock_model.DockItem(key, running=True, count=1, index=i,
                                    name="本地测试", xids=[windows[i].id])
                 for i, key in enumerate(bar.art)]
        bar._render(items)
        # These synthetic clients share a tooltip. Its own X11 popup would
        # occlude the glyphs on a long hold (above or below at the edge).
        # Change just the fixture tips; keep the full X11 root pixel crop.
        for button in bar._buttons:
            button.set_has_tooltip(False)
        pump(360)
        assert bar.plan.mode == layout and bar.window.get_scale_factor() == scale
        x, y, width, height = [n * scale for n in bar.plan.middle]
        surface = tuple(n * scale for n in bar.plan.surface)
        assert x11.get_geometry(bar.window.ming_xid) == surface
        stable = allocations()
        assert stable == anchors() and len(stable) == len(glyphs)
        origin = capture()
        origin.save(proof / "rest.png")
        base = spans(origin)
        bx, by, bw, bh = stable[2]
        profile = "off" if layout == "classic" else ("single" if ram == 2 else "wave")
        assert bar._magnifier.mode == profile, bar._magnifier.mode
        tx, ty = bx + bw // 2, by + bh // 2
        start = time.monotonic()
        move(tx, ty)
        readings, frames = [], []
        while time.monotonic() - start < .35:
            pump(7)
            frame = capture()
            elapsed = round((time.monotonic() - start) * 1000, 2)
            assert allocations() == stable
            readings.append((elapsed, spans(frame)))
            frames.append(frame)
        assert frames
        frames[-1].save(proof / "hover.png")
        peak = readings[-1][1]
        for i, (ms, values) in enumerate(readings):
            if not i or readings[i - 1][1] != values:
                frames[i].save(proof / f"frame-{i:03}-{ms}ms.png")
        summary = dict(name=name, source=os.environ["SOURCE_SHA"], cgroup_bytes=memory_limit(),
                       software_mode=os.environ["MING_UI_RENDER_MODE"], hardware_vm=False,
                       profile=profile, size=bar.plan.icon, surface=surface, allocations=stable,
                       rest_px=base, hover_px=peak, timeline_ms_px=readings)
        print(name, base, peak, profile, flush=True)
        (proof / "measurements.json").write_text(json.dumps(summary, indent=2))
        if profile == "off":
            assert all(values == base for _, values in readings)
        else:
            ratio = peak[1] / base[1]
            assert (1.14 <= ratio <= 1.28 if ram == 2 else 1.24 <= ratio <= 1.39), ratio
            assert any(base[1] < values[1] < peak[1] for _, values in readings), readings
            for i in (0, 2):
                assert (peak[i] > base[i] if profile == "wave" else peak[i] == base[i])
        assert anchors() == stable
        # Real XTEST motion across the button boundary and back. GTK must not
        # change the hit target while the two images are moving.
        for offset in (-2, 2, -2, 2, -2):
            move(bx + bw + offset, ty)
            pump(32)
            assert allocations() == stable
            if profile != "off":
                assert bar._magnifier.current == bar._buttons[2 if offset < 0 else 3]
        move(8, 8)
        pump(290)
        assert spans(capture()) == base and bar._magnifier.current is None
        assert anchors() == stable and x11.get_geometry(bar.window.ming_xid) == surface

        def toggle(active):
            row.set_active(active)
            wait_for(row.get_sensitive)
            data = oobe_launch.read_settings()
            assert data["dock"] == {"layout": layout, "zoom": active}
            bar.apply_preferences(data)
            pump(220)
            assert allocations() == stable

        move(tx, ty)
        pump(260)
        toggle(False)
        assert bar._magnifier.current is None
        assert not zoom_row().get_active()
        move(tx + 3, ty)
        pump(230)
        off = capture()
        off.save(proof / "disabled.png")
        assert spans(off) == base and anchors() == stable
        toggle(True)
        for policy, config in enumerate(({"appearance": {"lightweight": True}}, {"appearance": {"animations": False}},
                       {"care": {"enabled": True, "motion": "normal"}})):
            move(8, 8)
            pump(250)
            bar.apply_preferences({**oobe_launch.read_settings(), **config})
            pump(260)
            resting = capture()
            resting.save(proof / f"policy-{policy}-rest.png")
            move(tx - 2, ty)
            pump(35)
            move(tx + 2, ty)
            pump(220)
            assert bar._magnifier.mode == "off" and bar._magnifier.current is None
            assert allocations() == stable and anchors() == stable
            inactive = capture()
            inactive.save(proof / f"policy-{policy}-hover.png")
            assert spans(inactive) == spans(resting) == base
        bar.apply_preferences(oobe_launch.read_settings())
        move(tx - 3, ty)
        pump(260)
        assert spans(capture()) == peak
        assert anchors() == stable
        summary.update(accepted=True, crossing=True, disabled_px=spans(off),
                       settings_row_readback=True, reduced=True, stationary_anchors=True)
        (proof / "result.json").write_text(json.dumps(summary, indent=2))
    finally:
        bar.stop()
        bus.close()


if __name__ == "__main__":
    run(sys.argv[1])
