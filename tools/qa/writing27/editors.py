"""Launch real widgets and observe their buffers. Input comes only from XTEST."""
import json
import os
from pathlib import Path
import sys


def publish(text, focused, **extra):
    state = dict(text=text, focused=focused, **extra)
    tmp = Path("state.tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace("state.json")
    return True


def qt():
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QLineEdit

    app = QApplication([])
    edit = QLineEdit()
    edit.setWindowTitle("MingWriting-qt6")
    edit.setGeometry(12, 416, 696, 32)
    edit.show()
    edit.setFocus()
    timer = QTimer()
    timer.timeout.connect(lambda: publish(edit.text(), edit.hasFocus(), scale=edit.devicePixelRatioF(),
                                          top=edit.mapToGlobal(edit.rect().topLeft()).y()
                                          * edit.devicePixelRatioF()))
    timer.start(60)
    return app.exec()


def gtk(target):
    if target == "papyrus":
        sys.path.insert(0, "/apps/papyrus")
        from workbench import ui
        from workbench.core import Library, as_text

        app = ui.Gtk.Application(application_id="cn.scahub.Papyrus")
        app.register(None)
        window = ui.Workbench(app, Library())
        window.show_all()
        window.present()
        window.new_buttons["docx"].clicked()
        editor = window.editor

        def saved():
            doc = window.library.get(window.record["id"])
            return as_text(doc["kind"], doc["data"])

    else:
        sys.path.insert(0, "/apps/ming-tools")
        import ui

        ui.Adw.init()
        app = ui.Adw.Application(application_id="os.ming.Tools")
        app.register(None)
        ui.style()
        window = ui.Window(app, "notes")
        window.present()
        notes = window.pages["notes"]
        editor = notes.text

        def saved():
            return window.db.fetch(notes.current["id"])["body"] if notes.current else ""

    def observe():
        buf = editor.get_buffer()
        return publish(buf.get_text(*buf.get_bounds(), True), editor.has_focus(), saved=saved())

    window.set_title("MingWriting-" + target)
    editor.grab_focus()
    ui.GLib.timeout_add(100, observe)
    ui.GLib.MainLoop().run()


if __name__ == "__main__":
    target = sys.argv[1]
    names = {target, target + "-comma-first"}
    if target == "qt6":
        names.add("qt6-undo")
    if (target not in ("qt6", "papyrus", "notes") or not Path("/.dockerenv").exists()
            or not Path.home().parent.match("/tmp/ming-writing.????????") or Path.home().name not in names
            or os.getuid() == 0 or Path.cwd() != Path.home()):
        raise SystemExit("CI session required")
    sys.exit(qt() if target == "qt6" else gtk(target))
