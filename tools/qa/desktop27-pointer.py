"""Verify real press/release delivery through an already running test WM."""
import os
import subprocess
import gi
gi.require_version('Gtk','4.0')
from gi.repository import Gtk, GLib

if os.getenv('MING_DISPOSABLE_X11') != '1' or os.getuid() == 0:
    raise SystemExit("only run inside disposable Xvfb")
Gtk.init()
loop = GLib.MainLoop()
pressed = []
window = Gtk.Window(title='MingPointerProbe')
window.set_default_size(460, 310)
button = Gtk.Button(label='Confirm')
button.connect('clicked', lambda *_: pressed.append(True))
window.set_child(button)
window.present()


def send_click():
    screen = subprocess.check_output(['xdotool','search','--onlyvisible','--name','^MingPointerProbe$'],
                                     text=True,timeout=3).strip().splitlines()[-1]
    subprocess.run(['xdotool','mousemove','--window',screen,'220','150','click','1'],
                   check=True, timeout=3)
    GLib.timeout_add(700, loop.quit)


GLib.timeout_add(750, send_click)
GLib.timeout_add(5000, loop.quit)
loop.run()
window.destroy()
if pressed != [True]:
    raise RuntimeError(f'Expected exactly one client click, got {len(pressed)}')
print('One real X11 click reached GTK exactly once.')
