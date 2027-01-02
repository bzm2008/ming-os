"""Offline Store handoff through the real Gtk.FileDialog. Never authorize a package.

Only for the non-legacy old phase of the guarded MingQADomestic VM, after
brands27 preflight and before its separate, existing installation exercise.
"""
from collections import deque
import hashlib
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time


ROOT = Path("/usr/local/lib/ming-qa-domestic")
HOME = Path("/home/mingtester")
CACHE = HOME / ".cache"
MEDIA = Path("/run/mingdom27/old.deb")
PACKAGE = "wps-office"
VERSION = "12.1.2.30327.AK.preread.sw"
SIZE = 574534378
SHA = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
TITLE = "WPS Office（金山办公）"
CHOOSER = "选择 WPS 官方 64 位 DEB"
STEPS = ("guard", "input", "search", "get", "local", "chooser", "selected", "preview",
         "dependencies", "unchanged", "cancel", "clean", "closed")
NOTES = ("native_candidate", "native_dialog", "native_widget", "native_active", "native_bound", "native_file_set",
         "external_title", "external_parent", "external_focus", "portal_executable",
         "portal_parent", "portal_bus", "portal_dialog", "portal_controls", "portal_location",
         "portal_entry", "portal_bound", "portal_submit", "file_returned", "review_dialog",
         "portal_text_visible", "portal_text_editable", "portal_text_focused", "portal_not_sensitive",
         "portal_search_refused", "portal_ambiguous", "portal_location_timeout",
         "portal_focus_lost", "portal_keys_busy", "portal_shortcut", "portal_changed",
         "portal_entry_visible", "portal_entry_written", "portal_entry_mismatch",
         "external_foreground", "native_selected", "native_open", "portal_action",
         "portal_manager", "portal_init", "portal_user_unit", "portal_pid_unit",
         "portal_fragment", "portal_start", "portal_rechecked", "ui_permission",
         "ui_missing", "ui_process", "ui_os", "ui_bus_denied", "ui_bus_missing", "ui_glib",
         "handoff_rejected", "ui_timeout", "ui_type", "ui_attribute", "ui_refused", "ui_other")
FLAGS = tuple("picker_" + s for s in STEPS + NOTES) + ("picker_private_copy", "picker_media_direct",
                                             "picker_package_unchanged")
ERRORS = tuple("picker-" + s for s in STEPS) + ("picker-timeout", "picker-state", "picker-trace")


def require(ok, code="picker-guard"):
    if not ok:
        raise RuntimeError(code)


def pinned(plan):
    old = plan["old"]
    return (plan["app"] == "wps" and plan["legacy"] is False and plan["package"] == PACKAGE
            and (old["version"], old["sha256"], old["size"]) == (VERSION, SHA, SIZE))


def summary_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stamp(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode), "picker-state")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_uid, info.st_nlink, info.st_mode & 0o7777)


def snapshot(base):
    # Even a failed or rolled-back attempt must not touch the package logs.
    files = (Path("/var/lib/dpkg/status"), Path("/var/lib/apt/extended_states"),
             Path("/var/log/dpkg.log"), Path("/var/log/ming-package-installer.log"), base.JOURNAL)
    require(base.marker() and set(os.listdir("/sys/class/net")) == {"lo"}
            and base.check["package_state"](PACKAGE) == {"installed": False}
            and not base.check["vendor_processes"]("wps") and not base.owner["focused_agent"](),
            "picker-state")
    return tuple(stamp(path) if os.path.lexists(path) else None for path in files)


def private_stages():
    return list(CACHE.glob("ming-wps-check-*")) + list(CACHE.glob("ming-wps-web-*"))


def clean(base):
    return (not private_stages() and not any(
        any((path / subdir).glob("*.deb")) for path in
        (CACHE, Path(os.environ["XDG_RUNTIME_DIR"]))
        for subdir in ("ming-os/store/local-deb", "ming-local-deb-private")))


def media_input(base, directory):
    """The ISO may be root-owned. Never chown or remount it for this test."""
    source = stamp(MEDIA)
    require(source[2] == SIZE and source[5] in (0, os.getuid())
            and base.verify_file(MEDIA, base.plan["old"]), "picker-input")
    if source[5] == os.getuid() and source[6] == 1:
        return MEDIA
    require(shutil.disk_usage(directory).free >= 2 * SIZE + 128 * 1024**2, "picker-input")
    target = directory / "old.deb"
    with MEDIA.open("rb") as src, target.open("xb") as out:
        shutil.copyfileobj(src, out, 1024**2)
        out.flush()
        os.fchmod(out.fileno(), 0o400)
    require(stamp(MEDIA) == source and base.verify_file(target, base.plan["old"]), "picker-input")
    return target


