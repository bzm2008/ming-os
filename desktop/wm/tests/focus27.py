#!/usr/bin/env python3
"""Check real X input focus after closing the last client, on a disposable Xvfb.

python3 -B desktop/wm/tests/focus27.py [/path/to/ming-wm]
"""
import ctypes as C
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def exercise(binary):
    x = C.CDLL("libX11.so.6")
    display, window = C.c_void_p, C.c_ulong
    x.XOpenDisplay.restype = display
    x.XDefaultRootWindow.restype = x.XCreateSimpleWindow.restype = window
    dpy = display(x.XOpenDisplay(None))
    if not dpy:
        raise RuntimeError("Xvfb unavailable")
    root = window(x.XDefaultRootWindow(dpy))
    request = Path(os.environ["XDG_RUNTIME_DIR"]) / "ming/shell-request"

    def focus():
        xid, revert = window(), C.c_int()
        x.XGetInputFocus(dpy, C.byref(xid), C.byref(revert))
        return xid.value

    def wait(reason, condition):
        deadline = time.monotonic() + 3
        while not condition():
            if wm.poll() is not None or time.monotonic() > deadline:
                raise AssertionError(f"{reason}, XGetInputFocus={focus():#x}, wm={wm.poll()}")
            time.sleep(.025)

    def client():
        xid = window(x.XCreateSimpleWindow(dpy, root, 50, 50, 320, 200, 0, 0, 0))
        x.XMapWindow(dpy, xid)
        x.XSync(dpy, 0)
        wait("client did not gain focus", lambda: focus() == xid.value)
        return xid

    def no_active():
        return subprocess.check_output(["xprop", "-root", "_NET_ACTIVE_WINDOW"],
                                       timeout=2).strip().endswith(b" 0x0")

    def close(xid):
        x.XDestroyWindow(dpy, xid)
        x.XSync(dpy, 0)
        # Wait for the WM's unmanage, not X's transient focus reversion.
        wait("stale active window", no_active)
        print(f"focus27 after close: XGetInputFocus={focus():#x}", flush=True)

    def chord(*args):
        subprocess.run(["xdotool", "keydown", "Super_L", *args, "keyup", "Super_L"],
                       check=True, timeout=3)

    wm = subprocess.Popen([binary])
    try:
        wait("WM startup", lambda: b" = " in subprocess.check_output(
            ["xprop", "-root", "_NET_WORKAREA"], timeout=2))
        close(client())
        chord("key", "space")
        wait("missing Super+Space", lambda: request.exists() and request.read_text() == "launcher-search\n")
        wait("expected PointerRoot after close", lambda: focus() == 1)
        other = client()
        chord("keydown", "Shift_L", "key", "2", "keyup", "Shift_L")
        wait("moved window retained focus", lambda: no_active() and focus() == 1)
        close(client())  # The other workspace must not receive the fallback.
        wait("hidden client took focus", lambda: focus() == 1)
        chord("key", "2")
        wait("switch did not focus visible client", lambda: focus() == other.value)
        chord("key", "1")
        wait("empty workspace did not regain desktop focus", lambda: no_active() and focus() == 1)
        chord("key", "2")
        wait("switch back", lambda: focus() == other.value)
        close(other)
        wait("final close", lambda: focus() == 1)
        print("focus27 OK: PointerRoot, Super+Space, workspace move and switch")
    finally:
        wm.terminate()
        wm.wait(timeout=5)
        x.XCloseDisplay(dpy)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ming-focus-") as home:
        (Path(home) / "ming").mkdir()
        (Path(home) / "ming/settings.json").write_text('{"workspaces.count":2}')
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home)
        env.pop("DISPLAY", None)
        binary = sys.argv[1] if len(sys.argv) > 1 else "ming-wm"
        subprocess.run(["xvfb-run", "-a", sys.executable, "-B", "-c",
                        "import runpy,sys; runpy.run_path(sys.argv[1])['exercise'](sys.argv[2])",
                        __file__, binary], env=env, check=True, timeout=30)
