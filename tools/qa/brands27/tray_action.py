"""Optional offline WorkBuddy check, separate from the original window-close result.

Stage this root-owned fixture alongside session_probe.py. In the guest, *after*
advancing to window-closed, set data["tray_action"] = exercise(self, check, owner).
In the host, pop that field before validated_window and call
checked(row, report["residence"], data["close_remaining"]). Never reinterpret
the original close or renderer results. Only the shell's GTK accessibility
actions are used. The session bus here is read-only, including for the menu.
"""

import os
from pathlib import Path
import re
import runpy
import sys
import time


ROOT = Path("/usr/local/lib/ming-qa-vendor")
LIB = Path("/usr/lib/ming-os")
SHELL = "os.ming.Shell"
MAIN = "/opt/WorkBuddy/workbuddy"
PACKAGE = {"installed": True, "version": "5.11.8", "architecture": "amd64"}
SHA256 = "916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22"
STEPS = ["verified", "center", "expanded", "menu", "quit"]
SUCCESS = "gone-after-gtk-quit"
FAILURES = ("fixture", "package", "session", "not-resident", "identity", "watcher", "registry",
            "item", "no-quit", "changed", "accessibility", "center", "expanded", "menu", "quit",
            "ambiguous", "refused", "timeout", "residual", "not-cleared", "abnormal", "unavailable")