def replay(data, trace, rc):
    # Diagnostic bytes cannot advance the required ordered proof.
    notes = [n - 128 for n in trace if n >= 128]
    require(len(set(notes)) == len(notes) and all(n < len(NOTES) for n in notes), "picker-trace")
    for index in notes:
        data["picker_" + NOTES[index]] = True
    trace = bytes(n for n in trace if n < 128)
    require(len(trace) <= len(STEPS) and trace == bytes(range(len(trace))), "picker-trace")
    for step in STEPS[:len(trace)]:
        data["picker_" + step] = True
    if len(trace) < len(STEPS):
        raise RuntimeError("picker-" + STEPS[len(trace)])
    require(rc == 0, "picker-closed")


def before_install(base, build):
    """Called in vm_guest immediately after Session() performed old preflight."""
    script = ROOT / "picker.py"
    require(base.phase == "old" and pinned(base.plan) and base.data.get("preview_matches") is True
            and base.data.get("media_readonly") is True and base.data.get("approval_exact") is True
            and base.HOME == Path.home() == HOME and base.MEDIA / "old.deb" == MEDIA
            and stamp(script)[5:] == (0, 1, 0o644) and CACHE.resolve() == CACHE
            and CACHE.stat().st_uid == os.getuid() and not CACHE.stat().st_mode & 0o022)
    baseline = snapshot(base)
    source = stamp(MEDIA)
    require(clean(base), "picker-state")
    hints = " ".join(summary_hash(base.plan[k]) for k in ("summary", "details")).encode("ascii")
    with tempfile.TemporaryDirectory(prefix="ming-qa-input-", dir=CACHE) as temp:
        directory = Path(temp)
        path = media_input(base, directory)
        base.data.update(picker_private_copy=path != MEDIA, picker_media_direct=path == MEDIA)
        original = stamp(path)
        r, w = os.pipe()
        try:
            os.set_blocking(r, False)
            try:
                proc = subprocess.run(
                    ["/usr/bin/python3", "-IB", str(script), build, str(w)], pass_fds=(w,),
                    cwd=directory, input=hints, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=75, check=False)
            except subprocess.TimeoutExpired:
                raise RuntimeError("picker-timeout") from None
            finally:
                os.close(w)
            trace = os.read(r, 128)
        finally:
            os.close(r)
        replay(base.data, trace, proc.returncode)
        require(stamp(path) == original and stamp(MEDIA) == source, "picker-state")
    require(not directory.exists() and clean(base) and snapshot(base) == baseline
            and not base.check["run"]("dpkg", "--audit") and not base.profile("wps"), "picker-state")
    base.data["picker_package_unchanged"] = True


def preview_matches(labels, expected):
    return ({"软件安装", "安装 " + TITLE, "版本 " + VERSION + "　·　本地安装包", "amd64",
             "wps-office.deb", "已比对金山官网样本", "本次下载的私有暂存目录", "依赖检查",
             "此版 WPS 的网页子进程出现关闭沙盒的参数。建议等待新版，避免打开不可信文件或链接。",
             "文件大小、SHA256、包名、版本和架构均与商店记录一致。未验证厂商签名。请自行阅读厂商协议。"}
            <= set(labels) and any("无需联网" in line and summary_hash(line) == expected for line in labels))


def selected_only(chooser, path):
    selected = chooser.get_files()
    if selected.get_n_items() != 1:
        return False
    item = selected.get_item(0)
    return item.is_native() and item.get_path() == str(path)


def product_row(item):
    return (item.get("app_id") == "wps" and item.get("source_id") == "vendor-official"
            and item.get("package_name") == PACKAGE and item.get("installation_mode") == "user-provided"
            and item.get("vendor_homepage") == "https://linux.wps.cn/")


PORTAL = Path("/usr/libexec/xdg-desktop-portal-gtk")
SERVICE = "org.freedesktop.impl.portal.desktop.gtk"
SYSTEMD = "org.freedesktop.systemd1"
UNIT = "xdg-desktop-portal-gtk.service"
BUS = "org.freedesktop.DBus"


