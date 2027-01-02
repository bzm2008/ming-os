#!/usr/bin/env python3
"""Debian: python3 -B desktop/shell/tests/notifications27.py

Runs a private Xvfb and D-Bus session. Only synthetic notifications and a
temporary HOME are used. No shell, session manager or host history needed.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def run_isolated():
    with tempfile.TemporaryDirectory(prefix="ming-notifications-") as home:
        env = dict(PATH=os.environ["PATH"], LANG="C.UTF-8", HOME=home,
                   XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home + "/.config",
                   XDG_CACHE_HOME=home + "/.cache", XDG_STATE_HOME=home + "/.state",
                   XDG_DATA_HOME=home + "/.local/share", GSK_RENDERER="cairo",
                   GDK_BACKEND="x11", GTK_A11Y="none", GSETTINGS_BACKEND="memory")
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24",
                        "dbus-run-session", "--", sys.executable, "-B", "-c",
                        "import runpy,sys; runpy.run_path(sys.argv[1])['exercise']()",
                        str(Path(__file__).resolve())], env=env, check=True, timeout=30)


def exercise():
    from unittest.mock import patch
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gio, GLib, Gtk
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ming_shell import notifications as notices, notify_contract as api, session27, x11

    # PyGObject forwards callback exceptions to sys.excepthook and removes
    # the failing GLib source. A successful Notify reply alone misses this.
    errors = []
    sys.excepthook = lambda kind, value, tb: errors.append(value.with_traceback(tb))

    def pump(ms):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, loop.quit)
        loop.run()
        if errors:
            raise errors[0]

    def wait(predicate):
        end = time.monotonic() + 4
        while not predicate():
            assert time.monotonic() < end, "notification operation timed out"
            pump(20)

    Gtk.init()
    service = notices.NotificationDaemon()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    ok, detail = service.export(bus)
    assert ok, detail
    closed = []
    bus.signal_subscribe(None, api.INTERFACE, "NotificationClosed", api.OBJECT_PATH,
                         None, Gio.DBusSignalFlags.NONE,
                         lambda *args: closed.append(args[5].unpack()))

    def call(method, args):
        responses = []
        bus.call(api.BUS_NAME, api.OBJECT_PATH, api.INTERFACE, method, args, None,
                 Gio.DBusCallFlags.NONE, 3000, None,
                 lambda conn, result, *rest: responses.append(result))
        wait(lambda: responses)
        return bus.call_finish(responses[0]).unpack()

    def send(title, urgency=1, timeout=10000, replace=0, transient=False):
        hints = {"urgency": GLib.Variant("y", urgency),
                 "transient": GLib.Variant("b", transient)}
        ident, = call("Notify", GLib.Variant("(susssasa{sv}i)", (
            "Synthetic " + title, replace, "dialog-information-symbolic",
            title, "<b>测试正文</b>", [], hints, timeout)))
        assert ident
        return ident

    try:
        assert not service.model.history
        first = send("输入法 <A&B>", transient=True)
        pump(2 * notices.TICK_MS + 50)
        assert GLib.MainContext.default().find_source_by_id(service._tick_source)
        bubble = service.bubbles[first]
        assert bubble.window.get_mapped() and bubble._summary.get_text() == "输入法 <A&B>"
        x, y, w, h = x11.get_geometry(bubble._xid)
        assert x + w == 1024 - notices.SCREEN_MARGIN and y > 0, (x, y, w, h)
        second = send("已连接")
        pump(350)
        other = service.bubbles[second]
        assert x11.get_geometry(other._xid)[1] >= y + h
        call("CloseNotification", GLib.Variant("(u)", (first,)))
        wait(lambda: (first, api.REASON_CLOSED_BY_CALL) in closed)
        assert x11.get_geometry(other._xid)[:2] == (x, y)
        assert send("已更新", replace=second, timeout=400) == second
        assert service.bubbles[second] is other
        wait(lambda: (second, api.REASON_EXPIRED) in closed)
        assert not service.bubbles

        service.apply_settings({"dnd": True})
        assert send("勿扰") not in service.bubbles
        service.apply_settings({"dnd": False})
        service.set_fullscreen(True)
        assert send("全屏") not in service.bubbles
        critical = send("紧急", urgency=2)
        assert critical in service.bubbles
        service.set_locked(True)
        assert send("锁屏", urgency=2) not in service.bubbles
        assert not service.bubbles
        service.set_locked(False)
        service.set_fullscreen(False)
        pump(350)
        assert not service.bubbles
        assert closed.count((second, api.REASON_EXPIRED)) == 1
        # Run real worker threads and GLib callbacks with a synthetic session
        # transport. No requests ever leave the isolated test process.
        state = {"phase": "running", "locked": False}
        with patch.object(session27, "_exchange", return_value={
                "result": "ok", "status": state}) as exchange:
            service._session = session27.NativeSessionClient()
            visible = send("会话核验")
            wait(lambda: visible in service.bubbles)
            assert service.bubbles[visible].window.get_mapped()
            state["locked"] = True
            wait(lambda: not service.bubbles)
            private = send("临时锁屏内容", urgency=2, transient=True)
            wait(lambda: service._checking is None)
            assert private not in service.bubbles
            assert all(call.args[0] == {"type": "get_status"}
                       for call in exchange.call_args_list)
        assert service.flush_history() or Path(service.history_path).exists()
        history = Path(service.history_path)
        assert history.stat().st_mode & 0o777 == 0o600
        saved = history.read_text(encoding="utf-8")
        assert "输入法" not in saved and "临时锁屏内容" not in saved
        print("GTK4/X11 synthetic notifications passed", flush=True)
    finally:
        service.unexport()
        sys.excepthook = sys.__excepthook__


if __name__ == "__main__":
    run_isolated()
