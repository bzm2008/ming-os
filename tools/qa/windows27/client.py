"""Real GTK and Qt test windows, started only inside the isolated X server."""
import os
from pathlib import Path
import sys

assert os.environ["MING_DISPOSABLE_X11"] == "1"
kind = sys.argv[1]
name = "Window27-" + kind
if kind == "qt":
    from PyQt6.QtWidgets import QApplication, QMainWindow, QPlainTextEdit
    app = QApplication([])
    window = QMainWindow()
    window.setWindowTitle(name)
    window.setCentralWidget(QPlainTextEdit("青岚流光    Qt 6"))
    window.setGeometry(192, 160, 518, 302)
    window.show()
    sys.exit(app.exec())

import gi
if kind == "gtk4":
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
    app = Gtk.Application(application_id="os.ming.WindowTrial")

    def activate(application):
        window = Gtk.ApplicationWindow(application=application, title=name)
        window.add_css_class("ming-settings-window")
        header = Gtk.HeaderBar()
        window.set_titlebar(header)
        window.set_default_size(620, 316)
        window.set_child(Gtk.Label(label="青岚流光    GTK 4"))
        Gtk.Settings.get_default().set_property("gtk-decoration-layout", ":minimize,maximize,close")
        provider = Gtk.CssProvider()
        provider.connect("parsing-error", lambda _, section, error: print("GTK CSS ERROR", error, flush=True))
        provider.load_from_path("assets/ming-cursors27/window-controls.css")
        Gtk.StyleContext.add_provider_for_display(window.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window.present()

    app.connect("activate", activate)
    sys.exit(app.run([]))

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

window = Gtk.Window(title=name)
window.set_default_size(550, 342)
window.move(180, 190)
view = Gtk.TextView()
view.set_left_margin(24)
view.set_top_margin(24)
view.get_buffer().set_text("青岚流光\n\n未保存的合成文档")
window.add(view)


def closing(*_args):
    dialog = Gtk.MessageDialog(transient_for=window, modal=True, text="文档尚未保存")
    dialog.set_title("Window27-Confirm")
    dialog.add_button("取消", Gtk.ResponseType.CANCEL)
    dialog.add_button("放弃修改", Gtk.ResponseType.REJECT)
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    response = dialog.run()
    dialog.destroy()
    if response == Gtk.ResponseType.REJECT:
        return False
    buffer = view.get_buffer()
    assert "未保存的合成文档" in buffer.get_text(*buffer.get_bounds(), True)
    (Path.home() / "cancelled").write_text("unsaved buffer preserved")
    return True


window.connect("delete-event", closing)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
