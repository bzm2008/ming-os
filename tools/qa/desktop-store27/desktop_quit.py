"""Optional, single-candidate, offline observation after the existing WM close.

Never return process, SNI, window, menu or user identifiers. Only the installed
Shell may dispatch the selected operation. Its GTK path is used at most once.
"""
import os
from pathlib import Path
import pwd
import re
import sys
import time

import tx
from tx import require

ROOT = Path("/usr/local/lib/ming-qa-domestic")
LIB = Path("/usr/lib/ming-os")
TOOLS = {"tray_action.py": "0ceba3a9b9417db433b6c324ae66fa2b5a28dd3bef13d65057d565de90a628a2",
         "session_probe.py": "619a4cfa2851feb01db4900a75429a3dccab23de20e170c2e9c4f95deef2a268"}
SHELL = {
    "/usr/bin/ming-shell": "6a2acef3c94cbbef63834a12d86524c703cb735baa8115d29e87e6ad88ccea2f",
    **{str(LIB / "ming_shell" / name): digest for name, digest in {
        "__init__.py": "b328c779d9d1ac148c066b1c56b6f8bef7974333618123f6d20f9c34dc2b9142",
        "tray27.py": "084673ae691f20f63c2a74b38905e661c524b41494587503403bacf0a70a8c1f",
        "tray27_bus.py": "f42863d7cc40af81994ee6fea445313a195d0791363c92cc42d3c27609370719",
        "tray27_gtk.py": "ef061dc9111518d25b67500f8320463bbba1ba8e140ea07dff0b9b1134e98ebd",
        "web_launch27.py": "aef0bdda7869fb0032d758d57ee8579b3ae0e4188efd6a3af48c09fa2b660aee",
        "catalog27.py": "880ed247b5ac45e0d74d6e99b38640285fdeed487ffec14f10a5767298db1a09",
    }.items()}
}
STEPS = ("verified", "center", "expanded", "menu", "quit")
REQUIRED = ("requested", "window_owner", "window_closed", "session", "unique_owner", "exact_quit",
            "stable_menu", *STEPS, "registry_clear", "processes_gone", "success")
FAILURES = ("fixture", "session-invalid", "not-resident", "identity", "watcher", "registry", "item",
            "no-quit", "changed", "accessibility", "center", "expanded", "menu", "quit", "ambiguous",
            "refused", "timeout", "residual", "not-cleared", "abnormal", "unavailable")
FLAGS = tuple("tray_" + k for k in REQUIRED) + tuple("tray_error_" + k.replace("-", "_") for k in FAILURES)
MENU_SIGNALS = ("tray_menu_measured", "tray_brand_in_title", "tray_brand_in_id",
                "tray_exact_brand_label", "tray_qualified_label", "tray_disabled_item", "tray_nested")
FLAGS += MENU_SIGNALS
COUNTS = ("tray_remaining", "tray_quiet_ms", "tray_clean_samples")


def ready(data):
    return (all(data.get(k) is True for k in ("entry_verified", "installed_store_launch", "exact_provider",
                "window_stable", "ancestors_verified", "input_verified", "media_readonly", "offline",
                "no_capture_device", "renderer_restricted"))
            and all(data.get(k) is False for k in ("exited_after_close", "closed_after_grace", "sandbox_disabled"))
            and 0 < data.get("renderer_count", 0) == data.get("filtered") == data.get("no_new_privs")
            and data.get("process_count") == data.get("residual_processes") == 1
            and 180 <= data.get("width", 0) <= 4096 and 100 <= data.get("height", 0) <= 4096)


def evidence(data):
    return (ready(data) and all(data.get("tray_" + k) is True for k in REQUIRED)
            and not any(key.startswith("tray_error_") for key in data)
            and data.get("tray_remaining") == 0 and 3 <= data.get("tray_clean_samples", 0) <= 32
            and 2000 <= data.get("tray_quiet_ms", 0) <= 12000)


