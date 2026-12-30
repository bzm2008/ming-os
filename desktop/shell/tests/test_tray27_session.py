"""Opt-in native smoke test, run as an unprivileged user in disposable Debian.

MING_DISPOSABLE_X11=1 GSK_RENDERER=cairo xvfb-run -a -s '-screen 0 1024x768x24' \
    dbus-run-session -- python3 -B desktop/shell/tests/test_tray27_session.py

Set MING_UI_EVIDENCE_DIR to retain synthetic screenshots. No vendor app or XEmbed.
"""

import os
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock


ITEM_XML = """<node><interface name="org.kde.StatusNotifierItem">
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
  <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
</interface></node>"""
MENU_XML = """<node><interface name="com.canonical.dbusmenu">
  <method name="GetLayout">
    <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
    <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/>
  </method>
  <method name="Event">
    <arg type="i" direction="in"/><arg type="s" direction="in"/>
    <arg type="v" direction="in"/><arg type="u" direction="in"/>
  </method>
</interface></node>"""


def exercise():
    from native27 import Gio, GLib, Gtk, capture, pump, taskbar27, x11
    from ming_shell import tray27 as sni
    from ming_shell.tray27_bus import Watcher

    variant = GLib.Variant
    flags = Gio.DBusCallFlags.NO_AUTO_START

    def wait(condition, label):
        end = time.monotonic() + 4
        context = GLib.MainContext.default()
        while not condition():
            if time.monotonic() > end:
                raise AssertionError(label)
            if not context.iteration(False):
                time.sleep(.005)

    def connection():
        f = Gio.DBusConnectionFlags
        return Gio.DBusConnection.new_for_address_sync(
            os.environ["DBUS_SESSION_BUS_ADDRESS"], f.AUTHENTICATION_CLIENT | f.MESSAGE_BUS_CONNECTION,
            None, None)

    def daemon(bus, method, name):
        args = variant("(su)", (name, 4)) if method == "RequestName" else variant("(s)", (name,))
        return bus.call_sync(sni.BUS, sni.BUS_PATH, sni.BUS, method, args, None, flags, 1500, None).unpack()[0]

    def watcher_call(bus, interface, method, args, reject=False):
        replies = []

        def completed(conn, result, *_):
            try:
                replies.append(conn.call_finish(result).unpack())
            except GLib.Error as exc:
                replies.append(Gio.DBusError.get_remote_error(exc))

        bus.call(sni.WATCHER, sni.WATCH_PATH, interface, method, args, None, flags, 1800, None, completed)
        wait(lambda: replies, method)
        if reject:
            assert replies[0] == sni.BUS + ".Error.AccessDenied", replies
        else:
            assert isinstance(replies[0], tuple), replies
        return replies[0]

    def register(bus, value, reject=False):
        return watcher_call(bus, sni.WATCHER, "RegisterStatusNotifierItem", variant("(s)", (value,)), reject)

    def prop(key):
        return watcher_call(observer, sni.BUS + ".Properties", "Get",
                            variant("(ss)", (sni.WATCHER, key)))[0]

    class Synthetic:
        def __init__(self, path="/StatusNotifierItem"):
            self.bus = connection()
            self.path = path
            self.menu = "/org/chromium/DbusMenu"
            self.version = 8
            self.events = []
            self.requests = []
            self.hidden = False
            self.slow = False
            self.hold = []
            self.bus.register_object(path, Gio.DBusNodeInfo.new_for_xml(ITEM_XML).lookup_interface(sni.ITEM),
                                     self.method, self.property, None)
            self.bus.register_object(self.menu, Gio.DBusNodeInfo.new_for_xml(MENU_XML).lookup_interface(sni.MENU),
                                     self.method, None, None)

        def property(self, conn, sender, path, interface, key):
            self.requests.append(key)
            return {"Id": variant("s", "chrome_status_icon_1"), "Title": variant("s", ""),
                    "ToolTip": variant("(sa(iiay)ss)", ("", [], "WorkBuddy", "<b>绝不显示此内容</b>")),
                    "ItemIsMenu": variant("b", False), "Menu": variant("o", self.menu)}[key]

        def method(self, conn, sender, path, interface, name, params, invocation):
            assert invocation.get_message().get_destination() == self.bus.get_unique_name()
            if name == "GetLayout":
                assert params.unpack() == (0, 1, list(sni.FIELDS))
                if self.slow:
                    self.hold.append(invocation)
                    return
                nodes = []
                for node_id, label in enumerate(("登录", "退出登录", "授予权限", "卸载", "退出 WorkBuddy", "Quit"), 1):
                    fields = {"label": variant("s", label)}
                    if node_id == 5:
                        fields["visible"] = variant("b", not self.hidden)
                    if node_id == 6:
                        fields["enabled"] = variant("b", False)
                    nodes.append(variant("(ia{sv}av)", (node_id, fields, [])))
                invocation.return_value(variant("(u(ia{sv}av))", (self.version, (0, {}, nodes))))
                return
            self.events.append((name, params.unpack()))
            invocation.return_value(None)

    Gtk.init()
    app = Gtk.Application(application_id="os.ming.TrayTest")
    assert app.register(None) and not app.get_is_remote()
    app.launcher = app.shell_service = app.notifications = None
    app.shell_state = SimpleNamespace(locked=False)
    app.apply_show_launcher = app.apply_toggle_launcher = app.apply_show_desktop = Mock()
    observer = connection()
    assert not daemon(observer, "NameHasOwner", sni.WATCHER)
    bar = app.dock = taskbar27.Taskbar(app, None, {})
    status = bar.status
    status._probe = lambda name: None  # never probe or modify test-host hardware
    tray = status.tray
    watcher = tray.watcher
    client, other = Synthetic(), Synthetic("/test/path")
    service = "org.example.TrayOwner"
    alternative = None
    try:
        bar.present()
        wait(lambda: watcher.active, "watcher acquisition")
        assert not tray.group.get_visible()
        assert prop("IsStatusNotifierHostRegistered") is True and prop("ProtocolVersion") == 0
        assert prop("RegisteredStatusNotifierItems") == []
        # A separate shell may not steal this name or queue for it.
        alternative = Watcher(observer, lambda *_: None)
        wait(lambda: not alternative.registration, "competing watcher retires")
        owner = daemon(observer, "GetNameOwner", sni.WATCHER)
        assert not alternative.active and owner == app.get_dbus_connection().get_unique_name()
        assert daemon(client.bus, "RequestName", service) == 1
        register(other.bus, service, reject=True)
        register(other.bus, "/bad/path/../app", reject=True)
        register(other.bus, client.bus.get_unique_name(), reject=True)
        register(other.bus, "/missing")
        wait(lambda: not watcher.entries, "missing object rejected")
        assert not tray.group.get_visible()
        pump()
        empty = [x11.get_geometry(surface.ming_xid) for surface in bar.surfaces]
        register(client.bus, service)
        wait(lambda: tray.rows, "verified service-name item")
        register(client.bus, service)
        assert prop("RegisteredStatusNotifierItems") == [service + client.path]
        assert [x11.get_geometry(surface.ming_xid) for surface in bar.surfaces] == empty
        row, = tray.rows.values()
        assert row.title.get_text() == "WorkBuddy" and not row.title.get_use_markup()
        initial = len(client.requests)
        pump()
        assert len(client.requests) == initial, "idle property polling"

        def show():
            assert bar._focus_button(status.clock_button)
            assert status.clock_button.activate()
            wait(status.center.get_mapped, "control center")
            tray.group.set_expanded(True)
            wait(lambda: row.box.get_mapped() and not row.entry.busy, "expanded tray")
            pump()

        for mode, factor in (("split", 1), ("classic", 1), ("unified", 2)):
            bar.apply_preferences({"dock": {"layout": mode},
                                   "appearance": {"theme": "dark" if factor == 2 else "light"}})
            bar.text_factor = factor
            bar._reflow()
            pump()
            assert bar.plan.mode == mode
            before = [x11.get_geometry(surface.ming_xid) for surface in bar.surfaces]
            show()
            assert row.open.grab_focus() and row.open.activate()
            wait(lambda: not status.center.get_mapped(), "Activate accepted")
            pump()
            assert client.events.pop() == ("Activate", (0, 0))
            show()
            assert row.toggle.grab_focus() and row.toggle.activate()
            wait(lambda: row.menu.get_visible(), "menu disclosure")
            pump()
            quit_button = row.menu.get_first_child()
            assert quit_button.get_label() == "退出" and not quit_button.get_next_sibling()
            assert quit_button.grab_focus()
            capture("tray-" + mode)
            assert row.buttons.get_width() <= status.center_scroll.get_width()
            assert status.center.get_surface().get_height() <= bar.monitor[3]
            assert [x11.get_geometry(surface.ming_xid) for surface in bar.surfaces] == before
            if mode == "split":
                app.shell_state.locked = True
                quit_button.emit("clicked")
                app.shell_state.locked = False
                assert not row.entry.busy and not client.events
                client.version += 1
                quit_button.emit("clicked")
                wait(lambda: not row.entry.busy, "stale menu rejected")
                assert not client.events and "重新展开" in row.message.get_text()
            elif mode == "classic":
                client.hidden = True
                quit_button.emit("clicked")
                wait(lambda: not row.entry.busy, "hidden action rejected")
                assert not client.events
                client.hidden = False
            else:
                assert quit_button.activate()
                wait(lambda: client.events and not row.entry.busy, "authorized menu click")
                assert client.events == [("Event", (5, "clicked", 0, 0))]
                assert row.message.get_text() == "已请求应用退出"
            status.center.popdown()
            pump()

        # A slow menu is bounded and the shell still answers while waiting.
        show()
        client.slow = True
        row.toggle.emit("clicked")
        wait(lambda: client.hold, "withheld reply")
        assert prop("IsStatusNotifierHostRegistered") is True
        wait(lambda: not row.entry.busy, "menu timeout")
        assert not row.menu.get_visible()
        client.hold.pop().return_dbus_error(sni.BUS + ".Error.Failed", "timeout fixture")
        assert daemon(client.bus, "ReleaseName", service) == 1
        assert daemon(other.bus, "RequestName", service) == 1
        wait(lambda: not tray.rows and not watcher.entries, "alias transfer revokes old widget")
        assert not tray.group.get_visible() and prop("RegisteredStatusNotifierItems") == []
        register(other.bus, other.path)
        wait(lambda: tray.rows, "object path registration")
        assert prop("RegisteredStatusNotifierItems") == [other.bus.get_unique_name() + other.path]
        row.open.emit("clicked")
        pump()
        assert not other.events and len(client.events) == 1
        other.bus.close_sync(None)
        wait(lambda: not watcher.entries and not tray.rows, "sender vanished")
        assert not tray.group.get_visible()
        print("Synthetic SNI: all layouts, text 200%, action, stale, lock, timeout and owner checks passed")
    finally:
        for endpoint in (other, client):
            if not endpoint.bus.is_closed():
                endpoint.bus.close_sync(None)
        bar.stop()
        pump()
        assert not daemon(observer, "NameHasOwner", sni.WATCHER)
        if alternative:
            alternative.close()
        observer.close_sync(None)


if __name__ == "__main__":
    if (os.environ.get("MING_DISPOSABLE_X11") != "1" or not os.environ.get("DISPLAY")
            or not os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.geteuid() == 0):
        raise SystemExit("Use an unprivileged disposable Xvfb + dbus-run-session environment")
    with tempfile.TemporaryDirectory(prefix="ming-sni-") as folder:
        os.environ.update(HOME=folder, XDG_CONFIG_HOME=folder + "/config", XDG_CACHE_HOME=folder + "/cache",
                          XDG_STATE_HOME=folder + "/state", XDG_DATA_HOME=folder + "/data",
                          MING_SESSION_DISABLE_POWER_SYSCALL="1", GTK_A11Y="none", GDK_BACKEND="x11")
        exercise()
