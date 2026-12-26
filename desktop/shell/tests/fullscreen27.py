#!/usr/bin/env python3
"""Opt-in native X11 test. Starts its own Xvfb, session bus, WM and temporary HOME.

MING_UI_EVIDENCE_DIR=/tmp/screens python3 desktop/shell/tests/fullscreen27.py
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def run_isolated():
    for geometry in ("1024x768", "1440x900"):
        with tempfile.TemporaryDirectory(prefix="ming-fullscreen-") as home:
            env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home + "/.config",
                       XDG_CACHE_HOME=home + "/.cache", XDG_DATA_HOME=home + "/.local/share",
                       GSK_RENDERER="cairo", GDK_BACKEND="x11", GTK_A11Y="none",
                       PYTHONDONTWRITEBYTECODE="1", MING_SESSION_DISABLE_POWER_SYSCALL="1")
            for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "MING_SHELL_LAYOUT"):
                env.pop(key, None)
            config = Path(home) / ".config/ming/settings.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"oobe": {"completed": True}}))
            subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 %sx24" % geometry,
                            "dbus-run-session", "--", sys.executable, "-c",
                            "import runpy,sys; runpy.run_path(sys.argv[1])['exercise']()", __file__],
                           env=env, check=True, timeout=60)


def exercise():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11, GLib, Gtk
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ming_shell import app_gtk, dock, dock_updates27, taskbar27, x11

    def pump(ms):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, loop.quit)
        loop.run()

    def wait(reason, condition, timeout=3):
        start = time.monotonic()
        while not condition():
            assert time.monotonic() - start < timeout, reason
            pump(25)

    def xdo(*args):
        subprocess.run(["xdotool", *map(str, args)], check=True, timeout=4)

    def capture(name):
        directory = os.environ.get("MING_UI_EVIDENCE_DIR")
        if directory:
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            target = path / ("%s-%dx%d.png" % (name, width, height))
            subprocess.run(["import", "-window", "root", str(target)], check=True, timeout=10)

    def publish(**fields):
        path = dock_updates27.cache_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(schema=1, status="ready", **fields)))
        tmp.replace(path)

    def mapped(expected):
        return all(surface.get_mapped() == expected for surface in bar.surfaces)

    def strut():
        return x11.read_cardinal_array(dock.NET_WM_STRUT_PARTIAL, bar._xid)

    wm = subprocess.Popen(["ming-wm"])
    try:
        wait("ming-wm did not start", lambda: x11.read_cardinal_array("_NET_WORKAREA"))
        Gtk.init()
        app = app_gtk.ShellApplication()
        assert app.register(None)
        app.activate()
        pump(450)
        bar = app.dock
        assert isinstance(bar, taskbar27.Taskbar) and wm.poll() is None
        _, _, width, height = bar.monitor
        status = bar.status
        assert not status.update_button.get_visible()
        publish(count=3, apps=[{"label": name} for name in ("铭录", "铭荼", "浏览器")])
        wait("missing update badge", status.update_button.get_visible)
        assert status.update_count.get_text() == "3" and not status.updates.get_visible()
        pump(250)
        capture("updates-badge")
        status.update_button.emit("clicked")
        pump(300)
        assert status.updates.get_mapped() and "3 个应用" in status.summary.title
        capture("updates-apps")
        publish(count=1, apps=[], system_version="27.0.0 Beta 1")
        wait("missing system update", lambda: status.summary and "系统" in status.summary.title)
        pump(300)
        capture("updates-system")
        publish(count=0, apps=[])
        wait("stale update badge", lambda: not status.update_button.get_visible())
        pump(300)
        assert not status.updates.get_mapped()

        client = Gtk.Window(title="Ming OS · 全屏测试")
        client.set_default_size(580, 360)
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                        halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        panel.append(Gtk.Label(label="Ming OS 27", css_classes=["title-1"]))
        panel.append(Gtk.Label(label="全屏窗口测试　·　Super + H 唤出任务栏"))
        client.set_child(panel)
        client.present()
        pump(400)
        xid = GdkX11.X11Surface.get_xid(client.get_surface())
        client.maximize()
        wait("maximize", client.is_maximized)
        pump(500)
        assert mapped(True) and strut() == bar.plan.strut()
        assert x11.get_geometry(xid)[3] <= bar.plan.middle[1]
        capture("dock-maximized")
        xdo("mousemove", width // 2, height // 2)
        client.fullscreen()
        wait("hide all three surfaces", lambda: app.shell_state.fullscreen_count and mapped(False))
        full = x11.get_geometry(xid)
        assert full[2:] == (width, height) and strut() == [0] * 12
        capture("dock-fullscreen")
        xdo("mousemove", width // 2, height - 1)
        pump(150)
        assert mapped(False)
        wait("edge dwell", lambda: mapped(True))
        pump(180)
        assert strut() == [0] * 12 and x11.get_geometry(xid) == full
        capture("dock-overlay")
        status.open_center()
        pump(180)
        xdo("mousemove", width // 2, height // 2)
        pump(1050)
        assert mapped(True) and status.center.get_mapped()
        capture("dock-fullscreen-controls")
        status.center.popdown()
        pump(450)
        assert mapped(True)
        wait("leave timeout", lambda: mapped(False))
        xdo("key", "Super_L+h")
        wait("Super+H reveal", lambda: mapped(True))
        assert app.shell_service.visibility.intent
        xdo("key", "Escape")
        wait("Esc hides overlay", lambda: mapped(False), 0.6)
        assert x11.get_geometry(xid) == full and app.shell_state.fullscreen_count
        bar.reveal.edge_enabled = False
        xdo("mousemove", width // 2, height - 1)
        pump(550)
        assert mapped(False)
        xdo("key", "Super_L+h")
        wait("manual reveal when edge disabled", lambda: mapped(True))
        client.unfullscreen()
        wait("restore reservation", lambda: not app.shell_state.fullscreen_count
             and mapped(True) and strut() == bar.plan.strut())
        xdo("key", "Super_L+h")
        wait("manual hide", lambda: mapped(False))
        assert not app.shell_service.visibility.intent
        client.fullscreen()
        wait("re-enter fullscreen", lambda: app.shell_state.fullscreen_count)
        xdo("key", "Super_L+h")
        wait("reveal while normally hidden", lambda: mapped(True))
        client.unfullscreen()
        wait("restore hidden preference", lambda: not app.shell_state.fullscreen_count and mapped(False))
        assert not app.shell_service.visibility.intent and wm.poll() is None
        client.destroy()
        bar.status.stop_clock()
        bar.status.stop_status()
        bar.stop()
        print("fullscreen27 OK", width, height, "fullscreen_no_resize", full)
    finally:
        wm.terminate()
        wm.wait(timeout=5)


if __name__ == "__main__":
    run_isolated()
