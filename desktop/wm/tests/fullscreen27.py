#!/usr/bin/env python3
"""Real F11, EWMH and X11 geometry on a private 1280x800 Xvfb.

python3 -B desktop/wm/tests/fullscreen27.py [--wm /path/to/ming-wm] [--firefox]
Requires python3-xlib, python3-pil, xdotool, xvfb-run, dbus-run-session.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

FULL = (0, 0, 1280, 800)
COLOR = (36, 99, 178)


def exercise(binary, firefox):
    from PIL import Image
    from Xlib import X, display, protocol

    d = display.Display()
    root = d.screen().root
    atom = d.intern_atom
    fs = atom("_NET_WM_STATE_FULLSCREEN")
    maximized = [atom("_NET_WM_STATE_MAXIMIZED_" + name) for name in ("HORZ", "VERT")]
    evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
    results = {}

    def prop(w, name):
        p = w.get_full_property(atom(name), X.AnyPropertyType)
        return list(p.value) if p else []

    def rect(w):
        g = w.get_geometry()
        xy = root.translate_coords(w, 0, 0)
        return xy.x, xy.y, g.width, g.height

    def states(w):
        return prop(w, "_NET_WM_STATE")

    def wait(reason, condition, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and wm.poll() is None:
            if condition():
                return
            time.sleep(.035)
        raise AssertionError(f"{reason}, wm={wm.poll()}")

    def state(w, add, *atoms):
        msg = protocol.event.ClientMessage(window=w, client_type=atom("_NET_WM_STATE"),
                                           data=(32, [int(add), *atoms, *([0] * (2-len(atoms))), 1, 0]))
        root.send_event(msg, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()

    def f11():
        subprocess.run(["xdotool", "key", "F11"], timeout=3, check=True)

    def screen():
        raw = root.get_image(*FULL, X.ZPixmap, 0xffffffff)
        return Image.frombytes("RGB", FULL[2:], raw.data, "raw", "BGRX")

    def filled():
        im = screen()
        return all(max(abs(a-b) for a, b in zip(im.getpixel(xy), COLOR)) < 8
                   for xy in ((12, 760), (1262, 756), (640, 778), (1262, 351)))

    def snapshot(w, label):
        results[label] = dict(rect=rect(w), depth=w.get_geometry().depth,
                              state=[d.get_atom_name(a) for a in states(w)], filled=filled())
        print(label, results[label], flush=True)
        if evidence:
            directory = Path(evidence)
            directory.mkdir(exist_ok=True, parents=True)
            (directory / "wm-fullscreen.json").write_text(json.dumps(results, indent=2))
            screen().save(directory / f"wm-{label}.png")

    def synthetic(csd, argb=False):
        attrs = dict(background_pixel=0x2463b2, event_mask=X.StructureNotifyMask)
        if argb:
            visual = next(v.visual_id for depth in d.screen().allowed_depths if depth.depth == 32
                          for v in depth.visuals if v.visual_class == X.TrueColor)
            attrs.update(visual=visual, colormap=root.create_colormap(visual, X.AllocNone),
                         border_pixel=0, background_pixel=0xff2463b2)
        w = root.create_window(65, 73, 704, 430, 0, 32 if argb else X.CopyFromParent, **attrs)
        if csd:
            w.change_property(atom("_GTK_FRAME_EXTENTS"), atom("CARDINAL"), 32, [0]*4)
        w.map()
        d.flush()
        wait("map synthetic", lambda: prop(root, "_NET_ACTIVE_WINDOW") == [w.id])
        parent = w.query_tree().parent
        assert (parent.id == root.id) == csd
        top = w if csd else parent
        original = rect(w), rect(top)
        extents = prop(w, "_NET_FRAME_EXTENTS")
        assert len(extents) == 4 and bool(any(extents)) != csd
        wait("initial paint", lambda: screen().getpixel((380, 300)) == COLOR and not filled())
        state(w, True, fs)
        wait("EWMH enter", lambda: fs in states(w) and rect(w) == rect(top) == FULL and filled())
        assert prop(w, "_NET_FRAME_EXTENTS") == [0]*4
        state(w, True, fs)  # duplicate ADD cannot overwrite the restore snapshot
        while d.pending_events():
            d.next_event()
        w.configure(x=105, y=91, width=830, height=517)
        d.flush()

        def confirmed():
            while d.pending_events():
                e = d.next_event()
                if e.type == X.ConfigureNotify and e.send_event and e.window.id == w.id:
                    assert (e.x, e.y, e.width, e.height) == FULL
                    return True
            return False

        wait("no actual geometry in synthetic ConfigureNotify for refused resize", confirmed)
        assert rect(w) == rect(top) == FULL
        state(w, False, fs)
        wait("restore original pair", lambda: fs not in states(w) and (rect(w), rect(top)) == original)
        assert prop(w, "_NET_FRAME_EXTENTS") == extents
        state(w, True, *maximized)
        wait("maximize", lambda: all(a in states(w) for a in maximized) and rect(top) == FULL)
        before = rect(w), rect(top)
        f11()
        wait("F11 enter", lambda: fs in states(w) and rect(w) == rect(top) == FULL)
        assert all(a in states(w) for a in maximized)
        f11()
        wait("F11 restore", lambda: fs not in states(w) and (rect(w), rect(top)) == before)
        state(w, False, *maximized)
        wait("unmaximize", lambda: (rect(w), rect(top)) == original)
        w.destroy()
        d.flush()
        wait("unmanage", lambda: w.id not in prop(root, "_NET_CLIENT_LIST"))
        print("fullscreen27 OK", "CSD" if csd else "SSD", "argb", argb, original, flush=True)

    def browser():
        profile = Path.home() / "profile"
        profile.mkdir()
        (profile / "user.js").write_text(
            'user_pref("browser.shell.checkDefaultBrowser", false);\n'
            'user_pref("browser.startup.firstrunSkipsHomepage", true);\n'
            'user_pref("browser.aboutwelcome.enabled", false);\n'
            'user_pref("network.proxy.type", 1);\n'
            'user_pref("network.proxy.http", "127.0.0.1");\n'
            'user_pref("network.proxy.http_port", 1);\n'
            'user_pref("network.proxy.ssl", "127.0.0.1");\n'
            'user_pref("network.proxy.ssl_port", 1);\n')
        page = Path.home() / "fixture.html"
        page.write_text("<title>MingFullscreenFixture</title><style>html{background:#2463b2}</style>")
        proc = subprocess.Popen(["firefox-esr", "-no-remote", "-profile", str(profile),
                                 "--width", "950", "--height", "570", page.as_uri()])
        try:
            def active():
                ids = prop(root, "_NET_ACTIVE_WINDOW")
                if not ids or not ids[0]:
                    return None
                w = d.create_resource_object("window", ids[0])
                return w if b"MingFullscreenFixture" in bytes(prop(w, "_NET_WM_NAME")) else None
            wait("Firefox local page", lambda: active() and screen().getpixel((480, 390)) == COLOR, 40)
            time.sleep(.8)
            w = active()
            original = rect(w)
            snapshot(w, "browser-normal")
            assert original != FULL and not filled()
            f11()
            try:
                wait("Firefox fullscreen state, size and painted edges",
                     lambda: fs in states(w) and rect(w) == FULL and filled(), 10)
                time.sleep(.6)
            finally:
                snapshot(w, "browser-full")
            assert fs in states(w) and rect(w) == FULL and filled()
            f11()
            wait("Firefox restore", lambda: fs not in states(w) and rect(w) == original and not filled(), 8)
            snapshot(w, "browser-restored")
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    wm = subprocess.Popen([binary])
    try:
        wait("WM startup", lambda: prop(root, "_NET_WORKAREA"))
        if firefox:
            browser()
            wait("Firefox cleanup", lambda: not prop(root, "_NET_CLIENT_LIST"))
        for csd in (True, False):
            synthetic(csd)
        synthetic(True, argb=True)
    finally:
        wm.terminate()
        wm.wait(timeout=5)
        d.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--wm", default="ming-wm")
    parser.add_argument("--firefox", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ming-fullscreen-") as home:
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home + "/.config",
                   XDG_DATA_HOME=home + "/.local/share", XDG_CACHE_HOME=home + "/.cache",
                   GDK_BACKEND="x11", MOZ_ENABLE_WAYLAND="0", GTK_A11Y="none")
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(name, None)
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x800x24", "dbus-run-session", "--",
                        sys.executable, "-B", "-c",
                        "import runpy,sys; runpy.run_path(sys.argv[1])['exercise'](sys.argv[2],sys.argv[3]=='1')",
                        __file__, args.wm, str(int(args.firefox))], env=env, check=True, timeout=100)
