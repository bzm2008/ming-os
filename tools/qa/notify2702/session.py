"""Exercise a real libnotify client + GTK4 shell on an isolated X11 display.

Session.locked is supplied by a test double. Do not run in a logged-in user's
session. This is a private desktop integration test, not installed-VM evidence.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch


def exercise():
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "desktop/shell/tests"))
    from native27 import Gio, GLib, Gtk, capture, pump, taskbar27
    from ming_shell import notifications, notify_contract as api, notify_model, session27

    errors = []

    def error(*exc):
        errors.append(exc)
        sys.__excepthook__(*exc)

    sys.excepthook = error

    def wait(condition, detail):
        end = time.monotonic() + (28 if detail == "read AT-SPI actions" else 6)
        context = GLib.MainContext.default()
        while not condition():
            assert not errors and time.monotonic() < end, detail
            if not context.iteration(False):
                time.sleep(.005)

    def widgets(root):
        if root is None:
            return
        yield root
        child = root.get_first_child()
        while child is not None:
            yield from widgets(child)
            child = child.get_next_sibling()

    def labels():
        return [widget.get_text() for widget in widgets(status.history.get_child())
                if isinstance(widget, Gtk.Label)]

    def has(text):
        return any(text in value for value in labels())

    def click(text):
        matches = [widget for widget in widgets(status.history.get_child())
                   if isinstance(widget, Gtk.Label) and text in widget.get_text()]
        assert len(matches) == 1, (text, labels())
        button = matches[0].get_ancestor(Gtk.Button)
        assert button and button.get_mapped() and button.is_sensitive(), text
        assert button.grab_focus() and button.activate(), text

    def inspect_control(name):
        if os.environ.get("MING_ATSPI_PROBE") != "1":
            return
        process = subprocess.Popen([sys.executable, "-IB", str(Path(__file__).with_name("accessibility.py")),
                                    name, str(os.getpid())])
        try:
            wait(lambda: process.poll() is not None, "read AT-SPI actions")
            assert process.returncode == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)

    def show():
        assert bar._focus_button(status.bell)
        assert status.bell.activate()
        wait(status.history.get_mapped, "right-hand bell")
        pump()

    def send(summary, actions=(), replace=0, transient=False):
        hints = {"transient": GLib.Variant("b", transient),
                 "suppress-sound": GLib.Variant("b", True)}
        payload = GLib.Variant("(susssasa{sv}i)", (
            "文档测试", replace, "document-open-symbolic", summary,
            "<b>合成文件</b> · 不写真实资料", list(actions), hints, 0))
        replies = []
        other.call(api.BUS_NAME, api.OBJECT_PATH, api.INTERFACE, "Notify", payload, None,
                   Gio.DBusCallFlags.NO_AUTO_START, 2000, None,
                   lambda conn, result, *_: replies.append(result))
        wait(lambda: replies, "Notify reply")
        ident, = other.call_finish(replies[0]).unpack()
        assert ident
        return ident

    Gtk.init()
    app = Gtk.Application(application_id="os.ming.NotifySessionTest")
    assert app.register(None) and not app.get_is_remote()
    app.launcher = app.shell_service = None
    app.apply_show_launcher = app.apply_toggle_launcher = app.apply_show_desktop = Mock()
    app.shell_state = SimpleNamespace(locked=False)
    status_data = {"phase": "running", "locked": False}
    f = Gio.DBusConnectionFlags
    other = Gio.DBusConnection.new_for_address_sync(
        os.environ["DBUS_SESSION_BUS_ADDRESS"], f.AUTHENTICATION_CLIENT | f.MESSAGE_BUS_CONNECTION,
        None, None)
    signals = []
    other.signal_subscribe(None, api.INTERFACE, None, api.OBJECT_PATH, None, Gio.DBusSignalFlags.NONE,
                           lambda con, sender, path, iface, name, args, *_:
                           signals.append((name, args.unpack())))
    service = app.notifications = notifications.NotificationDaemon(application=app)
    service.apply_settings({"dnd": True})
    ok, detail = service.export()
    assert ok, detail
    bar = app.dock = taskbar27.Taskbar(app, None, {})
    status = bar.status
    status._probe = lambda *_: None
    client = None
    try:
        bar.present()
        pump()
        assert not service.model.history
        with patch.object(session27, "_exchange", return_value={
                "result": "ok", "status": status_data}):
            # First sender is libnotify's own application, not an in-process Notify call.
            client = subprocess.Popen([
                "notify-send", "-a", "日历测试", "-i", "appointment-soon-symbolic",
                "--wait", "--action=reply=确认提醒", "--expire-time=0", "日程提醒", "隔离会话"],
                universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            wait(lambda: service.model.history or client.poll() is not None, "libnotify client")
            if client.poll() is not None:
                raise AssertionError(client.communicate(timeout=1))
            assert service.model.history[-1].app_name == "日历测试"
            send("临时隐私", transient=True)
            assert service.model.unread_count() == 1 and not service.bubbles
            assert status.unread.get_visible()
            if os.environ.get("MING_ATSPI_PROBE") == "1":
                inspect_control("bell")
                wait(status.history.get_mapped, "bell from accessibility client")
                pump()
            else:
                show()
            assert has("勿扰已开启") and has("日历测试") and not has("临时隐私")
            capture("notify-libnotify")
            if os.environ.get("MING_ATSPI_PROBE") == "1":
                inspect_control("action")
            else:
                click("确认提醒")
            wait(lambda: client.poll() is not None, "libnotify action reply")
            out, err = client.communicate(timeout=1)
            assert client.returncode == 0 and out.strip() == "reply", (out, err)
            wait(lambda: not status.history.get_visible(), "close after action")
            assert not status.unread.get_visible()
            assert not any(event[0] == "ActionInvoked" for event in signals), signals

            first = send("文档保存", ("default", "打开", "show", "定位"))
            show()
            assert has("文档测试") and has("合成文件") and has("日历测试")
            assert "定位" in labels() and not has("确认提醒")
            assert any(isinstance(w, Gtk.Image) and w.get_icon_name() == "document-open-symbolic"
                       for w in widgets(status.history.get_child()))
            assert send("文档另存", ("default", "打开"), replace=first) == first
            wait(lambda: has("文档另存") and not has("定位"), "live replacement")
            assert service.model.unread_count() == 1
            capture("notify-history")
            click("文档另存")
            wait(lambda: ("NotificationClosed", (first, 2)) in signals, "default close")
            assert signals[-2:] == [("ActionInvoked", (first, "default")),
                                    ("NotificationClosed", (first, 2))], signals
            wait(lambda: not status.history.get_visible(), "close after default")
            send("旧消息可读")
            send("去掉这条")
            show()
            assert labels().count("文档测试") == 1
            buttons = [w for w in widgets(status.history.get_child())
                       if isinstance(w, Gtk.Button) and w.get_tooltip_text() == "移除此通知"]
            assert buttons[0].activate()
            wait(lambda: not has("去掉这条") and has("旧消息可读"), "single dismissal")
            click("全部已读")
            wait(lambda: not status.unread.get_visible(), "all read")
            pump()

            # A native session status change must clear the open popover even
            # when DND means there are no mapped bubbles to drive polling.
            status_data["locked"] = True
            wait(lambda: not status.history.get_visible() and not labels(), "lock purge")
            send("锁屏私密")
            pump()
            status.bell.emit("clicked")
            pump()
            assert not status.history.get_mapped() and not labels() and not service.bubbles
            capture("notify-locked")
            status_data["locked"] = False
            show()
            assert has("锁屏私密")
            status.history.popdown()
            pump()
            service.apply_settings({"dnd": False})
            status._update_dnd()
            inspect_control("dnd")
            assert not service.model.dnd
            live = send("回到桌面")
            wait(lambda: live in service.bubbles, "bubble after unlock")
            assert len(service.bubbles) == 1
            service.on_bubble_expired(live)
            assert service.model.get(live).unread
            service.flush_history()
            history = Path(service.history_path)
            assert history.stat().st_mode & 0o777 == 0o600
            assert "临时隐私" not in history.read_text()
            restored = notify_model.NotificationModel()
            restored.load(str(history))
            assert restored.unread_count() == 2 and not restored.active
            assert all(not item.actions for item in restored.history)
            assert not errors
            record = {"mode": "Xvfb + private session bus", "native_session": "synthetic",
                      "client": "notify-send", "reply": out.strip(), "callbacks": signals,
                      "unread_restored": restored.unread_count(), "installed_vm": False,
                      "verified": True}
            print(json.dumps(record, ensure_ascii=False))
            Path(os.environ["MING_UI_EVIDENCE_DIR"], "notifications.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    finally:
        if client and client.poll() is None:
            client.terminate()
            client.wait(timeout=2)
        bar.stop()
        service.unexport()
        other.close_sync(None)
        sys.excepthook = sys.__excepthook__


if __name__ == "__main__":
    if (os.environ.get("MING_DISPOSABLE_X11") != "1" or not os.environ.get("DISPLAY")
            or not os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.geteuid() == 0):
        raise SystemExit("Requires unprivileged disposable Xvfb and private session bus")
    with tempfile.TemporaryDirectory(prefix="ming-notify2702-") as home:
        os.environ.update(HOME=home, XDG_CONFIG_HOME=home + "/config", XDG_CACHE_HOME=home + "/cache",
                          XDG_STATE_HOME=home + "/state", XDG_DATA_HOME=home + "/data",
                          MING_SESSION_DISABLE_POWER_SYSCALL="1", GTK_A11Y="atspi" if os.environ.get("MING_ATSPI_PROBE") == "1" else "none", GDK_BACKEND="x11")
        exercise()
