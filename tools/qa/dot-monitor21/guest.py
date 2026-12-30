"""Read-only observer, one synthetic ordinary-user session, finite role enums."""
import os,pwd,re,stat,subprocess,sys,time,json,select,hashlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent));from case import *
from semantic import Probe

def guard():
    uid=os.getuid(); u=pwd.getpwuid(uid); d=Path('/sys/class/dmi/id'); b=json.loads(Path('/etc/ming-os-build.json').read_text())
    require(sys.platform=='linux' and sys.flags.isolated and 1000<=uid<60000 and uid==os.geteuid() and u.pw_name=='mingtester' and u.pw_dir=='/home/mingtester' and Path(__file__).resolve()==Path(LIB)/'guest.py' and (d/'sys_vendor').read_text().strip()=='QEMU' and (d/'product_name').read_text().strip()==DMI and set(os.listdir('/sys/class/net'))=={'lo'} and Path('/etc/ming-ota-slot').read_text().strip()=='A' and not Path('/run/live').exists() and b['source_commit']==SOURCE and b['profile']=='release-candidate' and b['version']=='27.0.0')
    p=Path(STATE);require(not p.exists() and not p.is_symlink() and not Path(PARTIAL_STATE).exists() and not Path(PARTIAL_STATE).is_symlink() and p.parent.resolve()==p.parent and p.parent.stat().st_uid==uid)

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

def clock():
    return time.monotonic_ns()//10**6


def visible(target):
    pattern='^铭卫' if target=='care' else '^铭察'
    try:
        p=subprocess.run(['/usr/bin/xdotool','search','--onlyvisible','--name',pattern],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=.55,check=False)
        if p.returncode==1:return False
        if p.returncode==0 and len(p.stdout)<4096:return bool(p.stdout.strip())
    except (OSError,subprocess.TimeoutExpired):pass
    return None


def identity(wid):
    try:
        pid=ask('getwindowpid',wid)
        require(pid.isdigit())
        p=Path('/proc')/pid
        require(p.stat().st_uid==os.getuid())
        start=p.joinpath('stat').read_text().rsplit(')',1)[1].split()[19]
        require(start.isdigit())
        return hashlib.sha256(f'{os.getuid()}:{pid}:{start}:{wid}'.encode()).hexdigest()
    except (OSError,RuntimeError,IndexError):return ''


def make_snapshot():
    from gi.repository import Gio,GLib
    bus=Gio.bus_get_sync(Gio.BusType.SESSION,None);probe=Probe()
    generation=0;last_owner=''
    def dbus_pid(owner):
        try:
            return bus.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus','GetConnectionUnixProcessID',GLib.Variant('(s)',(owner,)),GLib.VariantType.new('(u)'),Gio.DBusCallFlags.NONE,300,None).unpack()[0]
        except GLib.Error:return 0
    def dbus_owner():
        try:
            return bus.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus','GetNameOwner',GLib.Variant('(s)',('os.ming.Search',)),GLib.VariantType.new('(s)'),Gio.DBusCallFlags.NONE,300,None).unpack()[0]
        except GLib.Error:return ''
    def snapshot(target,semantic_requested):
        nonlocal generation,last_owner
        active=ask('getactivewindow');focus=ask('getwindowfocus');raw=ask('getwindowfocus','-f')
        a,ao=role(active);b,bo=role(focus) if focus!=active else (a,ao)
        owner=dbus_owner()
        if owner and owner!=last_owner:generation+=1
        last_owner=owner
        search_visible=bool(ask('search','--onlyvisible','--name','^智能搜索$'))
        semantic='not-search'
        if a==b=='search' and ao and bo and search_visible and owner:
            semantic='unavailable'
            if semantic_requested:
                pid=dbus_pid(owner)
                if str(pid)==ask('getwindowpid',active):semantic=probe.sample(pid)
        target_visible=visible(target)
        token=identity(active) if ao else ''
        # Synchronously revalidate the top-level state after DBus and optional
        # accessibility lookups. Never send a key based on a stale sample.
        same=bool(active and focus==active and ask('getactivewindow')==active and ask('getwindowfocus')==focus)
        return dict(mono_ms=clock(),active=a,focus=b,same_active_focus=same,
                    focus_raw_is_top=bool(raw and focus==raw),active_owned=ao,focus_owned=bo,
                    search_owner_generation=generation if owner else 0,visible_search=search_visible,
                    semantic=semantic,window_identity=token,target_visible=target_visible)
    return snapshot


