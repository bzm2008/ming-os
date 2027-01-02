"""Supplement a verified, disconnected WorkBuddy KVM window observation.

In vendor_guest, construct SessionProbe(self.app, self.owned, self.running(),
int(pid)) after verifying the window PID and before the existing WM close.
At the existing 9 s and final observations call sample(processes) and
finish(processes), respectively. Store only finish()'s result. The host must
pop that result, call checked(result, close_remaining), and then pass the
original result to validated_window unchanged. Never approve a sandbox or
normal exit from these supplementary signals alone.

No app invocation, UI actions, menu reads, arguments, logs, profile access,
root privileges, process signals, new watcher or D-Bus service activation.
"""
import ctypes
import hashlib
import os
from pathlib import Path
import re
import sys
import time


MAIN = "/opt/WorkBuddy/workbuddy"
DESKTOP = Path("/usr/share/applications/workbuddy.desktop")
FINGERPRINT = "1a0fa377ae80c18f6c55419d5b5c0a0584cbaa4ab14545564e7f390ef8d35d0e"
SNI = "org.kde.StatusNotifierWatcher"
BUS = "org.freedesktop.DBus"
LIMIT = 512
COUNTS = ("tracked_before", "renderer_names_before", "restricted_names_before", "package_processes", "unconfirmed_processes",
          "original_processes", "new_processes", "zombies", "fatal_signal_exits",
          "other_signal_exits", "nonzero_exits", "tracked_lost", "renderer_names",
          "restricted_renderer_names", "sni_owners", "sni_items")
BOOL = ("same_window_owner", "owner_has_sni", "owner_fatal_signal")
WATCHER = ("no-watcher", "registered-host", "no-host", "unavailable")
XEMBED = ("present", "absent", "unavailable")


def require(condition):
    if not condition:
        raise ValueError("invalid session evidence")


def guard():
    import pwd
    uid = os.getuid()
    expected = Path("/usr/local/lib/ming-qa-vendor/session_probe.py")
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform == "linux"
            and uid == os.geteuid() and 1000 <= uid < 60000 and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path(__file__) == expected == expected.resolve() and expected.stat().st_uid == 0
            and not expected.stat().st_mode & 0o022 and not Path("/run/live").exists()
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == "MingQAVendor"
            and Path("/etc/ming-ota-slot").read_text().strip() == "A"
            and DESKTOP.resolve() == DESKTOP and DESKTOP.stat().st_uid == 0
            and not DESKTOP.stat().st_mode & 0o022 and DESKTOP.stat().st_size <= 262144
            and hashlib.sha256(DESKTOP.read_bytes()).hexdigest() == FINGERPRINT)
    disconnected()


def disconnected():
    adapters = [p for p in Path("/sys/class/net").iterdir() if p.name != "lo"]
    require(len(adapters) <= 1 and all((p / "carrier").read_text().strip() == "0" for p in adapters))


def _stat(raw):
    # comm can contain spaces and parentheses. Never propagate it to evidence.
    fields = raw.rsplit(b") ", 1)[-1].split()
    require(len(fields) >= 50)
    return int(fields[19]), fields[0], int(fields[49])


def _processes(owned, processes):
    require(type(processes) is dict and len(processes) < LIMIT)
    uid = str(os.getuid())
    live = {}
    names = restricted = 0
    for pid, path in processes.items():
        require(type(pid) is int and pid > 1 and type(path) is str
                and path in owned and path.startswith("/opt/WorkBuddy/"))
        directory = Path("/proc") / str(pid)
        try:
            start, state, _ = _stat((directory / "stat").read_bytes())
            if state in (b"Z", b"X") or os.readlink(directory / "exe") != path:
                continue
            status = dict(line.split(":", 1) for line in (directory / "status").read_text().splitlines()
                          if ":" in line)
            if set(status["Uid"].split()) != {uid}:
                continue
            stamp, state, _ = _stat((directory / "stat").read_bytes())
            if start != stamp or state in (b"Z", b"X") or os.readlink(directory / "exe") != path:
                continue
            live[pid] = (start, path)
            if status["Name"].strip().lower() == "crrenderermain":
                names += 1
                restricted += int(status.get("NoNewPrivs", "").strip() == "1"
                                  and status.get("Seccomp", "").strip() == "2")
        except (OSError, KeyError, ValueError, UnicodeError):
            continue
    return live, names, restricted


