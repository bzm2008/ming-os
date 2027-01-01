"""Run once in a fresh, disposable installed QEMU guest, as ming, never on a live user desktop.

MING_DISPOSABLE_VM=1 timeout 50 /usr/bin/python3 -B installed.py /tmp/notify-evidence
Requires a new output directory, the default split 1280x800 desktop after OOBE and
the owner's actual session environment. No shell replacement, injections into
ming-shell, test DBus owner, settings edits, history deletion or lock bypass.
"""
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import subprocess
import sys
import time


def require(condition, stage):
    if not condition:
        raise RuntimeError(stage)


def check_guest():
    require(os.environ.get("MING_DISPOSABLE_VM") == "1" and os.getuid() == os.geteuid() == 1000
            and pwd.getpwuid(os.getuid()).pw_name == "ming" and os.environ.get("DISPLAY")
            and os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "requires disposable installed session")
    virt = subprocess.check_output(["systemd-detect-virt", "--vm"], timeout=3).strip()
    require(virt in (b"kvm", b"qemu") and not Path("/run/live/medium").is_mount(), "guest only")


def owner(bus, name):
    db = bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus", introspect=False)
    return int(db.GetConnectionUnixProcessID(name, dbus_interface="org.freedesktop.DBus", timeout=2))


def select(bus, pid, bell, label):
    """Only accept the shell's mapped Status window or the bell popover.

    A notification bubble has the same action label. It must never be an
    alternative if the notification center is unavailable.
    """
    import dbus
    prefix = "org.a11y.atspi."
    accessible = prefix + "Accessible"

    def obj(pair):
        return bus.get_object(*pair, introspect=False)

    def children(pair):
        return obj(pair).GetChildren(dbus_interface=accessible, timeout=2)

    def prop(pair, name):
        return str(obj(pair).Get(accessible, name, dbus_interface="org.freedesktop.DBus.Properties",
                                 timeout=2))

    root = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
    matches = []
    for app in children(root):
        if owner(bus, app[0]) != pid:
            continue
        for frame in children(app):
            title = prop(frame, "Name")
            if title == "Ming 通知" or (bell and title != "Ming 状态"):
                continue
            if not bell and title.startswith("Ming ") and title != "Ming 状态":
                continue
            candidates = []
            header = False
            pending = [frame]
            for _ in range(700):
                if not pending:
                    break
                pair = pending.pop()
                require(pair[0] == app[0], "foreign child")
                role = str(obj(pair).GetRoleName(dbus_interface=accessible, timeout=2))
                if role in ("password text", "entry", "text"):
                    continue
                if role in ("push button", "button"):
                    name = prop(pair, "Name")
                    description = prop(pair, "Description")
                    header |= name == "全部已读"
                    if ((bell and any(re.fullmatch(r"通知 · [0-9]+ 条未读", value)
                                      for value in (name, description))) or (not bell and name == label)):
                        candidates.append(pair)
                pending.extend(children(pair))
            if bell or header:
                matches.extend(candidates)
    require(len(matches) == 1, "missing or ambiguous notification center control")
    require(owner(bus, matches[0][0]) == pid, "changed accessibility owner")
    return obj(matches[0])


def pointer_activate(control, pid, observation):
    """Fallback only for the same uniquely identified, visibly mapped button."""
    from Xlib import X, error
    from Xlib.display import Display
    from Xlib.ext import xtest
    from PIL import Image
    accessible = "org.a11y.atspi.Accessible"
    component = "org.a11y.atspi.Component"
    require(str(control.GetRoleName(dbus_interface=accessible, timeout=2)) in ("button", "push button"),
            "unexpected pointer control")
    require(pid > 0, "missing mapped shell owner")
    display = Display()
    try:
        root = display.screen().root
        geo = root.get_geometry()
        require((geo.width, geo.height, geo.depth) == (1280, 800, 24), "unexpected pointer screen")
        atom = display.intern_atom("_NET_WM_PID")

        def bounds():
            rect = tuple(map(int, control.GetExtents(0, dbus_interface=component, timeout=2)))
            x, y, w, h = rect
            require(0 <= x < x + w <= 1280 and 0 <= y < y + h <= 800
                    and 8 <= w <= 550 and 8 <= h <= 160, "unsafe pointer bounds")
            return rect

        def mapped_owner(x, y):
            for window in reversed(root.query_tree().children):
                try:
                    attrs = window.get_attributes()
                    rect = window.get_geometry()
                    if (attrs.map_state != X.IsViewable or attrs.win_class != X.InputOutput
                            or not (rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height)):
                        continue
                    prop = window.get_full_property(atom, X.AnyPropertyType)
                    require(prop and int(prop.value[0]) == pid, "different visible pointer owner")
                    return window.id
                except error.BadWindow:
                    continue
            raise RuntimeError("missing visible pointer owner")

        rect = bounds()
        x, y, w, h = rect
        cx, cy = x + w // 2, y + h // 2
        window = mapped_owner(cx, cy)
        raw = root.get_image(x, y, w, h, X.ZPixmap, 0xffffff)
        image = Image.frombytes("RGB", (w, h), raw.data, "raw", "BGRX")
        require(image.getcolors(maxcolors=2) is None, "no visible control pixels")
        xtest.fake_input(display, X.MotionNotify, x=cx, y=cy)
        display.sync()
        time.sleep(.15)
        require(bounds() == rect and mapped_owner(cx, cy) == window,
                "pointer control moved after hover")
        pointer = root.query_pointer()
        require(not pointer.mask & (X.Button1Mask | X.Button2Mask | X.Button3Mask), "pointer already held")
        observation.update(method="x11-bounded-pointer", rect=list(rect))
        xtest.fake_input(display, X.ButtonPress, 1)
        xtest.fake_input(display, X.ButtonRelease, 1)
        display.sync()
    finally:
        display.close()