def send_key(key):
    require(key in ('Return','Alt+F4'))
    p=subprocess.run(['/usr/bin/xdotool','key',key],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1.2)
    return p.returncode==0


def open_port():
    expected=Path(PORT);end=time.monotonic()+15
    while not expected.exists() and time.monotonic()<end:time.sleep(.1)
    target=expected.resolve(strict=True);info=target.lstat()
    require(expected.is_symlink() and target.parent==Path('/dev') and re.fullmatch(r'vport[0-9]+p[0-9]+',target.name)
            and stat.S_ISCHR(info.st_mode) and info.st_uid==os.getuid() and stat.S_IMODE(info.st_mode)==0o600
            and (Path('/sys/class/virtio-ports')/target.name/'name').read_text().strip()==PORT_NAME)
    fd=os.open(target,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
    actual=os.fstat(fd)
    require(stat.S_ISCHR(actual.st_mode) and actual.st_rdev==info.st_rdev and actual.st_uid==os.getuid())
    return fd


def read_request(fd):
    buf=bytearray();deadline=time.monotonic()+110
    while time.monotonic()<deadline:
        timeout=max(0,min(.3,deadline-time.monotonic()))
        ready,_,_=select.select([fd],[],[],timeout)
        if not ready:continue
        try:part=os.read(fd,96-len(buf))
        except BlockingIOError:continue
        if not part:time.sleep(.1);continue
        buf.extend(part);require(len(buf)<=96)
        if b'\n' in buf:
            require(buf.count(b'\n')==1 and buf.endswith(b'\n'));return bytes(buf)
    raise TimeoutError()


def write_ack(fd,raw):
    require(type(raw) is bytes and len(raw)<=32);deadline=time.monotonic()+2
    while raw and time.monotonic()<deadline:
        _,ready,_=select.select([],[fd],[],.1)
        if ready:
            try:n=os.write(fd,raw);raw=raw[n:]
            except BlockingIOError:pass
    require(not raw)


def main():
    guard();snapshot=make_snapshot();port=open_port()
    flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(STATE,flags,0o600),'w') as f:
            def persist(row):
                f.write(json.dumps(row,separators=(',',':'))+'\n');f.flush();os.fsync(f.fileno())
            def checkpoint(phase,row):
                destination=Path(PARTIAL_STATE);tmp=destination.with_suffix('.tmp')
                require(phase in ('preflight','after-input','observation') and destination.parent.resolve()==destination.parent)
                data=json.dumps({'phase':phase,'receipt':row},separators=(',',':')).encode()
                require(len(data)<=128*1024)
                fd=os.open(tmp,flags,0o600)
                try:
                    with os.fdopen(fd,'wb') as output:
                        output.write(data);output.flush();os.fsync(output.fileno())
                    tmp.replace(destination)
                finally:
                    if tmp.exists():tmp.unlink()
            previous=None
            for seq in range(1,len(ACTIONS)+1):
                n,action,frame_sha=decode_request(read_request(port),seq)
                ci=previous['after'][-1]['window_identity'] if action.endswith('close') and previous else None
                row=execute_action(n,action,frame_sha,snapshot,send_key,clock,time.sleep,persist,checkpoint,ci)
                previous=row
                write_ack(port,encode_ack(n,row['status']))
                if row['status']!='passed':break
    finally:os.close(port)
if __name__=='__main__':main()
