#!/usr/bin/env python3
"""Actual GTK4 product entrypoints in a disposable X11 Ming-WM session."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from PIL import Image
from Xlib import display, X
from Xlib.ext import xtest

assert os.environ.get("MING_DISPOSABLE_X11")=="1" and os.getuid()!=0
wm_file, output, scene, baseline_dir=sys.argv[1:]
out=Path(output);out.mkdir(parents=True,exist_ok=True)
home=Path.home()
assert str(home).startswith("/tmp/ming-csd-apps-")
scale=2 if scene=="large" else 1
config=Path(os.environ["XDG_CONFIG_HOME"])
(config/"ming").mkdir(parents=True);(config/"ming-os").mkdir();(config/"gtk-4.0").mkdir()
high=scene=="contrast"
(config/"ming/settings.json").write_text(json.dumps({
    "appearance":{"theme":"light","animations":False},
    "care":{"enabled":high,"contrast":"high"},"compositor":{"enabled":not high}}))
(config/"ming-os/scale-preference.json").write_text(json.dumps({"percent":200 if scale==2 else 100}))
(config/"gtk-4.0/settings.ini").write_text("[Settings]\ngtk-decoration-layout=:minimize,maximize,close\ngtk-theme-name="
                                        +("HighContrast" if high else "Adwaita")+"\n")
d=display.Display();root=d.screen().root;atom=d.intern_atom
sw,sh=d.screen().width_in_pixels,d.screen().height_in_pixels
results={"scene":scene,"accepted":False,"apps":{}}
def save(): (out/"report.json").write_text(json.dumps(results,ensure_ascii=False,indent=2)+"\n")
def prop(win,key):
    value=win.get_full_property(atom(key),X.AnyPropertyType)
    return list(value.value) if value else []
def wait(desc,fn,secs=8):
    deadline=time.monotonic()+secs
    while time.monotonic()<deadline:
        d.sync()
        value=fn()
        if value:return value
        if wm.poll() is not None:break
        time.sleep(.06)
    raise AssertionError(desc)
def capture(name):
    time.sleep(.16)
    data=root.get_image(0,0,sw,sh,X.ZPixmap,0xffffff)
    im=Image.frombytes("RGB",(sw,sh),data.data,"raw","BGRX")
    im.save(out/(name+".png"))
    return im
def top_bounds(win,csd):
    obj=win if csd else win.query_tree().parent
    g=obj.get_geometry()
    z=root.translate_coords(obj,0,0)
    return z.x,z.y,g.width,g.height
def pick(name,image,bounds,csd):
    x,y,w,h=bounds
    # Restrict the top-right controls, not the rest of the application.
    span=(144 if csd else 110)*scale
    x0=max(0,x+w-span);x1=min(sw,x+w)
    y0=max(0,y);y1=min(sh,y+(84 if csd else 34)*scale)
    choices={}
    for label,color in (("min",(129,83,9)),("max",(0,107,87)),("close",(157,48,61))):
        hits=[]
        for yy in range(y0,y1):
            for xx in range(x0,x1):
                pixel=image.getpixel((xx,yy))
                if all(abs(a-b)<=12 for a,b in zip(pixel,color)):
                    hits.append((xx,yy))
        # The neighboring in-app action can use the same mint ink. Separate
        # horizontal glyph clusters rather than average unrelated text.
        groups=[]
        for point in sorted(hits):
            if not groups or point[0]-groups[-1][-1][0]>8*scale:
                groups.append([])
            groups[-1].append(point)
        choices[label]=[]
        for group in groups:
            if len(group)<max(5,scale*scale*4):continue
            gx=[v[0] for v in group];gy=[v[1] for v in group]
            if max(gx)-min(gx)>19*scale or max(gy)-min(gy)>22*scale:continue
            choices[label].append({"count":len(group),"x":round(sum(gx)/len(group)),
                                  "y":round(sum(gy)/len(group))})
    triples=[]
    for low in choices["min"]:
        for mid in choices["max"]:
            for high in choices["close"]:
                dx=mid["x"]-low["x"];dy=high["x"]-mid["x"]
                if (22*scale<=dx<=65*scale and 22*scale<=dy<=65*scale
                        and abs(dx-dy)<=10*scale and
                        max(low["y"],mid["y"],high["y"])-min(low["y"],mid["y"],high["y"])<=12*scale):
                    triples.append((high["x"],-abs(dx-dy),low,mid,high))
    if triples:
        _,_,low,mid,high=max(triples,key=lambda p:p[:2])
        return {"min":low,"max":mid,"close":high}
    return {k:max(v,key=lambda p:p["x"]) for k,v in choices.items() if v}
def activate(win):
    subprocess.run(["xdotool","windowactivate","--sync",str(win.id)],check=True,timeout=4)
    wait("activate",lambda:prop(root,"_NET_ACTIVE_WINDOW")==[win.id])
def click(point):
    xtest.fake_input(d,X.MotionNotify,x=point["x"],y=point["y"])
    d.sync();time.sleep(.12)
    xtest.fake_input(d,X.ButtonPress,1);d.sync();time.sleep(.07)
    xtest.fake_input(d,X.ButtonRelease,1);d.sync();time.sleep(.16)
    xtest.fake_input(d,X.MotionNotify,x=4,y=4);d.sync()
def keys(*chord):
    subprocess.run(["xdotool","key","--clearmodifiers",*chord],check=True,timeout=4)
def state(win):return prop(win,"_NET_WM_STATE")
max_atoms={atom("_NET_WM_STATE_MAXIMIZED_VERT"),atom("_NET_WM_STATE_MAXIMIZED_HORZ")}
def client(pid):
    for xid in prop(root,"_NET_CLIENT_LIST"):
        try:
            win=d.create_resource_object("window",xid)
            if prop(win,"_NET_WM_PID")==[pid] and win.get_attributes().map_state==X.IsViewable:return win
        except Exception:pass
    return None
def inspect(name,command,expect_colors=True,exercise=False,csd=True):
    rec={"accepted":False};results["apps"][name]=rec;save()
    f=(out/(name+".log")).open("w")
    process=subprocess.Popen(command,stdout=f,stderr=subprocess.STDOUT)
    try:
        win=wait("client "+name,lambda:client(process.pid) if process.poll() is None else None,12)
        activate(win)
        time.sleep(.4)
        ext=prop(win,"_NET_FRAME_EXTENTS")
        assert bool(win.query_tree().parent.id==root.id)==csd,(name,"frame parent",ext)
        if csd:assert not any(ext),(name,ext)
        else:assert ext and ext[2]>0,(name,ext)
        bounds=top_bounds(win,csd)
        image=capture(name+"-initial")
        points=pick(name,image,bounds,csd)
        rec.update(frame_extents=ext,csd=csd,bounds=bounds,colors=points)
        save()
        if expect_colors:
            assert set(points)=={"min","max","close"},(name,"color pixels",points,bounds)
            dx=points["max"]["x"]-points["min"]["x"];dy=points["close"]["x"]-points["max"]["x"]
            assert 22*scale<=dx<=65*scale and 22*scale<=dy<=65*scale and abs(dx-dy)<=10*scale,(name,points)
        else:
            assert len(points)<3,(name,"unexpected forced three colors",points)
        if exercise:
            original=bounds
            click(points["max"])
            wait("maximize",lambda:max_atoms.issubset(state(win)))
            zoom_bounds=top_bounds(win,csd)
            zoom=pick(name,capture(name+"-maximized"),zoom_bounds,csd)
            assert "max" in zoom,(name,zoom)
            click(zoom["max"])
            wait("restore",lambda:not max_atoms.intersection(state(win)))
            wait("geometry restored",lambda:top_bounds(win,csd)[2:]==original[2:])
            restored=pick(name,capture(name+"-restored"),top_bounds(win,csd),csd)
            click(restored["min"])
            wait("minimize",lambda:prop(win,"WM_STATE") and prop(win,"WM_STATE")[0]==3)
            activate(win)
            wait("restored after minimize",lambda:prop(win,"WM_STATE")[0]==1)
            keys("alt+F10")
            wait("keyboard maximize",lambda:max_atoms.issubset(state(win)))
            keys("alt+F10")
            wait("keyboard restore",lambda:not max_atoms.intersection(state(win)))
            restored=pick(name,capture(name+"-keyboard-restore"),top_bounds(win,csd),csd)
            click(restored["close"])
            rec["mouse_maximize_restore_minimize_close"]=True
            rec["keyboard_maximize_restore"]=True
        else:
            keys("alt+F4")
            rec["keyboard_close"]=True
        wait("normal close "+name,lambda:process.poll() is not None)
        assert process.returncode==0,(name,process.returncode)
        rec["accepted"]=True;save()
        print(scene,name,"PASS",flush=True)
    finally:
        if process.poll() is None:
            process.terminate()
            try:process.wait(3)
            except subprocess.TimeoutExpired:process.kill();process.wait()
        f.close()

wm_log=(out/"wm.log").open("w")
wm=subprocess.Popen([wm_file],stdout=wm_log,stderr=subprocess.STDOUT)
try:
    wait("Ming WM ready",lambda:prop(root,"_NET_SUPPORTING_WM_CHECK"))
    python="/usr/bin/python3"
    def app(path,*args):return [python,"-B",f"/usr/local/lib/ming-os/{path}",*args]
    if scene=="normal":
        cases=[
            ("baseline-calculator",[python,"-B",baseline_dir+"/ming-calculator/main.py"],False,False,True),
            ("calculator",app("ming-calculator/main.py"),True,True,True),
            ("care",app("ming-care/main.py"),True,True,True),
            ("monitor",app("ming-care/main.py","--monitor"),True,False,True),
            ("backup",app("ming-backup/main.py"),True,False,True),
            ("reader",app("ming-reader/main.py"),True,False,True),
            ("recorder",app("ming-recorder/main.py"),True,False,True),
            ("tools",app("ming-tools/main.py","--page","notes"),True,False,True),
            ("share",app("ming-share/main.py"),True,False,True),
            ("media-assist",app("ming-media-assist/main.py"),True,False,True),
            ("compat",app("ming-compat/main.py"),True,False,True),
            ("terminal",["/usr/bin/ming-term"],True,False,True),
            # Standard Qt native frame remains under Ming-WM, not GTK CSS.
            ("qt-native",[python,"-B","tools/qa/windows27/client.py","qt"],True,False,False),
        ]
    elif scene=="large":
        cases=[("calculator-200",app("ming-calculator/main.py"),True,True,True)]
    elif scene=="contrast":
        cases=[
            ("calculator-high-contrast",app("ming-calculator/main.py"),False,False,True),
            ("care-high-contrast",app("ming-care/main.py"),False,False,True)]
    elif scene=="backup":
        cases=[("backup",app("ming-backup/main.py"),True,True,True)]
    elif scene=="legacy":
        # Candidate's real entrypoints with the frozen 27.0.1 helper staged.
        # Calculator must open normally with native gray; reader's compatible
        # initial Adw header may still use the old palette.
        cases=[
            ("calculator-old-helper",app("ming-calculator/main.py"),False,False,True),
            ("reader-old-helper",app("ming-reader/main.py"),True,False,True)]
    else:raise AssertionError(scene)
    failures=[]
    for case in cases:
        try:inspect(*case)
        except Exception as exc:
            failures.append(case[0]);results["apps"].setdefault(case[0],{})["failure"]=str(exc);save()
            print(scene,case[0],"FAILED",str(exc),flush=True)
    assert not failures,failures
    results["accepted"]=True;save()
finally:
    wm.terminate()
    try:wm.wait(3)
    except subprocess.TimeoutExpired:wm.kill();wm.wait()
    wm_log.close()
