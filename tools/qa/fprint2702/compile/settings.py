"""GTK no-device path for the actual settings component under Xvfb."""
from pathlib import Path
import runpy
from time import monotonic, sleep
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, GLib


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from descendants(child)
        child = child.get_next_sibling()


assert Path('/.dockerenv').exists() and Path('/proof/common-auth.before').is_file()
Adw.init()
group = runpy.run_path('/usr/local/bin/ming_fingerprint27.py')['group']()
window = Gtk.Window(child=group, default_width=660, default_height=320)
window.present()
row, = [w for w in descendants(group) if isinstance(w, Adw.ActionRow)]
refresh, = [w for w in descendants(row) if isinstance(w, Gtk.Button)
            and w.get_icon_name() == 'view-refresh-symbolic']
try:
    for i in range(2):
        if i:
            refresh.emit('clicked')
        end = monotonic() + 8
        while monotonic() < end:
            GLib.MainContext.default().iteration(False)
            if (row.get_mapped() and refresh.get_sensitive() and
                    '未检测到受支持的传感器' in row.get_subtitle()):
                break
            sleep(.005)
        else:
            raise RuntimeError('GTK no-device state or refresh did not settle')
        assert not any(w.get_visible() for w in descendants(row)
                       if isinstance(w, Gtk.Button) and w != refresh)
    print('GTK no sensor and refresh: passed')
finally:
    window.destroy()
