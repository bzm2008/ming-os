"""Exercise the actual sound settings widgets and the notifications service.

The only recorder inputs are two single-purpose FIFO sinks in this disposable
container. No source device, microphone, physical adapter or session is used.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import socket
import stat
import subprocess
import sys
import threading
import time
import wave

import numpy as np

assert (__debug__ and sys.flags.isolated and os.getuid() != 0 and Path('/.dockerenv').exists()
        and not Path('/dev/snd').exists() and socket.if_nameindex() == [(1, 'lo')]
        and os.environ['PULSE_SERVER'] == 'unix:/tmp/runtime/pulse/native')
sys.path.insert(0, '/source/desktop/shell')
from ming_shell import sounds27, levels27, notifications

ui = runpy.run_path('/source/assets/ming-settings.py',run_name='ming_audio_settings')
Gtk, GLib, Adw = (ui[k] for k in ('Gtk','GLib','Adw'))
Adw.init()
ROOT = Path('/proof')
RATE = 32000
SINKS = ('ming_a', 'ming_b')
prefs = ui['native_config']('settings.json')
report = dict(passed=False, virtual=True, physical=False, captures=[], rate=RATE,
              sources={event:hashlib.sha256((sounds27.ASSETS/(event+'.wav')).read_bytes()).hexdigest()
                       for event in sounds27.EVENTS})


def stage(label):
    print(label, flush=True)
    report['stage'] = label
    (ROOT/'report.json').write_text(json.dumps(report, indent=2))


def pump(duration, ready=None):
    end = time.monotonic()+duration
    context = GLib.MainContext.default()
    while time.monotonic() < end:
        for _ in range(25):
            if not context.pending():
                break
            context.iteration(False)
        if ready and ready():
            return
        time.sleep(.005)
    if ready and not ready():
        raise RuntimeError('widget did not settle')


def ctl(*args):
    return subprocess.check_output(['pactl',*args], timeout=3, universal_newlines=True).strip()


def record(name):
    fifo = Path('/tmp/out_'+name[-1])
    assert stat.S_ISFIFO(fifo.lstat().st_mode)
    data = bytearray()
    fd = os.open(fifo,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)

    # A runner's default FIFO can hold more than a second of queued zeros.
    # Bound only the private capture pipe, not application latency/volume.
    fcntl.fcntl(fd,fcntl.F_SETPIPE_SZ,8192)
    assert fcntl.fcntl(fd,fcntl.F_GETPIPE_SZ)==8192
    def reader():
        while True:
            try:
                chunk = os.read(fd, RATE*2//100)
                data.extend(chunk)
                if not chunk:
                    time.sleep(.010)
                else:
                    time.sleep(len(chunk)/(2*RATE))
            except BlockingIOError:
                time.sleep(.004)

    threading.Thread(target=reader,daemon=True).start()
    return data


def samples(path):
    with wave.open(str(path),'rb') as f:
        assert (f.getframerate(),f.getnchannels(),f.getsampwidth()) == (RATE,1,2)
        return np.frombuffer(f.readframes(f.getnframes()), dtype='<i2').astype(float)


def compare(wanted, captured):
    reference = samples(sounds27.ASSETS/(wanted+'.wav'))
    # Align to the strongest direct correlation, then include all captured
    # energy: a second unwanted cue will also fail the single-event test.
    if len(captured)<len(reference):
        return 0,0
    n = 1 << (len(reference)+len(captured)-1).bit_length()
    score = np.fft.irfft(np.fft.rfft(reference[::-1],n)*np.fft.rfft(captured,n),n)
    dot = float(np.max(score[len(reference)-1:len(captured)]))
    rr = float(reference@reference)
    return round(dot/max(1,(rr*float(captured@captured))**.5),4),round(dot/rr,4)


def once(event, expected='played'):
    proc = subprocess.run([sys.executable,'-IB',sounds27.__file__,event],timeout=7,
                          check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    data = json.loads(proc.stdout)
    assert data['status']==expected, data
    return data


def measure(label, trigger, event=None, lane='ming_a', settle=.55):
    stage(label)
    start = {s:len(buf) for s,buf in taps.items()}
    before = levels27.read_control('volume')
    assert before['sink']==lane and before['ok'], before
    trigger()
    pump(settle)
    pump(5,lambda:sounds27._DISPATCHER.worker is None)
    pump(.72)
    after = levels27.read_control('volume')
    assert after['target']==before['target']
    results = {}
    for s,buf in taps.items():
        raw = bytes(buf[start[s]:])
        track = np.frombuffer(raw,dtype='<i2').astype(float)
        assert len(track)>RATE//5, (label,s,len(track))
        path = ROOT/(label+'-'+s+'.wav')
        with wave.open(str(path),'wb') as f:
            f.setparams((1,2,RATE,0,'NONE','not compressed'))
            f.writeframes(raw)
        corr,gain = compare(event,track) if event else (None,None)
        results[s] = dict(peak=int(np.max(np.abs(track))),frames=len(track),match=corr,gain=gain)
    report['captures'].append(dict(label=label, expected=event,route=lane,outputs=results,
                                   volume=after['level'],muted=after['muted']))
    stage('recorded '+label)
    for s,row in results.items():
        if not event or s!=lane:
            assert row['peak']<=1,row
        else:
            assert row['match']>.96 and row['peak']>30,row
    return results[lane]['gain']


def elements(w):
    yield w
    child = w.get_first_child()
    while child:
        yield from elements(child)
        child = child.get_next_sibling()


def sound_page():
    # Instantiate only the actual settings page, not unrelated system panes.
    # Keep its real switches, preference writer, slider, button and callbacks.
    class Page:
        native_shell=True
        def toast(self,*args):
            raise RuntimeError(str(args))

    for key in ('page_scroller','button_row','backend_switch_row','backend_set_async',
                'backend_get_async','build_levels'):
        setattr(Page, key, getattr(ui['MingSettings'],key))
    page=Page()
    win=Gtk.Window(default_width=800,default_height=740)
    win.set_child(page.build_levels())
    win.present()
    pump(.5)
    widgets=list(elements(win))
    slider=page.level_controls.controls[0]
    switch,=[w for w in widgets if isinstance(w,Adw.SwitchRow) and w.get_title()=='系统音效']
    button,=[w for w in widgets if isinstance(w,Gtk.Button) and w.get_label()=='试听']
    row,=[w for w in widgets if isinstance(w,Adw.ActionRow) and w.get_title()=='试听提示音']
    pump(5,lambda:bool(slider.target) and switch.get_sensitive())
    return page,win,slider,switch,button,row


def press(fragment):
    button.emit('clicked')
    pump(4,button.get_sensitive)
    assert fragment in row.get_subtitle(),row.get_subtitle()


def toggle(value):
    switch.set_active(value)
    pump(3,switch.get_sensitive)
    assert json.loads(prefs.read_bytes())['audio']['system_sounds'] is value


def bubble(label, urgency=1, quiet=False):
    hints={'urgency':urgency}
    if quiet:
        hints['suppress-sound']=True
    assert daemon.notify('Ming QA '+label,0,'',label,'',[],hints,1600)>0


def burst():
    for i in range(99,64,-1):
        slider.scale.set_value(i)
        pump(.008)
    pump(3,lambda:slider.value.get_text()=='65%' and not slider.busy and not slider.pending)


stage('bind isolated outputs')
assert set(x['name'] for x in json.loads(ctl('-f','json','list','sinks')))==set(SINKS)
taps={name:record(name) for name in SINKS}
for s in SINKS:
    ctl('set-sink-volume',s,'100%')
    ctl('set-sink-mute',s,'0')
# FIFO sinks can pause clocking when idle. Run an independent, all-zero
# baseline stream into each output so a missing reader never passes as silence.
def start_clocks():
    sizes={name:len(stream) for name,stream in taps.items()}
    with open('/dev/zero','rb') as zeros:
        streams = [subprocess.Popen(['pacat','--playback','--device='+s,'--raw','--channels=1',
                                     '--format=s16le','--rate=32000','--latency-msec=24'],
                                    stdin=zeros) for s in SINKS]
    pump(3,lambda:all(len(taps[s])-sizes[s]>RATE//2 for s in SINKS))
    return streams


def stop_clocks(streams):
    for clock in streams:
        assert clock.poll() is None
        clock.terminate()
        clock.wait(timeout=3)


clocks=start_clocks()
measure('login',lambda:once('login'),'login')
measure('once',lambda:once('login','already-played'))
daemon=notifications.NotificationDaemon()
measure('normal',lambda:bubble('notice'),'notify')
measure('error',lambda:bubble('alert',2),'warning')
measure('quiet',lambda:bubble('silent',1,True))
stage('settings GTK')
page,window,slider,switch,button,row=sound_page()
loud=measure('test-full',lambda:press('已播放'),'test')
measure('burst',burst,'volume')
assert levels27.read_control('volume')['level']==65
low=measure('test-65',lambda:press('已播放'),'test')
assert .14 < low/loud < .8,(loud,low)
ctl('set-sink-mute','ming_a','1')
measure('mute',lambda:press('静音'))
ctl('set-sink-mute','ming_a','0')
ctl('set-sink-volume','ming_a','0%')
measure('zero',lambda:press('静音'))
ctl('set-sink-volume','ming_a','100%')
# Pulse can move active streams on default change. Restart only the two
# zero-stream fixtures to avoid migrating either recorder's reference.
stop_clocks(clocks)
ctl('set-default-sink','ming_b')
clocks=start_clocks()
assert all(int(next(iter(s['volume'].values()))['value'])==65536 and not s['mute']
           for s in json.loads(ctl('-f','json','list','sinks')))
measure('switch',lambda:press('已播放'),'test','ming_b')
toggle(False)
measure('disabled',lambda:press('已关闭'),lane='ming_b')
toggle(True)
data=json.loads(prefs.read_bytes())
data['notifications']={'dnd':True}
prefs.write_text(json.dumps(data))
measure('dnd',lambda:press('勿扰'),lane='ming_b')
measure('dnd-alert',lambda:once('warning','dnd'),lane='ming_b')
data['notifications']={'dnd':False}
prefs.write_text(json.dumps(data))
measure('restored',lambda:press('已播放'),'test','ming_b')
window.close()
stage('no output')
stop_clocks(clocks)
# Module JSON uses different key names across Pulse versions. The
# first two columns in the short module list are the index and name.
pipes=[line.split()[:2] for line in ctl('list','short','modules').splitlines()
       if line.split()[1:2]==['module-pipe-sink']]
assert len(pipes)==2 and all(row[0].isdigit() for row in pipes)
for idx,_ in pipes:
    ctl('unload-module',idx)
assert not json.loads(ctl('-f','json','list','sinks'))
t0=time.monotonic()
once('test','no-output')
report['absent_ms']=round(1000*(time.monotonic()-t0),1)
assert report['absent_ms'] < 1900
report['passed']=True
stage('complete')
