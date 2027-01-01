"""Physical XTEST probe of the installed ming-music launcher in a fresh X11."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback
from PIL import Image
from Xlib import display, X, protocol
from Xlib.ext import xtest

wm_path, output_path, mode = sys.argv[1:]
out = Path(output_path)
assert mode in ("baseline", "candidate")
assert os.environ.get("MING_DISPOSABLE_X11") == "1"
assert Path.home().name.startswith("tinglan-drag-home.")
assert os.geteuid() != 0 and os.environ["DISPLAY"].startswith(":")
out.mkdir(parents=True, exist_ok=True)
d = display.Display()
root = d.screen().root
atom = d.intern_atom
report = dict(ok=False, mode=mode, display=os.environ["DISPLAY"],
              wm_sha256=hashlib.sha256(Path(wm_path).read_bytes()).hexdigest(),
              launcher_sha256=hashlib.sha256(Path("/usr/bin/ming-music").read_bytes()).hexdigest(),
              app_sha256={name:hashlib.sha256((Path("/usr/share/ming-music")/name).read_bytes()).hexdigest()
                          for name in ("main.cjs","index.html","player.css","preload.cjs")})
wm = None
app = None

def save():
    (out / "geometry.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")

def prop(win,key):
    p=win.get_full_property(atom(key),X.AnyPropertyType)
    return list(p.value) if p is not None else []

def wait(label, predicate, seconds=15):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        if predicate(): return
        if wm and wm.poll() is not None: raise RuntimeError("WM exited")
        if app and app.poll() is not None: raise RuntimeError("app exited")
        time.sleep(.05)
    raise RuntimeError("timeout: "+label)

def app_window():
    for xid in prop(root,"_NET_CLIENT_LIST"):
        try:
            win=d.create_resource_object("window",xid)
            name=bytes(prop(win,"_NET_WM_NAME")).decode("utf-8",errors="replace")
            if "听岚音乐" in name:
                return win
        except Exception: pass
    return None

def coords(win):
    g=win.get_geometry()
    # translate_coords is a destination-window method (source = win).
    origin=root.translate_coords(win,0,0)
    return {"x":origin.x,"y":origin.y,"w":g.width,"h":g.height}

def snap(win):
    return {"client":coords(win),"frame":coords(win.query_tree().parent),
            "frame_parent_is_root":win.query_tree().parent.id==root.id,
            "frame_extents":prop(win,"_NET_FRAME_EXTENTS"),
            "motif":prop(win,"_MOTIF_WM_HINTS"),"gtk_frame":prop(win,"_GTK_FRAME_EXTENTS"),
            "class":win.get_wm_class(),"state":prop(win,"_NET_WM_STATE")}

def screen(name):
    s=d.screen(); data=root.get_image(0,0,s.width_in_pixels,s.height_in_pixels,X.ZPixmap,0xffffff)
    Image.frombytes("RGB",(s.width_in_pixels,s.height_in_pixels),data.data,"raw","BGRX").save(out/(name+".png"))

def move(x,y):
    xtest.fake_input(d,X.MotionNotify,x=int(x),y=int(y)); d.sync(); time.sleep(.07)

def click(x,y):
    move(x,y); xtest.fake_input(d,X.ButtonPress,1); d.sync(); time.sleep(.075)
    xtest.fake_input(d,X.ButtonRelease,1); d.sync(); time.sleep(.15)

def drag(win,x,y,dx,dy):
    before=snap(win)
    move(x,y); xtest.fake_input(d,X.ButtonPress,1); d.sync(); time.sleep(.12)
    for i in range(1,9): move(x+dx*i/8,y+dy*i/8)
    xtest.fake_input(d,X.ButtonRelease,1); d.sync(); time.sleep(.28)
    after=snap(win)
    return {"before":before,"after":after,"desired_delta":[dx,dy],
            "actual_delta":[after["client"]["x"]-before["client"]["x"],after["client"]["y"]-before["client"]["y"]]}

def activate(win):
    ev=protocol.event.ClientMessage(window=win,client_type=atom("_NET_ACTIVE_WINDOW"),
        data=(32,[2,0,0,0,0]))
    root.send_event(ev,event_mask=X.SubstructureRedirectMask|X.SubstructureNotifyMask)
    d.flush(); wait("focus",lambda:prop(root,"_NET_ACTIVE_WINDOW")==[win.id])

try:
    config=Path(os.environ["XDG_CONFIG_HOME"])
    (config/"ming").mkdir(parents=True)
    (config/"ming-os").mkdir()
    (config/"ming/settings.json").write_text(json.dumps({"appearance":{"theme":"light","animations":False},"compositor":{"enabled":True}}))
    (config/"ming-os/scale-preference.json").write_text('{"percent":100}')
    with (out/"wm.log").open("w") as log:
        wm=subprocess.Popen([wm_path],stdout=log,stderr=subprocess.STDOUT)
    wait("WM",lambda:bool(prop(root,"_NET_SUPPORTING_WM_CHECK")))
    with (out/"launcher.log").open("w") as log:
        app=subprocess.Popen(["/usr/bin/ming-music"],stdout=log,stderr=subprocess.STDOUT)
    wait("window",lambda:app_window() is not None,25)
    win=app_window()
    activate(win)
    time.sleep(1)
    report["initial"]=snap(win)
    screen("initial")
    b=report["initial"]["client"]
    if mode=="baseline":
        # The documented application header has whitespace between search
        # and import at normal 1030px. This is a customer-area gesture.
        report["header_drag"]=drag(win,b["x"]+int(.77*b["w"]),b["y"]+28,-85,55)
        report["header_missing"]=report["header_drag"]["actual_delta"]==[0,0]
        # Separate real OS decoration drag, if the WM has one.
        if not report["initial"]["frame_parent_is_root"]:
            f=coords(win.query_tree().parent)
            report["native_drag"]=drag(win,f["x"]+85,f["y"]+13,-65,42)
        else: report["native_drag"]=None
        screen("after-drag")
        report["ok"]=report["header_missing"]
    else:
        # Candidate coordinates reserved for a non-interactive title strip.
        report["title_drag"]=drag(win,b["x"]+int(.30*b["w"]),b["y"]+14,-85,55)
        report["ok"]=abs(report["title_drag"]["actual_delta"][0])>=45 and abs(report["title_drag"]["actual_delta"][1])>=25
        screen("after-drag")
    save()
except Exception:
    report["error"]=traceback.format_exc()
    try: screen("failure")
    except Exception: pass
    save()
    raise
finally:
    # The fixture owns these process groups; ordinary application close first.
    if app and app.poll() is None:
        if app_window():
            subprocess.run(["xdotool","key","alt+F4"],timeout=3,check=False)
            try: app.wait(timeout=5)
            except subprocess.TimeoutExpired: app.terminate()
        else: app.terminate()
        try:app.wait(timeout=5)
        except subprocess.TimeoutExpired:app.kill();app.wait()
    if wm and wm.poll() is None:
        wm.terminate()
        try:wm.wait(timeout=5)
        except subprocess.TimeoutExpired:wm.kill();wm.wait()
    d.close()
sys.exit(0 if report["ok"] else 1)
