"""Render the real GTK settings widgets on ephemeral Xvfb as synthetic ming."""
import os
import runpy
import time
import gi
gi.require_version("Gtk","4.0")
from gi.repository import Gtk,Gdk,GLib
assert os.getuid()==1000
assert Gdk.Display.get_default() is not None or Gtk.init_check()
app=runpy.run_path("/usr/libexec/ming-scallion-recovery-settings")["RecoverySetup"]()
assert app.register(None)
app.activate()
for purpose,char in (("bind","b"),("reset","c")):
    app.show_qr({"url":"https://sca-hub.cn/ming-recovery#"+"a"*64+"."+char*64,"device_suffix":"aaaaaaaa","purpose":purpose})
    context=GLib.MainContext.default()
    for _ in range(10):
        while context.pending():context.iteration(False)
        time.sleep(.02)
    children=[];item=app.box.get_first_child()
    while item:
        children.append(item);item=item.get_next_sibling()
    pictures=[i for i in children if isinstance(i,Gtk.Picture)]
    assert len(pictures)==1 and pictures[0].get_visible() and pictures[0].get_realized()
    assert pictures[0].get_paintable().get_intrinsic_width()>200
    print("real GTK/Xvfb QR picture rendered:",purpose,pictures[0].get_paintable().get_intrinsic_width(),flush=True)
app.password_page("begin-binding")
assert app.window.get_visible()
app.window.destroy();app.quit()
