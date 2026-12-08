#!/usr/bin/env python3
"""Capture-only GStreamer timing in the fabricated installed QA guest."""
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


HERE=Path(__file__).resolve().parent
ARMS=(("FULL","OFF"),("FULL","ON"),("SMALL","ON"),("SMALL","OFF"),
      ("SMALL","OFF"),("SMALL","ON"),("FULL","ON"),("FULL","OFF"))


@dataclass(frozen=True)
class Slice:
    frames: int
    seconds: float

    def fps(self):
        if self.seconds <= 0 or self.frames <= 0:
            raise RuntimeError("no observed capture buffers")
        return self.frames / self.seconds


def graph(size, damage, small_w, small_h):
    if size not in {"FULL","SMALL"} or damage not in {"ON","OFF"}:
        raise ValueError("unexpected fixed arm")
    crop=""
    if size=="SMALL":
        if not (1 < small_w <= 640 and 1 < small_h <= 360):
            raise ValueError("invalid small dimensions")
        crop=f" startx=0 starty=0 endx={small_w-1} endy={small_h-1}"
    return ("ximagesrc show-pointer=true use-damage="+str(damage=="ON").lower()+crop+
            " ! video/x-raw,framerate=30/1 ! identity name=probe silent=true ! fakesink sync=false")


def load_base():
    spec=importlib.util.spec_from_file_location("ab_base",HERE/"run-installed-workload.py")
    mod=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=mod
    spec.loader.exec_module(mod)
    return mod


def run_trial(Gst, pipeline):
    p=Gst.parse_launch(pipeline)
    counter=p.get_by_name("probe")
    bus=p.get_bus()
    def buffers():
        msg=bus.pop_filtered(Gst.MessageType.ERROR|Gst.MessageType.EOS)
        if msg:
            raise RuntimeError("capture pipeline stopped")
        count=counter.get_property("stats").get_value("num-buffers")
        if not isinstance(count,int) or count < 0:
            raise RuntimeError("invalid capture buffer counter")
        return count
    try:
        if p.set_state(Gst.State.PLAYING)==Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("cannot start capture source")
        deadline=time.monotonic()+9
        while buffers()<2:
            if deadline<=time.monotonic():
                raise RuntimeError("no capture startup buffers")
            time.sleep(.1)
        time.sleep(.75)
        before=buffers()
        start=time.monotonic()
        time.sleep(4)
        after=buffers()
        sample=Slice(after-before,time.monotonic()-start)
        sample.fps()
        return sample
    finally:
        p.set_state(Gst.State.NULL)


def run(out):
    base=load_base()
    if (os.getuid()!=65534 or Path('/sys/fs/cgroup/memory.max').read_text().strip()!='4294967296'
            or sorted(p.name for p in Path('/sys/class/net').iterdir())!=['lo']):
        raise RuntimeError('expected isolated 4 GiB diagnostic container')
    build="cd5cd0e8a6009a0e24cd7d5378347fa87e540df9"
    if os.getuid()==0 or os.environ.get("XDG_SESSION_TYPE")!="x11" or os.environ.get("WAYLAND_DISPLAY"):
        raise RuntimeError("need the disposable installed X11 session")
    out.mkdir(mode=0o700)
    root=base.cmd("xrandr","--current")
    m=re.search(r"current\s+(\d+)\s+x\s+(\d+)",root)
    if not m:
        raise RuntimeError("could not read X11 display dimensions")
    width,height=map(int,m.groups())
    if width<640 or height<360:
        raise RuntimeError("root too small for controlled region")
    xd="UNKNOWN"
    if shutil.which("xdpyinfo"):
        xd="YES" if re.search(r"^\s*DAMAGE\s*$",base.cmd("xdpyinfo"),re.M) else "NO"
    import gi
    gi.require_version("Gst","1.0")
    from gi.repository import Gst
    Gst.init(None)
    ready=out/"visible-motion"
    animation=subprocess.Popen(
        ["xfce4-terminal","--disable-server","--fullscreen","--title=Ming QA Capture A B",
         "--execute",sys.executable,"-B",str(Path(__file__).resolve()),"--animation",str(ready)],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    rows=[]
    try:
        deadline=time.monotonic()+25
        while not ready.is_file():
            if animation.poll() is not None or time.monotonic()>deadline:
                raise RuntimeError("moving source not ready")
            time.sleep(.2)
        for size, damage in ARMS:
            if animation.poll() is not None:
                raise RuntimeError("moving source ended before measurements")
            try:
                sample=run_trial(Gst, graph(size,damage,640,360))
                rows.append({"size":size,"damage":damage,"frames":sample.frames,
                             "seconds":sample.seconds,"fps":sample.fps()})
            except (RuntimeError, TypeError, ValueError) as exc:
                rows.append({"size":size,"damage":damage,"error":str(exc)})
        (out/"receipt.json").write_text(json.dumps({"build":build,"root":[width,height],
             "xdamage":xd,"rows":rows,"scope":"X11 capture-only; no encoding, frame-fidelity, microphone or product performance"},indent=2)+"\n")
    finally:
        base.stop(animation)
    print(f"MING QA AB ROOT {width} X {height} DAMAGE {xd}",flush=True)
    for size in ("FULL","SMALL"):
        for damage in ("OFF","ON"):
            vals=[r["fps"] for r in rows if r["size"]==size and r["damage"]==damage and "fps" in r]
            value=" ".join(f"{fps:.2f}" for fps in vals)
            print(f"MING QA AB {size} {damage} {value if len(vals)==2 else 'INSUFFICIENT'}",flush=True)
    print("MING_QA_COMPONENT_CAPTURE_AB " + json.dumps({
        "rows": rows, "root": [width, height], "xdamage": xd,
        "scope": "Xvfb component capture only; not an installed VM",
    }, sort_keys=True), flush=True)
    if all("fps" in r for r in rows):
        print("MING QA CAPTURE AB OK",flush=True)
    else:
        raise RuntimeError("incomplete paired capture-only samples")

def animate(ready):
    try:
        for i in range(1200):
            cols = 4 + i % 16
            body = "".join(f"\x1b[{row};{cols}H\x1b[4{(i+row)%7+1}m"+" "*20+"\x1b[0m"
                           for row in range(4,12))
            print(f"\x1b[2J\x1b[H MING QA CAPTURE MOTION {i:04d}{body}",end="",flush=True)
            if i==2:
                ready.touch()
            time.sleep(.15)
    finally:
        print("\x1b[0m",end="",flush=True)



if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--animation":
        animate(Path(sys.argv[2]))
        sys.exit(0)
    try:
        if len(sys.argv)!=2:
            raise ValueError("expected result folder")
        run(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print(f"MING QA CAPTURE AB FAILED {type(exc).__name__}: {str(exc)[:130]}",flush=True)
        sys.exit(1)
