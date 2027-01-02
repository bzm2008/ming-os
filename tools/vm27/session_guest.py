"""Real installed X11 session only. No credentials, launcher replacement or Xvfb."""
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic, sleep

ROOT = Path("/usr/local/lib/ming-qa-ab")
HOME = Path("/home/mingtester")
OUT = HOME / ".cache/ming-qa-ab"
CONFIG = HOME / ".config/ming/settings.json"
BUILTIN = Path("/usr/share/backgrounds/ming/terrace.png")
LABEL = Path("/dev/disk/by-label/MINGWALL")
PERSONAL = HOME / ".local/share/ming/wallpapers"
COLORS = ((16, 75, 109), (197, 91, 61), (72, 160, 135), (102, 68, 153))
PROBES = ((380, 250), (890, 250), (380, 555), (890, 555))
APPLY = ("session", "inventory", "settings", "contrast", "large-menu", "keyboard", "reset-scale",
         "mount", "chooser", "filename", "preview", "apply", "redraw", "unmount", "eject", "detached")
RESTORE = ("session", "after-reboot", "settings", "reset-wallpaper", "default")
FRAMES = {"apply": ("large-menu", "keyboard", "preview", "redraw", "detached"),
          "restore": ("after-reboot", "default")}
SOURCES = ("session_guest", "entrypoints27")
ERRORS = ("RuntimeError", "TimeoutError", "CalledProcessError", "OSError", "ValueError", "AttributeError",
          "TypeError", "PermissionError", "ImportError", "ModuleNotFoundError", "AssertionError",
          "FileNotFoundError", "KeyError", "TimeoutExpired", "Error", "other")
SIZE = (1280, 800)


def require(value):
    if not value:
        raise RuntimeError("unexpected private desktop state")


def synthetic(image):
    return image.size == SIZE and all(
        max(abs(a - b) for a, b in zip(image.getpixel(xy), expected)) <= 6
        for xy, expected in zip(PROBES, COLORS))


def check_session():
    require(session_ready() and not bus.call_sync(
        "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
        GLib.Variant("(s)", ("os.ming.OOBE",)), GLib.VariantType.new("(b)"),
        Gio.DBusCallFlags.NONE, 2500, None).unpack()[0])
    require(json.loads(CONFIG.read_bytes())["oobe"]["completed"] is True)


def relay(phase):
    """Only fixed status words go over the isolated VM serial port."""
    previous = None
    folder = OUT / phase
    for _ in range(920):
        if (folder / "done").is_file():
            print("MING_UI_DONE!", flush=True)
            return
        try:
            code = (folder / "stage").read_bytes()[:32].decode("ascii")
            if code != previous and code in APPLY + RESTORE:
                print("MING_UI_" + code + "!", flush=True)
                previous = code
        except (OSError, ValueError):
            pass
        sleep(.4)


def persist():
    tmp = output / "new"
    tmp.write_text(json.dumps(report))
    tmp.replace(output / "result.json")


def stage(key):
    require(key == sequence[len(report["steps"])])
    report["steps"].append(key)
    persist()
    (output / "stage").write_text(key)


def pump(seconds=.24):
    end = monotonic() + seconds
    while monotonic() < end:
        GLib.MainContext.default().iteration(False)
        sleep(.003)


def until(test, limit=12):
    end = monotonic() + limit
    while monotonic() < end:
        value = test()
        if value:
            return value
        pump(.09)
    raise TimeoutError()


def command(*argv, limit=8):
    return subprocess.check_output(argv, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=limit).decode().strip()


def key(chord):
    command("/usr/bin/xdotool", "key", "--clearmodifiers", chord)
    pump(.35)


def snapshot():
    image = screen.pixels(screen.root)
    require(image.size == SIZE)
    return image


