"""Real Xorg XI2 touch contacts, no kernel input and no production session."""
import json
import os
from pathlib import Path
import re
import runpy
import socket
import struct
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace


HOME = Path("/home/touchlab")
RUNTIME = HOME / "runtime"
PROOF = HOME / "proof"
GREETER = Path("/usr/lib/ming-os/lightdm27")
SERVER = Path("/usr/lib/xorg/Xorg")
AUTH = RUNTIME / "fixture.auth"
DISPLAY = ":93"
RESULT = dict(verified=False, scope="Debian 13 dummy Xorg and inputtest XI2 direct touch; "
              "no physical device, libinput/firmware, authentication or radio claim")
ERRORS = []


def guard():
    assert __debug__ and sys.flags.isolated and Path("/.dockerenv").exists()
    assert os.getuid() == os.geteuid() >= 1000 and Path.home() == HOME
    assert Path.cwd() == Path("/opt/ming-lab") and not os.getenv("WAYLAND_DISPLAY")
    assert all(not Path("/dev", name).exists() for name in ("input", "uinput", "dri", "tty0", "fb0"))
    assert all(not any(Path(path).iterdir()) for path in ("/sys/class", "/sys/devices", "/sys/bus"))
    assert [name for _, name in socket.if_nameindex()] == ["lo"]
    status = Path("/proc/self/status").read_text()
    assert re.search(r"^CapEff:\s+0+$", status, re.M) and re.search(r"^NoNewPrivs:\s+1$", status, re.M)
    config = Path("/etc/X11/xorg.conf").read_text()
    assert 'Option "AutoAddDevices" "false"' in config
    assert re.findall(r'^\s*Driver\s+"([^"]+)"', config, re.M) == ["dummy", "inputtest"]


def start():
    assert not os.getenv("DISPLAY")
    os.umask(0o077)
    AUTH.touch(mode=0o600, exist_ok=False)
    subprocess.run(["xauth", "-q", "-f", AUTH], check=True, timeout=5,
                   input=f"add {DISPLAY} . {os.urandom(16).hex()}\n", text=True)
    env = dict(os.environ, DISPLAY=DISPLAY, XAUTHORITY=str(AUTH))
    with (PROOF / "xorg.log").open("w") as log:
        server = subprocess.Popen([SERVER, DISPLAY, "-nolisten", "tcp", "-noreset",
                                   "-novtswitch", "-sharevts", "-extension", "GLX", "-auth", AUTH],
                                  env=env, stdout=log, stderr=log)
    try:
        for _ in range(100):
            if server.poll() is not None:
                break
            if (RUNTIME / "touch.sock").is_socket() and not subprocess.run(
                    ["xrandr", "--query"], env=env, timeout=4,
                    stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL).returncode:
                return subprocess.run(["dbus-run-session", "--", sys.executable, "-IB",
                                       __file__, "--session"], timeout=100, stdout=subprocess.DEVNULL,
                                      env=dict(env, MING_TEST_PID=str(server.pid))).returncode
            time.sleep(.1)
        raise RuntimeError("private Xorg inputtest not ready")
    finally:
        if server.poll() is None:
            server.terminate()
            server.wait(timeout=8)
        detail = HOME / ".local/share/xorg/Xorg.93.log"
        if detail.is_file():
            events = [line for line in detail.read_text(errors="replace").splitlines()
                      if "inputtest" in line or "(EE)" in line]
            (PROOF / "server.log").write_text("\n".join(events) + "\n")
        output = PROOF / "xorg.log"
        output.write_text("\n".join(line for line in output.read_text(errors="replace").splitlines()
                                    if not line.startswith("Kernel command line:")) + "\n")


def save():
    (PROOF / "touch.json").write_text(json.dumps(RESULT, indent=2, ensure_ascii=False) + "\n")


def pump(ms=250):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()
    if ERRORS and ERRORS[-1].startswith("callback:"):
        ERRORS.append("failed")
        raise RuntimeError("GTK callback failed")


def shot(name):
    pump(150)
    subprocess.run(["scrot", "-o", PROOF / (name + ".png")], check=True, timeout=10)


def widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


def position(widget):
    assert widget.get_mapped() and widget.is_sensitive()
    native = widget.get_native()
    bounds = widget.compute_bounds(native)
    assert bounds[0]
    rect = bounds[1]
    surface = native.get_surface()
    xwindow = X.create_resource_object("window", surface.get_xid())
    pos = X.screen().root.translate_coords(xwindow, 0, 0)
    dx, dy = native.get_surface_transform()
    return pos.x + rect.get_x() + rect.get_width() / 2 - dx, pos.y + rect.get_y() + rect.get_height() / 2 - dy