class Stop(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Stop(reason)


def eligible(row, remaining):
    return (0 < remaining == row["package_processes"] and row["same_window_owner"] is True
            and row["owner_has_sni"] is True and row["watcher"] == "registered-host"
            and row["sni_owners"] == row["sni_items"] == 1 and not row["unconfirmed_processes"]
            and not any(row[k] for k in ("fatal_signal_exits", "other_signal_exits", "nonzero_exits")))


def checked(row, residence, close_remaining):
    """Host-side closed schema. No titles, IDs, paths, process data or error strings."""
    if not (type(row) is dict and set(row) == {"result", "steps", "remaining", "registry_clear",
                                               "clean_samples", "quiet_ms"}
            and type(close_remaining) is int and 0 <= close_remaining < 512
            and row["result"] in (*FAILURES, SUCCESS) and type(row["steps"]) is list
            and row["steps"] == STEPS[:len(row["steps"])]
            and type(row["registry_clear"]) is bool
            and (row["remaining"] is None or type(row["remaining"]) is int and 0 <= row["remaining"] < 512)
            and type(row["clean_samples"]) is int and 0 <= row["clean_samples"] <= 32
            and type(row["quiet_ms"]) is int and 0 <= row["quiet_ms"] <= 12000
            and (not row["steps"] or eligible(residence, close_remaining))
            and (row["steps"] == STEPS or (row["remaining"] is None and not row["registry_clear"]))
            and (not row["clean_samples"] or row["remaining"] == 0 and row["registry_clear"])
            and (not row["quiet_ms"] or row["clean_samples"] >= 2)
            and (row["result"] != SUCCESS or
                 row["steps"] == STEPS and row["clean_samples"] >= 3 and row["quiet_ms"] >= 2000)):
        raise ValueError("invalid tray observation")
    return row


def _trusted(path):
    stat = path.stat()
    require(path.resolve() == path and path.is_file() and stat.st_uid == 0 and not stat.st_mode & 0o022,
            "fixture")


def _guard(probe, check):
    for path in (ROOT / "session_probe.py", ROOT / "tray_action.py", ROOT / "phase",
                 Path("/usr/bin/ming-shell"), Path(MAIN)):
        _trusted(path)
    require(Path(__file__) == ROOT / "tray_action.py" and probe.app == probe.pkg == "workbuddy"
            and probe.stage == "window-closed" and probe.phase in ("install", "reopen")
            and (ROOT / "phase").read_text() == probe.phase and probe.data["window_closed"] is True, "fixture")
    module = runpy.run_path(str(ROOT / "session_probe.py"))
    module["guard"]()  # isolated Python, mingtester, exact desktop hash, disposable QEMU slot A, offline
    require(probe.digest == SHA256 and probe.item["sha256"] == SHA256
            and check["package_state"]("workbuddy") == PACKAGE
            and MAIN in probe.owned and str(module["DESKTOP"]) in probe.owned
            and probe.owned == set(check["run"]("dpkg-query", "-L", "workbuddy").splitlines())
            and os.access(MAIN, os.X_OK), "package")
    row = probe.data["residence"]
    require(probe.data["close_remaining"], "not-resident")
    require(row["watcher"] == "registered-host", "watcher")
    require(row["owner_has_sni"] and row["sni_owners"] == row["sni_items"] == 1, "registry")
    require(eligible(row, probe.data["close_remaining"]), "identity")
    for name in ("__init__", "tray27", "tray27_bus", "tray27_gtk"):
        _trusted(LIB / "ming_shell" / (name + ".py"))
    sys.path.insert(0, str(LIB))
    try:
        from ming_shell import tray27, tray27_bus
        for name, imported in (("tray27", tray27), ("tray27_bus", tray27_bus)):
            require(Path(imported.__file__) == LIB / "ming_shell" / (name + ".py"), "fixture")
    finally:
        sys.path.pop(0)
    return module, tray27, tray27_bus


def _proc(pid):
    parts = (Path("/proc") / str(pid) / "stat").read_bytes().rsplit(b") ", 1)[-1].split()
    return int(parts[19]), parts[0], int(parts[49])


def _tree(tracked, processes):
    """Keep birth stamps, including children whose sandbox hides /proc/PID/exe."""
    pending = list(set(processes) | set(tracked))
    seen = set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        require(type(pid) is int and pid > 1 and len(seen) < 511, "identity")
        seen.add(pid)
        try:
            start, state, code = _proc(pid)
            require(tracked.setdefault(pid, start) == start, "identity")
            if state == b"Z":
                require(code == 0, "abnormal")
                continue
            directory = Path("/proc") / str(pid) / "task"
            for index, thread in enumerate(directory.iterdir()):
                require(index < 1024, "identity")
                try:
                    pending.extend(map(int, (thread / "children").read_bytes().split()))
                except (FileNotFoundError, ProcessLookupError):
                    pass
        except (FileNotFoundError, ProcessLookupError):
            pass
    require(len(tracked) < 512, "identity")
    count = 0
    for pid, stamp in tracked.items():
        try:
            start, state, code = _proc(pid)
            require(start == stamp, "identity")
            require(state != b"Z" or code == 0, "abnormal")
            count += 1  # even a still-present zombie is not a clean sample
        except (FileNotFoundError, ProcessLookupError):
            pass
    return count


class Registry:
    """Only daemon queries, exact SNI properties and a bounded first-level layout."""

    def __init__(self, sni, wire, deadline):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib, self.sni, self.wire = Gio, GLib, sni, wire
        self.deadline = deadline
        flags = Gio.DBusConnectionFlags
        self.bus = Gio.DBusConnection.new_for_address_sync(
            "unix:path=/run/user/%d/bus" % os.getuid(),
            flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)

    def _read(self, destination, path, interface, method, signature, args, result):
        require(method in ("Get", "GetLayout", "GetNameOwner", "NameHasOwner",
                           "GetConnectionUnixUser", "GetConnectionUnixProcessID"), "identity")
        timeout = min(400, int(1000 * (self.deadline - time.monotonic())))
        require(timeout > 0, "timeout")
        value = self.bus.call_sync(destination, path, interface, method, self.GLib.Variant(signature, args),
                                   self.GLib.VariantType.new(result), self.Gio.DBusCallFlags.NO_AUTO_START,
                                   timeout, None)
        require(value.get_size() <= 32768, "registry")
        return value

    def lookup(self, method, name, result):
        s = self.sni
        return self._read(s.BUS, s.BUS_PATH, s.BUS, method, "(s)", (name,), result).unpack()[0]

    def resolve(self, service):
        unique = self.lookup("GetNameOwner", service, "(s)")
        require(re.fullmatch(r":[0-9]+[.][0-9]+", unique)
                and self.lookup("GetConnectionUnixUser", unique, "(u)") == os.getuid(), "identity")
        return unique, self.lookup("GetConnectionUnixProcessID", unique, "(u)")

    def watcher(self):
        s = self.sni
        shell = self.resolve(SHELL)
        require(shell == self.resolve(s.WATCHER), "watcher")
        pid = shell[1]
        proc = Path("/proc") / str(pid)
        stamp, state, _ = _proc(pid)
        require(state not in (b"Z", b"X") and proc.stat().st_uid == os.getuid()
                and (proc / "exe").samefile("/usr/bin/python3"), "watcher")
        args = (proc / "cmdline").read_bytes().split(b"\0")
        require(args[0] in (b"python3", b"/usr/bin/python3") and
                (args[1:2] == [b"/usr/bin/ming-shell"] or args[1:3] in
                 ([b"-B", b"/usr/bin/ming-shell"], [b"-IB", b"/usr/bin/ming-shell"])), "watcher")

        def prop(name, kind):
            value = self._read(shell[0], s.WATCH_PATH, s.BUS + ".Properties", "Get", "(ss)",
                               (s.WATCHER, name), "(v)").get_child_value(0).get_variant()
            require(value.get_type_string() == kind, "watcher")
            return value.unpack()

        require(prop("IsStatusNotifierHostRegistered", "b") is True, "watcher")
        ids = prop("RegisteredStatusNotifierItems", "as")
        require(len(ids) <= 24 and len(set(ids)) == len(ids), "registry")
        return (*shell, stamp), tuple(ids)

    def _consume(self, task, source):
        value = None
        while True:
            try:
                request = task.send(value)
            except StopIteration as done:
                return done.value
            require(request[0] == source.owner and request[3] in ("Get", "GetLayout"), "item")
            try:
                value = self.wire._decode(self._read(*request), request)
            except self.GLib.Error:
                value = None

    def snapshot(self, pid):
        shell, ids = self.watcher()
        matched = []
        for identifier in ids:
            service, _, path = identifier.partition("/")
            unique, process = self.resolve(service)
            if process == pid:
                require(self.sni.peer(unique, service) and self.sni.object_path("/" + path)
                        and (service == unique or path == "StatusNotifierItem"), "registry")
                matched.append(self.sni.Peer(unique, service, "/" + path))
        require(len(matched) == 1, "registry")
        source = matched[0]
        item = self._consume(self.sni.inspect(source), source)
        require(item and item.menu, "item")
        actions = self._consume(self.sni.menu_actions(source, item), source)
        quit_items = [a for a in actions if a.kind == "quit"]
        require(len(quit_items) == 1, "no-quit")
        require(self.resolve(source.service) == (source.owner, pid), "changed")
        return shell, ids, source, item, quit_items[0]

    def cleared(self, snapshot):
        shell, ids = self.watcher()
        require(shell == snapshot[0], "changed")
        source = snapshot[2]
        return (source.service + source.path not in ids
                and not self.lookup("NameHasOwner", source.owner, "(b)")
                and not self.lookup("NameHasOwner", source.service, "(b)"))


def _one(values):
    require(len(values) <= 1, "ambiguous")
    return values[0] if values else None


def _nodes(root, spi, deadline):
    pending = [root]
    count = 0
    while pending:
        require(time.monotonic() < deadline and count < 640, "timeout")
        node = pending.pop()
        count += 1
        if node is None or node.get_role() in (spi.Role.PASSWORD_TEXT, spi.Role.ENTRY, spi.Role.TEXT):
            continue
        yield node
        n = node.get_child_count()
        require(0 <= n <= 96, "accessibility")
        pending.extend(node.get_child_at_index(i) for i in range(n))


def _select(root, spi, step, label, deadline):
    controls = []
    for node in _nodes(root, spi, deadline):
        if node.get_role() not in (spi.Role.PUSH_BUTTON, spi.Role.TOGGLE_BUTTON):
            continue
        state = node.get_state_set()
        if not state.contains(spi.StateType.SHOWING) or not state.contains(spi.StateType.SENSITIVE):
            continue
        if node.get_name() == label or step == "center" and node.get_description() == label:
            controls.append(node)
    return _one(controls)


def _row(group, spi, name, deadline):
    # Each GTK row has its own title label immediately inside its column.
    labels = [node for node in _nodes(group, spi, deadline) if node.get_role() == spi.Role.LABEL
              and node.get_state_set().contains(spi.StateType.SHOWING) and node.get_name() == name]
    title = _one(labels)
    if not title:
        return None
    row = title.get_parent()
    require(row and row != group and row.get_child_at_index(0) == title, "ambiguous")
    return row


def _press(node, spi, pid, step, label):
    require((step, label) in (("center", "控制中心"), ("menu", "菜单"), ("quit", "退出"))
            or step == "expanded" and re.fullmatch(r"后台应用（(?:[1-9]|1[0-9]|2[0-4])）", label), "refused")
    node.clear_cache()
    require(node.get_name() == label or step == "center" and node.get_description() == label, "changed")
    require(node.get_role() == spi.Role.PUSH_BUTTON
            or step == "menu" and node.get_role() == spi.Role.TOGGLE_BUTTON, "changed")
    action = "activate" if step == "expanded" else "click"
    state = node.get_state_set()
    require(node.get_process_id() == pid and state.contains(spi.StateType.SHOWING)
            and state.contains(spi.StateType.SENSITIVE), "identity")
    iface = node.get_action_iface()
    require(iface and iface.get_n_actions() == 1 and iface.get_action_name(0) == action, "refused")
    require(iface.do_action(0), "refused")  # no retry, keyboard injection or coordinate fallback


def _navigate(snapshot, result, validate, deadline):
    from gi.repository import Atspi, GLib
    pid, name = snapshot[0][1], snapshot[3].name
    desktop = Atspi.get_desktop(0)
    n = desktop.get_child_count()
    require(0 < n <= 64, "accessibility")
    apps = [desktop.get_child_at_index(i) for i in range(n)]
    app = _one([x for x in apps if x and x.get_process_id() == pid])
    require(app, "accessibility")
    labels = ("控制中心", "后台应用（%d）" % len(snapshot[1]), "菜单", "退出")
    group = None
    for step, label in zip(STEPS[1:], labels):
        until = min(deadline, time.monotonic() + 2.5)
        while True:
            for _ in range(8):
                if not GLib.MainContext.default().iteration(False):
                    break
            app.clear_cache()
            scope = _row(group, Atspi, name, deadline) if group else app
            target = _select(scope, Atspi, step, label, deadline) if scope else None
            if target:
                break
            require(time.monotonic() < until, step)
            time.sleep(.12)
        if step == "expanded":
            group = target
        validate()
        require(time.monotonic() < deadline, "timeout")
        _press(target, Atspi, pid, step, label)
        result["steps"].append(step)
        time.sleep(.42)  # GTK activation, mapping and asynchronous SNI refresh


def _observe(result, sample, deadline):
    start = None
    for _ in range(32):
        if time.monotonic() >= deadline:
            break
        remaining, cleared = sample()
        now = time.monotonic()
        if now > deadline:
            return "timeout"
        result.update(remaining=remaining, registry_clear=cleared)
        if remaining or not cleared:
            result.update(clean_samples=0, quiet_ms=0)
            start = None
        else:
            start = start or now
            result["clean_samples"] += 1
            result["quiet_ms"] = int((now - start) * 1000)
            if result["clean_samples"] >= 3 and result["quiet_ms"] >= 2000:
                return SUCCESS
        time.sleep(.32)
    return "residual" if result["remaining"] else "not-cleared"


def exercise(probe, check, owner):
    """Run once from the existing unprivileged vendor GTK callback after WM close."""
    result = dict(result="unavailable", steps=[], remaining=None, registry_clear=False,
                  clean_samples=0, quiet_ms=0)
    registry = None
    try:
        result["result"] = "fixture"
        module, sni, wire = _guard(probe, check)
        deadline = time.monotonic() + 22
        original = probe.residence
        tracked = {pid: start for pid, (start, _) in original.before.items()}

        def session():
            probe.require_offline()
            require(owner["session"](probe.bus)[1] is False and owner["focused_agent"]() is None, "session")

        def live():
            session()
            processes = probe.running()
            current, _, _ = module["_processes"](probe.owned, processes)
            require(len(current) == len(processes)
                    and current.get(original.owner) == original.before[original.owner]
                    and current[original.owner][1] == MAIN
                    and Path(f"/proc/{original.owner}/exe").samefile(MAIN), "identity")
            _tree(tracked, processes)

        result["result"] = "identity"
        live()
        result["result"] = "watcher"
        registry = Registry(sni, wire, deadline)
        first = registry.snapshot(original.owner)
        result["steps"].append("verified")

        def validate():
            live()
            require(registry.snapshot(original.owner) == first, "changed")
            session()

        result["result"] = "accessibility"
        _navigate(first, result, validate, deadline)

        def sample():
            session()
            remaining = _tree(tracked, probe.running())
            return remaining, registry.cleared(first)

        result["result"] = "unavailable"
        result["result"] = _observe(result, sample, min(deadline, time.monotonic() + 11))
    except Stop as exc:
        result["result"] = exc.args[0]
    except Exception:
        pass  # no traces, accessibility text, bus names or vendor error details
    finally:
        if registry:
            try:
                registry.bus.close_sync(None)
            except Exception:
                pass
    return result
