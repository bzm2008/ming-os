#!/usr/bin/python3 -IB
"""Ming maintenance, activated on demand. An open panel grants no action.

No password/token passes through this service. The system bus supplies the
sender, logind supplies the active local seat, and polkit obtains a separate
decision for every concrete request. No executable or argument comes from UI.
"""
import json
import os
import secrets
import subprocess
import threading
import time

NAME = "org.mingos.Developer1"
PATH = "/org/mingos/Developer1"
BUS = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"
LOGIN = "org.freedesktop.login1"
MANAGER = "/org/freedesktop/login1"
POLKIT = "org.freedesktop.PolicyKit1"
AUTHORITY = "/org/freedesktop/PolicyKit1/Authority"
TTL = 900
ACTIONS = {
    "restart-bluetooth": "bluetooth.service",
    "restart-print": "cups.service",
    "verify-firewall": None,
}
XML = f"""<node><interface name="{NAME}">
  <method name="Open"><arg type="u" name="seconds" direction="out"/></method>
  <method name="Close"/>
  <method name="Run"><arg type="s" name="action" direction="in"/>
    <arg type="s" name="result" direction="out"/></method>
  <signal name="Closed"><arg type="s" name="reason"/></signal>
</interface></node>"""


def now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def require(condition):
    if not condition:
        raise PermissionError("request refused")


def validate_session(sender, cred, path, data):
    uid, pid = cred.get("UnixUserID"), cred.get("ProcessID")
    require(sender.startswith(":") and type(uid) is int and 1000 <= uid < 60000
            and type(pid) is int and pid > 1 and path.startswith(MANAGER + "/session/")
            and data["User"][0] == uid and data["Active"] is True
            and data["Remote"] is False and data["LockedHint"] is False
            and data["State"] == "active" and data["Class"] == "user"
            and data["Type"] in ("x11", "wayland") and bool(data["Seat"][0]))
    return sender, uid, pid, path


class Gate:
    """All mutable state is local to one bus service lifetime and boot."""

    def __init__(self, clock=now):
        self.clock = clock
        self.opened = {}
        self.pending = {}

    def request(self, subject, action):
        sender = subject[0]
        require(sender not in self.pending and len(self.pending) < 4)
        if action == "open":
            require(sender not in self.opened and len(self.opened) < 8)
        else:
            require(action in ACTIONS and self.active(subject))
        nonce = "ming-" + secrets.token_hex(16)
        self.pending[sender] = (subject, action, nonce, self.clock() + 75)
        return nonce

    def active(self, subject):
        entry = self.opened.get(subject[0])
        return entry is not None and entry[0] == subject and entry[1] > self.clock()

    def resolve(self, subject, nonce, approved):
        entry = self.pending.get(subject[0])
        require(entry and entry[2] == nonce)
        del self.pending[subject[0]]
        require(entry[0] == subject and approved is True and self.clock() < entry[3])
        if entry[1] == "open":
            self.opened[subject[0]] = (subject, self.clock() + TTL)
        else:
            require(self.active(subject))
        return entry[1]

    def revoke(self, sender):
        self.opened.pop(sender, None)
        return self.pending.pop(sender, None)

    def subjects(self):
        return {key: value[0] for key, value in {**self.opened, **self.pending}.items()}

    def expired(self):
        stamp = self.clock()
        return ({key for key, value in self.opened.items() if stamp >= value[1]} |
                {key for key, value in self.pending.items() if stamp >= value[3]})


def command(action):
    require(action in ACTIONS)
    if action == "verify-firewall":
        return ("/usr/local/sbin/ming-security-control", "status", "--json")
    return ("/usr/bin/systemctl", "--no-ask-password", "try-restart", ACTIONS[action])


ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}


def check_result(proc, action):
    try:
        out, _ = proc.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    if proc.returncode:
        raise RuntimeError("operation failed")
    if action == "verify-firewall":
        fw = json.loads(out)["firewall"]
        return "verified" if fw.get("effective") is True and fw.get("rules_loaded") is True else "limited"
    if subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", ACTIONS[action]],
                      cwd="/", env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL, timeout=4, check=False).returncode:
        raise RuntimeError("service not active")
    return "restarted"