def fixed_path(path, cwd):
    return path == MEDIA or (path == cwd / "old.deb" and cwd.parent == CACHE
                             and bool(re.fullmatch("ming-qa-input-[a-z0-9_]{8}", cwd.name)))


def process(pid, allowed):
    proc = Path("/proc") / str(pid)
    exe = (proc / "exe").resolve(strict=True)
    require(pid > 1 and proc.stat().st_uid == os.getuid() and exe in allowed
            and exe.stat().st_uid == 0 and not exe.stat().st_mode & 0o022)
    info = dict(row.split(":", 1) for row in (proc / "status").read_text().splitlines() if ":" in row)
    require(info["Uid"].split() == [str(os.getuid())] * 4)
    return int(info["PPid"])


class IdentityBus:
    """Read-only requests to the bus and pinned owners; never activate a service."""

    def __init__(self, base, kind):
        self.base = base
        self.bus = base.Gio.bus_get_sync(kind, None)
        self.deadline = time.monotonic() + 2.5

    def call(self, owner, path, interface, method, signature, args, result):
        Gio, GLib = self.base.Gio, self.base.GLib
        timeout = min(600, int((self.deadline - time.monotonic()) * 1000))
        require(timeout > 0)
        return self.bus.call_sync(owner, path, interface, method, GLib.Variant(signature, args),
                                  GLib.VariantType.new(result), Gio.DBusCallFlags.NO_AUTO_START,
                                  timeout, None).unpack()[0]

    def owner(self, name, uid, pid):
        def lookup(method, arg, result):
            return self.call(BUS, "/org/freedesktop/DBus", BUS, method, "(s)", (arg,), result)
        unique = lookup("GetNameOwner", name, "(s)")
        require(unique.startswith(":") and lookup("GetConnectionUnixUser", unique, "(u)") == uid
                and lookup("GetConnectionUnixProcessID", unique, "(u)") == pid)
        return unique

    def unit(self, manager, name, pid, check_pid=False):
        def lookup(method, signature, arg):
            return self.call(manager, "/org/freedesktop/systemd1", SYSTEMD + ".Manager",
                             method, signature, (arg,), "(o)")
        path = lookup("GetUnit", "(s)", name)
        if check_pid:
            require(path == lookup("GetUnitByPID", "(u)", pid))

        def field(interface, key):
            return self.call(manager, path, "org.freedesktop.DBus.Properties", "Get", "(ss)",
                             (SYSTEMD + "." + interface, key), "(v)")
        require(field("Unit", "Id") == name and field("Unit", "LoadState") == "loaded"
                and field("Unit", "ActiveState") == "active" and field("Service", "MainPID") == pid)
        return field


def standard_fragment(value, expected):
    # Accept merged-/usr aliases only when they resolve to the packaged path.
    path = Path(value)
    require(path.is_absolute() and path.resolve(strict=True) == expected
            and path in (expected, Path("/") / expected.relative_to("/usr")))
    info = expected.lstat()
    require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 65536
            and os.access(expected, os.R_OK)
            and all(p.stat().st_uid == 0 and not p.stat().st_mode & 0o022
                    for p in (expected, *expected.parents)))


def portal_identity(base, pid, ppid, note):
    # systemd --user can be non-dumpable. Do not dereference its /proc/exe.
    # Bind the portal's real PPid both to the session manager's authenticated
    # bus connection and to PID 1's active user@UID.service MainPID.
    uid = os.getuid()
    require(uid == os.geteuid() and uid >= 1000 and pid > 1 and ppid > 1 and pid != ppid)
    session = IdentityBus(base, base.Gio.BusType.SESSION)
    owner = session.owner(SERVICE, uid, pid)
    note("portal_bus")
    manager = session.owner(SYSTEMD, uid, ppid)
    note("portal_manager")
    system = IdentityBus(base, base.Gio.BusType.SYSTEM)
    init = system.owner(SYSTEMD, 0, 1)
    note("portal_init")
    parent = system.unit(init, "user@%d.service" % uid, ppid)
    standard_fragment(parent("Unit", "FragmentPath"), Path("/usr/lib/systemd/system/user@.service"))
    note("portal_user_unit")
    field = session.unit(manager, UNIT, pid, check_pid=True)
    note("portal_pid_unit")
    standard_fragment(field("Unit", "FragmentPath"), Path("/usr/lib/systemd/user") / UNIT)
    require(not field("Unit", "DropInPaths") and field("Service", "BusName") == SERVICE)
    note("portal_fragment")
    commands = field("Service", "ExecStart")
    require(len(commands) == 1 and commands[0][0] == str(PORTAL)
            and list(commands[0][1]) == [str(PORTAL)])
    note("portal_start")
    require(session.owner(SERVICE, uid, pid) == owner and session.owner(SYSTEMD, uid, ppid) == manager
            and process(pid, {PORTAL}) == ppid)
    note("portal_rechecked")
    return owner, manager


