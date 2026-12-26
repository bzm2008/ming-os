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
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", "dbus-run-session", "--",
                        sys.executable, "-c", "import runpy,sys; runpy.run_path(sys.argv[1])['exercise']()",
                        __file__], env=env, check=True, timeout=120)


def exercise():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import GLib, Gtk
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ming_shell import app_gtk, tasks27, x11

    result = dict(rounds=30, sent=0, wm_requests=0, dispatched=0, opened=0, closed=0, open_ms=[])
    evidence = os.environ.get("MING_UI_EVIDENCE_DIR")

    def pump(ms):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, loop.quit)
        loop.run()

    def wait(reason, test):
        deadline = time.monotonic() + 6
        while not test():
            if wm.poll() is not None or time.monotonic() >= deadline:
                raise AssertionError(f"{reason} at round {result['sent']}, wm={wm.poll()}")
            pump(15)

    def xdo(*args):
        # Use XTEST, with an explicit release order, never XSendEvent to a window.
        subprocess.run(["xdotool", *args], check=True, timeout=4)

    def searches():
        return [t.xid for t in overview._scan() if t.title == "智能搜索"]

    def focused():
        ids = searches()
        return len(ids) == 1 and ids[0] == app.dock._read_active()

    def request():
        try:
            return path.stat().st_ino
        except FileNotFoundError:
            return None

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
            if i % 3 == 0:
                xdo("type", "--delay", "15", "mingcare")
                pump(150)
            xdo("key", "Escape")
            wait("Escape did not close search", lambda: not searches())
            result["closed"] += 1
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
