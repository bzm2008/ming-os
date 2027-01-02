"""Exercise installed apps in the ordinary user's X11 session."""
import json
import os
from pathlib import Path
import pwd
import socket
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import APPS, EVENTS, HOME, ROOT, USER_REPORT, WIRE, check

data = dict(passed=False, stage="entry", events_ms={}, launches=[], switches_ms=[])


def ms():
    return round(monotonic()*1000)


def checkpoint():
    temporary = USER_REPORT.with_suffix(".tmp")
    temporary.write_text(json.dumps(data))
    temporary.replace(USER_REPORT)


def signal(value):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.connect(WIRE)
        channel.sendall(value.encode("ascii"))


def mark(value):
    check(value in EVENTS)
    data["stage"] = value
    data["events_ms"][value] = ms()
    checkpoint()
    signal(value)


def guard(sha):
    dmi = Path("/sys/class/dmi/id")
    name = pwd.getpwuid(os.getuid())
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    check(sys.platform == "linux" and sys.flags.isolated and 1000 <= os.getuid() == os.geteuid() < 60000
          and Path(__file__) == ROOT / "desktop.py" and Path(__file__).stat().st_uid == 0
          and not Path(__file__).stat().st_mode & 0o022 and name.pw_name == "mingtester"
          and Path.home() == HOME and HOME.resolve(strict=True) == HOME and HOME.stat().st_uid == os.getuid()
          and (dmi / "sys_vendor").read_text().strip() == "QEMU"
          and (dmi / "product_name").read_text().strip() == "MingQAApps"
          and socket.if_nameindex() == [(1, "lo")] and not Path("/run/live/medium").exists()
          and Path("/etc/ming-ota-slot").read_text().strip() == "A"
          and build["source_commit"] == sha and build["architecture"] == "amd64"
          and os.getenv("XDG_CURRENT_DESKTOP") == "Ming"
          and USER_REPORT.parent.resolve() == USER_REPORT.parent and not USER_REPORT.exists()
          and not USER_REPORT.is_symlink())


def focused(screen, win, proc, name):
    import ab_guest as app
    check(win.id in screen.ids(screen.root, "CLIENT_LIST") and proc.is_running()
          and app.owns(name, proc.cmdline()), "application window lost")
    start = ms()
    app.run_command("/usr/bin/xdotool", "windowactivate", "--sync", str(win.id))
    deadline = ms() + 2500
    while ms() < deadline:
        if screen.active(win):
            check(app.owns(name, proc.cmdline()), "window identity")
            return ms() - start
        sleep(.015)
    raise RuntimeError("focus not observed")


def launch(screen, name, mode):
    import ab_guest as app
    from gi.repository import Gio
    entry = Gio.DesktopAppInfo.new(app.desktop(name))
    check(entry and entry.get_filename() == "/usr/share/applications/" + app.desktop(name), "desktop entry")
    previous = screen.ids(screen.root, "CLIENT_LIST")
    start = ms()
    check(entry.launch([], None))
    while ms() - start < 28_000:
        found = screen.find(name, previous)
        if found:
            win, proc = found
            mapped_ms = ms() - start
            break
        sleep(.025)
    else:
        raise RuntimeError("window timeout")
    focused(screen, win, proc, name)
    while ms() - start < 42_000:
        if app.painted(screen.pixels(win)):
            painted_ms = ms() - start
            break
        sleep(.025)
    else:
        raise RuntimeError("paint timeout")
    check(screen.active(win) and app.owns(name, proc.cmdline()))
    data["launches"].append(dict(app=name, mode=mode, map_ms=mapped_ms,
                                 paint_ms=painted_ms, focus_ms=ms()-start))
    checkpoint()
    return win, proc


def close(screen, wins):
    import ab_guest as app
    for name, (win, proc) in reversed(list(wins.items())):
        check(win.id in screen.ids(screen.root, "CLIENT_LIST") and proc.is_running()
              and app.owns(name, proc.cmdline())
              and screen.display.intern_atom("WM_DELETE_WINDOW") in (win.get_wm_protocols() or []))
        app.run_command("/usr/bin/wmctrl", "-ic", hex(win.id))
        deadline = monotonic()+10
        while monotonic() < deadline and win.id in screen.ids(screen.root, "CLIENT_LIST"):
            sleep(.12)
        check(win.id not in screen.ids(screen.root, "CLIENT_LIST"), "normal close failed")


def run():
    import ab_guest as app
    from workspace_guest import session_ready
    deadline = monotonic()+60
    while not session_ready():
        check(monotonic() < deadline, "desktop not ready")
        sleep(.4)
    screen = app.Screen()
    mark("warmup")
    sleep(30.1)
    mark("idle")
    sleep(30.1)
    mark("launch")
    wins = {name: launch(screen, name, "first") for name in APPS}
    # Two independently identified application windows stay alive. We alternate
    # actual X11 focus and verify the WM's _NET_ACTIVE_WINDOW after every switch.
    mark("switch")
    start = monotonic()
    for i in range(30):
        name = APPS[i % len(APPS)]
        target = start + i*2
        if monotonic() < target:
            sleep(target-monotonic())
        check(monotonic() < target + 1.5, "switch schedule")
        delay = focused(screen, *wins[name], name)
        data["switches_ms"].append(delay)
    sleep(max(0, start+60.1-monotonic()))
    close(screen, wins)
    mark("cooldown")
    sleep(30.1)
    mark("reopen")
    wins = {name: launch(screen, name, "reopen") for name in APPS}
    close(screen, wins)
    mark("recovery")
    sleep(30.1)
    data["passed"] = True
    mark("done")


if __name__ == "__main__":
    armed = False
    try:
        guard(sys.argv[1])
        armed = True
        os.umask(0o077)
        run()
    except Exception:
        # Fixed schema, no arbitrary exception messages or shell/desktop contents.
        data["passed"] = False
        data["stage"] = "failed"
        if armed:
            try:
                checkpoint()
                signal("failed")
            except OSError:
                pass
        raise SystemExit(1) from None