def error_label(base, exc):
    for kind, label in ((PermissionError, "ui_permission"), (FileNotFoundError, "ui_missing"),
                        (ProcessLookupError, "ui_process"), (TimeoutError, "ui_timeout"),
                        (OSError, "ui_os"), (AttributeError, "ui_attribute"),
                        (TypeError, "ui_type"), (RuntimeError, "ui_refused")):
        if isinstance(exc, kind):
            return label
    if isinstance(exc, base.GLib.Error):
        remote = base.Gio.DBusError.get_remote_error(exc)
        if remote in (BUS + ".Error.AccessDenied", BUS + ".Error.AuthFailed"):
            return "ui_bus_denied"
        if remote in (BUS + ".Error.NameHasNoOwner", BUS + ".Error.ServiceUnknown",
                      SYSTEMD + ".NoSuchUnit"):
            return "ui_bus_missing"
        return "ui_glib"
    return "ui_other"


def portal_session(base, main, note):
    """Bind the portal modal to this exact Store window and user session."""
    from Xlib import X, Xatom, display
    conn = display.Display()
    try:
        root = conn.screen().root

        def prop(window, name, kind):
            value = window.get_full_property(conn.intern_atom(name), kind)
            return list(value.value) if value else []

        active = prop(root, "_NET_ACTIVE_WINDOW", Xatom.WINDOW)
        if len(active) != 1 or not active[0]:
            return None
        wid = int(active[0])
        window = conn.create_resource_object("window", wid)
        title = window.get_full_property(conn.intern_atom("_NET_WM_NAME"), conn.intern_atom("UTF8_STRING"))
        if prop(window, "_NET_WM_PID", Xatom.CARDINAL) != [os.getpid()]:
            note("external_foreground")
        if not title or bytes(title.value) != CHOOSER.encode():
            return None
        note("external_title")
        store = base.GdkX11.X11Surface.get_xid(main.get_surface())
        parent = conn.create_resource_object("window", store)
        require(main.get_mapped() and parent.get_attributes().map_state == X.IsViewable
                and prop(parent, "_NET_WM_PID", Xatom.CARDINAL) == [os.getpid()]
                and prop(window, "WM_TRANSIENT_FOR", Xatom.WINDOW) == [store]
                and window.get_attributes().map_state == X.IsViewable
                and conn.intern_atom("_NET_WM_WINDOW_TYPE_DIALOG") in
                prop(window, "_NET_WM_WINDOW_TYPE", Xatom.ATOM))
        note("external_parent")
        focus = conn.get_input_focus().focus
        for _ in range(8):
            if getattr(focus, "id", 0) in (0, 1, root.id, wid):
                break
            focus = focus.query_tree().parent
        if getattr(focus, "id", 0) != wid:
            return None
        note("external_focus")
        pid, = prop(window, "_NET_WM_PID", Xatom.CARDINAL)
        ppid = process(pid, {PORTAL})
        note("portal_executable")
        owner = portal_identity(base, int(pid), ppid, note)
        note("portal_parent")
        return wid, int(pid), ppid, owner, store
    finally:
        conn.close()


def named_button(name, label, shortcut):
    return name.replace("_", "") in (label, label + "(" + shortcut + ")")


def shortcut_events(conn, binding, focused, emit, codes, idle, note):
    """Single Ctrl+L, only on the empty test seat, never a path or Return."""
    if not idle():
        note("portal_keys_busy")
        raise RuntimeError("picker-chooser")
    require(len(codes) == 2 and all(codes) and codes[0] != codes[1])
    held = []
    try:
        for key in codes:
            if not focused(conn, binding):
                note("portal_focus_lost")
                raise RuntimeError("picker-chooser")
            emit(True, key)
            held.append(key)
    finally:
        for key in reversed(held):
            emit(False, key)
        conn.sync()
    note("portal_shortcut")


