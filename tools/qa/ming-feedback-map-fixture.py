#!/usr/bin/env python3
import importlib.util
import pathlib
import os
import time
import sys
from types import SimpleNamespace

path = pathlib.Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("ming_launch", path)
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib, Gdk

Gtk.init()
original = mod._x11_set_override_redirect

def record(window):
    result = original(window)
    xid = mod._x11_window_id(window)
    display = Gdk.Display.get_default()
    renderer = window.get_renderer()
    print(f"BEFORE_MAP t={time.monotonic():.7f} xid={xid:#x} renderer={renderer.__gtype__.name if renderer else 'none'} composited={display.is_composited()} env_renderer={os.environ.get('GSK_RENDERER')}",flush=True)
    print("STARTUP_FEEDBACK_XID=%#x OVERRIDE_REDIRECT=%s" % (xid, result), flush=True)
    return result

mod._x11_set_override_redirect = record
mod.FEEDBACK_TIMEOUT_MS = 6000
before_renderer = os.environ.get('GSK_RENDERER')
finish = mod._launch_feedback_window(
    SimpleNamespace(desktop_file="/usr/share/applications/ming-store.desktop"),
    {"x": 0, "y": 0, "width": 1280, "height": 800},
    animated=True,
)
assert os.environ.get('GSK_RENDERER') == before_renderer, 'renderer leaked to the launch environment'
if finish is None:
    raise RuntimeError("the launch feedback did not create a window")
loop = GLib.MainLoop()
GLib.timeout_add(6800, lambda: (loop.quit(), False)[1])
loop.run()
