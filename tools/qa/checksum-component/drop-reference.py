"""Independent GTK3 text/uri-list destination for comparison only."""
from pathlib import Path
import sys

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk, Gio

assert len(sys.argv) == 2
expected = Path(sys.argv[1]).resolve(strict=True)
window = Gtk.Window(title="Checksum QA independent URI receiver", default_width=620, default_height=475)
layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=25)
window.add(layout)
dest = Gtk.EventBox()
dest.set_visible_window(True)
dest.set_above_child(True)
dest.get_accessible().set_name("QA reference URI target")
dest.add(Gtk.Label(label="Drop sample here"))
layout.pack_start(dest, True, True, 0)
status = Gtk.Label(label="QA reference awaiting drop")
layout.pack_start(status, False, False, 0)
dest.drag_dest_set(Gtk.DestDefaults.ALL, [Gtk.TargetEntry.new("text/uri-list", 0, 0)], Gdk.DragAction.COPY)

def receive(_widget, context, _x, _y, selection, _info, stamp):
    uris = selection.get_uris() or []
    observed = Gio.File.new_for_uri(uris[0]).get_path() if len(uris) == 1 else None
    match = observed == str(expected)
    status.set_text("QA reference received exact URI" if match else "QA reference URI differs")
    print("MING_QA_CHECKSUM_REFERENCE receive exact=" + str(match).lower(), flush=True)
    Gtk.drag_finish(context, match, False, stamp)

dest.connect("drag-data-received", receive)
window.connect("destroy", Gtk.main_quit)
window.show_all()
Gtk.main()
