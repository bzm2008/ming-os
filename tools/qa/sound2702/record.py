"""Exercise the actual sound settings widgets and the notifications service.

The only recorder inputs are two single-purpose FIFO sinks in this disposable
container. No source device, microphone, physical adapter or session is used.
"""
import fcntl
import importlib.util
import types
from unittest.mock import Mock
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
from ming_shell import sounds27, levels27, notifications, sound_events27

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
# New event switches operate through the ACTUAL Settings widgets.
optional_titles = {
    'screenshot': '截图完成',
    'storage-ready': '外置存储就绪',
    'storage-ejected': '安全弹出',
    'task-complete': '软件任务完成',
}
option_switches = {
    event: next(w for w in elements(window) if isinstance(w,Adw.SwitchRow) and w.get_title()==title)
    for event,title in optional_titles.items()
}
for event, switch_widget in option_switches.items():
    pump(4,switch_widget.get_sensitive)
    assert not switch_widget.get_active()
    measure('default-off-'+event,lambda event=event:once(event,'event-disabled'),lane='ming_b')
for event,switch_widget in option_switches.items():
    switch_widget.set_active(True)
    pump(3,switch_widget.get_sensitive)
    assert json.loads(prefs.read_bytes())['audio'][sounds27.OPTIONAL_EVENTS[event]] is True
for event in option_switches:
    measure('opt-in-'+event,lambda event=event:once(event),event,lane='ming_b')

# Check real PCM behind same-session duplicate login and cross-process lock.
# This is not a physical-machine suspend/resume test; the same synthetic
# graphical session ID is deliberately retained for restart/lock/resume model.
measure('same-session-relogin',lambda:once('login','already-played'),lane='ming_b')
def overlap_with_long_login():
    original=os.environ['XDG_SESSION_ID']
    os.environ['XDG_SESSION_ID']='private-ming-audio-overlap'
    try:
        assert sounds27.play_async('login')
        def locked():
            path=Path(os.environ['XDG_RUNTIME_DIR'])/'ming-sounds/play.lock'
            try:
                fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
            except FileNotFoundError:
                return False
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                fcntl.flock(fd,fcntl.LOCK_UN)
                return False
            except BlockingIOError:
                return True
            finally:
                os.close(fd)
        pump(2,locked)
        engine=sounds27.SoundEngine()
        assert engine.play('notify')['status']=='busy'
        assert engine.play('task-complete')['status']=='busy'
        assert engine.play('volume')['status']=='busy'
    finally:
        os.environ['XDG_SESSION_ID']=original
measure('overlap-login-only',overlap_with_long_login,'login',lane='ming_b')
data=json.loads(prefs.read_bytes())
data['notifications']={'dnd':True}
prefs.write_text(json.dumps(data))
measure('optional-dnd',lambda:once('task-complete','dnd'),lane='ming_b')
data['notifications']={'dnd':False}
prefs.write_text(json.dumps(data))
ctl('set-sink-mute','ming_b','1')
measure('optional-muted',lambda:once('screenshot','muted'),lane='ming_b')
ctl('set-sink-mute','ming_b','0')

# Real Recorder GTK UI, actual per-app consent once, isolated X11 fallback,
# real PNG saved through validated OutputFile. Only synthetic Xvfb pixels.
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
sys.path.insert(0,'/source/assets')
sys.path.insert(0,'/source/apps/ming-recorder')
recmod=load('ming_recorder_qa','/source/apps/ming-recorder/main.py')
recmod.SCREENSHOT_DIR=Path('/tmp/fixture/qa-screenshots')
rec=recmod.Recorder()
assert rec.register(None)
rec.activate()
rec.screenshot_mode.set_active(True)
rec.screenshot_scope.set_selected(0)
pump(.2)

def consent(code=2):
    rec.x11_fallback.set_active(True)
    rec.start_button.emit('clicked')
    pump(3,lambda:rec.privacy_pending)
    dialogs=[w for w in Gtk.Window.get_toplevels()
             if isinstance(w,Gtk.MessageDialog) and w.get_transient_for() == rec.window]
    assert len(dialogs)==1
    dialogs[0].response(code)

def screenshot_actual():
    consent()
    pump(6,lambda:rec.screenshot_cancel is None and not rec.privacy_pending and rec.last_result is not None)
    assert rec.last_result.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    report['screenshot_png_bytes']=rec.last_result.stat().st_size

measure('recorder-real-png-save',screenshot_actual,'screenshot',lane='ming_b')
old=rec.last_result
measure('recorder-duplicate-callback',lambda:rec.screenshot_finished(old),lane='ming_b')
def consent_cancel():
    consent(Gtk.ResponseType.DELETE_EVENT)
    pump(3,lambda:not rec.privacy_pending)
measure('recorder-consent-cancel',consent_cancel,lane='ming_b')

def capture_cancel():
    rec.screenshot_scope.set_selected(1)
    consent()
    pump(2,lambda:rec.screenshot_cancel is not None)
    rec.stop_capture()
    pump(6,lambda:rec.screenshot_cancel is None and not rec.privacy_pending)
    assert rec.last_result is None
measure('recorder-capture-cancel',capture_cancel,lane='ming_b')
rec.screenshot_scope.set_selected(0)

def no_file():
    # Product has no clipboard-only screenshot flow in this frozen revision:
    # exercise the no-published-file completion and an unrelated clipboard action.
    provider=recmod.Gdk.ContentProvider.new_for_bytes("image/png",GLib.Bytes.new(old.read_bytes()))
    assert rec.window.get_clipboard().set_content(provider)
    rec.screenshot_cancel=threading.Event()
    rec.screenshot_finished(None)
