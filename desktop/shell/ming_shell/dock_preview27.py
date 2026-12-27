"""Transient per-session layout previews; never write a preference from IPC."""

from gi.repository import Gio


class Preview:
    CLIENTS = ("uno.scallion.MingSettings", "os.ming.OOBE")

    def __init__(self, bus, changed):
        self.bus = bus
        self.changed = changed
        self.clients = {}
        self.active = self.value = None
        self.watches = []
        if bus:
            for name in self.CLIENTS:
                self.watches.append(Gio.bus_watch_name_on_connection(
                    bus, name, Gio.BusNameWatcherFlags.NONE, self._appeared, self._gone))

    def _appeared(self, bus, name, owner):
        self._gone(bus, name)
        subscription = bus.signal_subscribe(
            owner, "os.ming.DockPreview", "Layout", "/os/ming/DockPreview", None,
            Gio.DBusSignalFlags.NONE, self._signal)
        self.clients[name] = (owner, subscription)

    def _gone(self, bus, name):
        if name in self.clients:
            sender, subscription = self.clients.pop(name)
            bus.signal_unsubscribe(subscription)
            if self.active and self.active[0] == sender:
                self._release()

    def _signal(self, bus, sender, path, interface, signal, params, *_):
        from .layout27 import LAYOUTS
        if params.get_type_string() != "(ss)" or not any(
                sender == owner for owner, _ in self.clients.values()):
            return
        token, mode = params.unpack()
        if not token or len(token) > 64:
            return
        # An older page closing must not undo a newer preview.
        if mode in LAYOUTS:
            self.active = sender, token
            self.value = mode
            self.changed(mode)
        elif mode == "" and self.active == (sender, token):
            self._release()

    def _release(self):
        self.active = self.value = None
        self.changed(None)

    def close(self):
        for watch in self.watches:
            Gio.bus_unwatch_name(watch)
        self.watches.clear()
        for _, subscription in self.clients.values():
            self.bus.signal_unsubscribe(subscription)
        self.clients.clear()
        self.active = self.value = None
