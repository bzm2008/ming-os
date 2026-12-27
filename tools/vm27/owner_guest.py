"""CI guest only. A local X11 user exercises the installed service and polkit.

No credentials are passed to this program. It never sends keystrokes, changes
policy, installs an agent, selects an identity or touches a password value.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import pwd
import re
import socket
import struct
import subprocess
import sys
import time
from xml.etree import ElementTree


PROBE = "/usr/local/lib/ming-qa-owner.py"
ENTRY = "/etc/xdg/autostart/ming-qa-owner.desktop"
WIRE = "/run/ming-qa-owner/events"
SERVICE = "org.mingos.Developer1"
OBJECT = "/org/mingos/Developer1"
LOGIN = "org.freedesktop.login1"
MANAGER = "/org/freedesktop/login1"
DBUS = "org.freedesktop.DBus"
CHECK = "verify-firewall"
HOME = Path("/home/mingtester")
STATE = HOME / ".cache/ming-qa-owner"
PROMPTS = ("cancel", "open", "verify", "prelock", "prelogout", "prereboot")
EVENTS = ("session", "initial-denied", "cancelled", "open-approved", "separate-denied",
          "unknown-denied", "verified", "limited", "closed-denied", "locked-denied",
          "unlocked-denied", "logout-ready", "logout-denied", "reboot-ready",
          "reboot-denied", "failed", "no-agent", "no-dialog", "no-message", "no-user",
          "no-entry", "no-focus", "unexpected-decision") + PROMPTS


def require(condition):
    if not condition:
        raise RuntimeError("owner test stopped")


def identity(build):
    require(__debug__ and sys.platform == "linux" and os.getuid() == os.geteuid()
            and 1000 <= os.getuid() < 60000 and Path(__file__).resolve() == Path(PROBE))
    user = pwd.getpwuid(os.getuid())
    require(user.pw_name == "mingtester" and Path(user.pw_dir) == HOME)
    require(Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAOwner"
            and not Path("/run/live/medium").exists()
            and sorted(os.listdir("/sys/class/net")) == ["lo"]
            and Path("/etc/ming-ota-slot").read_text().strip() == "A")
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(receipt["version"] == "27.0.0-rc.1" and receipt["profile"] == "vm-test"
            and receipt["architecture"] == "amd64" and receipt["release_eligible"] is False
            and receipt["build_id"] == build
            and re.fullmatch(r"2700-rc1-" + receipt["source_commit"][:12] + r"-[0-9]{8}T[0-9]{6}Z", build))


def relay():
    # The separate, unprivileged service has no system-bus role. Its stdout
    # is connected to the test serial console and accepts only these enums.
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        channel.settimeout(600)
        for _ in range(40):
            event, metadata, flags, _ = channel.recvmsg(64, socket.CMSG_SPACE(12))
            require(not flags and len(metadata) == 1)
            level, kind, data = metadata[0]
            require(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS)
            pid, uid, _gid = struct.unpack("iII", data)
            require(uid == os.getuid() and pid > 1)
            if event in (name.encode() for name in PROMPTS + ("locked-denied",)):
                # Never relay an input-ready message from a different client.
                args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                require(args == [b"/usr/bin/python3", b"-IB", PROBE.encode(), sys.argv[1].encode(), b""])
            if event in (name.encode() for name in EVENTS):
                print("MING_OWNER:" + event.decode() + ";", flush=True)


def mark(name):
    require(name in EVENTS)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(name.encode(), WIRE)


def iteration():
    from gi.repository import GLib
    for _ in range(12):
        if not GLib.MainContext.default().iteration(False):
            break
    time.sleep(.15)


def wait(condition, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        iteration()
        if condition():
            return
    raise TimeoutError()


def connect():
    from gi.repository import Gio
    flags = Gio.DBusConnectionFlags
    return Gio.DBusConnection.new_for_address_sync(
        "unix:path=/run/dbus/system_bus_socket",
        flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)


def invoke(bus, dest, path, interface, method, signature, args=None, timeout=5500):
    from gi.repository import Gio, GLib
    return bus.call_sync(dest, path, interface, method, args, GLib.VariantType.new(signature),
                         Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION if timeout > 60000
                         else Gio.DBusCallFlags.NONE, timeout, None).unpack()


def session(bus):
    from gi.repository import GLib
    path, = invoke(bus, LOGIN, MANAGER, LOGIN + ".Manager", "GetSessionByPID", "(o)",
                   GLib.Variant("(u)", (os.getpid(),)))
    data, = invoke(bus, LOGIN, path, DBUS + ".Properties", "GetAll", "(a{sv})",
                   GLib.Variant("(s)", (LOGIN + ".Session",)))
    require(data["User"][0] == os.getuid() and data["Seat"][0] and data["Type"] == "x11"
            and data["Class"] == "user" and data["Remote"] is False
            and data["Active"] is True and data["State"] == "active")
    return path, data["LockedHint"]


def request(bus, action, challenge=False):
    from gi.repository import Gio, GLib
    require(action in ("Open", "Close", CHECK, "unknown"))
    method = action if action in ("Open", "Close") else "Run"
    args = GLib.Variant("(s)", (action,)) if method == "Run" else None
    try:
        return invoke(bus, SERVICE, OBJECT, SERVICE, method,
                      {"Open": "(u)", "Run": "(s)", "Close": "()"}[method],
                      args, 80000 if challenge else 5500)
    except GLib.Error as exc:
        # Missing service, timeout, malformed reply and DBus policy errors
        # are not proof of a denial by the developer broker.
        if Gio.DBusError.get_remote_error(exc) == SERVICE + ".Denied":
            return None
        raise


def focused_agent():
    try:
        pid = subprocess.check_output(["/usr/bin/xdotool", "getwindowfocus", "getwindowpid"],
                                      timeout=2, stderr=subprocess.DEVNULL).strip()
        require(pid.isdigit())
        proc = Path("/proc") / pid.decode()
        if (proc.stat().st_uid == os.getuid()
                and (proc/"exe").resolve(strict=True) == Path("/usr/bin/lxpolkit").resolve(strict=True)):
            return int(pid)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass
    return None


def prompt_state(app, expected, roles, states):
    """Inspect only the focused agent. No text access on password entries."""
    pending = [app]
    message = user = empty = False
    entries = 0
    for _ in range(90):
        if not pending:
            break
        item = pending.pop()
        if item is None:
            continue
        role = item.get_role()
        shown = item.get_state_set().contains(states.SHOWING)
        if role == roles.PASSWORD_TEXT:
            if shown:
                entries += 1
                empty = (item.get_state_set().contains(states.FOCUSED)
                         and item.get_state_set().contains(states.SENSITIVE)
                         and item.get_text_iface() is not None
                         and item.get_text_iface().get_character_count() == 0)
            continue
        if shown and role == roles.LABEL:
            message |= item.get_name() == expected
        if shown and role == roles.COMBO_BOX:
            user |= item.get_name() == "mingtester"
            selection = item.get_selection_iface()
            if not user and selection and selection.get_n_selected_children() == 1:
                selected = selection.get_selected_child(0)
                user |= selected is not None and selected.get_name() == "mingtester"
            continue
        pending.extend(item.get_child_at_index(i) for i in range(min(24, item.get_child_count())))
    if not message:
        return "no-message"
    if not user:
        return "no-user"
    return "ready" if entries == 1 and empty else "no-entry"


def inspect_prompt(expected):
    from gi.repository import Atspi, GLib
    pid = focused_agent()
    if not pid:
        return "no-focus"
    try:
        desktop = Atspi.get_desktop(0)
        for index in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(index)
            if app and app.get_process_id() == pid:
                return prompt_state(app, expected, Atspi.Role, Atspi.StateType)
    except GLib.Error:
        pass
    return "no-dialog"


def authorize(bus, stage):
    require(stage in PROMPTS)
    action = CHECK if stage == "verify" else "Open"
    key = "org.mingos.developer." + action.lower()
    config = ElementTree.parse("/usr/share/polkit-1/actions/org.mingos.developer.policy")
    message = config.findtext(f"./action[@id='{key}']/message")
    require(bool(message) and session(bus)[1] is False and focused_agent() is None)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(request, bus, action, True)
        deadline = time.monotonic() + 35
        reason = "no-dialog"
        while time.monotonic() < deadline:
            iteration()
            if future.done():
                reason = "unexpected-decision"
                break
            reason = inspect_prompt(message)
            if reason == "ready" and not future.done():
                # End all field inspection before QMP may send any input.
                require(focused_agent() and not future.done())
                mark(stage)
                answer = future.result(timeout=50)
                wait(lambda: focused_agent() is None)
                if stage == "cancel":
                    require(answer is None)
                elif stage == "verify":
                    require(answer in (("limited",), ("verified",)))
                    mark(answer[0])
                else:
                    require(answer == (900,))
                return
        mark(reason)
        raise RuntimeError("unverified prompt")


def wait_for_exit(event, bus, events):
    # Keep the connection alive into logout/reboot. Some session managers
    # terminate clients; others leave autostarts running after sign-out.
    # In the latter case require explicit revocation and a denial before exit.
    events.clear()
    mark(event)
    wait(lambda: "locked" in events, timeout=95)
    require(request(bus, CHECK) is None)
    bus.close_sync(None)


def desktop():
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, Gio, GLib
    require(HOME == Path.home() == HOME.resolve(strict=True) and HOME.stat().st_uid == os.getuid()
            and (HOME/".config/ming-os/oobe-account-done").read_text().strip() == "configured")
    settings = json.loads((HOME/".config/ming/settings.json").read_bytes())
    require(settings["oobe"]["completed"] is True
            and settings.get("appearance", {}).get("developer_visible", False) is False)
    bus = connect()
    path, locked = session(bus)
    require(locked is False)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    require(STATE.parent.resolve(strict=True) == STATE.parent and not STATE.is_symlink())
    time.sleep(5)
    for name in ("ming-session", "ming-wm", "lxpolkit"):
        ok = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", name],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        if ok.returncode:
            mark("no-agent")
            raise RuntimeError()
    require(subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", r"(^|/)ming-oobe( |$)"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3).returncode == 1)
    events = []
    bus.signal_subscribe(SERVICE, SERVICE, "Closed", OBJECT, None, Gio.DBusSignalFlags.NONE,
                         lambda _bus, _src, _path, _iface, _name, params, *_: events.append(params.unpack()[0]))
    if STATE.exists():
        saved = json.loads(STATE.read_bytes())
        require(saved["uid"] == os.getuid())
        if saved["step"] == "reboot":
            require(saved["boot"] != boot and request(bus, CHECK) is None)
            mark("reboot-denied")
            return
        require(saved["step"] == "logout" and saved["boot"] == boot and saved["path"] != path)
        def disconnected():
            return invoke(bus, DBUS, "/org/freedesktop/DBus", DBUS, "NameHasOwner", "(b)",
                          GLib.Variant("(s)", (saved["sender"],))) == (False,)
        wait(disconnected)
        require(request(bus, CHECK) is None)
        mark("logout-denied")
        Atspi.init()
        authorize(bus, "prereboot")
        STATE.write_text(json.dumps(dict(uid=os.getuid(), boot=boot, step="reboot")))
        return wait_for_exit("reboot-ready", bus, events)

    mark("session")
    Atspi.init()
    require(request(bus, CHECK) is None)
    mark("initial-denied")
    authorize(bus, "cancel")
    require(request(bus, CHECK) is None)
    mark("cancelled")
    authorize(bus, "open")
    mark("open-approved")
    other = connect()
    require(other.get_unique_name() != bus.get_unique_name() and session(other) == (path, False))
    require(request(other, CHECK) is None)
    other.close_sync(None)
    mark("separate-denied")
    require(request(bus, "unknown") is None)
    mark("unknown-denied")
    authorize(bus, "verify")
    require(request(bus, "Close") == ())
    wait(lambda: "closed" in events)
    require(request(bus, CHECK) is None)
    mark("closed-denied")

    authorize(bus, "prelock")
    invoke(bus, LOGIN, path, LOGIN + ".Session", "Lock", "()")
    wait(lambda: "locked" in events and session(bus) == (path, True))
    require(request(bus, CHECK) is None)
    require(subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "ming-lock"],
                           stdout=subprocess.DEVNULL, timeout=3).returncode == 0)
    mark("locked-denied")
    wait(lambda: session(bus) == (path, False), timeout=50)
    require(request(bus, CHECK) is None)
    mark("unlocked-denied")
    authorize(bus, "prelogout")
    with STATE.open("x") as stream:
        json.dump(dict(step="logout", path=path, sender=bus.get_unique_name(), uid=os.getuid(), boot=boot), stream)
    wait_for_exit("logout-ready", bus, events)


if __name__ == "__main__":
    identity(sys.argv[1])
    os.umask(0o077)
    if sys.argv[2:] == ["relay"]:
        relay()
    else:
        require(len(sys.argv) == 2)
        try:
            desktop()
        except Exception:
            mark("failed")
            raise SystemExit(1) from None