def _lost(before, current, owner, read):
    # Once a parent has reaped a child its exit status is not available to
    # this observer. Only count an explicit kernel status for a known zombie.
    result = dict(zombies=0, fatal_signal_exits=0, other_signal_exits=0, nonzero_exits=0,
                  tracked_lost=0, owner_fatal_signal=False)
    for pid, previous in before.items():
        if current.get(pid) == previous:
            continue
        try:
            start, state, code = read(pid)
        except (OSError, ValueError, IndexError):
            start = None
        if start != previous[0] or state != b"Z":
            result["tracked_lost"] += 1
            continue
        result["zombies"] += 1
        if os.WIFSIGNALED(code):
            if os.WTERMSIG(code) in (4, 6, 7, 8, 11, 31):  # Linux x86-64 fault signals
                result["fatal_signal_exits"] += 1
                result["owner_fatal_signal"] |= pid == owner
            else:
                result["other_signal_exits"] += 1
        elif os.WIFEXITED(code) and os.WEXITSTATUS(code) != 0:
            result["nonzero_exits"] += 1
    return result


def _tray_owners(items, resolve, current):
    require(type(items) in (tuple, list) and len(items) <= 32)
    owners = set()
    matches = 0
    for item in set(items):
        require(isinstance(item, str) and len(item) <= 512)
        service = item.partition("/")[0]
        require(re.fullmatch(r"(?::[0-9]+[.][0-9]+|[a-zA-Z_][a-zA-Z0-9_-]*(?:[.][A-Za-z0-9_-]+)+)", service))
        pid = resolve(service)
        if pid in current:
            owners.add(pid)
            matches += 1
    return owners, matches


