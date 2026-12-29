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
# Categorical exit status only. Do not expose the broker reply, account or GTK logs.
stage = 10


def widgets(node):
    yield node
    child = node.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


def main(mode):
    global stage
    if not (sys.flags.isolated and os.getuid() == os.geteuid() >= 1000 and __debug__
            and Path(__file__) == ROOT/'reader_ui.py' and Path.home().parent == Path('/dev/shm')
            and Path.home().name.startswith('ming-sky-')
            and (Path.home()/'ming-ai/sca.sock').is_socket()
            and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQAApps'
            and set(os.listdir('/sys/class/net')) == {'lo'}):
        return False
    stage = 11
    sys.path.insert(0, str(LIB))
    import ming_sca_settings as settings
    # PyGObject uses __module__ in its registered GType names. The default
    # synthetic <run_path> includes invalid characters, unlike the real app.
    reader = runpy.run_path(str(LIB/'ming-reader/main.py'), run_name='ming_reader_qa')
    Gio, Gtk, GLib, Adw = (reader[key] for key in ('Gio','Gtk','GLib','Adw'))
    expected = {'ok':'LOCAL_RESULT', 'offline':settings.ACCOUNT_ERRORS['offline'],
                'legacy':settings.ACCOUNT_ERRORS['chat_unavailable']}[mode]
    stage = 12
    app = Adw.Application(application_id='os.ming.Reader', flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect('startup', lambda _: reader['style']())
    accepted = False
    sent = False
    start = time.monotonic()

    # Never return prompt or account text. Only classify a known, fully
    # rendered error panel, and distinguish it from an unready widget.
    def error_stage(contents):
        for code, name in enumerate(("auth", "conflict", "keyring", "offline", "timeout", "denied", "server"), 23):
            if settings.ACCOUNT_ERRORS[name] in contents:
                return code
        return 30

    def activate(application):
        global stage
        stage = 13
        win = reader['Window'](application)
        win.present()
        stage = 14
        win.preview(SELECTION)

        def inspect():
            global stage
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
                if '本机阅读、批注和打印仍可使用。' in notices:
                    stage = error_stage(contents)
                    app.quit()
                    return False
                stage = (15 if len(buttons) != 1 else 16 if not any('当前账户 Synthetic' in t for t in notices)
                         else 17 if contents != [reader['summary'].preview(SELECTION)] else 18)
                if (contents == [reader['summary'].preview(SELECTION)] and len(buttons)==1
                        and any('当前账户 Synthetic' in text for text in notices)
                        and buttons[0].get_sensitive()):
                    stage = 19
                    sent = True
                    buttons[0].emit('clicked')
                return True
            stage = 20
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
    try:
        success = main(sys.argv[1])
    except Exception:
        success = False
    raise SystemExit(0 if success else stage)