def reveal_location(binding, note):
    # XSendEvent to a toplevel does not establish the real modifier state.
    # Use normal XTEST input in this networkless disposable X11 session,
    # checking the exact owner, transient parent and input focus before
    # both key-downs. No activation, focus stealing or repeated shortcuts.
    from Xlib import X, XK, Xatom, display
    from Xlib.ext import xtest

    def focused(conn, expected):
        wid, pid, _, _, store = expected
        root = conn.screen().root
        win = conn.create_resource_object("window", wid)

        def matches(window, name, kind, value):
            prop = window.get_full_property(conn.intern_atom(name), kind)
            return prop is not None and list(prop.value) == [value]

        if not (win.get_attributes().map_state == X.IsViewable
                and matches(root, "_NET_ACTIVE_WINDOW", Xatom.WINDOW, wid)
                and matches(win, "_NET_WM_PID", Xatom.CARDINAL, pid)
                and matches(win, "WM_TRANSIENT_FOR", Xatom.WINDOW, store)):
            return False
        focus = conn.get_input_focus().focus
        for _ in range(8):
            if getattr(focus, "id", 0) in (0, 1, root.id, wid):
                break
            focus = focus.query_tree().parent
        return getattr(focus, "id", 0) == wid

    conn = display.Display()
    try:
        codes = [conn.keysym_to_keycode(XK.string_to_keysym(k)) for k in ("Control_L", "l")]

        def idle():
            mask = conn.screen().root.query_pointer().mask
            return not any(conn.query_keymap()) and not mask & ~(X.LockMask | X.Mod2Mask)

        def emit(pressed, code):
            xtest.fake_input(conn, X.KeyPress if pressed else X.KeyRelease, code)

        shortcut_events(conn, binding, focused, emit, codes, idle, note)
    finally:
        conn.close()


def focused_entry(kind, state, node, api, note):
    if kind not in (api.Role.TEXT, api.Role.ENTRY):
        return False
    note("portal_text_visible")
    if not state.contains(api.StateType.EDITABLE):
        return False
    note("portal_text_editable")
    if not state.contains(api.StateType.FOCUSED):
        return False
    note("portal_text_focused")
    if not state.contains(api.StateType.SENSITIVE):
        note("portal_not_sensitive")
        return False
    if re.search("搜索|查找|search|filter", node.get_name() or "", re.I):
        note("portal_search_refused")
        raise RuntimeError("picker-chooser")
    return True


def portal_widgets(api, pid, note):
    # Do not read the file list, other dialogs or typed contents on discovery.
    desktop = api.get_desktop(0)
    R, S = api.Role, api.StateType
    queue = deque()
    for n in range(min(40, desktop.get_child_count())):
        app = desktop.get_child_at_index(n)
        if app and app.get_process_id() == pid:
            queue.append((app, False))
    scopes, openers, cancels, entries = [], [], [], []
    for _ in range(480):
        if not queue:
            break
        node, inside = queue.popleft()
        if not node:
            continue
        kind, state = node.get_role(), node.get_state_set()
        visible = state.contains(S.SHOWING)
        if visible and not inside and kind in (R.DIALOG, R.FRAME, R.FILE_CHOOSER):
            if node.get_name() != CHOOSER:
                continue
            scopes.append(node)
            inside = True
        if inside and visible:
            require(kind != R.PASSWORD_TEXT)
            if kind == R.PUSH_BUTTON:
                label = node.get_name() or ""
                if named_button(label, "打开", "O") or named_button(label, "Open", "O"):
                    openers.append(node)
                if named_button(label, "取消", "C") or named_button(label, "Cancel", "C"):
                    cancels.append(node)
            if focused_entry(kind, state, node, api, note):
                entries.append(node)
        if kind not in (R.TABLE, R.TREE, R.TREE_TABLE, R.LIST):
            count = node.get_child_count()
            require(count <= 80)
            queue.extend((node.get_child_at_index(i), inside) for i in range(count))
    if queue or any(len(items) > 1 for items in (scopes, entries, openers, cancels)):
        note("portal_ambiguous")
        raise RuntimeError("picker-chooser")
    if len(scopes) == len(openers) == len(cancels) == 1:
        return openers[0], entries[0] if entries else None
    return None


