#!/usr/bin/env python3
"""Repeated Super+Space on a private X11 desktop with staged ming-wm and ming-search.

MING_UI_EVIDENCE_DIR=/tmp/evidence python3 -B desktop/shell/tests/search27.py
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def run_isolated():
    with tempfile.TemporaryDirectory(prefix="ming-search-") as home:
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home + "/.config",
                   XDG_CACHE_HOME=home + "/.cache", XDG_DATA_HOME=home + "/.local/share",
                   XDG_STATE_HOME=home + "/.local/state", GDK_BACKEND="x11", GSK_RENDERER="cairo",
                   GTK_A11Y="none", PYTHONDONTWRITEBYTECODE="1", MING_SESSION_DISABLE_POWER_SYSCALL="1")
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "MING_SHELL_LAYOUT"):
            env.pop(key, None)
        settings = Path(home) / ".config/ming/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"oobe": {"completed": True}}))
        # The only discoverable application is a short-lived X11 test window.
        data = Path(home) / "share"
        env["XDG_DATA_DIRS"] = str(data)
        data.mkdir()
        for name in ("glib-2.0", "icons", "mime", "themes"):
            (data / name).symlink_to(Path("/usr/share") / name)
        entry = Path(env["XDG_DATA_HOME"]) / "applications/ming-search-fixture.desktop"
        entry.parent.mkdir(parents=True)
        entry.write_text("[Desktop Entry]\nType=Application\nName=MingSearchFixture\n"
                         "Exec=/usr/bin/xmessage -title MingSearchFixture -timeout 12 Test\n")
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", "dbus-run-session", "--",
                        sys.executable, "-c", "import runpy,sys; runpy.run_path(sys.argv[1])['exercise']()",
                        __file__], env=env, check=True, timeout=120)


def exercise():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gio, GLib, Gtk
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ming_shell import app_gtk, tasks27, x11

    result = dict(rounds=40, sent=0, wm_requests=0, dispatched=0, opened=0, closed=0,
                  escape=0, fixture_opened=0, fixture_closed=0, open_ms=[], runtime_reopens=0)
    evidence = os.environ.get("MING_UI_EVIDENCE_DIR")

    def pump(ms):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, loop.quit)
        loop.run()

    def wait(reason, test, timeout=6, interval_ms=15):
        deadline = time.monotonic() + timeout
        while not test():
            if wm.poll() is not None or time.monotonic() >= deadline:
                raise AssertionError(f"{reason} at round {result['sent']}, wm={wm.poll()}")
            pump(interval_ms)

    def xdo(*args):
        # Use XTEST, with an explicit release order, never XSendEvent to a window.
        subprocess.run(["xdotool", *args], check=True, timeout=4)

    def windows(title="智能搜索"):
        return [t.xid for t in overview._scan() if t.title == title]

    def focused(title="智能搜索"):
        ids = windows(title)
        return len(ids) == 1 and ids[0] == app.dock._read_active()

    def request():
        try:
            return path.stat().st_ino
        except FileNotFoundError:
            return None

    def owner():
        try:
            return app.get_dbus_connection().call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetConnectionUnixProcessID", GLib.Variant("(s)", ("os.ming.Search",)),
                GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()[0]
        except GLib.Error as exc:
            if Gio.DBusError.get_remote_error(exc) == "org.freedesktop.DBus.Error.NameHasNoOwner":
                return None
            raise

    def counters(pid):
        proc = Path("/proc") / str(pid)
        status = (proc / "status").read_text().splitlines()
        rollup = {line.split(":")[0]: int(line.split()[1])
                  for line in (proc / "smaps_rollup").read_text().splitlines()
                  if line.startswith(("Pss:", "Private_Clean:", "Private_Dirty:"))}
        return {"rss_kib": int(next(s for s in status if s.startswith("VmRSS:")).split()[1]),
                "pss_kib": rollup["Pss"],
                "private_kib": rollup["Private_Clean"] + rollup["Private_Dirty"],
                "fds": len(list((proc / "fd").iterdir()))}

    wm = subprocess.Popen(["ming-wm"])
    try:
        wait("WM startup", lambda: x11.read_cardinal_array("_NET_WORKAREA"))
        Gtk.init()
        app = app_gtk.ShellApplication()
        if not app.register(None):
            raise RuntimeError("shell registration failed")
        app.activate()
        pump(450)
        overview = tasks27.Overview(app.dock)
        path = Path(app_gtk.shell_request_path())
        previous = None
        for i in range(result["rounds"]):
            before = request()
            last = getattr(app, "_last_shell_request", None)
            result["sent"] += 1
            start = time.monotonic()
            xdo("keydown", "Super_L", "key", "space", "keyup", "Super_L")
            wait("WM request", lambda: request() not in (None, before)
                 and path.read_text().strip() == "launcher-search")
            result["wm_requests"] += 1
            wait("shell dispatch", lambda: getattr(app, "_last_shell_request", None) != last)
            result["dispatched"] += 1
            wait("one focused search window", focused)
            result["opened"] += 1
            result["open_ms"].append(round((time.monotonic() - start) * 1000))
            pid = owner()
            assert pid is not None
            result["runtime_reopens"] += int(pid == previous)
            previous = pid
            # Match the VM sequence: initial Escape, then repeated app launches.
            if 1 <= i <= 10:
                xdo("key", "ctrl+2")
                xdo("type", "--delay", "15", "mingsearchfixture")
                xdo("key", "Return")
                wait("fixture launch", lambda: focused("MingSearchFixture"))
                result["fixture_opened"] += 1
                wait("Return did not close search", lambda: not windows())
                xdo("keydown", "Alt_L", "key", "F4", "keyup", "Alt_L")
                wait("Alt+F4 did not close fixture", lambda: not windows("MingSearchFixture"))
                result["fixture_closed"] += 1
            else:
                if i > 10 and i % 3 == 0:
                    xdo("type", "--delay", "15", "mingcare")
                    pump(150)
                xdo("key", "Escape")
                wait("Escape did not close search", lambda: not windows())
                result["escape"] += 1
            result["closed"] += 1
            if i in (0, 10, 19, 29, result["rounds"] - 1):
                pump(180)
                assert not windows()
                same_runtime = owner() == pid
                if i in (0, result["rounds"] - 1):
                    assert same_runtime
                    result["first_idle" if i == 0 else "last_idle"] = counters(pid)
                elif same_runtime:
                    result[f"idle_{i+1}"] = counters(pid)
        assert result["runtime_reopens"] > 0
        # Exercise the shipped deadline, not a shortened test-only timeout.
        started = time.monotonic()
        wait("idle runtime did not exit", lambda: owner() is None, 56, 500)
        result["idle_exit_s"] = round(time.monotonic() - started, 2)
        assert 46 <= result["idle_exit_s"] <= 56
        settings = Path(os.environ["XDG_CONFIG_HOME"]) / "ming/settings.json"
        config = json.loads(settings.read_text())
        config["appearance"] = {"lightweight": True}
        settings.write_text(json.dumps(config))
        xdo("keydown", "Super_L", "key", "space", "keyup", "Super_L")
        wait("lightweight restart", focused)
        xdo("key", "Escape")
        wait("lightweight runtime remained", lambda: not windows() and owner() is None)
        result["lightweight_exit"] = True
    finally:
        wm.terminate()
        wm.wait(timeout=5)
        print("search27", json.dumps(result), flush=True)
        if evidence:
            output = Path(evidence) / "search-shortcuts.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    run_isolated()
