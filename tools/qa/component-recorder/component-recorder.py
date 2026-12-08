#!/usr/bin/env python3
"""Real installed X11 recorder test against a fabricated animated desktop."""
import array
import faulthandler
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
    if (os.getuid()!=65534 or Path('/sys/fs/cgroup/memory.max').read_text().strip()!='4294967296'
            or sorted(p.name for p in Path('/sys/class/net').iterdir())!=['lo']):
        raise RuntimeError('expected isolated 4 GiB diagnostic container')
    build="cd5cd0e8a6009a0e24cd7d5378347fa87e540df9"
    if os.environ.get('XDG_SESSION_TYPE')!='x11' or os.environ.get('WAYLAND_DISPLAY'):
        raise RuntimeError('Recorder test requires a dedicated component X11 display, never XWayland')
    if not (INSTALLED/'lib/capture.py').is_file():
        raise RuntimeError('Installed recorder files missing')
    sys.path.insert(0,str(INSTALLED))
    print('MING QA REC STAGE IMPORT',flush=True)
    from gi.repository import GLib
    from lib.capture import Capture
    from gi.repository import Gst
    from lib.screenshot import capture_x11,copy_valid_png

    out.mkdir(mode=0o700)
    def pump_until(check,seconds):
        loop=GLib.MainContext.default()
        limit=time.monotonic()+seconds
        while time.monotonic()<limit:
            for _ in range(32):
                if not loop.pending():
                    break
                loop.iteration(False)
            if check():
                return True
            time.sleep(.02)
        return False
    sample_lib=load('qa_gst_throughput',HERE/'gst-throughput.py')
    samples=[]
    sample_errors=[]

    def observe_active(seconds):
        rows=[]
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            try:
                with recording.lock:
                    pipe=recording.pipeline
                if pipe is None or recording.state!='recording':
                    raise RuntimeError('not recording during sample')
                rows.append({**sample_lib.counters(pipe,Gst),'time':time.monotonic()})
            except (AttributeError,KeyError,OverflowError,RuntimeError,TypeError,ValueError) as exc:
                sample_errors.append(type(exc).__name__)
            pump_until(lambda:False,min(1,max(0,deadline-time.monotonic())))
        samples.append(rows)

    errors=[]
    recording=None
    module=None
    play=None
    animation=None
    try:
        print('MING QA REC STAGE WINDOW',flush=True)
        ready=out/'animation.ready'
        animation=subprocess.Popen([
            'xfce4-terminal','--disable-server','--fullscreen','--title=Ming QA Motion',
            '--execute',sys.executable,'-B',str(Path(__file__).resolve()),'--animation',str(ready),
        ],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if not pump_until(lambda: ready.is_file() or animation.poll() is not None,25) or not ready.is_file() or animation.poll() is not None:
            raise RuntimeError('Independent Xfce terminal fixture did not start')
        pump_until(lambda:False,2)
        print('MING QA REC STAGE PNG',flush=True)
        capture_x11(out/'raw.png','screen',lambda:False)
        copy_valid_png(out/'raw.png',out/'screen.png',lambda:False)
        print('MING QA RECORDER PNG OK',flush=True)
        print('MING QA REC STAGE AUDIO',flush=True)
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
        print('MING QA REC STAGE START',flush=True)
        recording.start()
        if not pump_until(lambda: recording.state in {'recording','error'},30) or recording.state!='recording':
            raise RuntimeError(f'Candidate recorder component did not start: {errors}')
        observe_active(7)
        recording.pause()
        if not pump_until(lambda: recording.state=='paused',8):
            raise RuntimeError('Recorder did not pause')
        pump_until(lambda:False,3)
        if recording.state!='paused':
            raise RuntimeError('Recorder did not remain paused')
        recording.pause()
        if not pump_until(lambda: recording.state=='recording',8):
            raise RuntimeError('Recorder did not resume')
        observe_active(7)
        recording.stop()
        if not pump_until(lambda: recording.state in {'finished','error'},35) or recording.state!='finished' or recording.warning:
            raise RuntimeError(f'Recording did not finish cleanly: {errors} {recording.warning}')
        print('MING QA REC STAGE PROBE',flush=True)
        evidence=load('probe_recording',HERE/'probe-recording.py')
        result=evidence.probe(out/'screen.mp4',min_seconds=9,max_seconds=22,audio=True,min_spread=10)
        result.update(source_commit=build,screenshot_sha256=hashlib.sha256((out/'screen.png').read_bytes()).hexdigest(),
                      scope='X11 screenshot, recorder pause/resume and virtual system audio; not physical or Wayland')
        rates=[sample_lib.active_segment(rows) for rows in samples]
        result.update(sampled_recording_segments=rates,sampling_errors=sample_errors)
        for i,sample in enumerate(rates,1):
            if sample is not None:
                print(f"MING QA PERF {i} {sample['source']} IN {sample['input_fps']:.1f} OUT {sample['after_decimator_fps']:.1f} QUEUE {sample['sampled_record_queue_peak']}",flush=True)
            else:
                print(f'MING QA PERF {i} UNAVAILABLE',flush=True)
        (out/'receipt.json').write_text(json.dumps(result,indent=2)+'\n')
        print("MING_QA_COMPONENT_RECORDER "+json.dumps(result,sort_keys=True),flush=True)
    finally:
        if recording:
            recording.stop()
            if recording.thread:
                recording.thread.join(timeout=12)
        baseline.stop(animation)
        baseline.stop(play)
        if module:
            baseline.cmd('pactl','unload-module',module,timeout=8)
    print('MING QA RECORDER PNG OK',flush=True)
    print(f"MING QA RECORDER OK FRAMES {result['frames']} SECONDS {result['seconds']:.1f}",flush=True)


def animate(ready):
    try:
        for i in range(480):
            rows=''.join(f'\x1b[{r};{1+i%40}H\x1b[4{(i+r)%7+1}m'+' '*34+'\x1b[0m' for r in range(5,16))
            print(f'\x1b[2J\x1b[H MING QA MOTION {i:04d}{rows}',end='',flush=True)
            if i==2:
                ready.touch()
            time.sleep(.15)
    finally:
        print('\x1b[0m',end='',flush=True)


if __name__=='__main__':
    faulthandler.enable()
    if len(sys.argv)==3 and sys.argv[1]=='--animation':
        animate(Path(sys.argv[2]))
        sys.exit(0)
    try:
        screen(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print(f'MING QA RECORDER ERROR {type(exc).__name__}: {" ".join(str(exc).split())[-290:]}',flush=True)
        sys.exit(1)