class Picker:
    def __init__(self, base, fd, hints):
        self.base, self.fd, self.hints = base, fd, hints
        self.index = 0
        self.window = self.chooser = self.dialog = self.chooser_window = None
        self.portal = self.location_until = self.location_entry = None
        self.notes = set()
        self.start = time.monotonic()

    def note(self, label):
        if label not in self.notes:
            os.write(self.fd, bytes([128 + NOTES.index(label)]))
            self.notes.add(label)

    def mark(self, step):
        require(step == STEPS[self.index])
        os.write(self.fd, bytes([self.index]))
        self.index += 1

    def active(self, window):
        if not window or not window.get_mapped() or not window.is_active():
            return False
        run = self.base.check["run"]
        return (run("/usr/bin/xdotool", "getactivewindow", "getwindowpid", allowed=(0, 1))
                == str(os.getpid()))

    def press(self, widget, step):
        require(widget and self.active(widget.get_root()))
        require(step in ("search", "get", "local", "selected", "cancel")
                and step == STEPS[self.index])
        self.base.ui["activate"](widget)
        self.mark(step)

    def portal_step(self, step):
        api = self.base.Atspi
        current = portal_session(self.base, self.window, self.note)
        if not current:
            return
        if self.portal is None:
            self.portal = current
            self.note("portal_dialog")
        if current != self.portal:
            self.note("portal_changed")
            raise RuntimeError("picker-chooser")
        require(fixed_path(self.path, Path.cwd()) and stamp(self.path) == self.original)
        if self.location_until is not None and time.monotonic() >= self.location_until:
            self.note("portal_location_timeout")
            raise RuntimeError("picker-chooser")
        widgets = portal_widgets(api, current[1], self.note)
        if not widgets:
            return
        self.note("portal_controls")
        opener, entry = widgets
        if self.location_until is None:
            require(step == "chooser" and portal_session(self.base, self.window, self.note) == current)
            if entry is None:
                reveal_location(current, self.note)
                self.note("portal_location")
            else:
                # Do not toggle an existing entry shut. Only recognize an
                # explicitly named location field, never an arbitrary input.
                require((entry.get_name() or "").strip().rstrip(":：") in ("位置", "Location"))
                self.location_entry = entry
                self.note("portal_entry_visible")
            self.location_until = time.monotonic() + 6
            return
        if entry is None:
            return
        if self.location_entry is not None and entry != self.location_entry:
            self.note("portal_entry_mismatch")
            raise RuntimeError("picker-" + step)
        require(portal_session(self.base, self.window, self.note) == current
                and entry.get_state_set().contains(api.StateType.FOCUSED)
                and stamp(self.path) == self.original)
        self.note("portal_entry")
        if step == "chooser":
            iface = entry.get_editable_text_iface()
            require(iface and api.EditableText.set_text_contents(iface, str(self.path)))
            self.location_entry = entry
            self.note("portal_entry_written")
            self.mark(step)
            return
        require(entry == self.location_entry)
        text = entry.get_text_iface()
        if not text or text.get_character_count() != len(str(self.path)):
            return
        require(api.Text.get_text(text, 0, len(str(self.path))) == str(self.path))
        self.note("portal_bound")
        if not opener.get_state_set().contains(api.StateType.SENSITIVE):
            return
        action = opener.get_action_iface()
        action_name = getattr(api.Action, "get_action_name", None) or api.Action.get_name
        require(action and action.get_n_actions() == 1 and action_name(action, 0) == "click")
        self.note("portal_action")
        require(stamp(self.path) == self.original and entry.get_state_set().contains(api.StateType.FOCUSED)
                and portal_session(self.base, self.window, self.note) == current
                and text.get_character_count() == len(str(self.path))
                and api.Text.get_text(text, 0, len(str(self.path))) == str(self.path))
        require(api.Action.do_action(action, 0))
        self.note("portal_submit")
        self.mark(step)

    def advance(self):
        base, ui = self.base, self.base.ui
        Gtk, Adw = base.Gtk, base.Adw
        step = STEPS[self.index]
        require(not base.owner["focused_agent"]() and set(os.listdir("/sys/class/net")) == {"lo"})
        windows = [w for w in Gtk.Window.list_toplevels() if w.get_mapped()]
        if step == "search":
            windows = [w for w in windows if isinstance(w, Adw.ApplicationWindow) and self.active(w)]
            if len(windows) != 1:
                return
            self.window, = windows
            app = self.window.get_application()
            require(app and not app.get_is_remote())
            hits = [w for w in ui["mapped"](self.window) if isinstance(w, Gtk.Button)
                    and w.has_css_class("store-shortcut") and TITLE in ui["labels"](w)
                    and ui["button"](w.get_parent(), "获取")]
            if len(hits) == 1:
                self.press(hits[0], step)
        elif step == "get":
            rows = [w for w in ui["mapped"](self.window)
                    if isinstance(w, Adw.ActionRow) and product_row(getattr(w, "_detail_item", {}))]
            if len(rows) == 1 and self.active(self.window):
                self.press(ui["button"](rows[0], "获取 WPS"), step)
        elif step == "local":
            dialogs = [w for w in windows if isinstance(w, Adw.MessageDialog)
                       and w.get_transient_for() == self.window and self.active(w)
                       and w.get_heading() == "从金山官网获取 WPS？"]
            if len(dialogs) == 1:
                dialog, = dialogs
                require(dialog.get_response_label("local") == "已有 DEB"
                        and dialog.get_default_response() == "cancel")
                self.press(ui["button"](dialog, "已有 DEB"), step)
        elif step == "chooser":
            # Gtk.FileDialog can use a local GtkDialog containing a chooser
            # widget, or delegate to the desktop's separate GTK portal.
            if any(w != self.window and isinstance(w, Gtk.FileChooser) for w in windows):
                self.note("native_candidate")
            dialogs = [w for w in windows if w != self.window and w.get_title() == CHOOSER]
            if not dialogs:
                self.portal_step(step)
                return
            require(len(dialogs) == 1 and not self.portal)
            dialog, = dialogs
            self.note("native_dialog")
            if not self.active(dialog):
                return
            self.note("native_active")
            require(dialog.get_transient_for() == self.window and isinstance(dialog, Gtk.Dialog))
            self.note("native_bound")
            if isinstance(dialog, Gtk.FileChooser):
                chooser = dialog
            else:
                chooser, = [w for w in ui["mapped"](dialog) if isinstance(w, Gtk.FileChooser)]
                self.note("native_widget")
            self.chooser_window, self.chooser = dialog, chooser
            require(Gtk.FileChooser.get_action(chooser) == Gtk.FileChooserAction.OPEN
                    and not Gtk.FileChooser.get_select_multiple(chooser))
            require(stamp(self.path) == self.original)
            Gtk.FileChooser.set_file(chooser, base.Gio.File.new_for_path(str(self.path)))
            self.note("native_file_set")
            self.mark(step)
        elif step == "selected":
            if self.portal:
                self.portal_step(step)
                return
            if not self.active(self.chooser_window) or not selected_only(self.chooser, self.path):
                return
            require(stamp(self.path) == self.original)
            self.note("native_selected")
            button = self.chooser_window.get_widget_for_response(Gtk.ResponseType.ACCEPT)
            if button and button.is_sensitive():
                self.note("native_open")
                self.press(button, step)
        elif step == "preview":
            if any(isinstance(w, Adw.MessageDialog) and w.get_heading() == "WPS 下载或核验未完成"
                   for w in windows):
                self.note("handoff_rejected")
                raise RuntimeError("picker-preview")
            if not self.active(self.window) or (self.chooser_window and self.chooser_window.get_mapped()):
                return
            self.note("file_returned")
            dialog = self.window.get_visible_dialog()
            if dialog:
                self.note("review_dialog")
            if not dialog or not preview_matches(ui["labels"](dialog), self.hints[0]):
                return
            require(ui["button"](dialog, "授权并安装") and ui["button"](dialog, "取消"))
            self.dialog = dialog
            self.mark(step)
        elif step == "dependencies":
            if self.hints[1] != summary_hash(""):
                details = [w for w in ui["mapped"](self.dialog) if isinstance(w, Gtk.Expander)
                           and w.get_label() == "查看依赖明细" and w.is_sensitive()]
                require(len(details) == 1)
                if not details[0].get_expanded():
                    details[0].set_expanded(True)
                    return
                if not any(summary_hash(t) == self.hints[1] for t in ui["labels"](details[0])):
                    return
            self.mark(step)
        elif step == "unchanged":
            stage, = private_stages()
            file = stage / "wps-office.deb"
            require(stage.name.startswith("ming-wps-check-") and stage.stat().st_uid == os.getuid()
                    and stage.stat().st_mode & 0o777 == 0o700
                    and stamp(file)[5:] == (os.getuid(), 1, 0o400)
                    and base.verify_file(file, base.plan["old"]) and snapshot(base) == self.baseline)
            self.mark(step)
        elif step == "cancel":
            require(self.window.get_visible_dialog() == self.dialog and self.active(self.window)
                    and preview_matches(ui["labels"](self.dialog), self.hints[0]))
            button = ui["button"](self.dialog, "取消")
            require(button and button.has_css_class("deb-cancel") and button.get_label() == "取消")
            self.press(button, step)
        elif step == "clean":
            if self.window.get_visible_dialog() is not None or not clean(base):
                return
            require(snapshot(base) == self.baseline and stamp(self.path) == self.original)
            self.mark(step)
            self.window.close()

    def tick(self):
        try:
            if time.monotonic() - self.start >= 62:
                self.note("ui_timeout")
                raise RuntimeError("picker-timeout")
            self.advance()
            return STEPS[self.index] != "closed"
        except Exception as exc:
            self.note(error_label(self.base, exc))
            # Fail closed. No fallback keystrokes or interaction with a foreign
            # portal, polkit prompt, download page or vendor process.
            if self.window:
                self.window.get_application().quit()
            return False


