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
assert mode in ("baseline", "contrast", "minimal")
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
    ids=prop(root,"_NET_CLIENT_LIST")
    if mode=="minimal":
        ids=[item.id for item in root.query_tree().children]
    for xid in ids:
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

def keys(*chords):
    for chord in chords:
        subprocess.run(["xdotool","key","--delay","40",chord],timeout=3,check=True)
        time.sleep(.06)

def move_controls(win,index):
    state=snap(win)
    assert not state["frame_parent_is_root"],state
    f=state["frame"]
    h=state["frame_extents"][2]
    click(f["x"]+f["w"]-4-(2*index-1)*min(h,40)//2,f["y"]+h//2)

def normal_checks(win):
    # Keep all window-system buttons native. Maximize, restore, and drag
    # from the maximized native bar, rather than the application header.
    f=snap(win)
    axes={atom("_NET_WM_STATE_MAXIMIZED_VERT"),atom("_NET_WM_STATE_MAXIMIZED_HORZ")}
    move_controls(win,2)
    wait("native maximize",lambda:axes <= set(prop(win,"_NET_WM_STATE")))
    report["maximized"]=snap(win)
    screen("maximized")
    move_controls(win,2)
    wait("native restore",lambda:not axes.intersection(prop(win,"_NET_WM_STATE")))
    assert coords(win)==f["client"],(coords(win),f)
    report["restored"]=snap(win)
    move_controls(win,2)
    wait("maximize again",lambda:axes <= set(prop(win,"_NET_WM_STATE")))
    m=snap(win)
    report["maximized_drag"]=drag(win,m["frame"]["x"]+m["frame"]["w"]//3,
        m["frame"]["y"]+m["frame_extents"][2]//2,80,110)
    restored=report["maximized_drag"]["after"]["client"]
    report["maximized_drag_restored"]=(not axes.intersection(prop(win,"_NET_WM_STATE")) and
        restored["w"]==f["client"]["w"] and restored["h"]==f["client"]["h"])
    screen("maximized-drag-result")
    # If a maximized native drag is ever broken, record the symptom rather
    # than misattribute it to the client. Restore via native system button.
    if axes.intersection(prop(win,"_NET_WM_STATE")):
        move_controls(win,2)
        wait("restore after maximized drag",lambda:not axes.intersection(prop(win,"_NET_WM_STATE")))
    a=coords(win)
    keys("alt+F7","Left","Down","Return")
    q=coords(win)
    report["keyboard_move"]={"before":a,"after":q,
        "actual_delta":[q["x"]-a["x"],q["y"]-a["y"]]}
    assert (q["x"],q["y"])!=(a["x"],a["y"]),report["keyboard_move"]
    a=coords(win)
    keys("alt+F8","Right")
    wait("native keyboard resize",lambda:coords(win)["w"]==a["w"]+10)
    keys("Escape")
    wait("resize canceled",lambda:coords(win)==a)
    report["keyboard_resize_cancel"]=True
    # No new UI behavior. Verify the original search and import menu by
    # actual pointer/keyboard events at their existing normal-scale positions.
    # The rendering font preferences remain unchanged; contrast is WM-only.
    b=coords(win)
    click(b["x"]+300,b["y"]+28)
    subprocess.run(["xdotool","type","--delay","25","MINGQA-DIAGNOSTIC"],timeout=4,check=True)
    time.sleep(.20)
    assert coords(win)==b
    screen("search-typed")
    keys("ctrl+a","BackSpace")
    click(b["x"]+b["w"]-47,b["y"]+28)
    time.sleep(.25)
    assert coords(win)==b
    screen("import-menu")
    keys("Escape")
    report["negative_clicks_unchanged_geometry"]=True
    move_controls(win,1)
    app.wait(timeout=5)
    assert app.returncode==0
    report["native_close_exit"]=True

def activate(win):
    ev=protocol.event.ClientMessage(window=win,client_type=atom("_NET_ACTIVE_WINDOW"),
        data=(32,[2,0,0,0,0]))
    root.send_event(ev,event_mask=X.SubstructureRedirectMask|X.SubstructureNotifyMask)
    d.flush(); wait("focus",lambda:prop(root,"_NET_ACTIVE_WINDOW")==[win.id])

try:
    config=Path(os.environ["XDG_CONFIG_HOME"])
    (config/"ming").mkdir(parents=True)
    (config/"ming-os").mkdir()
    high=mode=="contrast"
    (config/"ming/settings.json").write_text(json.dumps({
        "appearance":{"theme":"dark" if high else "light","animations":False},
        "care":{"enabled":high,"contrast":"high"},
        "compositor":{"enabled":not high}}))
    (config/"ming-os/scale-preference.json").write_text(json.dumps({"percent":200 if high else 100}))
    if high: os.environ["MING_LOW_RESOURCE"]="1"
    with (out/"wm.log").open("w") as log:
        wm=subprocess.Popen([wm_path]+(["--minimal"] if mode=="minimal" else []),stdout=log,stderr=subprocess.STDOUT)
    wait("WM",lambda:bool(prop(root,"_NET_SUPPORTING_WM_CHECK")))
    with (out/"launcher.log").open("w") as log:
        app=subprocess.Popen(["/usr/bin/ming-music"],stdout=log,stderr=subprocess.STDOUT)
    wait("window",lambda:app_window() is not None,25)
    win=app_window()
    if mode!="minimal": activate(win)
    time.sleep(1)
    report["initial"]=snap(win)
    screen("initial")
    if mode=="contrast":
        # No false positive on scaling: the product reads
        # $HOME/.config/ming-os/scale-preference.json at WM startup.
        assert report["initial"]["frame_extents"][2]==54,report["initial"]
    b=report["initial"]["client"]
    # Existing customer-area top-row gesture (not an OS title strip).
    report["header_drag"]=drag(win,b["x"]+int(.77*b["w"]),b["y"]+28,-85,55)
    report["header_missing"]=report["header_drag"]["actual_delta"]==[0,0]
    if mode=="minimal":
        # D1 is intentionally frameless/limited: no user-side mutation or
        # inference this is the reported user's real session.
        report["known_degraded_signature"]=(report["initial"]["frame_parent_is_root"]
            and report["initial"]["frame_extents"] in ([],[0,0,0,0]))
        report["native_drag"]=None
        screen("after-drag")
        report["ok"]=report["header_missing"] and report["known_degraded_signature"]
    else:
        assert not report["initial"]["frame_parent_is_root"],report["initial"]
        f=coords(win.query_tree().parent)
        report["native_drag"]=drag(win,f["x"]+85,f["y"]+report["initial"]["frame_extents"][2]//2,-65,42)
        screen("after-drag")
        assert report["native_drag"]["actual_delta"]==[-65,42],report["native_drag"]
        save()
        normal_checks(win)
        report["ok"]=report["header_missing"]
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