def stamp(pid, exe):
    root = Path("/proc") / str(pid)
    uid = str(os.getuid())
    fields = (root / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    ids = [line.split()[1:] for line in (root / "status").read_text().splitlines() if line.startswith("Uid:")]
    require(pid > 1 and ids == [[uid]*4] and root.stat().st_uid == os.getuid()
            and fields[0] not in (b"Z", b"X") and os.readlink(root / "exe") == exe
            and (root / "exe").samefile(exe), "identity")
    return int(fields[19])


class Window:
    """Passively bind the exact samples used by domestic_guest.launch before WM_DELETE."""
    def __init__(self, plan, read):
        self.plan, self.read = plan, read
        self.last = None
        self.same = False
        self.invalid = False

    def __call__(self, app, owned):
        value = self.read(app, owned)
        current = None
        if value and app == self.plan["app"] and self.plan["executable"] in owned:
            pid, wid, _ = value
            try:
                current = int(pid), wid, stamp(int(pid), self.plan["executable"])
            except (OSError, RuntimeError, ValueError, IndexError):
                # Do not interfere with the existing launch or its close timer.
                self.invalid = True
            if current and self.last and current[:2] == self.last[:2] and current != self.last:
                self.invalid = True
        self.same = not self.invalid and current is not None and current == self.last
        self.last = current
        return value


def permitted(item, choice, stats, app=None):
    # The optional branded label must agree with the exact package under
    # test as well as its SNI title. A heuristic observation cannot qualify.
    if not (item.name and item.identity and item.menu and choice.kind == "quit"
            and type(choice.node) is int and choice.node > 0
            and type(choice.revision) is int and choice.revision >= 0
            and type(choice.label) is str and choice.label.isprintable() and len(choice.label) <= 96
            and stats.get("state") == "eligible" and stats.get("eligible") == stats.get("recognized") == 1
            and stats.get("malformed") == 0):
        return False
    normalized = re.sub(r"^_(?=[a-zA-Z])| *\([&_]?[qQxXoO]\)$", "", choice.label).strip().lower()
    if normalized in ("退出", "退出应用", "退出程序", "quit", "exit"):
        return True
    return (app == "note-gen" and type(item.name) is str and item.name.lower() in ("notegen", "note-gen")
            and choice.label.lower().strip() in ("退出 notegen", "退出notegen", "quit notegen", "exit notegen"))


def hints(app, item, reply):
    """Report only candidate label classes. Never use these to approve a click."""
    brand = {"note-gen":"notegen", "vibe":"vibe"}[app]
    _, items = reply
    require(type(items) in (tuple, list) and len(items) <= 48, "fixture")
    def matches(value):
        return type(value) is str and value.strip().lower() in (brand, app)
    result = dict.fromkeys(MENU_SIGNALS, False)
    result.update(tray_menu_measured=True, tray_brand_in_title=matches(item.name),
                  tray_brand_in_id=matches(item.identity))
    for _, props, children in items:
        label=props.get("label")
        if not isinstance(label, str) or len(label)>96 or not label.isprintable():
            continue
        text=label.lower().strip()
        result["tray_nested"] |= bool(children or props.get("children-display"))
        result["tray_disabled_item"] |= props.get("enabled", True) is not True
        result["tray_exact_brand_label"] |= text in ("退出 "+brand,"退出"+brand,"quit "+brand,"exit "+brand)
        result["tray_qualified_label"] |= bool(re.search(r"退出|(?:^|[^a-z])(?:quit|exit)(?:$|[^a-z])",text))
    return result


def observe_menu(task, item, app, readings):
    """Pass through the original generator without issuing any new D-Bus request."""
    reply=None
    while True:
        try:
            query=task.send(reply)
        except StopIteration as end:
            return end.value
        reply=yield query
        if query[3]=="GetLayout" and reply is not None:
            try:
                readings.update(hints(app, item, reply))
            except (TypeError, ValueError, AttributeError, RuntimeError, KeyError):
                pass


def snapshot(registry, owners, pid, members, data, app=None):
    shell, ids = registry.watcher()
    require(owners(ids, lambda key: registry.resolve(key)[1], members) == ({pid}, 1), "registry")
    data["tray_unique_owner"] = True
    row = registry.snapshot(pid)
    require(row[:2] == (shell, ids), "changed")
    require(permitted(row[3], row[4], registry.menu_stats, app), "no-quit")
    data["tray_exact_quit"] = True
    return row


def submit(action, registry, owners, pid, live, sample, deadline, result, data, app=None):
    first = snapshot(registry, owners, pid, live(), data, app)
    time.sleep(.3)

    def validate():
        require(snapshot(registry, owners, pid, live(), data, app) == first, "changed")
        live()

    validate()
    data["tray_stable_menu"] = True
    result["steps"].append("verified")
    # The pinned helper calls validate again immediately before each GTK action.
    action._navigate(first, result, validate, deadline)
    require(tuple(result["steps"]) == STEPS and time.monotonic() < deadline, "changed")
    return action._observe(result, lambda: sample(first), min(deadline, time.monotonic() + 11))


def trusted(path, digest):
    require(path.is_file() and path.resolve() == path and all(
        p.stat().st_uid == 0 and not p.stat().st_mode & 0o022 for p in (path, *path.parents))
        and tx.digest(path) == digest, "fixture")


def scope(base, plan, phase):
    uid = os.getuid()
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and 1000 <= uid < 60000
            and uid == os.geteuid() and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path(__file__) == ROOT / "desktop_quit.py" == Path(__file__).resolve()
            and not Path("/run/live").exists() and Path("/etc/ming-ota-slot").read_text().strip() == "A"
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == "MingDesktopStore"
            and (dmi / "product_version").read_text().strip() == phase
            and (phase == "reopen" or phase == "old" and plan["mode"] == "upgrade")
            and base.ROOT == ROOT and base.PROBE == ROOT / "guest_tx.py", "fixture")
    rec = tx.read(Path("/etc/ming-os-build.json"))
    lock = tx.validate(tx.read(ROOT / "plan.json"))
    require(lock.get(tx.GTK_QUIT) is True and rec["build_id"] == tx.QUIT_BUILD
            and rec["source_commit"] == lock["commit"] and all(plan.get(k) == v for k, v in lock.items())
            and plan[phase] == lock["old" if phase == "old" else "new"], "fixture")
    for path, digest in SHELL.items():
        trusted(Path(path), digest)
    for name, digest in TOOLS.items():
        trusted(ROOT / name, digest)