def child():
    require(len(sys.argv) == 3 and sys.flags.isolated and __debug__
            and Path(__file__).resolve() == ROOT / "picker.py"
            and stamp(ROOT / "picker.py")[5:] == (0, 1, 0o644))
    build, channel = sys.argv[1:]
    require(Path("/proc/%d/cmdline" % os.getppid()).read_bytes().split(b"\0") == [
        b"/usr/bin/python3", b"-IB", bytes(ROOT / "vm_guest.py"), build.encode(), b"wps", b""])
    fd = int(channel)
    require(fd > 2 and stat.S_ISFIFO(os.fstat(fd).st_mode))
    os.set_inheritable(fd, False)
    sys.path.insert(0, str(ROOT))
    import vm_guest
    vm_guest.configure()
    base = vm_guest.base
    phase, base.plan = vm_guest.guarded(build, "wps")
    require(phase == "old" and pinned(base.plan) and Path.home() == HOME and base.marker())
    hints = sys.stdin.buffer.read(130).decode("ascii").split(" ")
    require(len(hints) == 2 and all(re.fullmatch("[0-9a-f]{64}", hint) for hint in hints))
    picker = Picker(base, fd, hints)
    picker.mark("guard")
    directory = Path.cwd()
    require(directory.parent == CACHE and directory.resolve() == directory
            and re.fullmatch("ming-qa-input-[a-z0-9_]{8}", directory.name)
            and directory.stat().st_uid == os.getuid() and directory.stat().st_mode & 0o777 == 0o700)
    picker.path = MEDIA if stamp(MEDIA)[5:7] == (os.getuid(), 1) else directory / "old.deb"
    picker.original = stamp(picker.path)
    require(picker.original[5:7] == (os.getuid(), 1)
            and (picker.path == MEDIA or picker.original[7] == 0o400)
            and base.verify_file(picker.path, base.plan["old"]) and stamp(picker.path) == picker.original)
    picker.mark("input")
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("Atspi", "2.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gtk, Adw, Gio, GLib, Atspi, GdkX11
    base.Gtk, base.Adw, base.Gio = Gtk, Adw, Gio
    base.Atspi, base.GLib, base.GdkX11 = Atspi, GLib, GdkX11
    Atspi.init()
    Atspi.set_timeout(500, 1000)
    base.owner = runpy.run_path(str(ROOT / "owner_guest.py"))
    base.check = runpy.run_path(str(ROOT / "fixture_user.py"))["CHECK"]
    base.check["OWNED_EXECUTABLE_PACKAGES"]["wps"] = PACKAGE
    base.ui = runpy.run_path(str(ROOT / "vendor_guest.py"), init_globals={"Gtk": Gtk})
    picker.baseline = snapshot(base)
    GLib.timeout_add(230, picker.tick)
    sys.argv = [base.STORE, "--search=wps"]
    try:
        runpy.run_path(base.STORE, run_name="__main__")
    except SystemExit as exit_status:
        require(exit_status.code == 0)
    require(not picker.window.get_mapped() and clean(base) and snapshot(base) == picker.baseline)
    picker.mark("closed")


if __name__ == "__main__":
    child()