def capture(name, image):
    check_session()
    require(name in FRAMES[phase])
    if name in ("large-menu", "keyboard"):
        # The full name and avatar never leave this private guest.
        image.paste((29, 66, 59), (0, 580, 500, 729))
    path = output / (name + ".png")
    image.save(path)
    report["frames"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    persist()


def inventory():
    from entrypoints27 import APPLICATIONS, HELPERS, entry_at
    from ming_shell import launcher_model as model
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    apps = {a.app_id: a for a in model.build_apps(model.installed_entries())}
    require(not any(model.derive_app_id(name) in apps for name in HELPERS))
    for key in APPLICATIONS:
        path = Path("/usr/share/applications") / (key + ".desktop")
        app = apps.get(model.derive_app_id(key))
        require(app and app.desktop_file == str(path) and app.icon == key and model.current_entry(app)
                and app.category in model.CATEGORY_NAMES[1:-1] and entry_at(path)["Icon"] == key)
        info = Gio.DesktopAppInfo.new(path.name)
        require(info and info.should_show() and info.get_filename() == str(path)
                and key in info.get_icon().get_names() and theme.has_icon(key))
        art = theme.lookup_icon(key, [], 48, 1, Gtk.TextDirection.LTR, Gtk.IconLookupFlags.FORCE_REGULAR)
        selected = Path(art.get_file().get_path())
        require(selected.name in (key + ".svg", key + ".png") and selected.is_file()
                and selected.resolve() == selected and Path("/usr/share/icons/hicolor") in selected.parents)
        pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(selected), 48, 48, True)
        require(max(pix.get_width(), pix.get_height()) == 48)
        report["icons"][key] = hashlib.sha256(selected.read_bytes()).hexdigest()
    require(len(set(report["icons"].values())) == len(APPLICATIONS) == 30)


def children(root):
    yield root
    node = root.get_first_child()
    while node:
        yield from children(node)
        node = node.get_next_sibling()


def widget(root, kind, label):
    matches = [w for w in children(root) if isinstance(w, kind) and w.get_mapped()
               and w.get_sensitive() and (w.get_label() if isinstance(w, Gtk.Button) else w.get_title()) == label]
    return matches[0] if len(matches) == 1 else None


def settings():
    # Import only the installed binary's Python source. Register its original application
    # ID and use the shipping window, GSettings, shell bus, file dialog and callbacks.
    location = Path("/usr/local/bin/ming-settings")
    require(location.is_file() and not location.is_symlink() and location.stat().st_uid == 0)
    loader = SourceFileLoader("session_settings", str(location))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    sys.modules[loader.name] = module
    loader.exec_module(module)
    app = module.MingSettingsApp()
    require(app.register(None) and not app.get_is_remote())
    app.initial_page = "appearance"
    app.activate()
    win = until(app.get_active_window)
    require(win.native_shell)
    until(lambda: win.get_mapped() and not getattr(win, "appearance_loading", True))
    return app, win


def settings_button(win, label):
    button = until(lambda: widget(win, Gtk.Button, label))
    button.grab_focus()
    pump(.5)
    require(button.get_mapped() and button.is_sensitive() and win.is_active())
    button.emit("clicked")
    pump(.45)


def enable_care(win, enabled):
    win.navigate_to_page("关怀模式")
    row = until(lambda: getattr(win, "care_master_row", None))
    until(lambda: row.get_mapped() and row.get_sensitive())
    require(row.get_active() != enabled)
    row.set_active(enabled)
    until(lambda: row.get_sensitive() and row.get_active() == enabled)
    if enabled:
        contrast = until(lambda: widget(win, Adw.ComboRow, "对比度"))
        contrast.set_selected(2)
        until(lambda: contrast.get_sensitive() and contrast.last_confirmed_value == "maximum")
    care = json.loads(CONFIG.read_bytes())["care"]
    require(care["enabled"] is enabled and (not enabled or care["contrast"] == "maximum"))


def menu_open():
    focus = screen.display.get_input_focus().focus
    if not hasattr(focus, "get_full_property"):
        return False
    data = focus.get_full_property(screen.display.intern_atom("_NET_WM_NAME"), 0)
    return bool(data and bytes(data.value).decode("utf-8", errors="replace") == "Ming 应用启动器")


