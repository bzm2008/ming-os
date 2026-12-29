"""Session-only KDE SNI watcher with a built-in host. No XEmbed bridge."""

import os

from gi.repository import Gio, GLib

from . import tray27 as sni


XML = """<node><interface name="org.kde.StatusNotifierWatcher">
  <method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
  <method name="RegisterStatusNotifierHost"><arg type="s" direction="in"/></method>
  <property name="RegisteredStatusNotifierItems" type="as" access="read"/>
  <property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
  <property name="ProtocolVersion" type="i" access="read"/>
  <signal name="StatusNotifierItemRegistered"><arg type="s"/></signal>
  <signal name="StatusNotifierItemUnregistered"><arg type="s"/></signal>
  <signal name="StatusNotifierHostRegistered"/>
  <signal name="StatusNotifierHostUnregistered"/>
</interface></node>"""


def _fields(row):
    fields = row.get_child_value(1)
    if fields.n_children() > len(sni.FIELDS):
        return None
    props = {}
    for j in range(fields.n_children()):
        pair = fields.get_child_value(j)
        key = pair.get_child_value(0).get_string()
        value = pair.get_child_value(1).get_variant()
        expected = "b" if key in ("enabled", "visible") else "s"
        if key in props or key not in sni.FIELDS or value.get_type_string() != expected:
            return None
        props[key] = value.unpack()
    return props


def _layout(reply):
    # Don't unpack client-provided recursive variants, submenus or images.
    root = reply.get_child_value(1)
    rows = root.get_child_value(2)
    props = _fields(root)
    if (root.get_child_value(0).get_int32() != 0 or rows.n_children() > sni.MAX_NODES
            or props is None or not props.get("visible", True) or not props.get("enabled", True)):
        return None
    nodes = []
    for i in range(rows.n_children()):
        row = rows.get_child_value(i).get_variant()
        if row.get_type_string() != "(ia{sv}av)":
            return None
        nodes.append((row.get_child_value(0).get_int32(), _fields(row), row.get_child_value(2).n_children()))
    return reply.get_child_value(0).get_uint32(), nodes


def _decode(reply, request):
    if reply is None or reply.get_size() > 32768:
        return None
    method, args = request[3], request[5]
    if method == "GetLayout":
        return _layout(reply)
    if method == "Get":
        value = reply.get_child_value(0).get_variant()
        expected = {"Id": "s", "Title": "s", "ItemIsMenu": "b", "Menu": "o",
                    "ToolTip": "(sa(iiay)ss)"}
        if value.get_type_string() != expected[args[1]]:
            return None
        if args[1] == "ToolTip":
            return value.get_child_value(2).get_string()
        return value.unpack()
    return True if request[6] == "()" else reply.unpack()[0]


def _run(bus, task, cancel, finish):
    """Drive one sequence of async Gio calls on the GTK main context."""
    deadline = GLib.get_monotonic_time() + 3_000_000

    def step(value=None):
        if cancel.is_cancelled():
            return
        try:
            request = task.send(value)
        except StopIteration as result:
            finish(result.value)
            return
        remaining = (deadline - GLib.get_monotonic_time()) // 1000
        if remaining <= 0 or bus.is_closed():
            finish(None)
            return

        def done(connection, result, *_):
            try:
                decoded = _decode(connection.call_finish(result), request)
            except (GLib.Error, ValueError, TypeError, OverflowError):
                decoded = None
            step(decoded)

        dest, path, interface, method, signature, args, result_type = request
        if method == "Event":
            args = (args[0], "clicked", GLib.Variant("i", 0), 0)
        bus.call(dest, path, interface, method, GLib.Variant(signature, args),
                 GLib.VariantType.new(result_type), Gio.DBusCallFlags.NO_AUTO_START,
                 min(remaining, 800), cancel, done)

    step()


class Entry:
    def __init__(self, source, invocation):
        self.source = source
        self.invocation = invocation
        self.info = None
        self.subscriptions = []
        self.cancel = Gio.Cancellable()
        self.busy = False


