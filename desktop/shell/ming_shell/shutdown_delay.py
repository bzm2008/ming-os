"""Release logind's bounded shutdown-delay lock after GTK has shut down."""
import os


SERVICE = "org.freedesktop.login1"
PATH = "/org/freedesktop/login1"
INTERFACE = SERVICE + ".Manager"


class ShutdownDelay:
    def __init__(self, app, gio, glib, log, audit):
        self.app = app
        self.gio = gio
        self.glib = glib
        self.log = log
        self.audit = audit
        self.cancellable = gio.Cancellable()
        self.proxy = None
        self.handlers = []
        self.fd = None
        self.owner = None
        self.generation = 0
        self.pending = False
        self.preparing = False
        self.quitting = False
        self.closed = False

    def start(self):
        # The request is asynchronous and will never stop the shell's startup.
        flags = (self.gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES |
                 self.gio.DBusProxyFlags.DO_NOT_AUTO_START)
        self.gio.DBusProxy.new_for_bus(
            self.gio.BusType.SYSTEM, flags, None, SERVICE, PATH, INTERFACE,
            self.cancellable, self._on_proxy, None)

    def _on_proxy(self, _source, result, _data):
        try:
            proxy = self.gio.DBusProxy.new_for_bus_finish(result)
        except self.glib.Error:
            if not self.closed:
                self.log("shutdown-delay: system bus unavailable")
                self.audit("delay-unavailable")
            return
        if self.closed:
            return
        self.proxy = proxy
        self.handlers = [proxy.connect("g-signal", self._on_signal),
                         proxy.connect("notify::g-name-owner", self._on_owner)]
        self._on_owner(proxy, None)

    def _on_owner(self, proxy, _property):
        owner = proxy.get_name_owner()
        if self.closed or owner == self.owner:
            return
        self.generation += 1
        self.owner = owner
        self.pending = self.preparing = False
        self._release()
        self._acquire()

    def _acquire(self):
        if self.closed or self.quitting or not self.owner or self.pending or self.fd is not None:
            return
        self.pending = True
        self.proxy.call_with_unix_fd_list(
            "Inhibit", self.glib.Variant("(ssss)", (
                "shutdown", "Ming Desktop", "Finish desktop shutdown", "delay")),
            self.gio.DBusCallFlags.NO_AUTO_START, 1000, None,
            self.cancellable, self._on_inhibit, self.generation)

    def _on_inhibit(self, proxy, result, generation):
        # Always finish a completed asynchronous request. On owner changes or
        # application exit, release any late descriptor without using it.
        try:
            reply, fd_list = proxy.call_with_unix_fd_list_finish(result)
            if not reply.is_of_type(self.glib.VariantType.new("(h)")) or fd_list is None:
                raise ValueError("invalid inhibitor response")
            fd = fd_list.get(reply.unpack()[0])
            if fd < 0:
                raise ValueError("invalid inhibitor descriptor")
        except (self.glib.Error, OSError, ValueError):
            if not self.closed and generation == self.generation:
                self.pending = False
                self.log("shutdown-delay: inhibitor unavailable")
                self.audit("delay-unavailable")
            return
        if self.closed or generation != self.generation:
            os.close(fd)
            return
        self.pending = False
        self.fd = fd
        self.log("shutdown-delay: inhibitor acquired")
        self.audit("delay-acquired")
        self._prepare()

    def _on_signal(self, _proxy, sender, name, parameters):
        if (self.closed or not self.owner or sender != self.owner or
                name != "PrepareForShutdown" or
                not parameters.is_of_type(self.glib.VariantType.new("(b)"))):
            return
        self.preparing = parameters.unpack()[0]
        if self.preparing:
            self._prepare()
        else:
            # A cancelled shutdown before quit leaves the existing lock valid.
            # If the lock was unavailable, try again on this lifecycle event.
            self._acquire()

    def _prepare(self):
        if self.preparing and self.fd is not None and not self.quitting:
            self.quitting = True
            self.log("shutdown-delay: preparing graceful exit")
            self.audit("delay-prepare")
            self.app.quit()

    def _release(self):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)
            self.log("shutdown-delay: inhibitor released")

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.cancellable.cancel()
        if self.proxy is not None:
            for handler in self.handlers:
                self.proxy.disconnect(handler)
        self._release()
