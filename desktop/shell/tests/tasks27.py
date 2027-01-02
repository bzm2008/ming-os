#!/usr/bin/env python3
"""Run on a disposable Xvfb display with synthetic GTK clients. No image output.

python3 desktop/shell/tests/tasks27.py
"""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import Mock, patch


def run_isolated():
    with tempfile.TemporaryDirectory(prefix="ming-tasks-") as home:
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home,
                   XDG_DATA_HOME=home, GSK_RENDERER="cairo", GDK_BACKEND="x11",
                   GTK_A11Y="none", PYTHONDONTWRITEBYTECODE="1")
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        for geometry in ("1024x768", "1440x900"):
            subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 %sx24" % geometry,
                            "dbus-run-session", "--", sys.executable, __file__, "--isolated"],
                           env=env, check=True, timeout=25)


def exercise():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gtk, Gdk, GdkX11, Gio, GLib
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ming_shell import dock, dock_model, taskbar27

    def pump():
        loop = GLib.MainLoop()
        GLib.timeout_add(300, loop.quit)
        loop.run()

    Gtk.init()
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.launcher = app.shell_service = app.notifications = None
    app.apply_show_desktop = app.apply_show_launcher = app.apply_toggle_launcher = Mock()
    bar = taskbar27.Taskbar(app, None, {})
    clients = []
    for index in range(5):
        client = Gtk.Window(title="Test surface %d" % index)
        client.set_default_size(460, 300)
        client.set_child(Gtk.Label(label="Synthetic GTK client %d" % index))
        client.present()
        clients.append(client)
    pump()
    ids = [GdkX11.X11Surface.get_xid(win.get_surface()) for win in clients]
    # Only our own synthetic XIDs can enter this run, even if started by hand.
    windows = [dock_model.WindowInfo(xid, wm_class="test-app") for xid in ids]
    bar._read_windows = lambda: windows
    bar._read_active = lambda: ids[0]
    bar._open_display()
    try:
        bar.present()
        pump()
        bar.left_box.get_last_child().emit("clicked")
        pump()
        overview = bar.overview
        assert overview.window.get_mapped() and len(overview.tasks) == 5
        assert [task.title for task in overview.tasks] == [win.get_title() for win in clients]
        assert len(overview.cards) == 4 and overview.selected == 0
        assert overview.window.get_width() <= bar.monitor[2]
        assert overview.window.get_height() <= bar.monitor[3]
        assert not overview._key(None, Gdk.KEY_Tab, 0, Gdk.ModifierType.ALT_MASK)
        overview.move(4)
        assert overview.selected == 4 and len(overview.cards) == 1
        # 翻页后、下一次 GLib idle 前热切换。取消待处理读取，不丢失焦点和页码。
        reader = overview.reader
        assert overview.draw_next
        with patch.object(reader, "read") as read, patch("ming_shell.tasks27.WindowPreview") as create:
            app.lightweight = True
            overview.refresh_previews()
            pump()
            assert overview.reader is None and overview.draw_next is None
            assert overview.selected == 4 and list(overview.cards) == [4]
            overview.move(-4)
            pump()
            assert overview.selected == 0 and len(overview.cards) == 4
            assert all(isinstance(card.get_child(), Gtk.Box) for card in overview.cards.values())
            overview.close()
            bar.toggle_overview()
            pump()
            assert overview.reader is None and overview.draw_next is None
            read.assert_not_called()
            create.assert_not_called()
        app.lightweight = False
        overview.refresh_previews()
        assert overview.reader and overview.draw_next
        overview.move(1)
        with patch.object(dock, "send_active_window", return_value=True) as activate:
            overview.cards[1].emit("clicked")
            assert activate.call_args.args == (ids[1],)
        assert not overview.tasks and not overview.cards and not overview.window.get_visible()
        bar.toggle_overview()
        pump()
        with patch.object(dock, "send_close_window", return_value=True) as close:
            overview._request(overview.tasks[2], closing=True)
            assert close.call_args.args == (ids[2],)
        bar.toggle_overview()
        pump()
        # Request redirection solely on a synthetic client to test the real pixmap path.
        reader = overview.reader
        if reader.composite:
            redirect = reader.composite.XCompositeRedirectWindow
            redirect.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int]
            redirect(bar._display, ids[0], 0)
            bar._lib.XFlush(bar._display)
            pump()
            preview = reader.read(ids[0], (230, 150))
            assert preview and len(preview[2]) == preview[0] * preview[1] * 3
            w, h, pixels = reader.read(ids[0], (230, 150), rgba=True)
            assert (w, h) == preview[:2] and len(pixels) == w * h * 4
            texture = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED,
                                            GLib.Bytes.new(pixels), 4 * w)
            assert texture.get_width() == w and texture.get_height() == h
        overview._key(None, Gdk.KEY_Escape, 0, 0)
        assert not overview.window.get_visible()
        windows.clear()
        bar.toggle_overview()
        assert overview.empty.get_visible()
        print("tasks27 OK", bar.monitor, "XComposite", bool(reader.composite))
    finally:
        bar.stop()
        for client in clients:
            client.destroy()


if __name__ == "__main__":
    if sys.argv[1:] == ["--isolated"]:
        exercise()
    else:
        run_isolated()
