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
from pathlib import Path
if len(sys.argv)==2:
    # Keep the process, normal IPC checks and dispatcher alive between requests.
    raise SystemExit(mod.main(["--server"]))
target = Path(sys.argv[2])
request = mod.request_from_desktop_file(target, source="desktop")
assert mod.send_to_broker(request), "persistent broker socket was not reached"
print(f"IPC_SENT t={time.monotonic():.7f} path={target.name}", flush=True)