def press(control, pid, audit=None):
    import dbus
    action = dbus.Interface(control, "org.a11y.atspi.Action")
    observation = {"method": "unavailable", "count": 0, "canonical_clicks": 0,
                   "canonical_activates": 0, "localized_matches": 0}
    if audit is not None:
        audit.append(observation)
    # GTK4 GetActions includes localized labels, and a button can expose
    # multiple actions. Resolve by its unlocalized GetName first. Do not
    # guess an index, or issue another click after a rejected invocation.
    deadline = time.monotonic() + 1.5
    while True:
        try:
            actions = list(action.GetActions(timeout=2))
        except dbus.DBusException:
            actions = []
        if actions or time.monotonic() >= deadline:
            break
        time.sleep(.15)
    require(len(actions) <= 32, "unexpected number of accessible actions")
    canonical = []
    for index in range(len(actions)):
        try:
            name = str(action.GetName(index, timeout=2)).strip().casefold()
        except dbus.DBusException:
            name = ""
        canonical.append(name)
    clicks = [index for index, name in enumerate(canonical) if name == "click"]
    activates = [index for index, name in enumerate(canonical) if name == "activate"]
    labels = [index for index, row in enumerate(actions)
              if str(row[0]).strip().casefold() in ("click", "activate", "点击", "单击", "激活")]
    observation.update(count=len(actions), canonical_clicks=len(clicks),
                       canonical_activates=len(activates), localized_matches=len(labels))
    if len(clicks) == 1:
        selected, method = clicks[0], "atspi-click"
    elif not clicks and len(activates) == 1:
        selected, method = activates[0], "atspi-activate"
    elif not clicks and not activates and len(labels) == 1:
        selected, method = labels[0], "atspi-localized"
    else:
        pointer_activate(control, pid, observation)
        return
    observation["method"] = method
    require(action.DoAction(selected, timeout=2), "accessible click rejected")


def probe(out, audit):
    import dbus
    from Xlib import X
    from Xlib.display import Display
    from PIL import Image
    display = Display()
    root = display.screen().root
    geometry = root.get_geometry()
    require((geometry.width, geometry.height, geometry.depth) == (1280, 800, 24), "desktop geometry")
    session = dbus.SessionBus()
    peer = session.get_name_owner("org.freedesktop.Notifications")
    pid = owner(session, peer)
    args = Path("/proc", str(pid), "cmdline").read_bytes().split(b"\0")
    require(b"/usr/bin/ming-shell" in args[:3], "not installed ming-shell")
    address = session.get_object("org.a11y.Bus", "/org/a11y/bus", introspect=False).GetAddress(
        dbus_interface="org.a11y.Bus", timeout=2)
    spi = dbus.bus.BusConnection(address)
    token = secrets.token_hex(4)
    label = "确认提醒 " + token
    summary = "隔离验收 " + token
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    history = state_dir / "ming/notifications.jsonl"

    def readback(phase):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if history.is_file():
                require(not history.is_symlink() and history.stat().st_mode & 0o777 == 0o600,
                        "history privacy")
                for raw in history.read_bytes().splitlines():
                    if token.encode() not in raw:
                        continue
                    record = json.loads(raw)
                    if record.get("summary") == summary and record.get("unread") is phase:
                        require(record["app_name"] == "通知验收" and not record["actions"],
                                "sender or action retention")
                        return record
            time.sleep(.15)
        raise RuntimeError("history readback")

    client = subprocess.Popen(["/usr/bin/notify-send", "-a", "通知验收", "-i", "document-open-symbolic",
                               "--wait", "--expire-time=55000",
                               "--action=verified=" + label, summary, "一次性虚拟机 · 合成文档"],
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        initial = readback(True)
        press(select(spi, pid, True, label), pid, audit)
        time.sleep(1.1)
        target = select(spi, pid, False, label)
        raw = root.get_image(0, 0, geometry.width, geometry.height, X.ZPixmap, 0xffffffff)
        Image.frombytes("RGB", (geometry.width, geometry.height), raw.data, "raw", "BGRX").save(
            out / "installed-notification.png")
        require(session.get_name_owner("org.freedesktop.Notifications") == peer, "service changed")
        press(target, pid, audit)
        answer, _ = client.communicate(timeout=6)
        require(client.returncode == 0 and answer.strip() == "verified", "libnotify callback")
        final = readback(False)
        require(initial["id"] == final["id"] and final["closed_reason"] == 2, "dismissal signal")
        require(session.get_name_owner("org.freedesktop.Notifications") == peer, "session changed")
        return dict(installed_vm=True, verified=True, client="notify-send", callback=answer.strip(),
                    history_before_unread=True, history_after_unread=False, close_reason=2,
                    desktop=[geometry.width, geometry.height], shell_pid=pid,
                    locked_session_tested=False, dnd_tested=False)
    finally:
        if client.poll() is None:
            client.terminate()
            client.wait(timeout=2)
        display.close()


if __name__ == "__main__":
    check_guest()
    directory = Path(sys.argv[1])
    directory.mkdir(mode=0o700)
    audit = []
    try:
        report = probe(directory, audit)
        (directory / "installed-notification.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report))
    finally:
        (directory / "action-diagnostic.json").write_text(json.dumps(audit, indent=2) + "\n")
