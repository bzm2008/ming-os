"""AT-SPI controls in the disposable, deferred graphical session, before any credential entry."""
import time

ACCESS = "org.a11y.atspi.Accessible"
ACTION = "org.a11y.atspi.Action"
APP = "uno.scallion.MingSettings"
BUTTONS = ("设置本机密码", "立即重启设置")
GO = (1191, 647)
STAGES = ("launch", "release", "settings", "first-click", "dialog", "confirm-click", "dispatched")


def check(ok):
    if not ok:
        raise RuntimeError("settings button not proven")


def owner(bus, name):
    proxy = bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus", introspect=False)
    return int(proxy.GetConnectionUnixProcessID(name, dbus_interface="org.freedesktop.DBus", timeout=2))


def target(bus, pid, label):
    import pyatspi

    def obj(pair):
        return bus.get_object(*pair, introspect=False)

    def children(pair):
        return obj(pair).GetChildren(dbus_interface=ACCESS, timeout=2)

    root = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
    matches = []
    for app in children(root):
        if owner(bus, app[0]) != pid:
            continue
        for frame in children(app):
            pending = [frame]
            buttons = []
            for _ in range(900):
                if not pending:
                    break
                pair = pending.pop()
                check(pair[0] == app[0])
                node = obj(pair)
                role = node.GetRoleName(dbus_interface=ACCESS, timeout=2)
                if role in ("password text", "entry", "text"):
                    continue
                if role in ("button", "push button"):
                    name = str(node.Get(ACCESS, "Name", dbus_interface="org.freedesktop.DBus.Properties",
                                        timeout=2))
                    if name in (label, "取消"):
                        states = node.GetState(dbus_interface=ACCESS, timeout=2)
                        if all(int(states[int(s)//32]) & (1 << (int(s)%32)) for s in (
                                pyatspi.STATE_VISIBLE, pyatspi.STATE_SHOWING)):
                            buttons.append((name, tuple(pair)))
                pending.extend(children(pair))
            check(not pending)
            if label == BUTTONS[0] or any(name == "取消" for name, _ in buttons):
                matches.extend(pair for name, pair in buttons if name == label)
    check(len(matches) <= 1)
    return matches[0] if matches else None


def button_index(action):
    rows = action.GetActions(timeout=2)
    check(0 < len(rows) <= 32)
    names = [str(action.GetName(index, timeout=2)).casefold() for index in range(len(rows))]
    indices = [i for i, name in enumerate(names) if name == "click"]
    if not indices:
        indices = [i for i, name in enumerate(names) if name == "activate"]
    check(len(indices) == 1)
    return indices[0]


def drive(proc, note):
    import dbus
    session = dbus.SessionBus()
    spi = dbus.bus.BusConnection(session.get_object(
        "org.a11y.Bus", "/org/a11y/bus", introspect=False).GetAddress(dbus_interface="org.a11y.Bus", timeout=2))
    for label, stage, click in zip(BUTTONS, ("settings", "dialog"), ("first-click", "confirm-click")):
        note(stage)
        previous = None
        until = time.monotonic() + 22
        while time.monotonic() < until:
            time.sleep(.22)
            check(proc.poll() is None and owner(session, APP) == proc.pid)
            try:
                pair = target(spi, proc.pid, label)
            except dbus.DBusException:
                previous = None
                continue
            if pair and pair == previous:
                break
            previous = pair
        else:
            raise TimeoutError()
        action = dbus.Interface(spi.get_object(*pair, introspect=False), ACTION)
        index = button_index(action)
        check(owner(spi, pair[0]) == proc.pid and owner(session, APP) == proc.pid and proc.poll() is None)
        note(click)
        # Never retry this call, even if a response is lost during shutdown.
        check(action.DoAction(index, timeout=3))
    note("dispatched")