def large_menu(win):
    stage("contrast")
    enable_care(win, True)
    scale = Gio.Settings.new("org.gnome.desktop.interface")
    require(scale.get_double("text-scaling-factor") == 1.0)
    try:
        require(scale.set_double("text-scaling-factor", 2.0))
        Gio.Settings.sync()
        win.minimize()
        until(lambda: not win.is_active())
        pump(1.7)
        stage("large-menu")
        from ming_shell.layout27 import layout
        plan = layout((0, 0, *SIZE), 10, {"layout": "split"}, 2.0)
        x, y = plan.start
        command("/usr/bin/xdotool", "mousemove", str(x), str(y), "click", "1")
        until(menu_open)
        pump(.7)
        require(scale.get_double("text-scaling-factor") == 2.0)
        initial = snapshot()
        # This strip is inside the 780px high-contrast panel only at 200%.
        # Verify the white panel on the actual X screen, not just its preference.
        require(sum(initial.crop((770, 250, 790, 550)).convert("L").histogram()[251:]) > 4000)
        capture("large-menu", initial)
        stage("keyboard")
        key("ctrl+2")
        require(menu_open())
        office = snapshot()
        require(ab.change(initial.crop((35, 192, 750, 540)), office.crop((35, 192, 750, 540))) > 5000)
        key("End")
        require(menu_open())
        last = snapshot()
        require(ab.change(last.crop((35, 192, 750, 540)), office.crop((35, 192, 750, 540))) > 600)
        key("Home")
        key("ctrl+1")
        capture("keyboard", snapshot())
        key("Escape")
        until(lambda: not menu_open())
        stage("reset-scale")
    finally:
        scale.set_double("text-scaling-factor", 1.0)
        Gio.Settings.sync()
        if menu_open():
            key("Escape")
        win.present()
        pump(.6)
        enable_care(win, False)
    win.navigate_to_page("外观与指针")
    until(lambda: not win.appearance_loading and win.dock_layout_picker.get_mapped())
    pump(.5)


def mount_source():
    stage("mount")
    device = until(lambda: LABEL.resolve() if LABEL.exists() else None, 30)
    require(re.fullmatch(r"/dev/sd[a-z]", str(device)) and device.is_block_device())
    info = Path("/sys/class/block") / device.name
    require((info / "ro").read_text().strip() == "1" and "/usb" in str(info.resolve()))
    def mounted():
        return command("/usr/bin/findmnt", "-nr", "-S", str(device), "-o", "TARGET")
    try:
        mount = mounted()
    except subprocess.CalledProcessError:
        command("/usr/bin/udisksctl", "mount", "--no-user-interaction", "-b", str(device), "-o", "ro")
        mount = mounted()
    require(mount in ("/media/mingtester/MINGWALL", "/run/media/mingtester/MINGWALL"))
    source = Path(mount) / "wall.png"
    require(source.is_file() and not source.is_symlink() and source.resolve() == source)
    return device, source


def chooser_focused():
    from Xlib import X
    wid = screen.ids(screen.root, "ACTIVE_WINDOW")
    if len(wid) != 1 or not wid[0]:
        return False
    win = screen.display.create_resource_object("window", wid[0])
    title = win.get_full_property(screen.display.intern_atom("_NET_WM_NAME"), X.AnyPropertyType)
    if not title or bytes(title.value).decode("utf-8", errors="replace") != "选择壁纸":
        return False
    pids = screen.ids(win, "WM_PID")
    return len(pids) == 1 and (pids[0] == os.getpid() or Path("/proc/%s/exe" % pids[0]).resolve().name
                               in ("xdg-desktop-portal-gtk", "xdg-desktop-portal-gnome"))