measure('recorder-no-file-clipboard-control',no_file,lane='ming_b')

def screenshot_failed():
    recmod.SCREENSHOT_DIR=Path('/source/apps/ming-recorder') # read-only bind
    consent()
    pump(6,lambda:rec.screenshot_cancel is None and not rec.privacy_pending)
    assert rec.last_result is None
measure('recorder-write-failure',screenshot_failed,lane='ming_b')
rec.window.destroy()

# Storage and eject: physical block devices are intentionally NOT attached
# to this container. Exercise genuine shell monitor/Files completion methods
# against deterministic Gio/sysfs/mountinfo fixtures; no permission or real disk.
import unittest
fixture_mod=load('sound_mount_fixtures','/source/desktop/shell/tests/test_sound_events27.py')
fixture=fixture_mod.FeedbackTests()
fixture.setUp()
drive,node,parts=fixture.disk('sdx',0)
mount,rootrow=parts[0]
monitor=fixture_mod.Monitor([])
rows=[]
factory=Mock(side_effect=lambda:sound_events27.ExternalStorageCues(
    monitor,GLib.timeout_add,GLib.source_remove,sys_block=fixture.sys,read_mounts=lambda:rows))
controller=sound_events27.StorageCueController(factory)
controller.configure({})
factory.assert_not_called()
controller.configure(json.loads(prefs.read_bytes()))
factory.assert_called_once_with()
watch=controller.watch
assert watch is not None

def attach(items,signal='mount-added'):
    monitor.mounts[:]=[m for m,r in items]
    rows[:]=[r for m,r in items]
    monitor.signals[signal](monitor,None)
measure('storage-physical-drive-first-ready',lambda:attach(parts[:1]),'storage-ready',lane='ming_b')
measure('storage-second-partition-dedup',lambda:attach(parts),lane='ming_b')
measure('storage-raw-unplug-no-eject',lambda:attach([], 'mount-removed'),lane='ming_b')
controller.configure({'audio': {'sound_storage_ready': False}})
assert controller.watch is None and not monitor.signals

filesmod=load('ming_files_qa','/source/assets/ming-files.py')
assert filesmod.GTK_AVAILABLE
for vol in drive.volumes:
    vol.get_mount.return_value=None
files=types.SimpleNamespace(_watchers_stopped=False,volume_monitor=monitor,
    model=types.SimpleNamespace(home_uri='file:///tmp/fixture'),navigate=Mock(),toast=Mock())
files._confirm_ejected=lambda proof:filesmod.MingFiles._confirm_ejected(files,proof)
def eject(mode):
    proof=sound_events27.capture_eject(mount,fixture.sys)
    assert proof is not None
    # Real proof object asks both mount sources; this container uses synthetic
    # mount rows because no physical disks may be accessed.
    original=proof.confirmed
    proof.confirmed=lambda mon:original(mon,read_mounts=lambda: [parts[1][1]] if mode=='still-mounted' else [])
    def finish(_):
        if mode in ('busy','cancel'):
            code=filesmod.Gio.IOErrorEnum.BUSY if mode=='busy' else filesmod.Gio.IOErrorEnum.CANCELLED
            raise filesmod.GLib.Error.new_literal(filesmod.Gio.io_error_quark(),mode,code)
        return mode!='false'
    method='unmount_with_operation_finish' if mode=='unmount' else 'eject_with_operation_finish'
    source=types.SimpleNamespace(**{method:finish})
    filesmod.MingFiles._finish_mount_action(files,source,None,method,proof)
for mode in ('busy','cancel','false','unmount','still-mounted'):
    measure('eject-negative-'+mode,lambda mode=mode:eject(mode),lane='ming_b')
measure('eject-ack-complete-no-mounts',lambda:eject('success'),'storage-ejected',lane='ming_b')
fixture.doCleanups()

# Actual Store controller's UI job termination hook. Package transactions are
# not allowed here; use simulated exact results, no dpkg/real application.
store=load('ming_store_qa','/source/assets/ming-store.py')
def finish_job(mode):
    item={"source_id":"vendor-official","app_id":"fixture","package_name":"fixture"}
    job={"item":item,"key":"fixture","action":"install","notify":None,
         "state":"active","sound_started_at":time.monotonic()-(0 if mode=='short' else 8)}
    result={"ok":True,"state":"succeeded","provider":"vendor-official","app_id":"fixture",
            "action":"install","installed_state":{"installed":True,"version":"1.0"}}
    if mode=='failed':result.update(ok=False,state='failed')
    if mode=='cancelled':result.update(ok=False,state='authorization_cancelled')
    if mode=='downloaded':result.update(state='downloading')
    if mode=='warning':result.update(state='refresh_warning')
    jobs=store.StoreJobs(None,None,Mock(),completed_sound=store._optional_feedback)
    jobs.jobs.append(job);jobs.active=job
    jobs._advance=Mock()
    jobs._finish(job,result)
    jobs._finish(job,result) # duplicate terminal callback must not play twice
for mode in ('failed','cancelled','downloaded','warning','short'):
    measure('store-negative-'+mode,lambda mode=mode:finish_job(mode),lane='ming_b')
measure('store-confirmed-long-completion',lambda:finish_job('success'),'task-complete',lane='ming_b')
report['storage_evidence']='Synthetic Gio/sysfs/kernel mountinfo only; no physical device attached'
report['login_evidence']='Same session ID: duplicate call silent; no physical lock/suspend'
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