def contact(action, x, y, finger=1):
    # Xorg 21.1.16 inputtest protocol 1.1, 64 valuators; only X/Y present.
    width, height = X.screen().width_in_pixels, X.screen().height_in_pixels
    assert 0 < x < width and 0 < y < height
    packet = struct.pack("<5IQ4x2d1008x", 1056, 6, finger, action, 0, 3,
                         65535 * x / width, 65535 * y / height)
    wire.sendall(packet)


def tap(widget, delay=72):
    x, y = position(widget)
    contact(18, x, y)
    pump(delay)
    contact(20, x, y)
    pump(330)


def key(panel, text):
    return next(k for k in widgets(panel) if isinstance(k, Gtk.Button)
                and k.get_label() == text and k.get_mapped() and k.is_sensitive())


def keyboard(button, field, name):
    assert field.get_position() == 0
    tap(button)
    popup = button.get_popover()
    assert popup and popup.get_mapped()
    shot(name)
    scroll = popup.get_child()
    for adjustment in (scroll.get_hadjustment(), scroll.get_vadjustment()):
        assert adjustment.get_upper() <= adjustment.get_page_size() + 1
    tap(key(popup, "0"))
    tap(key(popup, "p"))
    assert field.get_position() == 2
    tap(key(popup, "⌫"))
    assert field.get_position() == 1
    tap(key(popup, "⌫"))
    assert field.get_position() == 0
    tap(key(popup, "收起"))
    assert not popup.get_mapped()


def settings_check():
    data = runpy.run_path("assets/ming-settings.py", run_name="ming_touch_settings")
    win = Gtk.Window(title="触摸屏", default_width=730, default_height=510)
    box = Gtk.ListBox()
    win.set_child(box)
    status = data["touchscreen_status"]()
    box.append(status)
    action = Gtk.Button(label="连接")
    row = Adw.ActionRow(title="合成网络")
    row.add_suffix(action)
    box.append(row)
    editor = data["WifiPasswordEditor"](action, Gtk.PasswordEntry(), lambda *_: None, lambda *_: None)
    box.append(editor.row)
    password = Adw.PasswordEntryRow(title="新密码")
    button = data["TOUCH"].keyboard(password)
    password.add_suffix(button)
    box.append(password)
    win.present()
    pump(600)
    assert "当前会话识别到" in status.get_subtitle()
    keyboard(next(w for w in widgets(editor.row) if isinstance(w, Gtk.MenuButton)),
             editor.entry, "settings-wifi")
    keyboard(button, password, "settings-account")
    RESULT["settings"] = status.get_subtitle()
    win.destroy()
    pump()
    save()


def login_check():
    sys.path.insert(0, str(GREETER))
    from login27 import Login
    fake = runpy.run_path(str(GREETER / "tests/native27.py"), run_name="touch_login_fixture")
    greeter = fake["FakeGreeter"]()
    user = SimpleNamespace(get_name=lambda: "example", get_display_name=lambda: "小明",
                           get_language=lambda: "zh_CN.UTF-8")
    backend = SimpleNamespace(PromptType=SimpleNamespace(SECRET=1),
        UserList=SimpleNamespace(get_instance=lambda: SimpleNamespace(get_users=lambda: [user])),
        get_language=lambda: None, get_languages=lambda: [])
    view = Login(backend, greeter)
    view.begin()
    pump(450)
    keyboard(view.field_keyboard, view.field, "login")
    assert not greeter.calls and not greeter.session
    GLib.source_remove(view.indicator_timer)
    view.window.destroy()
    pump()
    RESULT["login"] = "field edited and cleared by touch, no authentication submitted"
    save()


def files_check(app):
    folder = HOME / "samples"
    folder.mkdir()
    dest = folder / "测试文件夹"
    dest.mkdir()
    (dest / "a.txt").write_text("one")
    (dest / "b.txt").write_text("two")
    data = runpy.run_path("assets/ming-files.py", run_name="ming_touch_files")
    win = data["MingFiles"](app, initial_uri=folder.as_uri())
    win.present()
    pump(900)
    item = next(w for w in widgets(win.list_view) if getattr(w, "file_object", None)
                and w.file_object.item.uri == dest.as_uri() and w.get_mapped())
    tap(item, 950)
    assert win.model.current_uri == folder.as_uri()
    assert win.current_popover and win.current_popover.get_mapped()
    shot("files-long-press")
    tap(key(win.current_popover, "打开"))
    pump(500)
    assert win.model.current_uri == dest.as_uri()
    panel = win.search.get_parent()
    keys = next(w for w in widgets(panel) if isinstance(w, Gtk.MenuButton))
    tap(keys)
    popup = keys.get_popover()
    tap(key(popup, "a"))
    tap(key(popup, "收起"))
    assert not win.active_search and win.store.get_n_items() == 2
    tap(next(w for w in widgets(panel) if w.get_tooltip_text() == "开始搜索"))
    pump(400)
    assert win.active_search == "a" and win.store.get_n_items() == 1
    assert win.store.get_item(0).item.name == "a.txt"
    shot("files-touch-search")
    RESULT["files"] = "hold retained parent, tap opened folder, touch search returned one match"
    win.close()
    pump()
    save()