class Watcher:
    """Own only an unclaimed watcher. Never follow, replace or queue behind another."""

    def __init__(self, bus, changed):
        self.bus = bus
        self.changed = changed
        self.entries = {}
        self.active = False
        self.registration = self.ownership = 0
        if not bus or bus.is_closed():
            return
        interface = Gio.DBusNodeInfo.new_for_xml(XML).lookup_interface(sni.WATCHER)
        try:
            self.registration = bus.register_object(sni.WATCH_PATH, interface, self._register,
                                                    self._property, None)
            self.ownership = Gio.bus_own_name_on_connection(
                bus, sni.WATCHER, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, self._acquired, self._lost)
        except GLib.Error:
            self.close()

    def _acquired(self, *_):
        if self.registration:
            self.active = True
            self._signal("StatusNotifierHostRegistered", None)

    def _lost(self, *_):
        self.close()

    def _signal(self, name, args):
        if self.active and not self.bus.is_closed():
            try:
                self.bus.emit_signal(None, sni.WATCH_PATH, sni.WATCHER, name, args)
            except GLib.Error:
                pass

    def _property(self, connection, sender, path, interface, name):
        if name == "ProtocolVersion":
            return GLib.Variant("i", 0)
        if name == "IsStatusNotifierHostRegistered":
            return GLib.Variant("b", self.active)
        if name == "RegisteredStatusNotifierItems":
            return GLib.Variant("as", [e.source.service + e.source.path for e in self.entries.values()
                                       if e.info])
        return None

    @staticmethod
    def _reject(invocation):
        invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "无法注册托盘项")

    def _register(self, connection, sender, path, interface, method, params, invocation):
        if not self.active or sender == connection.get_unique_name() or params.get_size() > 264:
            return self._reject(invocation)
        source = sni.peer(sender, params.unpack()[0])
        if not source:
            return self._reject(invocation)
        # This host is integrated. A second host cannot change the registered state.
        if method == "RegisterStatusNotifierHost":
            invocation.return_dbus_error("org.freedesktop.DBus.Error.NotSupported", "已内置托盘宿主")
            return
        key = (sender, source.path)
        old = self.entries.get(key)
        if old and old.source == source and old.info:
            invocation.return_value(None)
            return
        if (old or len(self.entries) >= sni.MAX_ITEMS
                or sum(owner == sender for owner, _ in self.entries) >= sni.MAX_PER_CONNECTION):
            return self._reject(invocation)

        entry = self.entries[key] = Entry(source, invocation)

        def lost(bus, name, path, interface, signal, params, *_):
            if params.unpack()[1] == sender:
                self._drop(entry)

        for name in {sender, source.service}:
            entry.subscriptions.append(connection.signal_subscribe(
                sni.BUS, sni.BUS, "NameOwnerChanged", sni.BUS_PATH, name,
                Gio.DBusSignalFlags.NONE, lost))

        def verified(ok):
            if not ok:
                self._drop(entry)
                return
            # A synchronous client may not dispatch Get until registration returns.
            entry.invocation.return_value(None)
            entry.invocation = None
            self.refresh(entry)

        _run(connection, sni.verify(source, os.getuid()), entry.cancel, verified)

    def refresh(self, entry):
        def loaded(info):
            if not info:
                self._drop(entry)
                return
            first = entry.info is None
            if info != entry.info:
                entry.info = info
                if first:
                    self._announce(entry, "Registered")
                self.changed(entry)

        self.request(entry, sni.inspect(entry.source), loaded)

    def request(self, entry, task, done):
        if not self.active or entry.busy or entry.cancel.is_cancelled():
            return False

        def finished(result):
            entry.busy = False
            done(result)

        entry.busy = True
        _run(self.bus, task, entry.cancel, finished)
        return True

    def _announce(self, entry, event):
        identifier = entry.source.service + entry.source.path
        self._signal("StatusNotifierItem" + event, GLib.Variant("(s)", (identifier,)))

    def _drop(self, entry):
        key = (entry.source.owner, entry.source.path)
        if self.entries.get(key) is not entry:
            return
        self.entries.pop(key)
        entry.cancel.cancel()
        for subscription in entry.subscriptions:
            self.bus.signal_unsubscribe(subscription)
        if entry.invocation:
            self._reject(entry.invocation)
            entry.invocation = None
        if entry.info:
            entry.info = None
            self._announce(entry, "Unregistered")
            self.changed(entry)

    def close(self):
        if self.active:
            self._signal("StatusNotifierHostUnregistered", None)
        self.active = False
        for entry in list(self.entries.values()):
            self._drop(entry)
        if self.registration:
            self.bus.unregister_object(self.registration)
            self.registration = 0
        if self.ownership:
            Gio.bus_unown_name(self.ownership)
            self.ownership = 0