class Broker:
    def __init__(self, conn, loop):
        from gi.repository import Gio, GLib
        self.conn, self.loop, self.gio, self.glib = conn, loop, Gio, GLib
        self.gate = Gate()
        self.idle = now()
        self.running = set()
        self.V = GLib.Variant
        self.introspection = Gio.DBusNodeInfo.new_for_xml(XML)
        self.reg = conn.register_object(PATH, self.introspection.interfaces[0], self.call, None, None)
        require(self.reg > 0)
        for source, iface, signal in [
            (BUS, BUS, "NameOwnerChanged"),
            (LOGIN, BUS + ".Properties", "PropertiesChanged"),
            (LOGIN, LOGIN + ".Session", "Lock"),
            (LOGIN, LOGIN + ".Manager", "SessionRemoved"),
            (LOGIN, LOGIN + ".Manager", "PrepareForSleep"),
        ]:
            conn.signal_subscribe(source, iface, signal, None, None, Gio.DBusSignalFlags.NONE,
                                  self.changed)
        conn.connect("closed", lambda *_: loop.quit())
        GLib.timeout_add_seconds(1, self.tick)

    def lookup(self, dest, path, interface, method, args, signature):
        return self.conn.call_sync(dest, path, interface, method, args,
                                   self.glib.VariantType.new(signature),
                                   self.gio.DBusCallFlags.NONE, 1600, None).unpack()[0]

    def session(self, sender):
        cred = self.lookup(BUS, BUS_PATH, BUS, "GetConnectionCredentials",
                           self.V("(s)", (sender,)), "(a{sv})")
        path = self.lookup(LOGIN, MANAGER, LOGIN + ".Manager", "GetSessionByPID",
                           self.V("(u)", (cred["ProcessID"],)), "(o)")
        data = self.lookup(LOGIN, path, BUS + ".Properties", "GetAll",
                           self.V("(s)", (LOGIN + ".Session",)), "(a{sv})")
        return validate_session(sender, cred, path, data)

    def tick(self):
        for sender in self.gate.expired():
            self.revoke(sender, "expired")
        if not self.running and not self.gate.subjects() and now() - self.idle > 25:
            self.loop.quit()
            return False
        return True

    def revoke(self, sender, reason):
        known = sender in self.gate.subjects()
        pending = self.gate.revoke(sender)
        if pending:
            self.conn.call(POLKIT, AUTHORITY, POLKIT + ".Authority", "CancelCheckAuthorization",
                           self.V("(s)", (pending[2],)), None, self.gio.DBusCallFlags.NONE,
                           1500, None, None, None)
        if known:
            self.conn.emit_signal(sender, PATH, NAME, "Closed", self.V("(s)", (reason,)))

    def changed(self, conn, source, path, iface, signal, params, *_):
        args = params.unpack()
        if signal == "NameOwnerChanged":
            name, before, after = args
            if before and name in (LOGIN, POLKIT):
                for sender in self.gate.subjects():
                    self.revoke(sender, "unavailable")
            elif not after and name in self.gate.subjects():
                self.revoke(name, "disconnected")
            return
        if signal == "PrepareForSleep":
            if args[0]:
                for sender in self.gate.subjects():
                    self.revoke(sender, "locked")
            return
        if signal == "SessionRemoved":
            path = args[1]
        if signal == "PropertiesChanged":
            interface, update, invalid = args
            if interface != LOGIN + ".Session":
                return
            if (update.get("LockedHint", False) is False and update.get("Active", True) is True
                    and update.get("State", "active") == "active"
                    and not {"Active", "State", "LockedHint"}.intersection(invalid)):
                return
        for sender, subject in self.gate.subjects().items():
            if subject[3] == path:
                self.revoke(sender, "locked")

    @staticmethod
    def refuse(inv):
        inv.return_dbus_error(NAME + ".Denied", "Local authorization unavailable or request expired")

    def call(self, conn, sender, path, iface, method, params, inv):
        try:
            require(iface == NAME and path == PATH and sender.startswith(":"))
            if method == "Close":
                self.revoke(sender, "closed")
                inv.return_value(self.V("()", ()))
                return
            require(method in ("Open", "Run"))
            action = "open" if method == "Open" else params.unpack()[0]
            require(method == "Open" or action in ACTIONS)
            require(not self.running)
            subject = self.session(sender)
            nonce = self.gate.request(subject, action)
            self.idle = now()
            self.conn.call(POLKIT, AUTHORITY, POLKIT + ".Authority", "CheckAuthorization",
                           self.V("((sa{sv})sa{ss}us)", (
                               ("system-bus-name", {"name": self.V("s", sender)}),
                               "org.mingos.developer." + action, {}, 1, nonce)),
                           self.glib.VariantType.new("((bba{ss}))"),
                           self.gio.DBusCallFlags.NONE, 75000, None, self.decided,
                           (sender, nonce, inv))
        except Exception:
            self.refuse(inv)

    def decided(self, conn, result, state):
        sender, nonce, inv = state
        try:
            (allowed, challenge, _), = conn.call_finish(result).unpack()
            # A late reply, switched seat or recycled session must not commit.
            action = self.gate.resolve(self.session(sender), nonce, allowed and not challenge)
            if action == "open":
                inv.return_value(self.V("(u)", (TTL,)))
                return
            require(not self.running)
            proc = subprocess.Popen(command(action), cwd="/", env=ENV, close_fds=True,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            self.running.add(nonce)
            threading.Thread(target=self.execute, args=(proc, action, nonce, inv), daemon=True).start()
        except Exception:
            entry = self.gate.pending.get(sender)
            if entry and entry[2] == nonce:
                self.revoke(sender, "unavailable")
            self.refuse(inv)

    def execute(self, proc, action, nonce, inv):
        try:
            status = check_result(proc, action)
        except Exception:
            status = None
        def done():
            self.running.discard(nonce)
            self.idle = now()
            if status:
                inv.return_value(self.V("(s)", (status,)))
            else:
                inv.return_dbus_error(NAME + ".Failed", "Could not verify operation")
            return False
        self.glib.idle_add(done)


def main():
    require(os.getuid() == os.geteuid() == 0 and not os.getenv("DBUS_SYSTEM_BUS_ADDRESS"))
    from gi.repository import GLib, Gio
    conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    loop = GLib.MainLoop()
    broker = Broker(conn, loop)
    response = broker.lookup(BUS, BUS_PATH, BUS, "RequestName",
                             GLib.Variant("(su)", (NAME, 4)), "(u)")
    require(response == 1)
    loop.run()


if __name__ == "__main__":
    main()
