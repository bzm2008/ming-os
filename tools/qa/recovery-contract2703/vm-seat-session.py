"""Actual local LightDM session: click GTK widgets, authenticate real Polkit dialog."""
import os, json, subprocess as s, time, runpy, traceback
from pathlib import Path
import gi
gi.require_version('Gtk','4.0')
from gi.repository import Gtk, GLib
result=Path('/run/ming-recovery-seat/result')
app=None; count=0; seat_ok=False; seen_titles=set()
password='Synthetic local old password'
def q(*args):
    return s.check_output(args,timeout=5).decode().strip()
def widgets():
    def descend(w):
        yield w
        ch=w.get_first_child()
        while ch:
            yield from descend(ch);ch=ch.get_next_sibling()
    return list(descend(app.box))
def button(label):
    buttons=[w for w in widgets() if isinstance(w,Gtk.Button) and w.get_label()==label]
    if len(buttons)==1:buttons[0].emit('clicked');return True
    return False
def spin():
    c=GLib.MainContext.default()
    while c.pending():c.iteration(False)
def auth():
    global count
    # Use the genuine graphical authentication window; not pkexec environment
    # spoofing, not a permissive Polkit rule, nor a test PAM bypass.
    ids=s.run(['xdotool','search','--onlyvisible','--name','.*'],capture_output=True,text=True).stdout.split()
    matches=[]
    for w in ids:
        title=s.run(['xdotool','getwindowname',w],capture_output=True,text=True).stdout.strip()
        if title:seen_titles.add(title)
        if any(v in title.lower() for v in ('authenticat','policykit','policy kit','授权','验证')):matches.append(w)
    if not matches:return
    w=matches[-1]
    s.run(['xdotool','windowactivate','--sync',w],check=True,timeout=4)
    s.run(['xdotool','type','--clearmodifiers',password],check=True,timeout=4)
    s.run(['xdotool','key','Return'],check=True,timeout=4)
    count+=1;time.sleep(.6)
def walk(predicate,timeout=30):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        spin()
        if predicate():return
        auth()
        time.sleep(.1)
    raise TimeoutError('actual GTK flow timed out')
try:
    assert os.getuid()==os.geteuid()==1000
    seat=q('loginctl','show-user','ming','-p','Display','--value')
    props=set(q('loginctl','show-session',seat,'-p','Active','-p','Remote','-p','LockedHint','-p','Seat','-p','User','-p','Type').splitlines())
    expected={'Active=yes','Remote=no','LockedHint=no','Seat=seat0','User=1000','Type=x11'}
    assert props==expected,props
    seat_ok=True
    app=runpy.run_path('/usr/libexec/ming-scallion-recovery-settings',run_name='ming_recovery_settings_fixture')['RecoverySetup']()
    assert app.register(None);app.activate();spin()
    assert button('查看绑定状态')
    walk(lambda:button('绑定已有 Scallion 密码账户'))
    for w in widgets():
        if isinstance(w,Gtk.Entry):w.set_text('synthetic-owner')
        if isinstance(w,Gtk.PasswordEntry):w.set_text(password)
        if isinstance(w,Gtk.CheckButton):w.set_active(True)
    assert button('验证并继续')
    walk(lambda:any(isinstance(w,Gtk.Picture) and w.get_realized() for w in widgets()))
    assert button('已在另一台设备批准，完成绑定')
    walk(lambda:any(isinstance(w,Gtk.Label) and w.get_text().startswith('已绑定恢复设备') for w in widgets()))
    assert count>=3
    result.write_text(json.dumps(dict(pass_=True,seat=True,polkit_prompts=count)).replace('"pass_"','"pass"'))
except Exception as e:
    result.write_text(json.dumps(dict(pass_=False,seat=seat_ok,polkit_prompts=count,error=type(e).__name__,trace=traceback.format_exc(),titles=sorted(seen_titles),notes=[w.get_text() for w in widgets() if isinstance(w,Gtk.Label)] if app else [])).replace('"pass_"','"pass"'))