def custom(win):
    device, source = mount_source()
    stage("chooser")
    settings_button(win, "选择本地图片")
    until(chooser_focused)
    key("ctrl+l")
    require(chooser_focused())
    key("ctrl+a")
    require(chooser_focused())
    command("/usr/bin/xdotool", "type", "--clearmodifiers", "--delay", "20", str(source))
    pump(.6)
    require(chooser_focused())
    stage("filename")
    key("Return")
    pump(.8)
    if chooser_focused():
        key("Return")
    dialog = until(win.get_visible_dialog)
    require(dialog.get_title() == "预览壁纸")
    stage("preview")
    selector, = [w for w in children(dialog) if isinstance(w, Gtk.DropDown)]
    selector.set_selected(1)
    pump(.5)
    capture("preview", snapshot())
    stage("apply")
    button = until(lambda: widget(dialog, Gtk.Button, "设为壁纸"))
    button.emit("clicked")
    until(lambda: not win.appearance_loading and win.wallpaper_status.get_subtitle() == "本地图片")
    check_copy()
    stage("redraw")
    win.minimize()
    until(lambda: not win.is_active())
    until(lambda: synthetic(snapshot()))
    capture("redraw", snapshot())
    stage("unmount")
    command("/usr/bin/udisksctl", "unmount", "--no-user-interaction", "-b", str(device))
    # The guest owns only its UDisks mount. It never detaches a USB device,
    # invokes a privileged helper or asks for an interactive permission.
    require(not source.exists() and device.is_block_device() and LABEL.resolve(strict=True) == device)
    unmounted = subprocess.run(["/usr/bin/findmnt", "-n", "-S", str(device), "-o", "TARGET"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=5)
    require(unmounted.returncode == 1 and not unmounted.stdout.strip())
    stage("eject")
    until(lambda: not LABEL.exists() and not device.exists(), 30)
    stage("detached")
    check_copy()
    pump(.6)
    image = snapshot()
    require(synthetic(image))
    capture("detached", image)


def check_copy():
    raw = CONFIG.read_bytes()
    pref = json.loads(raw)["appearance"]
    image = Path(pref["wallpaper"])
    require(pref["wallpaper_fit"] == "contain" and image.parent == PERSONAL
            and image.resolve(strict=True) == image and image.stat().st_uid == os.getuid()
            and not image.stat().st_mode & 0o077 and not PERSONAL.stat().st_mode & 0o077
            and b"MINGWALL" not in raw and b"wall.png" not in raw)
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    require(image.name == digest + ".png")
    report["copy"] = digest


def exercise():
    global screen, bus
    stage("session")
    require(os.environ.get("XDG_CURRENT_DESKTOP") == "Ming" and re.fullmatch(
        r":[0-9]+(?:[.]0)?", os.environ.get("DISPLAY", "")))
    until(session_ready, 60)
    screen = ab.Screen()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    pump(3)
    check_session()
    if phase == "apply":
        stage("inventory")
        inventory()
    else:
        stage("after-reboot")
        require(not LABEL.exists())
        check_copy()
        until(lambda: synthetic(snapshot()))
        capture("after-reboot", snapshot())
    stage("settings")
    app, win = settings()
    try:
        if phase == "apply":
            large_menu(win)
            custom(win)
        else:
            stage("reset-wallpaper")
            settings_button(win, "恢复默认壁纸")
            until(lambda: not win.appearance_loading and win.wallpaper_status.get_subtitle() == "青岚流光")
            pref = json.loads(CONFIG.read_bytes())["appearance"]
            require(pref["wallpaper"] == str(BUILTIN) and pref["wallpaper_fit"] == "cover")
            stage("default")
            win.minimize()
            until(lambda: not win.is_active() and not synthetic(snapshot()))
            pump(.8)
            capture("default", snapshot())
        check_session()
    finally:
        win.close()
        pump(.8)
    require(tuple(report["steps"]) == sequence)


if __name__ == "__main__":
    require(__debug__ and sys.flags.isolated and Path(__file__) == ROOT / "session_guest.py"
            and len(sys.argv) == 3 and sys.argv[2] in ("relay", "desktop"))
    sys.path[:0] = [str(ROOT), "/usr/lib/ming-os", "/usr/local/bin", "/usr/local/lib/ming-os"]
    import ab_guest as ab
    ab.identity(sys.argv[1])
    require(json.loads(Path("/etc/ming-os-build.json").read_bytes())["version"] == "27.0.0")
    phase = "restore" if (ROOT / "restore").exists() else "apply"
    if sys.argv[2] == "relay":
        relay(phase)
        sys.exit(0)
    sequence = APPLY if phase == "apply" else RESTORE
    output = OUT / phase
    output.mkdir(mode=0o700, parents=True)
    report = dict(steps=[], icons={}, frames={}, passed=False)
    try:
        from workspace_guest import session_ready
        import gi
        for lib, version in (("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1"), ("GdkPixbuf", "2.0")):
            gi.require_version(lib, version)
        from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk
        Adw.init()
        exercise()
        report["passed"] = True
    except Exception as exc:
        kind = type(exc).__name__
        report["failure"] = kind if kind in ERRORS else "other"
        trace = exc.__traceback__
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                report["line"] = trace.tb_lineno
            trace = trace.tb_next
    finally:
        persist()
        (output / "done").touch()
