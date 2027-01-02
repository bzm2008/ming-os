"""Render the real GTK settings widgets on ephemeral Xvfb as synthetic ming."""
import os
import runpy
import time
import json
from pathlib import Path
import gi
gi.require_version("Gtk","4.0")
from gi.repository import Gtk,Gdk,GLib
assert os.getuid()==1000
assert Gdk.Display.get_default() is not None or Gtk.init_check()
app=runpy.run_path("/usr/libexec/ming-scallion-recovery-settings",run_name="ming_recovery_settings_fixture")["RecoverySetup"]()
assert app.register(None)
app.activate()
for purpose,char in (("bind","b"),("revoke","revoke")):
    url="https://sca-hub.cn/ming-recovery#"+"a"*64+"."+((char*64) if purpose=="bind" else "revoke")
    detail={"url":url,"device_suffix":"aaaaaaaa","purpose":"bind"} if purpose=="bind" else {"revocation_url":url}
    app.show_qr(detail)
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

# Render and click both actual private-view QR stages on real X11/Xvfb.
# This directly exercises view.show; VT7 / secure X display ownership itself
# remains the separate trusted boot gate, not simulated as a real physical seat.
view=runpy.run_path("/usr/libexec/ming-owner-view",run_name="ming_owner_view_fixture")
for purpose,char in (("show","d"),("reset","e")):
    (Path.home()/".ming-scallion-link").write_text(json.dumps({
        "device":"a"*64,"nonce":char*64,"device_suffix":"aaaaaaaa","purpose":purpose}))
    seen=[]
    def descend(widget):
        yield widget
        child=widget.get_first_child()
        while child:
            yield from descend(child);child=child.get_next_sibling()
    def click_qr():
        for window in Gtk.Window.list_toplevels():
            if not window.get_visible():continue
            widgets=list(descend(window))
            pics=[i for i in widgets if isinstance(i,Gtk.Picture) and i.get_realized()]
            buttons=[i for i in widgets if isinstance(i,Gtk.Button) and i.get_label()=="已在另一台设备确认，继续"]
            if pics and buttons:
                assert pics[0].get_paintable().get_intrinsic_width()>200
                seen.append(True)
                print("real private-view Xvfb QR picture rendered:",purpose,flush=True)
                buttons[0].emit("clicked")
                return False
        return True
    GLib.timeout_add(250,click_qr)
    assert view["show"]("scallion-confirm")==0
    assert seen
