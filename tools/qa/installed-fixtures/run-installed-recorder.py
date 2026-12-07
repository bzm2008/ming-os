#!/usr/bin/env python3
"""Real installed X11 recorder test against a fabricated animated desktop."""
import array
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import wave

HERE=Path(__file__).resolve().parent
INSTALLED=Path('/usr/local/lib/ming-os/ming-recorder')

def load(name, path):
    spec=importlib.util.spec_from_file_location(name,path)
    obj=importlib.util.module_from_spec(spec)
    sys.modules[name]=obj
    spec.loader.exec_module(obj)
    return obj

def tone(path):
    data=array.array('h',(int(6000*math.sin(2*math.pi*440*i/16000)) for i in range(16000)))
    if sys.byteorder!='little':
        data.byteswap()
    with wave.open(str(path),'wb') as out:
        out.setparams((1,2,16000,0,'NONE','not compressed'))
        out.writeframes(data.tobytes()*55)

def screen(out):
    baseline=load('installed_browser_office',HERE/'run-installed-workload.py')
    build=baseline.installed_build()
    if os.environ.get('XDG_SESSION_TYPE')!='x11' or os.environ.get('WAYLAND_DISPLAY'):
        raise RuntimeError('Recorder test requires installed X11, never XWayland')
    if not (INSTALLED/'lib/capture.py').is_file():
        raise RuntimeError('Installed recorder files missing')
    sys.path.insert(0,str(INSTALLED))
    import gi
    gi.require_version('Gtk','4.0')
    from gi.repository import GLib,Gtk
    from lib.capture import Capture
    from lib.screenshot import capture_x11,copy_valid_png

    out.mkdir(mode=0o700)
    app=Gtk.Application(application_id='os.ming.qa.Recorder')
    if not app.register(None):
        raise RuntimeError('Synthetic GTK window could not register')
    window=Gtk.ApplicationWindow(application=app,title='Ming QA Recorder Fixture')
    label=Gtk.Label()
    label.add_css_class('title-1')
    window.set_child(label)
    window.fullscreen()
    window.present()
    counter=0
    def tick():
        nonlocal counter
        counter+=1
        label.set_markup(f'<span size="xx-large">MING TEST MOTION {counter:05d}</span>')
        return GLib.SOURCE_CONTINUE
    tick_id=GLib.timeout_add(150,tick)

    def pump_until(check,seconds):
        loop=GLib.MainContext.default()
        limit=time.monotonic()+seconds
        while time.monotonic()<limit:
            while loop.pending():
                loop.iteration(False)
            if check():
                return True
            time.sleep(.02)
        return False
    errors=[]
    recording=None
    module=None
    play=None
    try:
        if not pump_until(lambda: counter>=8 and window.get_mapped(),20):
            raise RuntimeError('Synthetic GTK surface never mapped')
        capture_x11(out/'raw.png','screen',lambda:False)
        copy_valid_png(out/'raw.png',out/'screen.png',lambda:False)
        print('MING QA RECORDER PNG OK',flush=True)
        tone(out/'tone.wav')
        sink='ming_qa_recorder_sink'
        module=baseline.cmd('pactl','load-module','module-null-sink',f'sink_name={sink}')
        if not module.isdecimal():
            module=None
            raise RuntimeError('invalid virtual audio module receipt')
        play=subprocess.Popen(['paplay',f'--device={sink}',str(out/'tone.wav')],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        recording=Capture(out/'screen.mp4',errors.append,audio='system',
                          audio_device=sink+'.monitor',allow_x11_fallback=True,quality='light')
        recording.start()
        if not pump_until(lambda: recording.state in {'recording','error'},30) or recording.state!='recording':
            raise RuntimeError(f'Installed recorder did not start: {errors}')
        pump_until(lambda: False,7)
        recording.pause()
        if not pump_until(lambda: recording.state=='paused',8):
            raise RuntimeError('Recorder did not pause')
        pump_until(lambda:False,3)
        if recording.state!='paused':
            raise RuntimeError('Recorder did not remain paused')
        recording.pause()
        if not pump_until(lambda: recording.state=='recording',8):
            raise RuntimeError('Recorder did not resume')
        pump_until(lambda:False,7)
        recording.stop()
        if not pump_until(lambda: recording.state in {'finished','error'},35) or recording.state!='finished' or recording.warning:
            raise RuntimeError(f'Recording did not finish cleanly: {errors} {recording.warning}')
        evidence=load('probe_recording',HERE/'probe-recording.py')
        result=evidence.probe(out/'screen.mp4',min_seconds=9,max_seconds=22,audio=True,min_spread=10)
        result.update(build_id=build,screenshot_sha256=hashlib.sha256((out/'screen.png').read_bytes()).hexdigest(),
                      scope='X11 screenshot, recorder pause/resume and virtual system audio; not physical or Wayland')
        (out/'receipt.json').write_text(json.dumps(result,indent=2)+'\n')
        print(f"MING QA RECORDER OK FRAMES {result['frames']} SECONDS {result['seconds']:.1f}",flush=True)
    finally:
        if recording:
            recording.stop()
            if recording.thread:
                recording.thread.join(timeout=12)
        baseline.stop(play)
        if module:
            baseline.cmd('pactl','unload-module',module,timeout=8)
        GLib.source_remove(tick_id)
        window.close()

if __name__=='__main__':
    try:
        screen(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print(f'MING QA RECORDER ERROR {type(exc).__name__}: {" ".join(str(exc).split())[-290:]}',flush=True)
        sys.exit(1)
