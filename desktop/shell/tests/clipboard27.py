#!/usr/bin/env python3
"""Real GTK clipboard and Super+V, private Xvfb only. Never start a recorder.

MING_UI_EVIDENCE_DIR=/tmp/screens python3 desktop/shell/tests/clipboard27.py
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch


def isolated():
    with tempfile.TemporaryDirectory(prefix="ming-clipboard-") as home:
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home + "/.config",
                   XDG_CACHE_HOME=home + "/.cache", XDG_DATA_HOME=home + "/.local/share",
                   GSK_RENDERER="cairo", GDK_BACKEND="x11", GTK_A11Y="none",
                   PYTHONDONTWRITEBYTECODE="1", MING_SESSION_DISABLE_POWER_SYSCALL="1")
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "MING_SHELL_LAYOUT"):
            env.pop(key, None)
        config = Path(home) / ".config/ming/settings.json"
        config.parent.mkdir(parents=True)
        wallpaper = Path(__file__).resolve().parents[2] / "design/wallpapers/terrace.png"
        config.write_text(json.dumps({"oobe": {"completed": True},
                                      "appearance.wallpaper": str(wallpaper)}))
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", "dbus-run-session",
                        "--", sys.executable, "-c",
                        "import runpy,sys; runpy.run_path(sys.argv[1])['exercise']()", __file__],
                       env=env, check=True, timeout=65)


def producer():
    from native27 import Gdk, GLib, Gtk
    Gtk.init()
    clipboard = Gdk.Display.get_default().get_clipboard()
    mime = "text/plain;charset=utf-8"
    payload = sys.argv[2].encode()
    if len(sys.argv) > 3 and sys.argv[3] == "file":
        mime = "text/uri-list"
    elif len(sys.argv) > 3 and sys.argv[3] == "image":
        import base64
        mime = "image/png"
        payload = base64.b64decode(payload)
    data = GLib.Bytes.new(payload)
    provider = Gdk.ContentProvider.new_for_bytes(mime, data)
    if len(sys.argv) > 3 and sys.argv[3] not in ("file", "image"):
        flag = Gdk.ContentProvider.new_for_bytes(sys.argv[3], GLib.Bytes.new(b"secret"))
        provider = Gdk.ContentProvider.new_union([provider, flag])
    assert clipboard.set_content(provider)
    Gdk.Display.get_default().sync()
    print("ready", flush=True)
    GLib.MainLoop().run()


def kde_owner():
    """Advertise a non-MIME privacy hint which GTK 4.18 strips from formats."""
    from Xlib import X, Xatom, display, protocol
    connection = display.Display()
    window = connection.screen().root.create_window(
        0, 0, 1, 1, 0, X.CopyFromParent, X.InputOnly, X.CopyFromParent)
    clipboard = connection.intern_atom("CLIPBOARD")
    targets = connection.intern_atom("TARGETS")
    offered = [targets, connection.intern_atom("text/plain;charset=utf-8"),
               connection.intern_atom("x-kde-passwordManagerHint")]
    window.set_selection_owner(clipboard, X.CurrentTime)
    connection.sync()
    print("ready", flush=True)
    while True:
        event = connection.next_event()
        if event.type == X.SelectionClear:
            return
        if event.type != X.SelectionRequest:
            continue
        prop = event.property
        if event.target == targets:
            event.requestor.change_property(prop, Xatom.ATOM, 32, offered)
        else:
            prop = X.NONE
        event.requestor.send_event(protocol.event.SelectionNotify(
            time=event.time, requestor=event.requestor, selection=clipboard,
            target=event.target, property=prop))
        connection.flush()


def paste_target():
    """A distinct process must receive Ctrl+V after the overlay returns focus."""
    from native27 import GLib, Gtk
    Gtk.init()
    loop = GLib.MainLoop()
    window = Gtk.Window(title="MingClipboard27-Paste", default_width=380)
    entry = Gtk.Entry()
    window.set_child(entry)
    window.present()
    entry.grab_focus()
    entry.connect("changed", lambda *_: loop.quit() if entry.get_text() == "周末去看山间的薄雾" else None)
    GLib.timeout_add(12000, loop.quit)
    loop.run()
    assert entry.get_text() == "周末去看山间的薄雾"


def receiver():
    from native27 import Gdk, GLib, Gtk
    Gtk.init()
    clipboard = Gdk.Display.get_default().get_clipboard()
    received = []
    loop = GLib.MainLoop()

    def chunk(stream, result):
        data = stream.read_bytes_finish(result).get_data()
        if data:
            assert sum(map(len, received)) + len(data) <= 1024
            received.append(data)
            stream.read_bytes_async(1024, GLib.PRIORITY_DEFAULT, None, chunk)
            return
        stream.close_async(GLib.PRIORITY_DEFAULT, None, None)
        received.append(b"")
        loop.quit()

    def read(source, result):
        stream, mime = source.read_finish(result)
        assert mime == sys.argv[2]
        # X11 transfers can require further GLib events on this very context.
        stream.read_bytes_async(1024, GLib.PRIORITY_DEFAULT, None, chunk)

    GLib.timeout_add(3000, loop.quit)
    clipboard.read_async([sys.argv[2]], 0, None, read)
    loop.run()
    import base64
    assert received and received[-1] == b"" and b"".join(received) == base64.b64decode(sys.argv[3])


def exercise():
    import base64
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from native27 import Gtk, capture, pump, taskbar27
    from ming_shell import app_gtk, clipboard_gtk27, dock, oobe_launch, session27, x11
    providers = []

    def publish(value, *flags):
        method = "kde_owner" if flags == ("kde",) else "producer"
        child = subprocess.Popen([sys.executable, "-c",
                                  f"import runpy,sys; runpy.run_path(sys.argv[1])['{method}']()",
                                  str(Path(__file__).resolve()), value, *flags], stdout=subprocess.PIPE, universal_newlines=True,
                                 cwd=Path(__file__).resolve().parent)
        providers.append(child)
        assert child.stdout.readline().strip() == "ready"
        pump()

    def key(name):
        subprocess.run(["xdotool", "key", name], check=True, timeout=4)
        pump()

    def verify_transfer(mime, payload):
        child = subprocess.Popen([sys.executable, "-c",
                                  "import runpy,sys; runpy.run_path(sys.argv[1])['receiver']()",
                                  str(Path(__file__).resolve()), mime, base64.b64encode(payload).decode()],
                                 cwd=Path(__file__).resolve().parent)
        try:
            for _ in range(15):
                pump()
                if child.poll() is not None:
                    break
            assert child.poll() == 0, (mime, child.returncode)
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)

    wm = subprocess.Popen(["ming-wm"])
    try:
        Gtk.init()
        pump()
        assert x11.read_cardinal_array("_NET_WORKAREA") and wm.poll() is None
        state = {"reachable": True, "methods": []}
        with patch.object(session27.NativeSessionClient, "probe", return_value=state), \
                patch.object(dock, "launch_argv", return_value=True) as launch, \
                patch.object(clipboard_gtk27, "_read", wraps=clipboard_gtk27._read) as read:
            app = app_gtk.ShellApplication()
            assert app.register(None)
            app.activate()
            pump()
            bar = app.dock
            status = bar.status
            publish("开启前的样本文本")
            key("Super_L+v")
            panel = status.clipboard_panel
            assert panel and panel.window.get_mapped() and panel.clipboard is None
            capture("clipboard-off")
            panel.enable.emit("clicked")
            pump()
            assert panel.history.enabled and not panel.history.items
            read.assert_not_called()
            key("Escape")
            assert not panel.window.get_visible()
            publish("忽略保密标记", "application/x-kde-passwordManagerHint")
            read.assert_not_called()
            publish("忽略不带斜杠的提示", "kde")
            assert "text/plain;charset=utf-8" in panel.clipboard.get_formats().get_mime_types()
            pump()
            read.assert_not_called()
            publish("验证码 123456")
            assert not panel.history.items
            publish("周末去看山间的薄雾")
            assert panel.history.items == ["周末去看山间的薄雾"], (
                panel.clipboard.get_formats().get_mime_types(), read.call_count)
            publish("明天上午讨论设计方案")
            dest = subprocess.Popen([sys.executable, "-c",
                                     "import runpy,sys; runpy.run_path(sys.argv[1])['paste_target']()",
                                     str(Path(__file__).resolve())], cwd=Path(__file__).resolve().parent)
            providers.append(dest)
            subprocess.run(["xdotool", "search", "--sync", "--onlyvisible", "--name",
                            "^MingClipboard27-Paste$", "windowfocus", "--sync"], check=True, timeout=5)
            pump()
            key("Super_L+v")
            assert panel.window.get_mapped() and len(panel.history.items) == 2
            capture("clipboard-on")
            panel.search.set_text("薄雾")
            panel._pin(panel.history.items[1])
            assert len(panel.history.pins) == 1
            capture("clipboard-search")
            panel.search.grab_focus()
            key("Return")
            assert panel.clipboard.is_local() and not panel.window.get_visible()
            key("ctrl+v")
            for _ in range(5):
                if dest.poll() is not None:
                    break
                pump()
            assert dest.poll() == 0
            verify_transfer("text/plain;charset=utf-8", "周末去看山间的薄雾".encode())
            sample = "file:///tmp/ming-synthetic.txt\r\n"
            publish(sample, "file")
            assert len(panel.history.items) == 2
            key("Super_L+v")
            panel.media.set_active(True)
            publish(sample, "file")
            assert panel.history.items[0].mime == "text/uri-list"
            panel._copy(0)
            pump()
            verify_transfer("text/uri-list", sample.encode())
            pixel = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            publish(pixel, "image")
            assert panel.history.items[0].mime == "image/png"
            key("Super_L+v")
            capture("clipboard-media")
            panel._copy(0)
            pump()
            verify_transfer("image/png", base64.b64decode(pixel))
            key("Super_L+v")
            panel._remove(panel.history.items[0])
            panel.media.set_active(False)
            assert len(panel.history.items) == 2
            panel.clear.emit("clicked")
            assert panel.history.enabled and not panel.history.items
            capture("clipboard-cleared")
            panel.disable.emit("clicked")
            assert panel.clipboard is None and not panel.history.enabled
            before = read.call_count
            publish("停用后不记录")
            assert read.call_count == before
            panel.close()
            status.open_center()
            capture("control-quick")
            assert status.center.get_mapped() and status.center.get_height() < bar.monitor[3]
            status.edit.emit("clicked")
            status.choices["care"].set_active(False)
            status.choices["bluetooth"].set_active(False)
            capture("control-edit")
            status.edit.emit("clicked")
            pump()
            settings = oobe_launch.read_settings()
            assert "care" not in status.chosen and status.chosen == taskbar27.quick_tiles(settings)
            assert not status.tiles["care"].get_parent() and settings["oobe"]["completed"]
            assert "周末" not in str(settings)
            with patch.object(taskbar27, "RECORDER", Path(__file__)):
                status.tiles["recorder"].emit("clicked")
                launch.assert_called_once_with(["/usr/bin/python3", str(Path(__file__))])
            pump()
            status.open_center()
            pump()
            status.tiles["clipboard"].emit("clicked")
            pump()
            assert panel.window.get_visible() and not status.center.get_visible()
            panel.enable.emit("clicked")
            pump()
            publish("即将清除的测试记录")
            assert panel.history.items
            state["reachable"] = False
            status.refresh_status(session=True)
            assert not panel.history.items and not panel.history.enabled and not panel.window.get_visible()
            status.stop_clock()
            status.stop_status()
            bar.stop()
            print("clipboard27 OK", bar.monitor, "Super+V, consent, MIME, copy, clear, lock, tiles")
    finally:
        for child in [*providers, wm]:
            child.terminate()
            child.wait(timeout=5)


if __name__ == "__main__":
    isolated()
