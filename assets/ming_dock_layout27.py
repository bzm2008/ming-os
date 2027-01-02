"""Shared, offline GTK4 Dock layout picker for Settings and first login."""

from uuid import uuid4

MODES = ("split", "classic", "unified")
LABELS = ("三段式", "经典式", "一体式")


def thumbnail(mode):
    """A small static illustration of the actual anchor groups. No live blur or polling."""
    left, apps, status = {
        "split": (10, 94, 247), "classic": (5, 48, 252), "unified": (48, 91, 209)
    }[mode]
    frames = {
        "split": [(6, 44), (88, 116), (241, 65)],
        "classic": [(0, 312)],
        "unified": [(43, 226)],
    }[mode]
    radius = 0 if mode == "classic" else 13
    strips = "".join(f'<rect x="{x}" y="11" width="{width}" height="26" rx="{radius}"/>'
                     for x, width in frames)
    tiles = "".join(f'<rect x="{apps + 18 * i}" y="17" width="14" height="14" rx="4" fill="{color}"/>'
                    for i, color in enumerate(("#328ee2", "#066fc7", "#078469", "#8160bf",
                                               "#dd7357", "#526978")))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="624" height="96" viewBox="0 0 312 48">
      <rect width="312" height="48" fill="#aad3c3" rx="10"/>
      <path fill="#85bba9" d="M0 31L86 5L150 30L229 3L312 25V38Q312 48 302 48H10Q0 48 0 38Z"/>
      <g fill="#f4fffb">{strips}</g>
      <rect x="{left}" y="16" width="16" height="16" rx="5" fill="#067563"/>
      <path transform="translate({left} 16)" d="M4 12V4L8 9L12 4V12" fill="none" stroke="white" stroke-width="2"/>
      <circle cx="{left+29}" cy="23" r="4" stroke="#446967" stroke-width="2" fill="none"/>
      <path d="M{left+32} 26l3 3" stroke="#446967" stroke-width="2"/>
      {tiles}
      <g fill="#456961" transform="translate({status} 21)">
        <circle cx="5" cy="3" r="3"/><circle cx="16" cy="3" r="3"/>
        <rect x="25" width="22" height="6" rx="3"/>
      </g>
    </svg>"""


def build_picker(owner, *, initial=None, save=None):
    """Settings supplies its async backend. OOBE supplies an atomic save(value)->bool."""
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

    class Picker(Gtk.Box):
        def __init__(self):
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True)
            self.add_css_class("dock-layout-picker")
            self.token = uuid4().hex
            self.saved = self.value = "split"
            self.busy = False
            self.loading = False
            self.pending = False
            self.epoch = 0
            self.pictures = {}
            title = Gtk.Label(label="任务栏布局", xalign=0, wrap=True)
            title.add_css_class("heading")
            self.append(title)
            self.picture = Gtk.Picture(can_shrink=True, halign=Gtk.Align.CENTER)
            self.picture.set_size_request(-1, 48)
            self.append(self.picture)
            self.choices = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                       min_children_per_line=1, max_children_per_line=3,
                                       column_spacing=4, row_spacing=4)
            self.buttons = {}
            for mode, label in zip(MODES, LABELS):
                button = Gtk.CheckButton(label=label)
                if self.buttons:
                    button.set_group(self.buttons["split"])
                self.buttons[mode] = button
                button.connect("toggled", self._select, mode)
                self.choices.insert(button, -1)
                button.get_parent().set_focusable(False)
            self.append(self.choices)
            self.actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
            self.cancel = Gtk.Button(label="取消")
            self.cancel.connect("clicked", self._cancel)
            self.confirm = Gtk.Button(label="保存")
            self.confirm.add_css_class("suggested-action")
            self.confirm.connect("clicked", self.commit)
            self.actions.append(self.cancel)
            self.actions.append(self.confirm)
            self.append(self.actions)
            self._load(initial)
            self.connect("map", self._mapped)
            self.connect("unmap", self._cancel)

        def _mapped(self, *_):
            if save is None and not self.busy:
                self.epoch += 1
                token = self.epoch
                self.choices.set_sensitive(False)
                owner.backend_get_async("dock.layout", "split",
                                        lambda result: self._load(result) if token == self.epoch else None)

        def _load(self, mode):
            self.loading = True
            self.saved = self.value = mode if mode in MODES else "split"
            self.buttons[self.value].set_active(True)
            self._draw()
            self.loading = False
            self.choices.set_sensitive(True)
            self.actions.set_visible(False)

        def _draw(self):
            if self.value not in self.pictures:
                loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
                loader.set_size(312, 48)
                loader.write(thumbnail(self.value).encode("utf-8"))
                loader.close()
                self.pictures[self.value] = Gdk.Texture.new_for_pixbuf(loader.get_pixbuf())
            self.picture.set_paintable(self.pictures[self.value])
            self.picture.set_alternative_text(LABELS[MODES.index(self.value)] + "任务栏预览")

        def _signal(self, mode):
            if not mode and not self.pending:
                return
            app = owner.get_application()
            bus = app.get_dbus_connection() if app else None
            if not bus:
                return
            try:
                bus.emit_signal("os.ming.Shell", "/os/ming/DockPreview", "os.ming.DockPreview",
                                "Layout", GLib.Variant("(ss)", (self.token, mode)))
                self.pending = bool(mode)
            except GLib.Error:
                # The thumbnail and local save work without a desktop bus.
                pass

        def _select(self, button, mode):
            if self.loading or self.busy or not button.get_active():
                return
            self.value = mode
            self._draw()
            dirty = mode != self.saved
            self.actions.set_visible(dirty)
            self._signal(mode if dirty else "")

        def _cancel(self, *_):
            self.epoch += 1
            self._signal("")
            if not self.busy:
                self._load(self.saved)

        def commit(self, *_):
            if self.busy:
                return False
            if self.value == self.saved:
                return True
            self.busy = True
            self.set_sensitive(False)

            def finished(ok, _result=None):
                self.busy = False
                self.set_sensitive(True)
                self._signal("")
                self._load(self.value if ok else self.saved)

            if save is not None:
                success = save(self.value)
                finished(success)
                return success
            owner.backend_set_async("dock.layout", self.value, on_complete=finished)
            return True

    return Picker()
