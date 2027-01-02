"""Exercise the real wallpaper chooser and X11 desktop only on private CI displays."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "desktop/shell/tests"), str(ROOT / "desktop/shell"), str(ROOT / "assets")]
from jade27 import isolated_display


def pump(duration=.2):
    end = time.monotonic() + duration
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
        time.sleep(.004)


def wait_draw(layer):
    until = time.monotonic() + 12
    while layer._decoding and time.monotonic() < until:
        pump(.05)
    pump()
    assert not layer._decoding and layer.background.get_paintable() is not None


def children(root):
    yield root
    child = root.get_first_child()
    while child:
        yield from children(child)
        child = child.get_next_sibling()


def snap(key):
    subprocess.run(["import", "-window", "root", str(output / (key + ".png"))],
                   stdin=subprocess.DEVNULL, check=True, timeout=15)


def run(home):
    os.environ.update(HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"),
                      XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"))
    spec = importlib.util.spec_from_file_location("settings", ROOT / "assets/ming-settings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    Adw.init()
    display = Gdk.Display.get_default()
    screen = display.get_monitors().get_item(0).get_geometry()
    viewport = (0, 0, screen.width, screen.height)
    css = Gtk.CssProvider()
    css.load_from_path(str(desktop.ART / "shell.css"))
    Gtk.StyleContext.add_provider_for_display(display, css, 605)
    official = Path("/usr/share/backgrounds/ming")
    assert all((official / (stem + ".png")).is_file() for stem in wall.COLLECTION)
    desktop.WALLPAPER = str(official / "terrace.png")
    config = {"appearance": {"wallpaper": desktop.WALLPAPER}}
    layer = desktop.DesktopLayer(config, [], viewport)
    wait_draw(layer)
    observed = []
    for stem in wall.COLLECTION:
        source = official / (stem + ".png")
        layer.apply_wallpaper({"appearance": {"wallpaper": str(source)}})
        wait_draw(layer)
        assert layer.window.get_width() == screen.width and layer.window.get_height() == screen.height
        art_code = ("terrace", "white-jade", "jade-estuary", "evening-silk").index(stem)
        assert desktop.x11.read_root_cardinal("_MING_LOCK_ART")[0] == art_code
        observed.append({"stem": stem, "lock_art": art_code, "clock_dark": layer.window.has_css_class("bright-clock"),
                         "icons_light": layer.window.has_css_class("dark-canvas")})
        snap(stem)
    source = home / "removable.jpg"
    from PIL import Image
    Image.new("RGB", (520, 376), "#145976").save(source)
    saved = []
    window = Adw.Window(default_width=620, default_height=460)
    window.present()
    pump()

    def confirm(path, fit, digest):
        saved.append(module.save_native_appearance("--wallpaper", path, fit, digest))

    wall.preview(window, source, wall.prepare(source), confirm)
    pump(.6)
    dialog = window.get_visible_dialog()
    assert dialog and not saved
    snap("preview")
    selector, = [item for item in children(dialog) if isinstance(item, Gtk.DropDown)]
    button, = [item for item in children(dialog) if isinstance(item, Gtk.Button)
               and item.get_label() == "设为壁纸"]
    selector.set_selected(1)
    pump()
    button.emit("clicked")
    pump()
    assert len(saved) == 1 and saved[0]["wallpaper_fit"] == "contain"
    window.close()
    source.unlink()
    path = module.native_config("settings.json")
    assert "removable" not in path.read_text()
    for mode in wall.FITS:
        module.save_native_appearance("--wallpaper-fit", mode)
        layer.apply_wallpaper(module.read_preferences(path))
        wait_draw(layer)
        assert layer.wallpaper[0] == saved[0]["wallpaper"] and layer.wallpaper[1] == mode
        assert desktop.x11.read_root_cardinal("_MING_LOCK_ART")[0] == 0
        snap("custom-" + mode)
    layer.window.destroy()
    second = desktop.DesktopLayer(module.read_preferences(path), [], viewport)
    wait_draw(second)
    assert second.wallpaper[1] == "center" and second.background.get_width() == 520
    snap("reopened")
    second.window.destroy()
    report = dict(official=observed, fits=list(wall.FITS), import_after_source_removal=True,
                  reloaded=True, viewport=viewport, renderer="offline Xvfb", vm=False)
    (output / "wallpapers.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    assert sys.platform == "linux" and Path("/.dockerenv").is_file() and os.getuid() >= 1000
    assert isolated_display() and __debug__
    output = Path(os.environ["MING_UI_EVIDENCE_DIR"]).resolve(strict=True)
    assert output.parent == Path("/home/mingci/evidence") and output.stat().st_uid == os.getuid()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GLib, Gtk
    import ming_wallpaper27 as wall
    from ming_shell import desktop
    failures = []
    original = sys.excepthook

    def record(kind, error, tb):
        failures.append(kind.__name__)
        original(kind, error, tb)

    sys.excepthook = record
    with tempfile.TemporaryDirectory() as session:
        run(Path(session))
    assert not failures, failures
