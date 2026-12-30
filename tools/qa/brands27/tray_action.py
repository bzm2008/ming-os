"""Optional offline WorkBuddy check, separate from the original window-close result.

Stage this root-owned fixture alongside session_probe.py. In the guest, *after*
advancing to window-closed, set data["tray_action"] = exercise(self, check, owner).
In the host, pop that field before validated_window and call
checked(row, report["residence"], data["close_remaining"]). Never reinterpret
the original close or renderer results. Only the shell's GTK accessibility
actions are used. The session bus here is read-only, including for the menu.
Optional pre-close observation: immediately after creating probe.residence,
set probe.tray_visible = observe_visible(probe, check, owner). This never
presses a control and does not qualify any renderer or exit action.

Process counters count package processes, not threads. "both" means leader
NoNewPrivs=1 and Seccomp=2 with no known disable flag. This does not establish
the contents of a filter, all thread states, or a WebContents association.
Menu categories describe a bounded depth-one GetLayout, not private submenus.
The separate passive window samples are diagnostics only; they do not affect
renderer, normal-exit or release acceptance. A passive renderer-task count
classifies a process by the states of all sampled tasks, and descendant counts
remain unassigned even when the kernel exposes both isolation flags.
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


MENU_STATES = (
    "not-sampled", "invalid-item", "menu-unreadable", "no-menu", "layout-unavailable",
    "layout-timeout", "layout-unsupported", "layout-too-large", "invalid-root", "root-hidden",
    "root-disabled", "node-limit", "invalid-structure", "invalid-ids", "empty", "unreadable-fields",
    "submenu-only", "no-match", "unrecognized-label", "blocked", "ambiguous", "eligible",
)
MENU_COUNTS = (
    "nodes", "malformed", "submenus", "separators", "toggles", "hidden", "disabled",
    "labels", "recognized", "eligible", "branded", "qualified", "logout", "close", "open",
)
ROLES = ("owner", "renderer", "zygote", "gpu", "utility", "crashpad", "other_type", "other")
ROLE_COUNTS = (
    "total", "unchanged", "inspected", "unavailable", "no_new_privs", "filtered", "both",
    "sandbox_off", "nested_pid_namespace", "renderer_id_switch", "renderer_comm",
    "webcontents_comm", "renderer_thread", "webcontents_thread", "compositor_thread",
    "incomplete_threads", "zygote_children", "flattened_renderer", "name_only",
    "renderer_both", "named_both", "zygote_children_both",
) + ROLES
PASSIVE_TIMES = (0, 5, 10, 15, 20)
PASSIVE_COUNTS = ("renderer_tasks_all_both", "renderer_tasks_not_all_both", "renderer_tasks_unknown",
                  "unattributed_descendants", "unattributed_both", "unattributed_status_unknown")
PASSIVE_STATES = ("observed", "unavailable", "window-changed", "time-limit")


def _menu(state):
    return dict.fromkeys(MENU_COUNTS, 0) | {"state": state}


def _menu_summary(sni, decoded, item=None):
    """Classify the original reply only. No new action or looser matching path."""
    if decoded is None:
        return _menu("invalid-structure")
    revision, rows = decoded
    if len(rows) > sni.MAX_NODES:
        return _menu("node-limit")
    out = _menu("empty")
    out["nodes"] = len(rows)
    ids = set()
    for node, props, children in rows:
        if type(node) is not int or node <= 0 or node in ids:
            return _menu("invalid-ids")
        ids.add(node)
        if not isinstance(props, dict):
            out["malformed"] += 1
            continue
        out["submenus"] += int(bool(children or props.get("children-display")))
        out["toggles"] += int(bool(props.get("toggle-type")))
        out["separators"] += int(props.get("type") == "separator")
        out["hidden"] += int(props.get("visible", True) is not True)
        out["disabled"] += int(props.get("enabled", True) is not True)
        label = props.get("label")
        if not isinstance(label, str) or not label:
            continue
        out["labels"] += 1
        kind = sni._kind(label)
        branded = getattr(sni, "_branded_quit", None)
        if kind == "quit" or (branded and branded(label, item)):
            out["recognized"] += 1
            flags = {"item":item} if branded else {}
            out["eligible"] += int(bool(sni.actions(revision, [(node, props, children)], **flags)))
        elif kind == "open":
            out["open"] += 1
        elif len(label) <= 96 and label.isprintable():
            # Hints only, never authorization. Do not retain text, IDs or hashes.
            text = label.casefold().strip()
            if text in ("退出workbuddy", "退出 workbuddy", "quit workbuddy", "exit workbuddy"):
                out["branded"] += 1
            elif text in ("退出登录", "退出登陆", "退出账号", "注销", "log out", "sign out", "logout"):
                out["logout"] += 1
            elif text in ("close", "关闭", "关闭窗口", "close window"):
                out["close"] += 1
            elif re.search(r"退出|(?:^|[^a-z])(?:quit|exit)(?:$|[^a-z])", text):
                out["qualified"] += 1
    if out["eligible"]:
        out["state"] = "eligible" if out["eligible"] == 1 else "ambiguous"
    elif out["recognized"]:
        out["state"] = "blocked"
    elif out["branded"] or out["qualified"]:
        out["state"] = "unrecognized-label"
    elif out["malformed"]:
        out["state"] = "unreadable-fields"
    elif out["submenus"] and out["submenus"] + out["separators"] == len(rows):
        out["state"] = "submenu-only"
    elif rows:
        out["state"] = "no-match"
    return out


def _layout_failure(wire, reply, limit):
    # Keep the same type, depth and size limits as the installed shell decoder.
    root = reply.get_child_value(1)
    if root.get_child_value(0).get_int32() != 0:
        return "invalid-root"
    if root.get_child_value(2).n_children() > limit:
        return "node-limit"
    props = wire._fields(root)
    if props is None:
        return "unreadable-fields"
    if not props.get("visible", True):
        return "root-hidden"
    if not props.get("enabled", True):
        return "root-disabled"
    return "invalid-structure"


def _layout_error(gio, error):
    if error.matches(gio.io_error_quark(), gio.IOErrorEnum.TIMED_OUT):
        return "layout-timeout"
    remote = gio.DBusError.get_remote_error(error)
    if remote in ("org.freedesktop.DBus.Error.UnknownMethod", "org.freedesktop.DBus.Error.UnknownObject",
                  "org.freedesktop.DBus.Error.UnknownInterface"):
        return "layout-unsupported"
    if remote in ("org.freedesktop.DBus.Error.NoReply", "org.freedesktop.DBus.Error.Timeout"):
        return "layout-timeout"
    return "layout-unavailable"


def _valid_sample(sample, limit):
    if type(sample) is not dict or set(sample) != {"menu", "processes"}:
        return False
    m, p = sample["menu"], sample["processes"]
    if not (type(m) is dict and set(m) == set(MENU_COUNTS) | {"state"} and m["state"] in MENU_STATES
            and all(type(m[k]) is int and 0 <= m[k] <= 48 for k in MENU_COUNTS)
            and all(m[k] <= m["nodes"] for k in MENU_COUNTS)
            and m["eligible"] <= m["recognized"] <= m["labels"]
            and sum(m[k] for k in ("recognized", "branded", "qualified", "logout", "close", "open")) <= m["labels"]
            and (m["state"] == "eligible") == (m["eligible"] == 1)
            and (m["state"] == "ambiguous") == (m["eligible"] > 1)):
        return False
    return _valid_process_summary(p, limit)


def _valid_process_summary(p, limit):
    return (type(p) is dict and set(p) == set(ROLE_COUNTS)
            and all(type(p[k]) is int and 0 <= p[k] < 512 for k in ROLE_COUNTS)
            and 0 < p["total"] == p["inspected"] + p["unavailable"]
            and (limit is None or p["total"] == limit)
            and p["unchanged"] <= p["total"] and p["owner"] <= 1
            and sum(p[k] for k in ROLES) == p["inspected"]
            and all(p[k] <= p["inspected"] for k in ROLE_COUNTS if k not in ("total", "unavailable", "unchanged"))
            and p["both"] <= min(p["no_new_privs"], p["filtered"])
            and p["renderer_both"] <= min(p["both"], p["renderer"])
            and p["named_both"] <= min(p["both"], p["name_only"])
            and p["zygote_children_both"] <= min(p["both"], p["zygote_children"]))


def checked_passive(rows):
    """Closed schema for separate, aggregate-only pre-close observations."""
    if type(rows) is not list or not 1 <= len(rows) <= len(PASSIVE_TIMES):
        raise ValueError("invalid passive observations")
    previous = -1
    for index, row in enumerate(rows):
        if not (type(row) is dict and set(row) == {"elapsed_ms", "state", "processes", "isolation"}
                and type(row["elapsed_ms"]) is int
                and 0 <= row["elapsed_ms"] <= 25000
                and row["elapsed_ms"] > previous and row["state"] in PASSIVE_STATES
                and (row["state"] != "observed" or row["elapsed_ms"] >= PASSIVE_TIMES[index] * 1000)):
            raise ValueError("invalid passive sample")
        previous = row["elapsed_ms"]
        p, isolation = row["processes"], row["isolation"]
        if row["state"] != "observed":
            if p is not None or isolation is not None or index != len(rows) - 1:
                raise ValueError("invalid unavailable observation")
        elif not (_valid_process_summary(p, None) and p["owner"] == 1
                  and type(isolation) is dict and set(isolation) == set(PASSIVE_COUNTS) | {"tree_incomplete"}
                  and all(type(isolation[key]) is int and 0 <= isolation[key] < 512 for key in PASSIVE_COUNTS)
                  and type(isolation["tree_incomplete"]) is bool
                  and sum(isolation[key] for key in PASSIVE_COUNTS[:3]) == p["renderer"]
                  and isolation["unattributed_both"] + isolation["unattributed_status_unknown"]
                      <= isolation["unattributed_descendants"]):
            raise ValueError("invalid passive process observation")
    return rows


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
    fields = {"result", "steps", "remaining", "registry_clear", "clean_samples", "quiet_ms"}
    if not (type(row) is dict and set(row) in (fields, fields | {"diagnostics"})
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
    if "diagnostics" in row:
        samples = row["diagnostics"]
        if not (type(samples) is dict and set(samples) == {"visible", "resident"}
                and (samples["visible"] is None or _valid_sample(samples["visible"], residence["tracked_before"]))
                and (samples["resident"] is None or _valid_sample(samples["resident"], None))
                and (row["result"] != SUCCESS or samples["resident"] is not None
                     and samples["resident"]["menu"]["state"] == "eligible")):
            raise ValueError("invalid tray diagnostics")
    return row


def _trusted(path):
    stat = path.stat()
    require(path.resolve() == path and path.is_file() and stat.st_uid == 0 and not stat.st_mode & 0o022,
            "fixture")


def _guard(probe, check, visible=False):
    for path in (ROOT / "session_probe.py", ROOT / "tray_action.py", ROOT / "phase",
                 Path("/usr/bin/ming-shell"), Path(MAIN)):
        _trusted(path)
    require(Path(__file__) == ROOT / "tray_action.py" and probe.app == probe.pkg == "workbuddy"
            and probe.phase in ("install", "reopen") and (ROOT / "phase").read_text() == probe.phase
            and (probe.stage in ("offline", "closed") if visible
                 else probe.stage == "window-closed" and probe.data["window_closed"] is True), "fixture")
    module = runpy.run_path(str(ROOT / "session_probe.py"))
    module["guard"]()  # isolated Python, mingtester, exact desktop hash, disposable QEMU slot A, offline
    require(probe.digest == SHA256 and probe.item["sha256"] == SHA256
            and check["package_state"]("workbuddy") == PACKAGE
            and MAIN in probe.owned and str(module["DESKTOP"]) in probe.owned
            and probe.owned == set(check["run"]("dpkg-query", "-L", "workbuddy").splitlines())
            and os.access(MAIN, os.X_OK), "package")
    if not visible:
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


def _proc_stat(path):
    parts = path.read_bytes().rsplit(b") ", 1)[-1].split()
    return int(parts[19]), parts[0], int(parts[49])


def _proc(pid):
    return _proc_stat(Path("/proc") / str(pid) / "stat")


def _status_fields(path, keys):
    return {k: v.strip() for k, _, v in (line.partition(b":") for line in path.read_bytes().splitlines())
            if k in keys}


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


def _role(owner, command, status, threads):
    """Local classification only. A thread name does not attest a WebContents PID."""
    args = set(re.split(rb"[\x00 \t]+", command))
    kinds = {v for v in args if v.startswith(b"--type=")}
    tokens = {b"--type=renderer": "renderer", b"--type=zygote": "zygote",
              b"--type=gpu-process": "gpu", b"--type=utility": "utility",
              b"--type=crashpad-handler": "crashpad"}
    if owner:
        role = "owner"
    elif len(kinds) == 1:
        role = tokens.get(next(iter(kinds)), "other_type")
    else:
        role = "other_type" if kinds else "other"
    nnp = status.get(b"NoNewPrivs") == b"1"
    filtered = status.get(b"Seccomp") == b"2"
    off = bool(args & {b"--no-sandbox", b"--disable-seccomp-filter-sandbox", b"--disable-setuid-sandbox"})
    both = nnp and filtered and not off
    comm = status.get(b"Name", b"").lower()
    renderer = {b"crrenderermain", b"renderer", b"renderermain"}
    web = {b"webcontents", b"webcontentsimpl"}
    names = {name.lower() for name in threads}
    named = role != "renderer" and (comm in renderer | web or bool(names & (renderer | web)))
    return dict(role=role, no_new_privs=nnp, filtered=filtered, both=both, sandbox_off=off,
                nested_pid_namespace=len(status.get(b"NSpid", b"").split()) > 1,
                renderer_id_switch=any(re.fullmatch(rb"--renderer-client-id=[0-9]+", a) for a in args),
                renderer_comm=comm in renderer, webcontents_comm=comm in web,
                renderer_thread=bool(names & renderer), webcontents_thread=bool(names & web),
                compositor_thread=bool(names & {b"compositor", b"compositortilew"}),
                flattened_renderer=role == "renderer" and b"--type=renderer" not in command.split(b"\0"),
                name_only=named, renderer_both=role == "renderer" and both, named_both=named and both)


def _thread_status(root, pid, uid, deadline):
    """Only assess all currently observable tasks of an explicitly identified renderer."""
    def tasks():
        entries = []
        for thread in (root / "task").iterdir():
            require(len(entries) < 256 and time.monotonic() < deadline and thread.name.isdigit(), "timeout")
            entries.append(thread)
        return entries

    try:
        entries = tasks()
        require(any(t.name == str(pid) for t in entries), "identity")
        restricted = True
        for thread in entries:
            require(time.monotonic() < deadline, "timeout")
            start, state, _ = _proc_stat(thread / "stat")
            fields = _status_fields(thread / "status", (b"Tgid", b"Uid", b"NoNewPrivs", b"Seccomp"))
            require(state not in (b"Z", b"X") and fields[b"Tgid"] == str(pid).encode()
                    and set(fields[b"Uid"].split()) == {uid}
                    and fields[b"NoNewPrivs"] in (b"0", b"1") and fields[b"Seccomp"] in (b"0", b"1", b"2")
                    and _proc_stat(thread / "stat")[0] == start, "identity")
            restricted &= fields[b"NoNewPrivs"] == b"1" and fields[b"Seccomp"] == b"2"
        require({t.name for t in entries} == {t.name for t in tasks()}, "changed")
        return "all_both" if restricted else "not_all_both"
    except (OSError, ValueError, KeyError, IndexError, Stop):
        return "unknown"


def _process_row(pid, identity, owner, deadline, *, thread_evidence=False):
    """Read only same-UID package executables whose birth stamps still match."""
    start, exe = identity
    root = Path("/proc") / str(pid)
    uid = str(os.getuid()).encode()

    def inspect():
        stamp, state, _ = _proc(pid)
        require(time.monotonic() < deadline and stamp == start and state not in (b"Z", b"X")
                and exe.startswith("/opt/WorkBuddy/") and os.readlink(root / "exe") == exe
                and (root / "exe").samefile(exe), "identity")
        fields = _status_fields(root / "status", (b"Uid", b"Name", b"PPid", b"Seccomp", b"NoNewPrivs", b"NSpid"))
        require(set(fields[b"Uid"].split()) == {uid}, "identity")
        return fields

    fields = inspect()
    with (root / "cmdline").open("rb") as stream:
        command = stream.read(65537)
    require(0 < len(command) <= 65536, "identity")
    names, incomplete = set(), False
    for i, thread in enumerate((root / "task").iterdir()):
        if i >= 256 or time.monotonic() >= deadline:
            incomplete = True
            break
        if thread.name == str(pid):
            continue
        try:
            names.add((thread / "comm").read_bytes().rstrip(b"\n"))
        except OSError:
            incomplete = True
    row = _role(pid == owner, command, fields, names)
    if thread_evidence and row["role"] == "renderer":
        row["thread_restrictions"] = _thread_status(root, pid, uid, deadline)
    require(inspect() == fields, "changed")
    row["incomplete_threads"] = incomplete
    return int(fields[b"PPid"]), row


def _process_summary(current, original, expected, isolation=None, limit=None):
    out = dict.fromkeys(ROLE_COUNTS, 0)
    out["total"] = expected
    out["unchanged"] = sum(original.before.get(pid) == identity for pid, identity in current.items())
    deadline = time.monotonic() + 1.25
    if limit is not None:
        deadline = min(deadline, limit)
    samples = {}
    for pid, identity in current.items():
        if time.monotonic() >= deadline:
            break
        try:
            if isolation is None:
                samples[pid] = _process_row(pid, identity, original.owner, deadline)
            else:
                samples[pid] = _process_row(pid, identity, original.owner, deadline, thread_evidence=True)
        except (OSError, ValueError, Stop, IndexError, KeyError):
            continue
    out["inspected"] = len(samples)
    out["unavailable"] = expected - len(samples)
    for parent, fields in samples.values():
        if parent in samples and samples[parent][1]["role"] == "zygote":
            out["zygote_children"] += 1
            out["zygote_children_both"] += int(fields["both"])
        out[fields["role"]] += 1
        for key, value in fields.items():
            if key == "thread_restrictions":
                isolation["renderer_tasks_" + value] += 1
            elif key != "role":
                out[key] += int(value)
    return out


def _descendant_observation(current, deadline):
    """Count same-UID descendants missed by executable ownership; never assign a role."""
    uid = str(os.getuid()).encode()
    pending = {pid: identity[0] for pid, identity in current.items()}
    seen = set(pending)
    unknown = both = status_unknown = 0
    incomplete = False
    while pending:
        pid, stamp = pending.popitem()
        root = Path("/proc") / str(pid)
        try:
            require(time.monotonic() < deadline and _proc(pid)[0] == stamp, "identity")
            if pid in current:
                require((root / "exe").samefile(current[pid][1]), "identity")
            fields = _status_fields(root / "status", (b"Uid",))
            require(set(fields[b"Uid"].split()) == {uid}, "identity")
            for index, thread in enumerate((root / "task").iterdir()):
                require(index < 256 and time.monotonic() < deadline, "timeout")
                with (thread / "children").open("rb") as stream:
                    children = stream.read(8193)
                require(len(children) <= 8192, "timeout")
                for child in children.split():
                    require(len(seen) < 511 and time.monotonic() < deadline, "timeout")
                    child = int(child)
                    if child in seen:
                        continue
                    seen.add(child)
                    path = Path("/proc") / str(child) / "status"
                    keys = (b"Uid", b"PPid", b"NoNewPrivs", b"Seccomp")
                    fields = _status_fields(path, keys)
                    require(fields[b"PPid"] == str(pid).encode() and set(fields[b"Uid"].split()) == {uid}, "identity")
                    start, state, _ = _proc(child)
                    if state in (b"Z", b"X"):
                        continue
                    require(_status_fields(path, keys) == fields and _proc(child)[0] == start
                            and _proc(pid)[0] == stamp, "identity")
                    unknown += 1
                    nnp, seccomp = fields.get(b"NoNewPrivs"), fields.get(b"Seccomp")
                    both += int(nnp == b"1" and seccomp == b"2")
                    status_unknown += int(nnp not in (b"0", b"1") or seccomp not in (b"0", b"1", b"2"))
                    pending[child] = start
            require(_proc(pid)[0] == stamp, "identity")
        except (OSError, ValueError, KeyError, IndexError, Stop):
            incomplete = True
        if time.monotonic() >= deadline:
            incomplete = True
            break
    return dict(unattributed_descendants=unknown, unattributed_both=both,
                unattributed_status_unknown=status_unknown, tree_incomplete=incomplete)


class PassiveObservation:
    """Bounded, read-only role samples in an already verified WorkBuddy window."""

    def __init__(self, sample):
        self.start = time.monotonic()
        self.window = sample[:2]
        self.owner = int(sample[0])
        self.before = None
        self.rows = []
        self.module = None

    def tick(self, probe, check, owner, sample):
        index = len(self.rows)
        if (index == len(PASSIVE_TIMES) or self.rows and
                (self.rows[-1]["state"] != "observed" or self.rows[-1]["elapsed_ms"] == 25000)):
            return False
        now = time.monotonic()
        elapsed = int((now - self.start) * 1000)
        unchanged = sample and sample[:2] == self.window
        if unchanged and elapsed < PASSIVE_TIMES[index] * 1000:
            return True
        elapsed = max(elapsed, self.rows[-1]["elapsed_ms"] + 1 if self.rows else 0)
        row = dict(elapsed_ms=min(elapsed, 25000), state="window-changed", processes=None, isolation=None)
        if elapsed >= 25000:
            row["state"] = "time-limit"
        elif unchanged:
            row["state"] = "unavailable"
            try:
                if self.module is None:
                    self.module, _, _ = _guard(probe, check, visible=True)
                probe.require_offline()
                require(owner["session"](probe.bus)[1] is False and owner["focused_agent"]() is None, "session")
                processes = probe.running()
                current, _, _ = self.module["_processes"](probe.owned, processes)
                require(current.get(self.owner, (0, ""))[1] == MAIN
                        and Path(f"/proc/{self.owner}/exe").samefile(MAIN), "identity")
                if self.before is None:
                    self.before = current
                require(current[self.owner] == self.before[self.owner], "identity")
                isolation = dict.fromkeys(PASSIVE_COUNTS, 0)
                summary = _process_summary(current, self, len(processes), isolation, self.start + 25)
                require(summary["owner"] == 1, "identity")
                isolation.update(_descendant_observation(current, min(time.monotonic() + 1.25, self.start + 25)))
                require(_proc(self.owner)[0] == self.before[self.owner][0], "identity")
                probe.require_offline()
                row.update(state="observed", processes=summary, isolation=isolation)
            except Exception:
                pass  # optional supplement; never disclose exception text or metadata
        self.rows.append(row)
        checked_passive(self.rows)
        return row["state"] == "observed" and len(self.rows) < len(PASSIVE_TIMES)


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
        if method == "GetLayout" and value.get_size() > 32768:
            self.menu_stats = _menu("layout-too-large")
            raise Stop("no-quit")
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

    def _consume(self, task, source, item=None):
        value = None
        while True:
            try:
                request = task.send(value)
            except StopIteration as done:
                return done.value
            require(request[0] == source.owner and request[3] in ("Get", "GetLayout"), "item")
            try:
                reply = self._read(*request)
                value = self.wire._decode(reply, request)
                if request[3] == "GetLayout":
                    self.menu_stats = (_menu_summary(self.sni, value, item) if value is not None
                                       else _menu(_layout_failure(self.wire, reply, self.sni.MAX_NODES)))
                elif request[5][1] == "Menu":
                    self.menu_stats = _menu("menu-unreadable" if value is None else "no-menu")
            except self.GLib.Error as error:
                if request[3] == "GetLayout":
                    self.menu_stats = _menu(_layout_error(self.Gio, error))
                elif request[5][1] == "Menu":
                    self.menu_stats = _menu("menu-unreadable")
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
        self.menu_stats = _menu("invalid-item")
        item = self._consume(self.sni.inspect(source), source)
        require(item and item.menu, "item")
        self.menu_stats = _menu("layout-unavailable")
        actions = self._consume(self.sni.menu_actions(source, item), source, item)
        quit_items = [a for a in actions if a.kind == "quit"]
        require(self.resolve(source.service) == (source.owner, pid), "changed")
        require(len(quit_items) == 1, "no-quit")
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


def _diagnose(registry, current, original, expected):
    summary = dict(processes=_process_summary(current, original, expected), menu=_menu("not-sampled"))
    try:
        registry.snapshot(original.owner)
    except Stop as exc:
        if exc.args[0] not in ("no-quit", "item"):
            return summary
    except Exception:
        return summary
    summary["menu"] = registry.menu_stats
    return summary


def observe_visible(probe, check, owner):
    """Optional single passive observation on the verified, still-mapped window."""
    registry = None
    try:
        module, sni, wire = _guard(probe, check, visible=True)
        probe.require_offline()
        require(owner["session"](probe.bus)[1] is False and owner["focused_agent"]() is None, "session")
        original = probe.residence
        current, _, _ = module["_processes"](probe.owned, probe.running())
        require(current == original.before and current[original.owner][1] == MAIN
                and Path(f"/proc/{original.owner}/exe").samefile(MAIN), "identity")
        registry = Registry(sni, wire, time.monotonic() + 3)
        sample = _diagnose(registry, current, original, len(original.before))
        probe.require_offline()
        return sample
    except Exception:
        return None
    finally:
        if registry:
            try:
                registry.bus.close_sync(None)
            except Exception:
                pass


def exercise(probe, check, owner):
    """Run once from the existing unprivileged vendor GTK callback after WM close."""
    result = dict(result="unavailable", steps=[], remaining=None, registry_clear=False,
                  clean_samples=0, quiet_ms=0)
    registry = None
    try:
        result["result"] = "fixture"
        diagnostics = result["diagnostics"] = dict(visible=getattr(probe, "tray_visible", None), resident=None)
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
            return current

        result["result"] = "identity"
        current = live()
        result["result"] = "watcher"
        registry = Registry(sni, wire, deadline)
        # This sample is after the independent close observation. Do not
        # replace close_remaining or assume that its process count is frozen.
        diagnostics["resident"] = dict(processes=_process_summary(current, original, len(current)),
                                       menu=_menu("not-sampled"))
        try:
            first = registry.snapshot(original.owner)
        finally:
            diagnostics["resident"]["menu"] = getattr(registry, "menu_stats", _menu("not-sampled"))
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