def reader_check(app):
    import cairo
    path = HOME / "sample.pdf"
    surface = cairo.PDFSurface(str(path), 600, 1200)
    context = cairo.Context(surface)
    context.set_font_size(21)
    for i in range(1, 21):
        context.move_to(28, 55 * i)
        context.show_text(f"Touch sample {i}")
    surface.finish()
    data = runpy.run_path("apps/ming-reader/main.py", run_name="ming_touch_reader")
    data["style"]()
    win = data["Window"](app)
    win.present()
    win.load(str(path))
    pump(900)
    assert win.document and win.sheet.get_mapped()
    x, y = position(win.viewport)
    adjustment = win.viewport.get_vadjustment()
    report = RESULT["reader"] = dict(
        page=adjustment.get_page_size(), upper=adjustment.get_upper(),
        center=[x, y], scroll=[adjustment.get_value()], scale=[win.scale])
    report["sheet"] = [win.sheet.get_content_height(), win.sheet.get_height()]
    report["gestures"] = {}
    def count(_controller, *args):
        key = args[-1]
        report["gestures"][key] = report["gestures"].get(key, 0) + 1
    controls = win.viewport.get_parent().observe_controllers()
    for index in range(controls.get_n_items()):
        controller = controls.get_item(index)
        if isinstance(controller, Gtk.GestureDrag):
            controller.connect_after("drag-begin", count, "pan")
            controller.connect_after("drag-update", count, "move")
        if isinstance(controller, Gtk.GestureZoom):
            controller.connect_after("begin", count, "pinch")
            controller.connect_after("scale-changed", count, "zoom")
            controller.connect_after("update", count, "pinch-update")
            controller.connect_after("cancel", count, "pinch-cancel")
            controller.connect_after("end", count, "pinch-end")
    shot("reader-before")

    def swipe(direction):
        contact(18, x, y + 80 * direction)
        for i in range(1, 12):
            pump(34)
            contact(19, x, y + (80 - 16*i) * direction)
        pump(75)
        contact(20, x, y - 96 * direction)
        pump(500)
        report["scroll"].append(adjustment.get_value())
        report["pan_cleared"] = win.pan_origin is None and not win.drag and not win.detail
        save()

    def pinch(start, delta):
        contact(18, x - start, y)
        pump(42)
        contact(18, x + start, y, 2)
        for i in range(1, 10):
            pump(48)
            contact(19, x - start - delta*i, y)
            contact(19, x + start + delta*i, y, 2)
        pump(85)
        contact(20, x - start - delta*9, y)
        contact(20, x + start + delta*9, y, 2)
        pump(450)
        report["scale"].append(win.scale)
        report["zoom_cleared"] = win.pinch_origin is None and not win.drag and not win.detail
        save()

    swipe(1)
    shot("reader-scroll")
    pinch(90, 7)
    shot("reader-pinch")
    pinch(150, -6)
    swipe(1)
    swipe(-1)
    initial, enlarged, reduced = report["scale"]
    first, second, third, fourth = report["scroll"]
    assert report["pan_cleared"] and report["zoom_cleared"], report
    assert second > first + 45 and third > fourth + 45, report
    assert enlarged > initial * 1.3 and reduced < enlarged * .85, report

    # Only the private, verified dummy X server receives this ordinary mouse
    # and keyboard regression. Never run on a real display or login prompt.
    from Xlib import X as event, XK
    from Xlib.ext import xtest
    native = X.create_resource_object("window", win.get_surface().get_xid())
    X.set_input_focus(native, event.RevertToParent, event.CurrentTime)
    def inject(kind, code=0, **kwargs):
        xtest.fake_input(X, kind, code, **kwargs)
        X.sync()
        pump(55)

    ctrl = X.keysym_to_keycode(XK.string_to_keysym("Control_L"))
    zero = X.keysym_to_keycode(XK.string_to_keysym("0"))
    inject(event.KeyPress, ctrl)
    inject(event.KeyPress, zero)
    inject(event.KeyRelease, zero)
    inject(event.KeyRelease, ctrl)
    pump(350)
    assert win.zoom is None
    report["keyboard_fit"] = True
    old = adjustment.get_value()
    inject(event.MotionNotify, x=round(x), y=round(y))
    inject(event.ButtonPress, 5)
    inject(event.ButtonRelease, 5)
    pump(350)
    report["wheel"] = [old, adjustment.get_value()]
    assert adjustment.get_value() > old, report
    inject(event.ButtonPress, 1)
    inject(event.MotionNotify, x=round(x+42), y=round(y))
    report["mouse_drag"] = bool(win.drag)
    inject(event.ButtonRelease, 1)
    assert report["mouse_drag"] and not win.drag
    save()
    win.close()
    pump()
    save()


