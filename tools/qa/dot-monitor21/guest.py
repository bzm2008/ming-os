"""Read-only observer, one synthetic ordinary-user session, finite role enums."""
import os,pwd,re,stat,subprocess,sys,time,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent));from case import *
from semantic import Probe

def guard():
    uid=os.getuid(); u=pwd.getpwuid(uid); d=Path('/sys/class/dmi/id'); b=json.loads(Path('/etc/ming-os-build.json').read_text())
    require(sys.platform=='linux' and sys.flags.isolated and 1000<=uid<60000 and uid==os.geteuid() and u.pw_name=='mingtester' and u.pw_dir=='/home/mingtester' and Path(__file__).resolve()==Path(LIB)/'guest.py' and (d/'sys_vendor').read_text().strip()=='QEMU' and (d/'product_name').read_text().strip()==DMI and set(os.listdir('/sys/class/net'))=={'lo'} and Path('/etc/ming-ota-slot').read_text().strip()=='A' and not Path('/run/live').exists() and b['source_commit']==SOURCE and b['profile']=='release-candidate' and b['version']=='27.0.0')
    p=Path(STATE);require(not p.exists() and p.parent.resolve()==p.parent and p.parent.stat().st_uid==uid)

def ask(*args):
    try:
        p=subprocess.run(['/usr/bin/xdotool',*args],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=.55,check=False)
        return p.stdout.decode('utf-8','replace').strip() if p.returncode==0 and len(p.stdout)<1024 else ''
    except (OSError,subprocess.TimeoutExpired):return ''

def role(wid):
    if not wid.isdigit():return 'missing',False
    name=ask('getwindowname',wid); pid=ask('getwindowpid',wid)
    kind='search' if name=='智能搜索' else 'care' if name.startswith('铭卫') else 'monitor' if name.startswith('铭察') else 'other'
    if kind=='other' or not pid.isdigit():return kind,False
    try:
        proc=Path('/proc')/pid;require(proc.stat().st_uid==os.getuid())
        argv=tuple(proc.joinpath('cmdline').read_bytes().split(b'\0'))
        names={'search':(b'/usr/local/bin/ming-search',b'/usr/local/lib/ming-os/ming-search/main.py'),
               'care':(b'/usr/local/bin/ming-care',b'/usr/local/lib/ming-os/ming-care/main.py',b'ming-care'),
               'monitor':(b'/usr/local/bin/ming-monitor',b'/usr/local/lib/ming-os/ming-care/main.py',b'ming-monitor')}
        known=any(k in argv for k in names[kind])
        is_monitor=b'/usr/local/bin/ming-monitor' in argv or b'ming-monitor' in argv or (
            b'/usr/local/lib/ming-os/ming-care/main.py' in argv and b'--monitor' in argv)
        if kind=='monitor':known=known and is_monitor
        if kind=='care':known=known and not is_monitor
        return kind,known
    except (OSError,RuntimeError):return kind,False

def main():
    guard();from gi.repository import Gio,GLib
    bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
    probe=Probe();semantic='not-search';semantic_at=0
    def dbus_pid(owner):
        try:
            return bus.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus','GetConnectionUnixProcessID',GLib.Variant('(s)',(owner,)),GLib.VariantType.new('(u)'),Gio.DBusCallFlags.NONE,300,None).unpack()[0]
        except GLib.Error:return 0
    def dbus_owner():
        try:
            return bus.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus','GetNameOwner',GLib.Variant('(s)',('os.ming.Search',)),GLib.VariantType.new('(s)'),Gio.DBusCallFlags.NONE,300,None).unpack()[0]
        except GLib.Error:return ''
    gen=0;last_owner='';prev=None;last_at=0;start=time.monotonic()
    flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW
    with os.fdopen(os.open(STATE,flags,0o600),'w') as f:
        while time.monotonic()-start<165:
            active=ask('getactivewindow');focus=ask('getwindowfocus');raw=ask('getwindowfocus','-f')
            a,ao=role(active);b,bo=role(focus) if focus!=active else (a,ao)
            owner=dbus_owner();
            if owner and owner!=last_owner:gen+=1
            last_owner=owner
            visible=bool(ask('search','--onlyvisible','--name','^智能搜索$'))
            if a==b=='search' and ao and bo and visible and owner:
                if time.monotonic()-semantic_at>=.8 or semantic=='not-search':
                    pid=dbus_pid(owner); semantic_at=time.monotonic()
                    semantic=probe.sample(pid) if str(pid)==ask('getwindowpid',active) else 'unavailable'
            else:semantic='not-search'
            state=dict(active=a,focus=b,same_active_focus=bool(active and focus==active),focus_raw_is_top=bool(raw and focus==raw),active_owned=ao,focus_owned=bo,search_owner_generation=gen if owner else 0,visible_search=visible,semantic=semantic)
            # Changed state or heartbeat, never export raw title, PID, XID, keys or owner ID.
            at=time.time_ns()//10**6
            if state!=prev or at-last_at>=800:
                if at>last_at:
                    f.write(json.dumps(dict(at_ms=at,**state),separators=(',',':'))+'\n');f.flush();prev=state;last_at=at
            time.sleep(.17)
if __name__=='__main__':main()
