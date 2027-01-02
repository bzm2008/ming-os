"""Ming 27 桌面底层与三个独立 X11 表面的公共逻辑。"""

import ctypes
import os
from pathlib import Path
import stat
import threading
import time

import gi
from gi.repository import Gdk, GLib, Gtk

from . import components_model, dock, x11


ART = Path(__file__).with_name("art27")
WALLPAPER = "/usr/share/backgrounds/ming/terrace.png"


# Only the single immutable bundled raster is shared. The weak reference
# does not keep a hidden texture alive after the last view has gone away.
_tea_ref = None
_tea_stamp = None


def _tea_image(path, size):
    global _tea_ref, _tea_stamp
    try:
        info = path.stat()
    except OSError:
        return dock.make_icon(str(path), size)
    stamp = (str(path), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
    if _tea_ref is not None and stamp == _tea_stamp:
        texture = _tea_ref()
        if texture is not None:
            image = Gtk.Image.new_from_paintable(texture)
            image.set_pixel_size(max(1, int(size or 0)))
            return image
    image = dock.make_icon(str(path), size)
    texture = image.get_paintable()
    if isinstance(texture, Gdk.Texture) and texture.get_width() == texture.get_height() == 512:
        _tea_ref, _tea_stamp = texture.weak_ref(), stamp
    return image


def icon(name, size):
    # Separate image widgets keep their own allocation and hit area. SVG
    # and theme icons still use GTK's per-display, scale-aware loader.
    image = (_tea_image(ART / "tea.png", size) if name == "tea"
             else dock.make_icon(str(ART / (name + ".svg")), size))
    image.set_halign(Gtk.Align.CENTER)
    image.set_valign(Gtk.Align.CENTER)
    return image


def button(child, tip, callback):
    widget = Gtk.Button()
    widget.set_child(child)
    widget.set_tooltip_text(tip)
    widget.connect("clicked", lambda _: callback())
    return widget


def position(window, rect):
    x, y, width, height = rect
    window.set_size_request(width, height)
    window.set_default_size(width, height)
    scale = window.get_scale_factor()
    return x11.move_resize(window.ming_xid, x * scale, y * scale,
                           width * scale, height * scale)


def map_surface(window, rect, desktop=False, interactive=False):
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11
    window.set_decorated(False)
    window.set_resizable(False)
    window.set_can_focus(interactive or desktop)
    window.realize()
    Gdk.Display.get_default().sync()
    xid = GdkX11.X11Surface.get_xid(window.get_surface())
    if not xid or not x11.set_override_redirect(xid):
        raise RuntimeError("无法创建 X11 桌面表面")
    window.ming_xid = xid
    kind = "_NET_WM_WINDOW_TYPE_DESKTOP" if desktop else dock.WINDOW_TYPE_DOCK
    if interactive:
        kind = "_NET_WM_WINDOW_TYPE_POPUP_MENU"
    x11.set_window_type(xid, kind)
    position(window, rect)
    window.set_visible(True)
    Gdk.Display.get_default().sync()
    position(window, rect)
    if desktop:
        # 在已登录的会话重启 shell 时也不能盖住用户窗口。
        lower_surface(window)
    return xid


def lower_surface(window):
    """Leave the underlying X surface mapped while a drag is in flight."""
    lib = x11._load_xlib()
    lib.XLowerWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    display = lib.XOpenDisplay(None)
    if display:
        try:
            lib.XLowerWindow(display, window.ming_xid)
        finally:
            lib.XCloseDisplay(display)


def load_background(path, fit, viewport, scale):
    from gi.repository import GdkPixbuf
    # Bound even old, externally referenced preferences before decoding. A
    # single pinned descriptor protects the dimension check against replacement.
    try:
        from ming_wallpaper27 import placement
    except ImportError:
        # The standalone desktop test suite runs directly from the checkout.
        import runpy
        module = Path(__file__).resolve().parents[3] / "assets/ming_wallpaper27.py"
        placement = runpy.run_path(str(module))["placement"]
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 72 * 1024 * 1024:
            raise ValueError("invalid background")
        source = "/proc/self/fd/%d" % stream.fileno()
        fmt, width, height = GdkPixbuf.Pixbuf.get_file_info(source)
        if (not fmt or fmt.get_name() not in ("png", "jpeg") or min(width, height) <= 0
                or max(width, height) > 8192 or width * height > 24_000_000):
            raise ValueError("invalid image size")
        x, y, w, h = placement((width, height), viewport, fit)
        ratio = min(1, w * scale / width, h * scale / height)
        picker = GdkPixbuf.Pixbuf.new_from_file_at_scale(
            source, max(1, round(width * ratio)), max(1, round(height * ratio)), True)
    # Measure the actual visible regions, including any letterboxing.
    small = picker.scale_simple(24, 24, GdkPixbuf.InterpType.BILINEAR)
    pixels = small.get_pixels()
    def lightness(u, v):
        i = int(24 * (u * viewport[0] - x) / w)
        j = int(24 * (v * viewport[1] - y) / h)
        if not (0 <= i < 24 and 0 <= j < 24):
            return 42
        base = j * small.get_rowstride() + i * small.get_n_channels()
        r, g, b = pixels[base:base + 3]
        return .2126 * r + .7152 * g + .0722 * b
    bright = sum(lightness(u, v) for u in (.79, .87, .94) for v in (.08, .15, .21)) > 9 * 153
    dark = sum(lightness(.07, v) for v in (.12, .28, .44, .60, .76)) < 5 * 128
    return picker, (round(x), round(y), max(1, round(w)), max(1, round(h))), bright, dark


class DesktopLayer:
    def __init__(self, settings, shortcuts, monitor, art=None, reserve=76):
        self.window = Gtk.Window(title="Ming 桌面")
        self.window.add_css_class("ming27-desktop")
        stage = Gtk.Overlay()
        self.window.set_child(stage)
        stage.set_child(Gtk.Box())
        self.canvas = Gtk.Fixed(can_target=False, overflow=Gtk.Overflow.HIDDEN)
        self.background = Gtk.Picture(can_shrink=True)
        self.canvas.put(self.background, 0, 0)
        stage.add_overlay(self.canvas)
        self.wallpaper = None
        self._decoding = False
        self._viewport = monitor[2:]
        self.apply_wallpaper(settings)
        self.grid = None
        if components_model.component_enabled(settings, "desktop_icons", default=True):
            from .desktop_grid_gtk import DesktopGrid
            self.grid = DesktopGrid(self.window, stage, shortcuts, art or {}, settings)
        clock = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        clock.set_can_target(False)
        clock.set_halign(Gtk.Align.END)
        clock.set_valign(Gtk.Align.START)
        clock.set_margin_end(60)
        clock.set_margin_top(47)
        self.hour = Gtk.Label(xalign=1)
        self.hour.add_css_class("hour")
        self.day = Gtk.Label(xalign=1)
        self.day.add_css_class("day")
        clock.append(self.hour)
        clock.append(self.day)
        stage.add_overlay(clock)
        self.clock = clock
        self.tick(time.localtime())
        map_surface(self.window, monitor, desktop=True)
        self.resize(monitor, reserve)

    def apply_wallpaper(self, settings):
        appearance = settings.get("appearance")
        appearance = appearance if isinstance(appearance, dict) else {}
        path = settings.get("appearance.wallpaper", appearance.get("wallpaper"))
        fit = settings.get("appearance.wallpaper_fit", appearance.get("wallpaper_fit"))
        if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
            path = WALLPAPER
        if fit not in ("cover", "contain", "center"):
            fit = "cover"
        key = (path, fit, self._viewport, self.window.get_scale_factor())
        if key == self.wallpaper:
            return
        if self.wallpaper is None or self.wallpaper[0] != path:
            builtin = {
                "/usr/share/backgrounds/ming/white-jade.png": 1,
                "/usr/share/backgrounds/ming/jade-estuary.png": 2,
                "/usr/share/backgrounds/ming/evening-silk.png": 3,
            }
            x11.publish_lock_art(builtin.get(path, 0))
        self.wallpaper = key
        if not self._decoding:
            self._start_decode()

    def _start_decode(self):
        # Keep at most one decoder alive during a burst of resize/preference events.
        self._decoding = True
        key = self.wallpaper

        def decode():
            path, fit, viewport, scale = key
            chosen = None
            for candidate in (path, WALLPAPER):
                try:
                    chosen = load_background(candidate, fit, viewport, scale)
                    break
                except (GLib.Error, OSError, TypeError, ValueError, OverflowError):
                    continue
            GLib.idle_add(self._show_background, key, chosen)

        threading.Thread(target=decode, daemon=True).start()

    def _show_background(self, key, chosen):
        self._decoding = False
        if key != self.wallpaper:
            self._start_decode()
        elif chosen:
            bitmap, rect, light, dark_labels = chosen
            x, y, w, h = rect
            if key[1] != "center":
                x = y = 0
                w, h = self._viewport
            self.background.set_content_fit(Gtk.ContentFit.CONTAIN if key[1] == "contain"
                                            else Gtk.ContentFit.COVER)
            self.background.set_paintable(Gdk.Texture.new_for_pixbuf(bitmap))
            self.background.set_size_request(w, h)
            self.canvas.move(self.background, x, y)
            for flag, name in ((light, "bright-clock"), (dark_labels, "dark-canvas")):
                (self.window.add_css_class if flag else self.window.remove_css_class)(name)
        return GLib.SOURCE_REMOVE

    def tick(self, now):
        self.hour.set_text(time.strftime("%H:%M", now))
        self.day.set_text("%d 月 %d 日　星期%s" % (
            now.tm_mon, now.tm_mday, "一二三四五六日"[now.tm_wday]))

    def resize(self, monitor, reserve=76):
        position(self.window, monitor)
        if self._viewport != monitor[2:] or self.window.get_scale_factor() != self.wallpaper[3]:
            self._viewport = monitor[2:]
            self.apply_wallpaper({"appearance.wallpaper": self.wallpaper[0],
                                  "appearance.wallpaper_fit": self.wallpaper[1]})
        if self.grid:
            self.grid.resize(*monitor[2:], reserve=reserve)
        self.clock.set_visible(monitor[2] >= 580)