def run(base, window, no_capture, parents, daily):
    data, plan, phase = base.data, base.plan, base.phase
    require(not any(k in data for k in FLAGS + COUNTS), "identity")
    data["tray_requested"] = True
    result = dict(steps=[], registry_clear=False, remaining=None, quiet_ms=0, clean_samples=0)
    registry = session = None
    reason = "unavailable"
    try:
        require(ready(data), "not-resident")
        require(window.same and window.last, "identity")
        scope(base, plan, phase)
        base.entry_checks(data, plan["app"])
        stage = "old" if phase == "old" else "new"
        parents(plan, stage)
        require(daily.same_version(plan, stage) and daily.catalog(plan) == plan["vendor"], "identity")
        import tray_action as action
        import session_probe
        sys.path.insert(0, str(LIB))
        try:
            from ming_shell import tray27, tray27_bus
        finally:
            sys.path.pop(0)
        for module, folder in ((tray27, LIB / "ming_shell"), (tray27_bus, LIB / "ming_shell"),
                               (action, ROOT), (session_probe, ROOT)):
            require(Path(module.__file__) == folder / (module.__name__.split(".")[-1] + ".py"), "fixture")
        require(tuple(action.STEPS) == STEPS, "fixture")
        session = base.owner["connect"]()
        pid, _, birth = window.last
        exe = plan["executable"]
        tracked = {pid: birth}

        def isolated():
            require(set(os.listdir("/sys/class/net")) == {"lo"} and no_capture()
                    and base.owner["session"](session)[1] is False
                    and not base.owner["focused_agent"](), "session-invalid")
            data["tray_session"] = True

        def live():
            isolated()
            members = base.check["vendor_processes"](plan["app"])
            require(members == {pid: exe} and stamp(pid, exe) == birth, "identity")
            data["tray_window_owner"] = True
            # A timeout, an unavailable X server or a visible client blocks the next step.
            require(base.check["run"]("/usr/bin/xprop", "-root", "_NET_CLIENT_LIST").startswith("_NET_CLIENT_LIST(")
                    and not base.check["run"]("/usr/bin/xdotool", "search", "--onlyvisible",
                                              "--pid", str(pid), allowed=(1,)), "changed")
            data["tray_window_closed"] = True
            action._tree(tracked, members)
            require(stamp(pid, exe) == birth, "changed")
            return members

        def sample(first):
            isolated()
            members = base.check["vendor_processes"](plan["app"])
            remaining = action._tree(tracked, members)
            return max(len(members), remaining), registry.cleared(first)

        deadline = time.monotonic() + 22
        isolated()
        registry = action.Registry(tray27, tray27_bus, deadline)
        consume = registry._consume
        def measured(task, source, item=None):
            if item is not None:
                task = observe_menu(task, item, plan["app"], data)
            return consume(task, source, item)
        registry._consume = measured
        reason = submit(action, registry, session_probe._tray_owners, pid, live, sample, deadline, result, data, plan["app"])
    except Exception as error:
        reason = error.args[0] if error.args and error.args[0] in FAILURES else "unavailable"
    finally:
        for bus in (registry.bus if registry else None, session):
            if bus is not None:
                try:
                    bus.close_sync(None)
                except Exception:
                    reason = "unavailable"
    require(result["steps"] == list(STEPS[:len(result["steps"])]), "identity")
    for step in result["steps"]:
        data["tray_" + step] = True
    if result["remaining"] is not None:
        data.update(tray_remaining=result["remaining"], tray_clean_samples=result["clean_samples"],
                    tray_quiet_ms=result["quiet_ms"], tray_registry_clear=result["registry_clear"] is True,
                    tray_processes_gone=result["remaining"] == 0)
    data["tray_success"] = reason == "gone-after-gtk-quit"
    if not data["tray_success"]:
        reason = reason if reason in FAILURES else "unavailable"
        data["tray_error_" + reason.replace("-", "_")] = True
