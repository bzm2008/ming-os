"""Probe Ming WM via XTEST and actual client windows in a fresh Xvfb only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

from PIL import Image
from Xlib import display, protocol, X
from Xlib.ext import xtest

import xcursor

wm_path, folder, scene = sys.argv[1:]
output = Path(folder)
assert os.environ.get("MING_DISPOSABLE_X11") == "1"
assert str(Path.home()).startswith("/tmp/ming-window27.")
assert not os.geteuid() == 0
config = Path(os.environ["XDG_CONFIG_HOME"])
(config / "ming").mkdir(parents=True)
(config / "ming-os").mkdir()
large = scene == "dark-large"
dual = scene == "dual"
(config / "ming/settings.json").write_text(json.dumps({
    "appearance": {"theme": "dark" if large else "light", "animations": False},
    "care": {"enabled": scene == "contrast", "contrast": "high"},
    "compositor": {"enabled": scene != "contrast"},
}))
(config / "ming-os/scale-preference.json").write_text(json.dumps(dict(percent=200 if large else 100)))
if scene == "quiet":
    os.environ["MING_WM_BUTTONS"] = "quiet"
if scene == "contrast":
    os.environ["MING_LOW_RESOURCE"] = "1"
d = display.Display()
root = d.screen().root
atom = d.intern_atom
marks = {"scene": scene, "checks": [], "accepted": False}
server_width, server_height = d.screen().width_in_pixels, d.screen().height_in_pixels


def save():
    (output / "result.json").write_text(json.dumps(marks, indent=2) + "\n")


def mark(test):
    marks["checks"].append(test)
    print(f"{scene} {test}", flush=True)
    save()


def prop(win, key):
    value = win.get_full_property(atom(key), X.AnyPropertyType)
    return list(value.value) if value else []


def wait(test, predicate):
    until = time.monotonic() + 4
    while time.monotonic() < until and wm.poll() is None:
        if predicate():
            return
        time.sleep(.025)
    raise AssertionError((scene, test, wm.poll(), (output / "wm.log").read_text(errors="replace")[-1750:]))


def geometry(win):
    g = win.get_geometry()
    return g.x, g.y, g.width, g.height


def capture(name):
    time.sleep(.14)
    data = root.get_image(0, 0, server_width, server_height, X.ZPixmap, 0xffffff)
    image = Image.frombytes("RGB", (server_width, server_height), data.data, "raw", "BGRX")
    image.save(output / (name + ".png"))
    return image


def request(win, kind, *data):
    ev = protocol.event.ClientMessage(window=win, client_type=atom(kind),
                                       data=(32, list(data) + [0] * (5 - len(data))))
    root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
    d.flush()


def active(win):
    return prop(root, "_NET_ACTIVE_WINDOW") == [win.id]


def move(x, y):
    xtest.fake_input(d, X.MotionNotify, x=x, y=y)
    d.sync()
    time.sleep(.065)


def mouse(down, button=1):
    xtest.fake_input(d, X.ButtonPress if down else X.ButtonRelease, button)
    d.sync()
    time.sleep(.070)


def keys(*chords):
    for chord in chords:
        subprocess.run(["xdotool", "key", "--delay", "35", chord], timeout=3, check=True)
        time.sleep(.05)


def at(frame, index):
    x, y, width, _ = geometry(frame)
    height = 54 if large else 28
    return x + width - 4 - (2*index-1)*min(height, 40)//2, y + height//2


def click(frame, index, button=1):
    move(*at(frame, index))
    mouse(True, button)
    mouse(False, button)


def client(csd=False):
    win = root.create_window(1170 if dual else 148, 152, 542, 308, 0, X.CopyFromParent,
                             background_pixel=0xfafefc, event_mask=X.ButtonPressMask)
    win.change_property(atom("_NET_WM_NAME"), atom("UTF8_STRING"), 8,
                        ("未保存的文档 · 青岚流光  " * 10).encode())
    win.set_wm_protocols([atom("WM_DELETE_WINDOW")])
    if csd:
        win.change_property(atom("_MOTIF_WM_HINTS"), atom("_MOTIF_WM_HINTS"), 32, [2, 0, 0, 0, 0])
    win.map()
    d.flush()
    wait("map", lambda: win.id in prop(root, "_NET_CLIENT_LIST"))
    request(win, "_NET_ACTIVE_WINDOW", 2)
    wait("activate", lambda: active(win))
    return win


def drain():
    d.sync()
    return [d.next_event() for _ in range(d.pending_events())]


def close_requests():
    return [event for event in drain() if event.type == X.ClientMessage
            and event.client_type == atom("WM_PROTOCOLS")
            and event.data[1][0] == atom("WM_DELETE_WINDOW")]


def control_checks():
    win = client()
    frame = win.query_tree().parent
    assert frame.id != root.id
    extents = prop(win, "_NET_FRAME_EXTENTS")
    assert extents == [1, 1, 54 if large else 28, 1], extents
    original = geometry(frame)
    mx = 1024 if dual else 0
    width = 1024 if dual else server_width
    maximized = (mx, 0, width, server_height)
    if dual:
        click(frame, 2)
        wait("right monitor maximize", lambda: geometry(frame) == maximized)
        capture("right-screen")
        click(frame, 2)
        wait("right monitor restore", lambda: geometry(frame) == original)
        mark("RandR right monitor maximize and restore")
        x, y, width, height = original
        move(x+100, y+14)
        mouse(True)
        move(330, 215)
        mouse(False)
        wait("drag across monitors", lambda: geometry(frame) == (230, 201, width, height))
        click(frame, 2)
        wait("left monitor maximize", lambda: geometry(frame) == (0, 0, 1024, 768))
        capture("left-screen")
        click(frame, 2)
        wait("left monitor restore", lambda: geometry(frame) == (230, 201, width, height))
        mark("RandR cross-monitor drag and left maximize and restore")
        return
    move(48, 48)
    regular = capture("normal")
    x, y, w, _ = original
    expected = {"dark-large": (25, 54, 51), "contrast": (255, 255, 255)}.get(scene, (232, 246, 241))
    assert regular.getpixel((x+2, y+9)) == expected, regular.getpixel((x+2, y+9))
    center = at(frame, 1)
    crop = (center[0]-13, center[1]-13, center[0]+13, center[1]+13)
    move(*center)
    hover = capture("hover")
    mouse(True)
    pressed = capture("pressed")
    assert len({image.crop(crop).tobytes() for image in (regular, hover, pressed)}) == 3
    assert not close_requests()
    move(*at(frame, 2))
    mouse(False)
    click(frame, 1, 3)
    assert not close_requests() and geometry(frame) == original
    mark("distinct rest/hover/press, release elsewhere and secondary button cancel")
    click(frame, 2)
    wait("maximize", lambda: geometry(frame) == maximized)
    axes = {atom("_NET_WM_STATE_MAXIMIZED_" + direction) for direction in ["VERT", "HORZ"]}
    assert axes <= set(prop(win, "_NET_WM_STATE"))
    capture("maximized")
    click(frame, 2)
    wait("restore", lambda: geometry(frame) == original)
    click(frame, 3)
    wait("iconify", lambda: prop(win, "WM_STATE")[:1] == [3] and frame.get_attributes().map_state != X.IsViewable)
    request(win, "_NET_ACTIVE_WINDOW", 2)
    wait("reactivate", lambda: active(win) and geometry(frame) == original and prop(win, "WM_STATE")[:1] == [1])
    mark("maximize, restore, minimize, pager reactivation")
    keys("alt+F10")
    wait("keyboard maximize", lambda: geometry(frame) == maximized)
    keys("alt+F10")
    wait("keyboard restore", lambda: geometry(frame) == original)
    move(x+80, y+14)
    mouse(True)
    move(x+160, y+84)
    mouse(False)
    moved = (x+80, y+70, w, original[3])
    wait("drag", lambda: geometry(frame) == moved)
    keys("Super_L+Left")
    wait("left tile", lambda: geometry(frame) == (0, 0, width//2, server_height))
    keys("Super_L+Right")
    wait("right tile", lambda: geometry(frame) == (width//2, 0, width//2, server_height))
    # A tooltip mapping/unmapping forces the WM to re-evaluate struts.
    tooltip = root.create_window(10, 10, 100, 28, 0, X.CopyFromParent, override_redirect=True)
    tooltip.map()
    d.sync()
    time.sleep(.08)
    tooltip.destroy()
    d.sync()
    time.sleep(.08)
    assert geometry(frame) == (width//2, 0, width//2, server_height), geometry(frame)
    keys("Super_L+Down")
    wait("restore after drag and tile", lambda: geometry(frame) == moved)
    keys("alt+F8", "Right")
    wait("keyboard resize", lambda: geometry(frame)[2] == w+10)
    keys("Escape")
    wait("abort resize", lambda: geometry(frame) == moved)
    keys("alt+F8", "Right", "Return")
    wait("commit resize", lambda: geometry(frame)[2] == w+10)
    mark("keyboard maximize, drag, tile L/R, restore, keyboard resize cancel and commit")
    peer = client(csd=True)
    assert peer.query_tree().parent.id == root.id and prop(peer, "_NET_FRAME_EXTENTS") == [0]*4
    before = geometry(peer)
    capture("inactive")
    drain()
    move(before[0]+before[2]-18, before[1]+14)
    mouse(True)
    mouse(False)
    assert any(e.type == X.ButtonPress and e.window.id == peer.id for e in drain())
    keys("Super_L+Right")
    wait("CSD right tile", lambda: geometry(peer) == (width//2, 0, width//2, server_height))
    keys("Super_L+Down")
    wait("CSD restore", lambda: geometry(peer) == before)
    peer.destroy()
    d.flush()
    wait("focus fallback", lambda: active(win))
    mark("CSD no frame, top row click, right tile and lossless restore")
    click(frame, 1)
    wait("WM_DELETE_WINDOW", lambda: len(close_requests()) == 1)
    assert active(win)
    keys("alt+F4")
    wait("Alt-F4", lambda: len(close_requests()) == 1)
    win.destroy()
    d.flush()
    wait("destroy", lambda: win.id not in prop(root, "_NET_CLIENT_LIST"))
    mark("WM_DELETE_WINDOW mouse and keyboard, veto and application exit")


def by_name(name):
    for xid in prop(root, "_NET_CLIENT_LIST"):
        window = d.create_resource_object("window", xid)
        if bytes(prop(window, "_NET_WM_NAME")).decode(errors="ignore") == name:
            return window
    return None


electron = Path("/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron")


def toolkit(kind):
    path = output / f"{kind}.log"
    env = dict(os.environ, GTK_CSD="0") if kind == "gtk3" else os.environ
    command = [sys.executable, "-B", str(Path(__file__).with_name("client.py")), kind]
    if kind.startswith("electron"):
        command = [str(electron), "--ozone-platform=x11", str(Path(__file__).with_name("electron.cjs"))]
        if kind == "electron-custom":
            command.append("--ming-custom-window")
    with path.open("w") as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        name = "Window27-" + kind
        wait(kind, lambda: by_name(name) is not None)
        app = by_name(name)
        request(app, "_NET_ACTIVE_WINDOW", 2)
        wait("application focused", lambda: active(app))
        frame = app.query_tree().parent
        csd = frame.id == root.id
        assert csd == (kind in ("gtk4", "electron-custom")), (kind, csd, prop(app, "_NET_FRAME_EXTENTS"))
        capture(kind)
        if csd:
            assert "GTK CSS ERROR" not in path.read_text()
            keys("alt+F4")
        elif kind == "gtk3":
            click(frame, 1)
            wait("unsaved prompt", lambda: by_name("Window27-Confirm") is not None)
            dialog = by_name("Window27-Confirm")
            request(dialog, "_NET_ACTIVE_WINDOW", 2)
            wait("focus prompt", lambda: active(dialog))
            capture("unsaved")
            keys("Escape")
            wait("preserve buffer", lambda: (Path.home() / "cancelled").exists() and active(app))
            assert process.poll() is None
            mark("GTK3 unsaved prompt, cancel, buffer preserved")
            return
        else:
            click(frame, 1)
        process.wait(timeout=4)
        assert process.returncode == 0
        mark(kind + (" native CSD and shortcut close" if csd else " one SSD and pointer close"))
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=4)


def run_dual():
    for name, offset, dest in (("left", 0, "screen"), ("right", 1024, "none")):
        subprocess.run(["xrandr", "--setmonitor", name, f"1024/270x768/202+{offset}+0", dest], timeout=3)
    state = subprocess.check_output(["xrandr", "--listactivemonitors"], universal_newlines=True, timeout=3)
    marks["randr"] = state
    return ("Monitors: 2" in state and "1024/270x768/202+1024+0" in state
            and "1024/270x768/202+0+0" in state)


if dual and not run_dual():
    marks.update(accepted=None, blocked="Xvfb did not expose two active RandR monitors")
    save()
    print(marks, flush=True)
    d.close()
    sys.exit(0)
with (output / "wm.log").open("wb") as log:
    wm = subprocess.Popen([wm_path], stdout=log, stderr=subprocess.STDOUT)
try:
    wait("startup", lambda: prop(root, "_NET_WORKAREA"))
    errors = []

    def run(name, operation):
        try:
            operation()
        except Exception:
            traceback.print_exc()
            errors.append(name)
            marks["failed"] = errors
            save()

    def check_cursors():
        marks["xcursor"] = xcursor.exercise(output)
        mark("24 static cursors and 72 explicit animation frames, XFIXES hot spots and Adwaita fallback")

    run("controls", control_checks)
    if scene == "jade":
        run("cursors", check_cursors)
        kinds = ["gtk3", "gtk4", "qt"]
        if electron.is_file():
            kinds.extend(("electron", "electron-custom"))
        else:
            marks["electron"] = "unverified: installed Ming Tea Electron runtime absent"
        for kind in kinds:
            run(kind, lambda: toolkit(kind))
    if errors:
        raise AssertionError((scene, errors))
    marks.update(accepted=True)
finally:
    save()
    wm.terminate()
    wm.wait(timeout=4)
    d.close()