def _sni(current):
    """Query only a pre-existing local watcher and the bus' owner mapping."""
    from gi.repository import Gio, GLib
    flags = Gio.DBusConnectionFlags
    bus = Gio.DBusConnection.new_for_address_sync(
        "unix:path=/run/user/%d/bus" % os.getuid(),
        flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
    deadline = time.monotonic() + 0.55

    def call(service, path, interface, method, args, signature):
        millis = min(150, int((deadline - time.monotonic()) * 1000))
        require(millis > 0)
        return bus.call_sync(service, path, interface, method, args, GLib.VariantType.new(signature),
                             Gio.DBusCallFlags.NO_AUTO_START, millis, None).unpack()[0]

    def lookup(method, name, result):
        return call(BUS, "/org/freedesktop/DBus", BUS, method, GLib.Variant("(s)", (name,)), result)

    def resolve(service):
        owner = lookup("GetNameOwner", service, "(s)")
        require(lookup("GetConnectionUnixUser", owner, "(u)") == os.getuid())
        return lookup("GetConnectionUnixProcessID", owner, "(u)")

    try:
        if not lookup("NameHasOwner", SNI, "(b)"):
            return "no-watcher", set(), 0
        name = lookup("GetNameOwner", SNI, "(s)")
        def prop(key):
            return call(name, "/StatusNotifierWatcher", "org.freedesktop.DBus.Properties",
                        "Get", GLib.Variant("(ss)", (SNI, key)), "(v)")
        host = prop("IsStatusNotifierHostRegistered")
        require(type(host) is bool)
        owners, count = _tray_owners(prop("RegisteredStatusNotifierItems"), resolve, current)
        require(lookup("GetNameOwner", SNI, "(s)") == name)
        return "registered-host" if host else "no-host", owners, count
    finally:
        bus.close_sync(None)


def _xembed_host():
    # Selection ownership is evidence of a tray manager, never of this app's icon.
    library = ctypes.CDLL("libX11.so.6")
    ptr, atom = ctypes.c_void_p, ctypes.c_ulong
    library.XOpenDisplay.argtypes, library.XOpenDisplay.restype = [ctypes.c_char_p], ptr
    library.XInternAtom.argtypes, library.XInternAtom.restype = [ptr, ctypes.c_char_p, ctypes.c_int], atom
    library.XGetSelectionOwner.argtypes, library.XGetSelectionOwner.restype = [ptr, atom], atom
    library.XCloseDisplay.argtypes = [ptr]
    display = os.environ.get("DISPLAY", "")
    require(re.fullmatch(r":[0-9]{1,3}(?:[.]0)?", display))
    conn = library.XOpenDisplay(display.encode("ascii"))
    require(conn)
    try:
        key = library.XInternAtom(conn, b"_NET_SYSTEM_TRAY_S0", 1)
        return "present" if key and library.XGetSelectionOwner(conn, key) else "absent"
    finally:
        library.XCloseDisplay(conn)


def checked(row, remaining):
    require(type(row) is dict and set(row) == set(COUNTS + BOOL + ("watcher", "xembed_host")))
    require(type(remaining) is int and 0 <= remaining < LIMIT)
    require(all(type(row[k]) is bool for k in BOOL) and all(type(row[k]) is int and 0 <= row[k] < LIMIT for k in COUNTS))
    require(row["watcher"] in WATCHER and row["xembed_host"] in XEMBED)
    require(row["package_processes"] + row["unconfirmed_processes"] == remaining
            and row["original_processes"] + row["new_processes"] == row["package_processes"]
            and int(row["same_window_owner"]) <= row["original_processes"]
            and row["restricted_names_before"] <= row["renderer_names_before"] <= row["tracked_before"]
            and row["tracked_before"] == row["zombies"] + row["tracked_lost"] + row["original_processes"]
            and row["tracked_before"] > 0
            and (row["same_window_owner"] or row["tracked_lost"] + row["zombies"] > 0)
            and row["sni_owners"] <= row["package_processes"] and row["sni_owners"] <= row["sni_items"] <= 32
            and bool(row["sni_owners"]) == bool(row["sni_items"])
            and row["restricted_renderer_names"] <= row["renderer_names"] <= row["package_processes"]
            and row["fatal_signal_exits"] + row["other_signal_exits"] + row["nonzero_exits"] <= row["zombies"]
            and not (row["owner_fatal_signal"] and (not row["fatal_signal_exits"] or row["same_window_owner"])))
    if row["watcher"] in ("no-watcher", "unavailable"):
        require(not row["sni_owners"])
    if row["owner_has_sni"]:
        require(row["sni_owners"] and row["same_window_owner"])
    return row


class SessionProbe:
    def __init__(self, app, owned, processes, window_pid):
        guard()
        require(app == "workbuddy" and MAIN in owned and str(DESKTOP) in owned and type(window_pid) is int)
        self.owned, self.owner = owned, window_pid
        self.before, self.names, self.restricted = _processes(owned, processes)
        require(window_pid in self.before and self.before[window_pid][1] == MAIN)
        self.faults = {}

    def sample(self, processes):
        disconnected()
        current, _, _ = _processes(self.owned, processes)
        for pid, old in self.before.items():
            if current.get(pid) != old and pid not in self.faults:
                try:
                    raw = (Path("/proc") / str(pid) / "stat").read_bytes()
                    start, status, code = _stat(raw)
                    if start == old[0] and status == b"Z":
                        self.faults[pid] = (start, status, code)
                except (OSError, ValueError):
                    pass

    def finish(self, processes):
        self.sample(processes)
        current, _, _ = _processes(self.owned, processes)
        try:
            watcher, owners, count = _sni(current)
        except Exception:
            watcher, owners, count = "unavailable", set(), 0
        try:
            xembed = _xembed_host()
        except Exception:
            xembed = "unavailable"
        live, names, restricted = _processes(self.owned, processes)
        if any(current.get(pid) != live.get(pid) for pid in owners):
            watcher, owners, count = "unavailable", set(), 0
        same = live.get(self.owner) == self.before[self.owner]
        original = sum(self.before.get(pid) == identity for pid, identity in live.items())
        def stat(pid):
            if pid in self.faults:
                return self.faults[pid]
            return _stat((Path("/proc") / str(pid) / "stat").read_bytes())
        row = _lost(self.before, live, self.owner, stat)
        row.update(watcher=watcher, xembed_host=xembed, same_window_owner=same,
                   tracked_before=len(self.before), owner_has_sni=same and self.owner in owners,
                   renderer_names_before=self.names, restricted_names_before=self.restricted,
                   package_processes=len(live), unconfirmed_processes=len(processes)-len(live),
                   original_processes=original, new_processes=len(live)-original,
                   renderer_names=names, restricted_renderer_names=restricted,
                   sni_owners=len(owners), sni_items=count)
        return checked(row, len(processes))


def classify(row, remaining):
    """Call only after the existing independent closed-window assertion."""
    checked(row, remaining)
    if row["owner_fatal_signal"]:
        return "owner-fault-signal"
    if row["fatal_signal_exits"] or row["other_signal_exits"] or row["nonzero_exits"]:
        return "abnormal-exit-observed"
    if row["unconfirmed_processes"]:
        return "processes-unconfirmed"
    if not row["package_processes"]:
        return "gone-exit-status-unknown"
    if not row["same_window_owner"]:
        return "owner-gone-other-processes"
    if row["sni_owners"] and row["watcher"] == "registered-host":
        return "resident-with-registered-tray"
    if row["sni_owners"]:
        return "resident-sni-without-host"
    return "resident-tray-unconfirmed"