def owner_check():
    # Exercise the private display's view only. Never call main, owner.py or
    # the submit button. stdout is /dev/null. Neither entry holds credentials.
    data = runpy.run_path("/usr/libexec/ming-owner-view", run_name="ming_touch_owner")

    def check():
        try:
            win = next(w for w in Gtk.Window.list_toplevels() if w.get_title() == "设置本机密码")
            fields = [w for w in widgets(win) if isinstance(w, Gtk.PasswordEntry)]
            menus = [w for w in widgets(win) if isinstance(w, Gtk.MenuButton)]
            assert len(fields) == len(menus) == 2
            keyboard(menus[0], fields[0], "owner-first")
            keyboard(menus[1], fields[1], "owner-second")
            assert all(w.get_position() == 0 for w in fields)
            assert all(f.get_show_peek_icon() for f in fields)
            tap(key(win, "以后再说"))
            assert key(win,"继续进入桌面").is_sensitive()
            shot("owner-confirm")
            tap(key(win,"返回设置密码"))
            assert key(win,"完成设置").is_sensitive()
            assert all(field.get_position() == 0 for field in widgets(win) if isinstance(field,Gtk.PasswordEntry))
            RESULT["owner"] = "both fields typed and cleared using XI2, no submission"
            RESULT["explicit_deferral_warning_and_cancel"] = True
            RESULT["verified"] = not ERRORS
            save()
            os._exit(0 if RESULT["verified"] else 1)
        except Exception:
            traceback.print_exc()
            os._exit(1)

    GLib.timeout_add(500, check)
    data["show"]()
    raise RuntimeError("owner view unexpectedly exited")


def session():
    global Adw, Gtk, GLib, X, wire
    pid = int(os.environ["MING_TEST_PID"])
    assert Path(f"/proc/{pid}/exe").resolve() == SERVER and Path(f"/proc/{pid}").stat().st_uid == os.getuid()
    assert os.environ["DISPLAY"] == DISPLAY and Path(os.environ["XAUTHORITY"]) == AUTH
    assert (RUNTIME / "touch.sock").is_socket() and os.path.samefile("/dev/null", "/proc/self/fd/1")
    wire = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    wire.settimeout(3)
    wire.connect(str(RUNTIME / "touch.sock"))
    wire.sendall(struct.pack("<IIHH", 12, 0, 1, 1))
    assert struct.unpack("<IIHH", wire.recv(12, socket.MSG_WAITALL)) == (12, 0, 1, 1)
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Adw, Gdk, GdkX11, GLib, Gtk
    from Xlib.display import Display
    X = Display()
    Adw.init()
    seat = Gdk.Display.get_default().get_default_seat()
    devices = seat.get_devices(Gdk.SeatCapabilities.TOUCH)
    assert any(d.get_source() == Gdk.InputSource.TOUCHSCREEN for d in devices)
    RESULT["device"] = "Xorg inputtest / GDK touchscreen"
    save()
    app = Adw.Application(application_id="os.ming.TouchFixture")
    assert app.register(None)

    def error(kind, exc, tb):
        ERRORS.append("callback:" + kind.__name__)
        sys.__excepthook__(kind, exc, tb)

    sys.excepthook = error
    for task, args in ((settings_check, ()), (login_check, ()), (files_check, (app,)),
                       (reader_check, (app,)), (owner_check, ())):
        try:
            print(task.__name__, file=sys.stderr, flush=True)
            task(*args)
        except Exception:
            ERRORS.append(task.__name__)
            traceback.print_exc()
            save()
            if task == owner_check:
                return 1
            # Do not drive a later test under another window's popover.
            for win in list(Gtk.Window.list_toplevels()):
                win.destroy()
    return 1


if __name__ == "__main__":
    guard()
    sys.exit(session() if sys.argv[1:] == ["--session"] else start())
