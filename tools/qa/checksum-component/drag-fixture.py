"""Synthetic GTK3 drag source; only explicit local fixture paths are supplied."""
from pathlib import Path
import sys

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk

paths = [Path(arg).resolve(strict=True) for arg in sys.argv[1:]]
assert len(paths) == 4 and len({p.parent for p in paths}) == 1
win = Gtk.Window(title="Checksum QA synthetic drag source", default_width=360, default_height=300)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=16)
win.add(box)
for index, path in enumerate(paths):
    source = Gtk.Button(label=f"QA fixture {index+1}")
    source.get_accessible().set_name(f"QA fixture {index+1}")
    source.drag_source_set(Gdk.ModifierType.BUTTON1_MASK,
                           [Gtk.TargetEntry.new("text/uri-list", 0, 0)], Gdk.DragAction.COPY)
    source.connect("drag-data-get", lambda widget, context, selection, info, stamp, uri=path.as_uri():
                   selection.set_uris([uri]))
    box.pack_start(source, True, True, 0)
win.connect("destroy", Gtk.main_quit)
win.show_all()
Gtk.main()
