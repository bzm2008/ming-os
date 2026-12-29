#!/usr/bin/python3
"""Drive the installed GTK reader with one preselected synthetic excerpt."""
import os
from pathlib import Path
import runpy
import sys
import time

ROOT = Path('/usr/local/lib/ming-qa-skylight')
LIB = Path('/usr/local/lib/ming-os')
SELECTION = 'LOCAL_ONLY'


def widgets(node):
    yield node
    child = node.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


def main(mode):
    if not (sys.flags.isolated and os.getuid() == os.geteuid() >= 1000 and __debug__
            and Path(__file__) == ROOT/'reader_ui.py' and Path.home().parent == Path('/dev/shm')
            and Path.home().name.startswith('ming-sky-')
            and (Path.home()/'ming-ai/sca.sock').is_socket()
            and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQAApps'
            and set(os.listdir('/sys/class/net')) == {'lo'}):
        return False
    sys.path.insert(0, str(LIB))
    import ming_sca_settings as settings
    reader = runpy.run_path(str(LIB/'ming-reader/main.py'))
    Gio, Gtk, GLib, Adw = (reader[key] for key in ('Gio','Gtk','GLib','Adw'))
    expected = {'ok':'LOCAL_RESULT', 'offline':settings.ACCOUNT_ERRORS['offline'],
                'legacy':settings.ACCOUNT_ERRORS['chat_unavailable']}[mode]
    app = Adw.Application(application_id='os.ming.Reader', flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect('startup', lambda _: reader['style']())
    accepted = False
    sent = False
    start = time.monotonic()

    def activate(application):
        win = reader['Window'](application)
        win.present()
        win.preview(SELECTION)

        def inspect():
            nonlocal sent, accepted
            if time.monotonic() - start > 15:
                app.quit()
                return False
            panel = win.detail
            if not panel or not panel.get_mapped() or win.child:
                return True
            contents, notices, buttons = [], [], []
            for widget in widgets(panel):
                if not widget.get_mapped():
                    continue
                if isinstance(widget,Gtk.TextView):
                    buf = widget.get_buffer()
                    contents.append(buf.get_text(*buf.get_bounds(),True))
                if isinstance(widget,Gtk.Label):
                    notices.append(widget.get_text())
                if isinstance(widget,Gtk.Button) and widget.get_label() == '确认联网发送':
                    buttons.append(widget)
            if not sent:
                if (contents == [reader['summary'].preview(SELECTION)] and len(buttons)==1
                        and any('当前账户 Synthetic' in text for text in notices)
                        and buttons[0].get_sensitive()):
                    sent = True
                    buttons[0].emit('clicked')
                return True
            if expected in contents and (mode!='ok' or SELECTION in contents):
                accepted = True
                win.close()
                app.quit()
                return False
            return True
        GLib.timeout_add(150,inspect)

    app.connect('activate',activate)
    app.run([sys.argv[0]])
    return sent and accepted


if __name__ == '__main__':
    raise SystemExit(0 if main(sys.argv[1]) else 1)
