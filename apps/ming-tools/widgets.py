"""Shared GTK controls for the six local tools."""
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gdk, Gtk, Pango


HERE = Path(__file__).resolve().parent


def box(*children, gap=10, css=None, vertical=False, **kw):
    node = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                   spacing=gap, **kw)
    if css:
        node.add_css_class(css)
    for child in children:
        node.append(child)
    return node


def column(*children, **kw):
    return box(*children, vertical=True, **kw)


def clear(node):
    while child := node.get_first_child():
        node.remove(child)


def label(text, css=None, wrap=False, **kw):
    node = Gtk.Label(label=text, xalign=0, **kw)
    if wrap:
        node.set_wrap(True)
        node.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    else:
        node.set_ellipsize(Pango.EllipsizeMode.END)
    if css:
        node.add_css_class(css)
    return node


def button(text, run, css="action", **kw):
    node = Gtk.Button(label=text, valign=Gtk.Align.CENTER, css_classes=[css], **kw)
    node.connect("clicked", lambda _: run())
    return node


def icon(name, size=24):
    node = Gtk.Image.new_from_file(str(HERE / f"ming-{name}.svg"))
    node.set_pixel_size(size)
    return node


def scroll(node, **kw):
    return Gtk.ScrolledWindow(child=node, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, **kw)


def read_only(text):
    node = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, editable=False, cursor_visible=False,
                        left_margin=10, right_margin=10, top_margin=8, bottom_margin=8)
    node.get_buffer().set_text(text)
    return scroll(node, min_content_height=130)


def choose(window, title, callback, *, kind="open", extensions=None, name=None, folder=None):
    dialog = Gtk.FileDialog(title=title, modal=True)
    if folder is not None:
        dialog.set_initial_folder(Gio.File.new_for_path(str(folder)))
    if name:
        dialog.set_initial_name(name)
    if extensions:
        allowed = Gtk.FileFilter()
        allowed.set_name(title)
        for suffix in sorted(extensions):
            allowed.add_suffix(suffix[1:])
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(allowed)
        dialog.set_filters(filters)
        dialog.set_default_filter(allowed)

    def picked(source, result):
        try:
            selection = getattr(source, kind + "_finish")(result)
            items = list(selection) if kind == "open_multiple" else [selection]
            if not items or any(not item.get_path() for item in items):
                window.notify("请从本机选择文件。")
                return
            callback([Path(item.get_path()) for item in items])
        except GLib.Error as error:
            if not (error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED)
                    or error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.CANCELLED)):
                window.notify("文件选择器未能打开，请重试。")
        except (ValueError, OSError) as error:
            window.notify(str(error) if isinstance(error, ValueError) else "无法访问文件，请检查路径和权限。")

    getattr(dialog, kind)(window, None, picked)
