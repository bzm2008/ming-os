#!/usr/bin/env python3
"""Run on an isolated Xvfb + dbus-run-session display like native27.py.

The shell, Gtk widgets and signals are real. Only disposable preferences are used.
No active application is launched; the input model uses a synthetic client.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock


def exercise(home):
    root = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(root / "assets"), str(root / "desktop/oobe")]
    from native27 import Gdk, Gio, GLib, Gtk, assert_hits, capture, check_dock, pump, taskbar27, x11
    import ming_dock_layout27
    import ming_oobe
    from ming_shell import dock_model, dock_settings27, oobe_launch

    Gtk.init()
    app = Gtk.Application(application_id="os.ming.Shell")
    assert app.register(None) and not app.get_is_remote()
    app.launcher = app.shell_service = app.notifications = None
    app.apply_show_launcher = app.apply_toggle_launcher = Mock()
    app.apply_show_desktop = Mock()

    def check(bar, mode):
        pump()
        plan = bar.plan
        assert plan.mode == mode, (plan.mode, mode)
        assert len(bar.surfaces) == (3 if mode == "split" else 1)
        assert all(window.get_mapped() == (window in bar.surfaces) for window in bar._windows)
        if mode == "split":
            check_dock(bar)
        else:
            assert bar.left_box.get_root() == bar.status.row.get_root() == bar.window
            assert bar.window.get_child().has_css_class(mode)
            expected = tuple(n * bar.window.get_scale_factor() for n in plan.surface)
            actual = x11.get_geometry(bar.window.ming_xid)
            assert actual == expected, (mode, actual, expected)
            assert_hits(bar.left_box.get_first_child(), bar.window, plan.start, plan.surface)
            assert_hits(bar.status.clock_button, bar.window, plan.control, plan.surface)
            for i, widget in enumerate(bar._buttons):
                assert_hits(widget, bar.window, plan.center(i, bar.separator_before), plan.surface)
        assert bar._items[0].active and bar._items[0].running
        assert bar._items[0].key == "layout-test"
        assert all(w.get_mapped() for w in bar._keyboard_targets())
        assert list(dict(bar._pinned)) == pins

    path = Path(oobe_launch.settings_path())
    assert home in path.parents
    entries = taskbar27.dock.read_desktop_entries()
    chosen = [entry for entry in entries if entry.exec_argv and not entry.hidden
              and entry.type == "Application" and entry.app_id not in dock_model.UNREMOVABLE_APP_IDS]
    sample = dock_model.parse_desktop(
        "[Desktop Entry]\nType=Application\nName=Layout test\nExec=true\n"
        "Icon=utilities-terminal\nStartupWMClass=layout-test\n",
        app_id="layout-test", desktop_file="layout-test.desktop")
    pins = ["layout-test"] + list(dict.fromkeys(entry.app_id for entry in chosen))[:7]
    if len(pins) < 4:
        pins.extend(["layout-second", "layout-third", "layout-fourth"])
    config = {"pinned": pins, "size_mode": "auto", "opacity": 92}
    dock_settings27.write_dock_options(config)
    initial = path.read_bytes()
    bar = app.dock = taskbar27.Taskbar(app, None, {"dock": config})
    bar._entries = [sample] + entries
    bar._read_windows = lambda: [dock_model.WindowInfo(89, wm_class="layout-test")]
    bar._read_active = lambda: 89
    session = Gio.DBusConnection.new_for_address_sync(
        os.environ["DBUS_SESSION_BUS_ADDRESS"],
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None, None)
    result = session.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                               "org.freedesktop.DBus", "RequestName",
                               GLib.Variant("(su)", ("os.ming.OOBE", 4)), GLib.VariantType.new("(u)"),
                               Gio.DBusCallFlags.NONE, 2000, None)
    assert result.unpack() == (1,)
    owner = SimpleNamespace(get_application=lambda: SimpleNamespace(get_dbus_connection=lambda: session))

    def save(mode):
        saved = ming_oobe.record_choice(path, dock_layout=mode)
        return saved["dock"]["layout"] == mode

    window = Gtk.Window(title="任务栏布局")
    window.set_default_size(385, 252)
    picker = ming_dock_layout27.build_picker(owner, initial="split", save=save)
    window.set_child(picker)
    try:
        bar.present()
        window.present()
        check(bar, "split")
        assert "os.ming.OOBE" in bar.preview.clients
        for mode in ("classic", "unified"):
            picker.buttons[mode].set_active(True)
            check(bar, mode)
            capture("dock-preview-" + mode)
            assert path.read_bytes() == initial
            picker.cancel.emit("clicked")
            check(bar, "split")
            assert path.read_bytes() == initial
        picker.buttons["unified"].set_active(True)
        check(bar, "unified")
        picker.confirm.emit("clicked")
        check(bar, "unified")
        assert json.loads(path.read_text())["dock"] == dict(config, layout="unified")
        picker.buttons["classic"].set_active(True)
        check(bar, "classic")
        window.set_visible(False)
        check(bar, "unified")
        window.present()
        pump()
        picker.buttons["split"].set_active(True)
        check(bar, "split")
        session.close_sync(None)
        check(bar, "unified")
        window.destroy()
        for mode in ("split", "classic", "unified"):
            bar.apply_preferences({"dock": dict(config, layout=mode)})
            check(bar, mode)
            capture("dock-live-" + mode)
            assert bar._desktop_key(None, Gdk.KEY_F6, 0, 0)
            host = bar.left_box.get_root()
            keys = SimpleNamespace(get_widget=lambda: host)
            assert bar._overlay_key(keys, Gdk.KEY_End, 0, 0)
            end = list(bar._keyboard_targets())[-1]
            assert end.get_root().get_focus() == end
            assert bar._overlay_key(SimpleNamespace(get_widget=end.get_root), Gdk.KEY_Escape, 0, 0)
            bar.set_visible(False)
            pump()
            assert not any(surface.get_mapped() for surface in bar._windows)
            bar.set_visible(True)
            check(bar, mode)
            bar.status.open_history()
            pump()
            assert bar.status.history.get_mapped()
            bar.status.history.popdown()
        # Real drag/reorder callbacks persist only the new pin order alongside the saved layout.
        original = list(pins)
        bar._on_drag_prepare(None, 0, 0, bar._items[2])
        assert bar._on_drop(None, bar._drag_pin[1], 0, 0, bar._items[1])
        pins[1], pins[2] = pins[2], pins[1]
        assert original != pins
        check(bar, "unified")
        assert json.loads(path.read_text())["dock"] == dict(config, layout="unified", pinned=pins)
        bar.text_factor = 2.0
        bar._reflow()
        check(bar, "unified")
        capture("dock-unified-large-text")
        items = [dock_model.DockItem(str(i), pinned=True) for i in range(60)]
        bar._render(items)
        pump()
        assert bar._items[-1].overflow
        assert bar._items[:-1] + bar._items[-1].folded == items
        print("layout_modes27 OK", bar.monitor, "scale", bar.window.get_scale_factor())
    finally:
        if not session.is_closed():
            session.close_sync(None)
        window.destroy()
        bar.stop()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ming-dock-layout-") as folder:
        os.environ.update(HOME=folder, XDG_CONFIG_HOME=folder + "/config", XDG_CACHE_HOME=folder + "/cache",
                          XDG_STATE_HOME=folder + "/state", XDG_DATA_HOME=folder + "/data",
                          MING_SESSION_DISABLE_POWER_SYSCALL="1", GTK_A11Y="none", GDK_BACKEND="x11")
        exercise(Path(folder))
