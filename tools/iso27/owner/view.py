#!/usr/bin/python3 -IB
"""Unprivileged local first-boot prompt. No session or account operations."""
import ctypes
import os
from pathlib import Path
import pwd
import stat
import sys

STYLE = b"""
window { background: linear-gradient(145deg, #e2f5ed, #e6eff7); color: #183832; }
.owner-card { background: #ffffff; border: 1px solid #cfdfd9; border-radius: 20px; padding: 26px 32px; }
.owner-brand { color: #087358; font-weight: 600; font-size: 15px; }
.owner-title { font-weight: 700; font-size: 26px; }
.owner-hint { color: #496962; font-size: 14px; }
.owner-warning { color: #a33d13; font-size: 14px; }
passwordentry { min-height: 40px; border: 1px solid #a9c3bb; border-radius: 10px; padding: 0 12px; }
passwordentry:focus-within { border: 2px solid #087358; }
button { background: #087358; color: white; min-height: 36px; border-radius: 10px; }
button:focus-visible { outline: 2px solid #163c32; outline-offset: 2px; }
"""


def validate(one, two):
    if not (8 <= len(one) <= 127 and one.strip() and all(c.isprintable() for c in one)):
        return "请输入 8 至 127 个可见字符。"
    if one != two:
        return "两次密码不一致，请重新输入。"
    return ""


def focus_window(window):
    # There is no window manager or desktop session on this private display.
    x = ctypes.CDLL("libX11.so.6")
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = x.XOpenDisplay(None)
    if not display:
        raise RuntimeError()
    try:
        x.XSetInputFocus(display, window.get_surface().get_xid(), 2, 0)
        x.XSync(display, 0)
    finally:
        x.XCloseDisplay(display)


def show():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gdk, GdkX11, GLib, Gtk
    # Same root-installed GTK controls as the greeter. No input service,
    # session bus or virtual keyboard process on this private display.
    sys.path.insert(0, "/usr/lib/ming-os/lightdm27")
    from touch27 import keyboard
    Gtk.init()
    loop = GLib.MainLoop()
    display = Gdk.Display.get_default()
    if not isinstance(display, GdkX11.X11Display):
        raise RuntimeError()
    bounds = display.get_monitors().get_item(0).get_geometry()
    provider = Gtk.CssProvider()
    provider.load_from_data(STYLE)
    Gtk.StyleContext.add_provider_for_display(display, provider, 650)
    window = Gtk.Window(title="设置本机密码", decorated=False)
    window.set_default_size(bounds.width, bounds.height)
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                    halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    panel.add_css_class("owner-card")
    panel.set_size_request(min(400, max(264, bounds.width-102)), -1)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_child(panel)
    window.set_child(scroll)

    def label(text, kind):
        view = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=32)
        view.add_css_class(kind)
        panel.append(view)
        return view

    label("Ming OS  ·  设备拥有者", "owner-brand")
    label("设置本机密码", "owner-title")
    label("登录和解锁这台设备时使用。密码至少 8 位，设置后请再登录一次。", "owner-hint")
    fields = []
    for title in ("输入本机密码", "再次输入密码"):
        field = Gtk.PasswordEntry()
        field.set_property("placeholder-text", title)
        field.set_show_peek_icon(False)
        field.set_hexpand(True)
        field.update_property([Gtk.AccessibleProperty.LABEL], [title])
        line = Gtk.Box(spacing=6)
        line.append(field)
        line.append(keyboard(field))
        panel.append(line)
        fields.append(field)
    first, second = fields
    note = label("无需联网，稍后可在设置中连接云账户。", "owner-hint")
    button = Gtk.Button(label="完成设置")
    panel.append(button)
    finished = False

    def submit(*_):
        nonlocal finished
        if finished:
            return
        one, two = [f.get_text() for f in fields]
        error = validate(one, two)
        for field in fields:
            field.set_text("")
        if error:
            note.remove_css_class("owner-hint")
            note.add_css_class("owner-warning")
            note.set_text(error)
            first.grab_focus()
            return
        button.set_sensitive(False)
        payload = (one+"\n"+two+"\n").encode("utf-8")
        finished = os.write(1, payload) == len(payload)
        loop.quit()

    def focus():
        focus_window(window)
        first.grab_focus()
        return False

    first.connect("activate", lambda *_: second.grab_focus())
    second.connect("activate", submit)
    button.connect("clicked", submit)
    window.connect("close-request", lambda *_: True)
    window.set_focus(first)
    window.present()
    GLib.idle_add(focus)
    loop.run()
    window.destroy()
    return 0 if finished else 1


def main():
    if not (sys.flags.isolated and 0 < os.getuid() == os.geteuid() < 1000
            and pwd.getpwuid(os.getuid()).pw_name == "ming-setup"
            and os.getenv("DISPLAY") == ":71" and os.getenv("XDG_SEAT") == "seat0"
            and Path("/sys/class/tty/tty0/active").read_text().strip() == "tty7"
            and stat.S_ISFIFO(os.fstat(1).st_mode)):
        return 1
    return show()


if __name__ == "__main__":
    raise SystemExit(main())
