#!/usr/bin/env python3
"""Read-only timing probe for the actual GTK4 Store window in disposable X11."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time

if sys.argv[1:2] == ["--child"]:
    source = Path("assets/ming-store.py").resolve()
    spec = importlib.util.spec_from_file_location("native_store", source)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    configure = mod.configure_store_renderer
    def recorded(environ=None):
        configure(environ)
        env = os.environ if environ is None else environ
        print("STORE_MAIN_CHOSEN_RENDERER=" + env.get("GSK_RENDERER", "<unset>"), flush=True)
    mod.configure_store_renderer = recorded
    prepare = mod._prepare_x11_store_window_background
    def recorded_background(window):
        result = (False if os.environ.get("MING_STORE_PROBE_CONTROL") == "1"
                  else prepare(window))
        print(f"PRODUCT_NATIVE_CANVAS_BEFORE_MAP={result}", flush=True)
        return result
    mod._prepare_x11_store_window_background = recorded_background
    raise SystemExit(mod.main([]))

from PIL import Image
from Xlib import X, display, error

out = Path(sys.argv[1]).absolute()
out.mkdir(parents=True, exist_ok=True)
dpy = display.Display()
root = dpy.screen().root
clients = dpy.intern_atom("_NET_CLIENT_LIST")
name_type = dpy.intern_atom("_NET_WM_NAME")
utf8 = dpy.intern_atom("UTF8_STRING")
manager = dpy.intern_atom(f"_NET_WM_CM_S{dpy.get_default_screen()}")
owner = dpy.get_selection_owner(manager)
assert not owner, f"Expected no compositor, found {owner}"

def store_window():
    prop = root.get_full_property(clients, X.AnyPropertyType)
    if prop is None:
        return None
    for wid in prop.value:
        try:
            win = dpy.create_resource_object("window", int(wid))
            title = win.get_full_property(name_type, utf8)
            if title is None or b"Ming" not in bytes(title.value):
                continue
            if win.get_attributes().map_state == X.IsViewable:
                sz = win.get_geometry()
                if sz.width >= 510 and sz.height >= 420:
                    return win, sz.width, sz.height
        except error.BadWindow:
            continue
    return None

def frame(win, width, height):
    raw = win.get_image(0, 0, width, height, X.ZPixmap, 0xffffff)
    if raw is None:
        return None
    return Image.frombytes("RGB", (width, height), raw.data, "raw", "BGRX")

for scenario in ("control", "product-cairo", "product-explicit-gl"):
    widget_env = dict(os.environ)
    widget_env.pop("GSK_RENDERER", None)
    widget_env.pop("MING_STORE_PROBE_CONTROL", None)
    if scenario == "control":
        widget_env["MING_STORE_PROBE_CONTROL"] = "1"
    elif scenario == "product-explicit-gl":
        widget_env["GSK_RENDERER"] = "gl"
    child_log = out / f"{scenario}.log"
    with child_log.open("wb") as log:
        proc = subprocess.Popen([sys.executable, __file__, "--child"],
                                env=widget_env, stdout=log, stderr=subprocess.STDOUT)
    launched = time.monotonic()
    try:
        window = None
        while time.monotonic() - launched < 14 and proc.poll() is None:
            window = store_window()
            if window:
                break
            time.sleep(0.012)
        if not window:
            if scenario == "product-explicit-gl":
                print(f"{scenario}: no viewable window (diagnostic override only)", flush=True)
                continue
            raise RuntimeError(f"No viewable Store window for {scenario}; read the child log")
        win, width, height = window
        first_viewable = time.monotonic()
        first_black = None
        with (out / f"{scenario}-frame-stats.tsv").open("w") as stats:
            for index in range(45):
                t = time.monotonic()
                img = frame(win, width, height)
                if img is None:
                    time.sleep(0.025)
                    continue
                sample = img.crop((width//3, height//3, 2*width//3, 2*height//3))
                bounds = sample.getextrema()
                flat_black = all(hi <= 4 for lo, hi in bounds)
                print(f"{index}\t{t-first_viewable:.5f}\t{flat_black}\t{bounds}", file=stats)
                if index == 0:
                    img.save(out / f"{scenario}-earliest.png")
                if flat_black and first_black is None:
                    first_black = index
                    img.save(out / f"{scenario}-black.png")
                if index == 44:
                    img.save(out / f"{scenario}-steady.png")
                time.sleep(0.030)
        with (out / f"{scenario}-window.txt").open("wb") as info:
            subprocess.run(["xwininfo", "-id", hex(win.id)], check=True, stdout=info)
        print(f"STORE_MAIN_FRAME_PROBE {scenario} xid={win.id:#x} size={width}x{height} "
              f"first_viewable_ms={(first_viewable-launched)*1000:.0f} black={first_black}",
              flush=True)
        child_text = child_log.read_text(errors="replace")
        print(child_text[-2000:], flush=True)
        if scenario != "control":
            assert "PRODUCT_NATIVE_CANVAS_BEFORE_MAP=True" in child_text
            assert first_black is None, "Store main window presented a black frame"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        time.sleep(0.3)
