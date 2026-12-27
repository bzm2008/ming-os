#!/usr/bin/env python3
"""Private Xvfb regression for initial placement, focus and XRender damage.

python3 -B desktop/wm/tests/compositor27.py /path/to/ming-wm
Requires Xvfb, xauth, xdotool and python3-xlib. No real desktop is accessed.
"""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


def exercise(binary):
    from Xlib import X, display, protocol

    d = display.Display()
    root = d.screen().root
    atom = d.intern_atom
    frame = re.compile(rb"frame seq=(\d+) pixels=(\d+) captures=(\d+) moves=(\d+) releases=(\d+)")

    def stats():
        rows = frame.findall(log.read_bytes())
        return tuple(map(int, rows[-1])) if rows else (0,) * 5

    def prop(w, name):
        value = w.get_full_property(atom(name), X.AnyPropertyType)
        return list(value.value) if value else []

    def wait(reason, test):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and wm.poll() is None:
            if test():
                return
            time.sleep(.020)
        raise AssertionError((reason, wm.poll(), stats(), log.read_text(errors="replace")[-3500:]))

    def pixel(x, y):
        return int.from_bytes(root.get_image(x, y, 1, 1, X.ZPixmap, 0xffffff).data[:3], "little")

    def position(w):
        g = w.get_geometry()
        return g.x, g.y

    def active(w):
        return (prop(root, "_NET_ACTIVE_WINDOW") == [w.id]
                and getattr(d.get_input_focus().focus, "id", None) == w.id)

    def request(w, name, *data):
        event = protocol.event.ClientMessage(window=w, client_type=atom(name),
                                             data=(32, list(data) + [0] * (5 - len(data))))
        root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()

    def client(x=0, y=0, kind="NORMAL", name="ming-reader", hints=0, parent=None, states=(), app_id=None):
        w = root.create_window(x, y, 320, 240, 0, X.CopyFromParent, background_pixel=0x2463b2)
        w.set_wm_class(name, name)
        if app_id is not None:
            w.change_property(atom("_GTK_APPLICATION_ID"), atom("UTF8_STRING"), 8, app_id.encode())
        w.change_property(atom("_GTK_FRAME_EXTENTS"), atom("CARDINAL"), 32, [0] * 4)
        if kind:
            w.change_property(atom("_NET_WM_WINDOW_TYPE"), atom("ATOM"), 32,
                              [atom("_NET_WM_WINDOW_TYPE_" + kind)])
        if hints:
            w.change_property(atom("WM_NORMAL_HINTS"), atom("WM_SIZE_HINTS"), 32, [hints] + [0] * 17)
        if parent:
            w.set_wm_transient_for(parent)
        if states:
            w.change_property(atom("_NET_WM_STATE"), atom("ATOM"), 32, list(states))
        w.map()
        d.flush()
        wait("map", lambda: w.id in prop(root, "_NET_CLIENT_LIST")
             and w.get_attributes().map_state == X.IsViewable)
        return w

    log = Path.home() / "wm.log"
    with log.open("wb") as output:
        wm = subprocess.Popen([binary], stdout=output, stderr=subprocess.STDOUT,
                              env=dict(os.environ, MING_WM_FRAME_STATS="1"))
    try:
        wait("WM startup", lambda: stats()[0] and prop(root, "_NET_WORKAREA"))
        panel = root.create_window(0, 0, 1280, 48, 0, X.CopyFromParent,
                                   override_redirect=True, background_pixel=0x174848)
        panel.change_property(atom("_NET_WM_STRUT_PARTIAL"), atom("CARDINAL"), 32,
                              [0, 0, 48, 0, 0, 0, 0, 0, 0, 1279, 0, 0])
        panel.map()
        d.flush()
        wait("work area", lambda: prop(root, "_NET_WORKAREA")[:4] == [0, 48, 1280, 752])
        # Reuse this exact search identity for the move/iconify/remap checks too.
        search = dict(name="ming-search", app_id="os.ming.Search")
        installer = dict(name="ming-install", app_id="os.ming.Installer")
        main = client(**search)
        axes = tuple(atom("_NET_WM_STATE_MAXIMIZED_" + axis) for axis in ("HORZ", "VERT"))
        wait("initial placement", lambda: position(main) == (480, 304) and active(main)
             and pixel(645, 401) == 0x2463b2)
        for args, expected in [
                (dict(x=19, y=76), (19, 76)), (dict(hints=1), (0, 0)), (dict(hints=4), (0, 0)),
                (dict(kind="DIALOG"), (0, 0)), (dict(kind=None), (0, 0)),
                (dict(parent=main), (0, 0)), (dict(name="Calamares"), (0, 0)),
                (dict(states=axes[:1]), (0, 0)), (dict(states=axes, hints=4), (0, 0)),
                (dict(states=axes + (atom("_NET_WM_STATE_MODAL"),)), (0, 0)),
                (dict(name="Ming-Lock"), (0, 0)), (dict(name="ming-shell"), (0, 0)),
                (installer, (480, 304)),
                (dict(installer, name="Calamares"), (0, 0)),
                (dict(installer, name="ming-install-helper"), (0, 0)),
                (dict(installer, name="other"), (0, 0)),
                (dict(installer, app_id="os.ming.Installer.Dialog"), (0, 0)),
                (dict(installer, kind="DIALOG"), (0, 0)),
                (dict(installer, parent=main), (0, 0)),
                (dict(installer, hints=1), (0, 0)),
                (dict(installer, hints=4), (0, 0)),
                (dict(installer, x=21, y=63), (21, 63)),
                (dict(installer, states=[atom("_NET_WM_STATE_FULLSCREEN")]), (0, 0)),
                (dict(name="ming-search"), (0, 0)),
                (dict(search, app_id="os.ming.Search.Popup"), (0, 0)),
                (dict(search, name="ming-search-helper"), (0, 0)),
                (dict(search, name="ming-ime"), (0, 0)),
                (dict(search, kind="POPUP_MENU"), (0, 0)),
                (dict(search, kind="DIALOG"), (0, 0)),
                (dict(search, parent=main), (0, 0)),
                (dict(search, hints=1), (0, 0)),
                (dict(search, hints=4), (0, 0)),
                (dict(search, x=18, y=60), (18, 60)),
                (dict(search, states=[atom("_NET_WM_STATE_FULLSCREEN")]), (0, 0)),
                (dict(name="ming-settings"), (480, 304))]:
            peer = client(**args)
            assert position(peer) == expected and active(main), (args, position(peer))
            peer.destroy()
            d.flush()
            wait("peer cleanup", lambda: peer.id not in prop(root, "_NET_CLIENT_LIST") and active(main))

        def geometry(w):
            g = w.get_geometry()
            return g.x, g.y, g.width, g.height

        peer = client(**installer)
        request(peer, "_NET_MOVERESIZE_WINDOW", X.StaticGravity | 0x300, 181, 125)
        wait("installer moved", lambda: position(peer) == (181, 125))
        peer.unmap()
        d.flush()
        wait("installer unmapped", lambda: peer.get_attributes().map_state == X.IsUnmapped)
        peer.map()
        d.flush()
        wait("installer remap", lambda: peer.get_attributes().map_state == X.IsViewable)
        assert position(peer) == (181, 125) and active(main)
        peer.destroy()
        d.flush()
        wait("installer cleanup", lambda: peer.id not in prop(root, "_NET_CLIENT_LIST"))

        for pair in (axes, axes[::-1]):
            peer = client(states=pair)
            assert active(main) and geometry(peer) == (0, 48, 1280, 752)
            request(peer, "_NET_ACTIVE_WINDOW", 2)
            wait("activate maximized", lambda: active(peer))
            subprocess.run(["xdotool", "key", "Alt_L+F10"], check=True, timeout=3)
            wait("restore centered", lambda: geometry(peer) == (480, 304, 320, 240)
                 and not set(pair).intersection(prop(peer, "_NET_WM_STATE")))
            peer.destroy()
            d.flush()
            wait("maximized peer closed", lambda: peer.id not in prop(root, "_NET_CLIENT_LIST")
                 and active(main))

        time.sleep(.2)
        before = stats()
        time.sleep(.3)
        assert before == stats(), ("idle redraw", before, stats())
        request(main, "_NET_MOVERESIZE_WINDOW", X.StaticGravity | 0x300, 192, 166)
        wait("move and clear old pixels", lambda: position(main) == (192, 166)
             and pixel(310, 290) == 0x2463b2 and pixel(645, 401) != 0x2463b2)
        moved = stats()
        assert moved[2] == before[2] and moved[3] > before[3], (before, moved)
        assert moved[1] < 1280 * 800, moved

        panel.change_attributes(background_pixel=0x938452)
        panel.clear_area()
        d.flush()
        wait("panel damage", lambda: pixel(600, 25) == 0x938452)
        panel_frame = stats()
        assert panel_frame[1] == 1280 * 48, panel_frame
        request(main, "WM_CHANGE_STATE", 3)
        wait("discard iconified picture", lambda: main.get_attributes().map_state != X.IsViewable
             and stats()[4] > moved[4] and pixel(310, 290) != 0x2463b2)
        main.map()
        d.flush()
        wait("restore without re-centering", lambda: active(main) and position(main) == (192, 166)
             and pixel(310, 290) == 0x2463b2 and stats()[2] > moved[2])
        print("compositor27 OK", dict(before=before, moved=moved, panel=panel_frame, restored=stats()))

        # Typical X11 candidate geometry. Check the pixels on the root and
        # every submitted frame in each transition, not just the final damage.
        def popup_step(label, action, check, budget):
            start = log.stat().st_size
            action()
            d.sync()
            wait(label, check)
            time.sleep(.10)
            assert check(), label
            sizes = [int(row[1]) for row in frame.findall(log.read_bytes()[start:])]
            assert sizes and 0 < max(sizes) <= budget, (label, sizes, budget)
            print("popup:", label, "submitted pixels", sizes, flush=True)

        time.sleep(.24)
        popup = root.create_window(225, 201, 226, 94, 0, X.CopyFromParent,
                                   override_redirect=True, background_pixel=0x007761)
        area = 226 * 94
        popup_step("map", popup.map, lambda: pixel(255, 245) == 0x007761, area)
        popup_step("dismiss", popup.unmap, lambda: pixel(255, 245) == 0x2463b2, area)
        popup.change_attributes(background_pixel=0x5466ac)
        popup_step("remap", popup.map, lambda: pixel(255, 245) == 0x5466ac, area)
        popup_step("move and resize", lambda: popup.configure(x=292, y=251, width=185, height=86),
                   lambda: pixel(255, 245) == 0x2463b2 and pixel(320, 290) == 0x5466ac,
                   (292 + 185 - 225) * (251 + 86 - 201))

        # Simulate a full-screen cover such as a lock surface. The popup's
        # damage and unmap cannot punch through the higher window.
        cover = root.create_window(0, 0, 1280, 800, 0, X.CopyFromParent,
                                   override_redirect=True, background_pixel=0x382542)
        popup_step("cover", cover.map,
                   lambda: all(pixel(x, y) == 0x382542 for x, y in
                               [(0, 0), (1279, 799), (320, 290), (660, 25)]), 1280 * 800)
        popup.change_attributes(background_pixel=0x007761)
        popup.clear_area()
        d.sync()
        time.sleep(.08)
        assert pixel(320, 290) == 0x382542
        popup.destroy()
        d.sync()
        time.sleep(.10)
        assert pixel(320, 290) == 0x382542
        popup_step("uncover", cover.destroy,
                   lambda: pixel(320, 290) == 0x2463b2 and pixel(660, 25) == 0x938452,
                   1280 * 800)
        idle = stats()
        time.sleep(.2)
        assert stats() == idle, ("popup idle redraw", idle, stats())

        # The focus strip belongs to the SSD frame, below any higher OR window.
        ssd = root.create_window(810, 201, 320, 240, 0, X.CopyFromParent, background_pixel=0x242424)
        ssd.map()
        d.flush()
        wait("SSD map", lambda: ssd.id in prop(root, "_NET_CLIENT_LIST"))
        outer = ssd.query_tree().parent
        assert outer.id != root.id
        x, y = position(outer)
        request(ssd, "_NET_ACTIVE_WINDOW", 2)
        wait("SSD focus cue", lambda: active(ssd) and pixel(x + 80, y) == 0x88c0d0)
        assert position(outer) == (x, y)
        print("SSD focus levels", re.findall(rb"focus=(\d+)", log.read_bytes())[-12:])
        cover = root.create_window(x, y, 180, 36, 0, X.CopyFromParent,
                                   override_redirect=True, background_pixel=0x4b1337)
        cover.map()
        d.flush()
        wait("overlay above SSD", lambda: pixel(x + 80, y) == 0x4b1337)
        request(main, "_NET_ACTIVE_WINDOW", 2)
        wait("focus leaves SSD", lambda: active(main) and pixel(x + 220, y) == 0xf0f4f3)
        assert pixel(x + 80, y) == 0x4b1337
        cover.destroy()
        d.flush()
        settings = Path(os.environ["XDG_CONFIG_HOME"]) / "ming/settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text('{"appearance":{"animations":false}}')
        start = log.stat().st_size
        request(ssd, "_NET_ACTIVE_WINDOW", 2)
        wait("reduced motion", lambda: active(ssd) and pixel(x + 80, y) == 0x88c0d0)
        levels = set(map(int, re.findall(rb"focus=(\d+)", log.read_bytes()[start:])))
        assert 160 in levels and levels <= {0, 160}, levels
        print("compositor27 SSD OK", position(outer), "reduced levels", levels)
    finally:
        wm.terminate()
        wm.wait(timeout=5)
        d.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ming-compositor-") as home:
        env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=home + "/.config", XDG_RUNTIME_DIR=home)
        env.pop("DISPLAY", None)
        binary = sys.argv[1] if len(sys.argv) > 1 else "ming-wm"
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x800x24", sys.executable, "-B",
                        "-c", "import runpy,sys; runpy.run_path(sys.argv[1])['exercise'](sys.argv[2])",
                        __file__, binary], env=env, check=True, timeout=60)
