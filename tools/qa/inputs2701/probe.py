"""Exercise the compiled WM, native toolkits and Fcitx, only on a private Xvfb."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from Xlib import display, X, XK, protocol
from Xlib.ext import xtest

QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def guard():
    assert __debug__ and os.geteuid() != 0 and Path("/.dockerenv").is_file()
    assert socket.if_nameindex() == [(1, "lo")] and Path.home().parent.name.startswith("input-lab.")
    assert os.environ.get("DISPLAY", "").startswith(":") and not os.environ.get("WAYLAND_DISPLAY")
    assert any(path.name.isdigit() and (path / "comm").is_file()
               and (path / "comm").read_text().strip() == "Xvfb"
               and os.environ["DISPLAY"].encode() in (path / "cmdline").read_bytes().split(b"\0")
               for path in Path("/proc").iterdir() if path.name.isdigit())


def pause(seconds=.13):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        pump()
        time.sleep(.006)
    pump()


def wait(condition, seconds=5):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        pause(.04)
        if condition():
            return
    raise AssertionError("condition not observed")


def key(*names):
    codes = [d.keysym_to_keycode(XK.string_to_keysym(name)) for name in names]
    assert all(codes)
    for event, keys in ((X.KeyPress, codes), (X.KeyRelease, reversed(codes))):
        for code in keys:
            xtest.fake_input(d, event, code)
            d.sync()
            pause(.035)
    pause()


def pointer(x, y, event=None):
    xtest.fake_input(d, X.MotionNotify, x=x, y=y)
    if event:
        xtest.fake_input(d, event, 1)
    d.sync()
    pause(.06)


def click(x, y):
    pointer(x, y, X.ButtonPress)
    pointer(x, y, X.ButtonRelease)
    pause(.24)


def drag(x, y, dx, dy):
    pointer(x, y, X.ButtonPress)
    for i in range(1, 9):
        pointer(x + i * dx // 8, y + i * dy // 8)
    pointer(x + dx, y + dy, X.ButtonRelease)
    pause(.35)


def prop(win, name):
    value = win.get_full_property(atom(name), X.AnyPropertyType)
    return list(value.value) if value else []


def geometry(win):
    g = win.get_geometry()
    return [g.x, g.y, g.width, g.height]


def engine(*args):
    response = subprocess.run(["fcitx5-remote", *args], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
    return response.stdout.decode().strip()


def save(stage, **changes):
    result.update(stage=stage, **changes)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(scenario, stage, flush=True)


def test_ssd():
    save("ssd-map")
    win = root.create_window(140, 160, 420, 260, 0, X.CopyFromParent, background_pixel=0x23775B)
    win.set_wm_class("inputqa", "InputQA")
    win.map()
    d.sync()
    wait(lambda: win.query_tree().parent.id != root.id and prop(root, "_NET_ACTIVE_WINDOW") == [win.id])
    top = win.query_tree().parent
    pause(.25)
    before = geometry(top)
    drag(before[0] + 145, before[1] + 14, 108, 72)
    moved = geometry(top)
    save("ssd-shifted", ssd_initial=before, ssd_moved=moved)
    assert moved == [before[0] + 108, before[1] + 72, *before[2:]]
    # Releasing must end the grab, even if the cursor crosses other surfaces.
    pointer(900, 450)
    assert geometry(top) == moved
    key("Alt_L", "F10")
    wait(lambda: geometry(top)[2] >= 1240)
    full = geometry(top)
    click(full[0] + 400, full[1] + 14)
    assert geometry(top) == full
    drag(full[0] + 400, full[1] + 14, 40, 170)
    restored = geometry(top)
    save("ssd-restored", ssd_restored=restored)
    assert restored[2:] == before[2:] and restored[1] >= 120
    key("Alt_L", "F7")
    win.destroy()
    d.sync()
    wait(lambda: win.id not in prop(root, "_NET_CLIENT_LIST"))
    save("ssd-destroyed-during-keyboard-move", ssd=True)


def gtk_test():
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("GdkX11", "3.0")
    from gi.repository import Gtk, GdkX11
    global pump

    def iteration():
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)

    pump = iteration
    window = Gtk.Window(title="Ming QA")
    header = Gtk.HeaderBar(title="Ming drag")
    header.set_show_close_button(True)
    window.set_titlebar(header)
    entry = Gtk.Entry()
    entry.set_margin_top(28)
    entry.set_margin_start(38)
    entry.set_margin_end(38)
    entry.set_valign(Gtk.Align.START)
    window.add(entry)
    window.set_default_size(520, 300)
    window.move(216, 176)
    window.show_all()
    pause(.45)
    xid = window.get_window().get_xid()
    target = d.create_resource_object("window", xid)
    wait(lambda: target.query_tree().parent.id == root.id)
    save("gtk-map")

    def point(widget):
        origin = root.translate_coords(target, 0, 0)
        x, y = widget.translate_coordinates(window, widget.get_allocated_width() // 3,
                                            widget.get_allocated_height() // 2)
        return origin.x + x, origin.y + y

    def edited():
        click(*point(entry))
        wait(lambda: entry.has_focus() and prop(root, "_NET_ACTIVE_WINDOW") == [xid])

    edited()
    before = geometry(target)
    # No genuine press. A message by itself cannot acquire the pointer.
    fake = protocol.event.ClientMessage(window=target, client_type=atom("_NET_WM_MOVERESIZE"),
                                        data=(32, [before[0], before[1], 8, 1, 1]))
    root.send_event(fake, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
    d.sync()
    pointer(400, 300)
    assert geometry(target) == before
    save("gtk-header-drag", gtk_initial=before)
    drag(*point(header), 104, 72)
    moved = geometry(target)
    save("gtk-moved", gtk_moved=moved)
    assert moved[0] - before[0] >= 68 and moved[1] - before[1] >= 42 and moved[2:] == before[2:]
    key("Alt_L", "F10")
    wait(lambda: geometry(target)[2] >= 1240)
    pause(.3)
    drag(*point(header), 72, 164)
    restored = geometry(target)
    save("gtk-restored", gtk_restored=restored)
    assert restored[2] < 1000 and restored[1] > 80
    edited()
    engine("-c")
    wait(lambda: engine() == "1")
    save("gtk-combinations")
    key("Shift_L", "a")
    wait(lambda: entry.get_text() == "A")
    key("Shift_R", "Left")
    wait(lambda: entry.get_selection_bounds() == (0, 1))
    assert engine() == "1"
    key("Delete")
    wait(lambda: entry.get_text() == "")
    save("left-shift", combos=True)
    key("Shift_L")
    wait(lambda: engine("-n") == "pinyin")
    pause(.4)
    for letter in "nihao":
        key(letter)
    key("space")
    wait(lambda: entry.get_text() == "你好")
    save("right-shift", left_shift=True)
    key("Shift_R")
    wait(lambda: engine() == "1")
    key("Shift_R")
    wait(lambda: engine("-n") == "pinyin")
    key("Shift_L")
    wait(lambda: engine() == "1")
    save("ctrl-space", right_shift=True)
    key("Control_L", "space")
    wait(lambda: engine("-n") == "pinyin")
    key("Control_L", "space")
    wait(lambda: engine() == "1")
    save("gtk-complete", gtk3=True)
    window.destroy()
    pause(.4)


def qt_test():
    from PyQt6.QtWidgets import QApplication, QWidget, QLineEdit, QVBoxLayout
    global pump
    app = QApplication([])
    pump = app.processEvents
    window = QWidget()
    layout = QVBoxLayout(window)
    one, two = QLineEdit(), QLineEdit()
    two.setEchoMode(QLineEdit.EchoMode.Password)
    layout.addWidget(one)
    layout.addWidget(two)
    window.resize(480, 180)
    window.move(220, 230)
    window.show()
    pause(.6)
    center = one.mapToGlobal(one.rect().center())
    click(center.x(), center.y())
    wait(one.hasFocus)
    engine("-c")
    wait(lambda: engine() == "1")
    key("Shift_R", "a")
    key("b")
    wait(lambda: one.text() == "Ab")
    key("Tab")
    wait(two.hasFocus)
    key("Shift_L", "c")
    key("7")
    wait(lambda: two.text() == "C7")
    key("Shift_L", "Tab")
    wait(one.hasFocus)
    key("Shift_R")
    wait(lambda: engine("-n") == "pinyin")
    key("Shift_L")
    wait(lambda: engine() == "1")
    window.close()
    pause()


def exercise():
    stage = Path(os.environ["MING_QA_ROOT"])
    seed = Path.home() / ".config/fcitx5/config"
    sys.path.insert(0, str(stage / "usr/local/lib/ming-os"))
    import ming_ime
    if scenario == "upgraded":
        assert seed.read_text() == ming_ime.DEFAULTS["config"]
        seed.write_text(ming_ime.PRE_SHIFT_CONFIG)
    subprocess.run([stage / "usr/local/bin/ming-ime", "--migrate"], check=True, timeout=10)
    if scenario != "fresh":
        assert (seed.parent / "config.ming2701-shift.bak").read_text() == ming_ime.PRE_SHIFT_CONFIG
    processes = []
    try:
        save("start-wm")
        processes.append(subprocess.Popen(["/tmp/build/wm/ming-wm"], **QUIET))
        wait(lambda: atom("_NET_WM_MOVERESIZE") in prop(root, "_NET_SUPPORTED"))
        test_ssd()
        save("start-fcitx")
        processes.append(subprocess.Popen(["fcitx5", "-D", "-u", "classicui"], **QUIET))
        wait(lambda: subprocess.run(["fcitx5-remote", "--check", "-n"], timeout=4,
                                    **QUIET).returncode == 0, 14)
        gtk_test()
        save("qt6-focused-form")
        subprocess.run([sys.executable, "-IB", __file__, "qt6"], check=True, timeout=24)
        assert all(proc.poll() is None for proc in processes)
        save("complete", qt6=True, passed=True)
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


if __name__ == "__main__":
    guard()
    scenario = sys.argv[1]
    assert scenario in ("fresh", "upgraded", "restart", "qt6")
    d = display.Display()
    root = d.screen().root
    atom = d.intern_atom
    pump = lambda: None
    if scenario == "qt6":
        qt_test()
    else:
        output = Path("/proof") / (scenario + ".json")
        result = dict(passed=False, synthetic=True, real_hardware=False, calamares=False,
                      display="private Xvfb / XTEST", scenario=scenario)
        exercise()
