"""Ming 27 桌面底层与三个独立 X11 表面的公共逻辑。"""

import ctypes
from pathlib import Path
import time

import gi
from gi.repository import Gdk, Gtk

from . import components_model, dock, x11


ART = Path(__file__).with_name("art27")
WALLPAPER = "/usr/share/backgrounds/ming/terrace.png"


def icon(name, size):
    filename = "tea.png" if name == "tea" else name + ".svg"
    return dock.make_icon(str(ART / filename), size)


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
    window.set_can_focus(interactive)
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
        lib = x11._load_xlib()
        lib.XLowerWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        display = lib.XOpenDisplay(None)
        if display:
            try:
                lib.XLowerWindow(display, xid)
            finally:
                lib.XCloseDisplay(display)
    return xid


class DesktopLayer:
    def __init__(self, settings, shortcuts, monitor):
        self.window = Gtk.Window(title="Ming 桌面")
        self.window.add_css_class("ming27-desktop")
        stage = Gtk.Overlay()
        self.window.set_child(stage)
        appearance = settings.get("appearance", {})
        path = appearance.get("wallpaper") if isinstance(appearance, dict) else None
        path = settings.get("appearance.wallpaper", path)
        if not isinstance(path, str) or not path or not Path(path).is_file():
            path = WALLPAPER
        background = Gtk.Picture.new_for_filename(path)
        background.set_can_shrink(True)
        if hasattr(Gtk, "ContentFit"):
            background.set_content_fit(Gtk.ContentFit.COVER)
        stage.set_child(background)
        self.icons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.icons.set_halign(Gtk.Align.START)
        self.icons.set_valign(Gtk.Align.START)
        self.icons.set_margin_start(24)
        self.icons.set_margin_top(32)
        stage.add_overlay(self.icons)
        if components_model.component_enabled(settings, "desktop_icons", default=True):
            for art, title, action in shortcuts:
                col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                col.append(icon(art, 55))
                label = Gtk.Label(label=title)
                label.set_max_width_chars(12)
                label.set_ellipsize(3)
                col.append(label)
                item = button(col, title, action)
                item.set_size_request(100, -1)
                self.icons.append(item)
        clock = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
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
        self.resize(monitor)

    def tick(self, now):
        self.hour.set_text(time.strftime("%H:%M", now))
        self.day.set_text("%d 月 %d 日　星期%s" % (
            now.tm_mon, now.tm_mday, "一二三四五六日"[now.tm_wday]))

    def resize(self, monitor):
        position(self.window, monitor)
        self.icons.set_spacing(27 if monitor[3] >= 620 else 8)
        self.clock.set_visible(monitor[2] >= 580)
