"""Unprivileged listening checks in one disconnected, fresh Ming desktop."""
import ctypes
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
from time import monotonic, sleep

ROOT = Path('/usr/local/lib/ming-qa-listening')
HOME = Path('/home/mingtester')
OUT = HOME / '.cache/ming-qa-listening'
SOURCES = ('candidate_identity', 'workspace_guest', 'tinglan_guest', 'coco_guest', 'listening_guest', 'ab_guest')
COMMIT = '9ac702534789b43df026bdfd795d641937119ece'
VERSION = '0.1.8+ming3-1'
TESTS = ('probe.cjs', 'providers-probe.cjs', 'signal.cjs', 'synthetic.cjs')
PROVIDERS = ('local-play', 'address', 'aggregate', 'combined-search', 'filtered', 'denied',
             'no-search-or-denied-traffic', 'index-only', 'grant', 'mixed-preview', 'mixed-playlist',
             'mixed-local', 'mixed-next-stream', 'remote-seek', 'mixed', 'favorite', 'revoked-stop',
             'retained-slots', 'address', 'aggregate', 'account-isolation', 'logout', 'address', 'aggregate',
             'offline', 'offline-local', 'manual-retry', 'account-recovery', 'replay', 'disconnect-stop',
             'm3u-local-preview', 'm3u-commit', 'import-folder', 'folder-only', 'unindex', 'reset-play-button',
             'narrow-dark-200', 'compact-navigation', 'sources-dark-200')
STAGES = ('session', 'package', 'desktop', 'audio-route', 'first', 'warm', 'play', 'retained',
          'release-route', 'local', 'providers', 'final', 'complete')
ERRORS = ('TimeoutExpired', 'CalledProcessError', 'PermissionError', 'RuntimeError', 'TimeoutError',
          'ChildProcessError', 'FileNotFoundError', 'KeyError', 'OperationalError', 'JSONDecodeError',
          'ImportError', 'ValueError', 'other')
QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
SINK = 'ming_listening_qa'


def check(ok):
    if not ok:
        raise RuntimeError('listening gate')


def isolation():
    check(__debug__ and sys.flags.isolated and sys.platform == 'linux' and len(sys.argv) == 1
          and Path(__file__).resolve(strict=True) == ROOT / 'listening_guest.py'
          and 1000 <= os.getuid() == os.geteuid() < 60000 and pwd.getpwuid(os.getuid()).pw_name == 'mingtester'
          and HOME == Path.home() == HOME.resolve(strict=True) and HOME.stat().st_uid == os.getuid()
          and OUT.parent.resolve(strict=True) == OUT.parent and OUT.parent.stat().st_uid == os.getuid()
          and Path('/sys/class/dmi/id/sys_vendor').read_text().strip() == 'QEMU'
          and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQAApps'
          and not Path('/run/live/medium').exists() and 'boot=live' not in Path('/proc/cmdline').read_text().split()
          and Path('/etc/ming-ota-slot').read_text().strip() == 'A'
          and set(os.listdir('/sys/class/net')) == {'lo'} and os.environ.get('XDG_CURRENT_DESKTOP') == 'Ming'
          and not os.environ.get('WAYLAND_DISPLAY') and re.fullmatch(r':[0-9]+(?:[.][0-9]+)?', os.environ.get('DISPLAY', ''))
          and not any(name in os.environ for name in ('NODE_OPTIONS', 'NODE_EXTRA_CA_CERTS',
                  'NODE_TLS_REJECT_UNAUTHORIZED', 'ELECTRON_RUN_AS_NODE', 'ELECTRON_NO_SANDBOX')))
    for path in (ROOT, ROOT / 'test', *(ROOT / (n + '.py') for n in SOURCES), *(ROOT / 'test' / n for n in TESTS)):
        check(path.resolve(strict=True) == path and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022)
    sys.path.insert(0, str(ROOT))
    from candidate_identity import match
    receipt = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    check(match(receipt, COMMIT) and receipt['version'] == '27.0.0')


def monitor():
    """Only read the dedicated synthetic output, never a default microphone."""
    from coco_guest import peaks
    with subprocess.Popen(['/usr/bin/parec', '--raw', '--device=' + SINK + '.monitor', '--rate=8000',
                           '--channels=2', '--format=s16le', '--latency-msec=50'],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as p:
        try:
            p.communicate(timeout=1)
            return 0, 0
        except subprocess.TimeoutExpired:
            p.terminate()
            pcm = p.communicate(timeout=3)[0]
            return peaks(pcm)


TRACE = ("runtime", "application", "arguments", "desktop_tag", "adopted", "own_session",
         "class_first", "viewable", "other_switch", "profile", "session_member", "main_process",
         "x11_pid", "x11_visible", "x11_bounds", "x11_title", "x11_class", "x11_painted", "profile_written",
         "alive", "profile_created", "library_created", "default_created", "exit_zero", "exit_failure",
         "killed", "trapped", "segfault", "stopped", "direct_visible", "direct_failed", "direct_session_done",
         "direct_profile_written", "direct_inconclusive", "cmdline_lost", "marker_updated")
DIAG = {
    "log_fatal": rb"fatal|check failed|assertion",
    "log_stderr": rb".",
    "log_lock": rb"single.instance|singleton|process lock|already running",
    "log_config": rb"permission denied|access denied|read.only|no such file|cannot create",
    "log_runtime": rb"unable to find|error while loading|cannot open shared|module_not_found|cannot find module",
    "log_node": rb"node:|require\(|uncaught|typeerror|syntaxerror",
    "log_security": rb"seccomp|sandbox|zygote|suid",
    "log_profile": rb"user.?data|profile|crashpad|configuration",
    "log_display": rb"x11|x server|display|ozone|gtk.warning",
    "log_core": rb"exception|crash|core dumped|received signal",
    "log_db": rb"sqlite|music.db|database",
    "log_portal": rb"portal|d.bus|dbus",
    "log_io": rb"broken pipe|ebadf|stdin|input/output|file descriptor",
    "log_gpu": rb"gpu|vaapi|opengl|egl",
}
TRACE += tuple(DIAG) + tuple("direct_" + key for key in DIAG)
TRACE += ("gio_bound", "same_uid", "entry_command", "visible_other", "main_in_session",
          "cmdline_match", "wrong_program", "gone", "image_unavailable", "process_unreadable",
          "profile_confirmed", "data_pending", "executable_checked", "class_flag", "audio_arg",
          "present", "child_process", "single_title", "joined", "forbidden_option", "same_inode",
         "file_bound", "profile_secure", "pid_bound")


def classified(raw):
    # Ephemeral stderr from this synthetic offline process only. Return no
    # messages, file paths, PIDs, usernames or arbitrary arguments.
    return {key:True for key, pattern in DIAG.items() if re.search(pattern, raw, re.I)}


def ended(session, record):
    for _ in range(64):
        try:
            pid, status = os.waitpid(-session, os.WNOHANG)
        except ChildProcessError:
            break
        if not pid:
            break
        code = os.waitstatus_to_exitcode(status)
        flag = {0:'exit_zero',-5:'trapped',-11:'segfault',-9:'killed',-6:'stopped'}.get(code,'exit_failure')
        record[flag] = True


def direct_contrast(screen, observed):
    # Only on failure after all GIO descendants exited. This independent
    # diagnostic cannot satisfy any production desktop assertion.
    import tinglan_guest as native
    profile = OUT / 'control'
    profile.mkdir(mode=0o700)
    for name in ('config','cache','data','state'):
        (profile / name).mkdir(mode=0o700)
    with os.fdopen(os.memfd_create('qa-output'), 'w+b') as diagnostics:
        process = subprocess.Popen([str(native.LAUNCHER)], env=native.env_for(profile),
                                   stdin=subprocess.DEVNULL, stdout=diagnostics, stderr=diagnostics,
                                   start_new_session=True)
        until = monotonic() + 12
        while process.poll() is None and monotonic() < until:
            wid = music_frame(screen,process.pid,{})
            if wid:
                observed['direct_visible'] = True
                native.cmd('wmctrl','-i','-c',wid)
                break
            sleep(.25)
        try:
            observed['direct_failed'] = process.wait(timeout=8) != 0
            observed['direct_session_done'] = not native.processes(process.pid)
        except subprocess.TimeoutExpired:
            observed['direct_inconclusive'] = True
        observed['direct_profile_written'] = (profile/'config/os.ming.Music/music.db').is_file()
        observed.update({'direct_'+k:v for k,v in classified(os.pread(diagnostics.fileno(),65536,0)).items()})



def same_arguments(raw, args):
    # libuv can leave unused NUL padding. Do not ignore empty *interior*
    # arguments, arbitrary switches, paths, or a missing --class argument.
    if not raw.endswith(b'\0'):
        return False
    actual = raw.rstrip(b'\0').split(b'\0')
    return actual == args[:-1] or actual == [args[0], args[2], args[1], *args[3:-1]]


def identify_title(raw, args):
    # Chromium can flatten or replace its argv area after startup. Do not
    # trust that mutable string for process identity or split an input path.
    parts = raw.rstrip(b'\0').split(b'\0')
    exact = same_arguments(raw, args)
    joined = len(parts) == 1 and parts[0] in (b' '.join(args[:-1]),
             b' '.join([args[0],args[2],args[1],*args[3:-1]]))
    forbidden = re.search(rb'(?:^|[\0\s])--(?:no-sandbox|type=|disable-.*?sandbox|inspect|remote-debugging|user-data-dir)',raw)
    return dict(cmdline_match=exact,joined=joined,single_title=(len(parts)==1 and bool(parts[0])),
                forbidden_option=bool(forbidden))


def bound_application(status):
    # The installed .desktop file, launcher bytes and app modules are also
    # matched to the immutable release manifest on both sides of the run.
    return (all(status.get(key) is True for key in
                ('gio_bound','same_uid','adopted','main_in_session','same_inode','profile_secure',
                 'x11_pid','x11_visible','x11_bounds','x11_title','x11_class','x11_painted','pid_bound'))
            and (status.get('session_member') or status.get('own_session'))
            and not status.get('forbidden_option') and not status.get('child_process')
            and (status.get('cmdline_match') or status.get('single_title')))


def music_frame(screen, pid, observed):
    # Read the numeric X11 properties directly. Do not parse a localised
    # wmctrl column, or accept the title / process / splash screen by itself.
    from Xlib import X, error
    from ab_guest import painted
    for id_ in screen.ids(screen.root, 'CLIENT_LIST'):
        try:
            w = screen.display.create_resource_object('window', id_)
            if screen.ids(w,'WM_PID') != [pid]:
                continue
            observed['x11_pid'] = True
            if w.get_attributes().map_state != X.IsViewable:
                continue
            observed['x11_visible'] = True
            size = w.get_geometry()
            if not 340 <= size.width <= 2000 or not 360 <= size.height <= 1400:
                continue
            observed['x11_bounds'] = True
            atom = screen.display.intern_atom('_NET_WM_NAME')
            prop = w.get_full_property(atom, X.AnyPropertyType)
            title = bytes(prop.value).decode('utf8','replace') if prop and prop.format == 8 else ''
            observed['x11_title'] = '听岚音乐' in title
            observed['x11_class'] = 'ming-music' in {s.lower() for s in (w.get_wm_class() or ())}
            if not (observed['x11_title'] or observed['x11_class']):
                continue
            observed['x11_painted'] = bool(painted(screen.pixels(w)))
            if observed['x11_painted']:
                return hex(id_)
        except error.XError:
            continue
    return None


def gio_child(fd, with_file):
    # A separate process gives the launched program an unambiguous session
    # even when GIO double forks. No caller-controlled executable or path.
    import stat
    check(len(sys.argv) == 4 and with_file in ('0','1') and fd > 2 and stat.S_ISFIFO(os.fstat(fd).st_mode))
    os.set_inheritable(fd,False)
    check(os.getsid(0) == os.getpid()
          and (Path('/proc')/str(os.getppid())/'cmdline').read_bytes().split(b'\0') ==
          [b'/usr/bin/python3', b'-IB', os.fsencode(ROOT/'listening_guest.py'), b''])
    sys.argv=sys.argv[:1]
    isolation()
    import tinglan_guest as native
    from gi.repository import Gio
    info = Gio.DesktopAppInfo.new(native.DESKTOP.name)
    check(info and info.get_filename() == str(native.DESKTOP) and info.should_show()
          and info.get_commandline() == 'ming-music %F')
    context = Gio.AppLaunchContext.new()
    pids = []
    def observe(_ctx, app, data):
        if app.get_id()==info.get_id() and data:
            pids.append(data.unpack().get('pid'))
    context.connect('launched', observe)
    files = [Gio.File.new_for_path(str(OUT/'desktop/Calibration.wav'))] if with_file=='1' else []
    check(info.launch(files, context))
    check(len(pids) == 1 and type(pids[0]) is int and 1 < pids[0] < 2**31)
    os.write(fd, str(pids[0]).encode('ascii'))
    os.close(fd)


def start_gio(audio, env, log):
    r, w = os.pipe()
    try:
        try:
            with subprocess.Popen(['/usr/bin/python3','-IB',str(ROOT/'listening_guest.py'),'gio',str(w),
                                   '1' if audio else '0'], env=env, pass_fds=(w,),
                                  stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True) as helper:
                check(helper.wait(timeout=12)==0)
                session = helper.pid
        finally:
            os.close(w)
        os.set_blocking(r,False)
        value=os.read(r,32)
        check(re.fullmatch(rb'[1-9][0-9]{0,9}',value))
        return session,int(value)
    finally:
        os.close(r)


def find_window(session, pid, args, profile, status, screen):
    import tinglan_guest as native
    # The launcher reports its exact child via Gio.AppLaunchContext::launched.
    # Verify that PID before inspecting a single window. Electron can guard
    # /proc/.../exe and environ after startup; never defeat those protections.
    root = Path('/proc')/str(pid)
    try:
        if root.stat().st_uid != os.getuid():
            return
        status['same_uid']=True
        fields=(root/'stat').read_bytes().rsplit(b') ',1)[1].split()
        parent, sid=int(fields[1]),int(fields[3])
        status.update(adopted=parent==os.getpid(),session_member=sid==session,own_session=sid==pid)
        if parent!=os.getpid() or sid not in (session,pid) or fields[0]==b'Z':
            return
        status['main_in_session']=pid in native.processes(sid)
        raw=(root/'cmdline').read_bytes()
        argv=raw.rstrip(b'\0').split(b'\0')
        status.update(identify_title(raw,args))
        status.update(entry_command=argv[0]==args[0],application=args[1] in argv,
                      class_flag=args[2] in argv,audio_arg=len(args)==4 or args[3] in argv,
                      other_switch=any(a.startswith(b'--') and a!=args[2] for a in argv),
                      child_process=any(a.startswith(b'--type=') for a in argv))
        if not status['main_in_session']:
            return
        current = {}
        wid = music_frame(screen,pid,current)
        status.update(current)
        # Re-check the executable identity from the kernel, not its display
        # name. At no point is a title-only match sufficient.
        real = root/'exe'
        try:
            status['same_inode']=os.path.samestat(real.stat(),native.RUNTIME.stat())
        except PermissionError:
            status['image_unavailable']=True
            return
        profile_db = profile/'config/os.ming.Music/music.db'
        status['profile_written']=profile_db.is_file()
        if not wid or not status['profile_written']:
            return
        info=profile_db.lstat()
        status['profile_secure']=(profile_db.resolve()==profile_db and info.st_uid==os.getuid()
                                  and info.st_mode & 0o777 == 0o600 and info.st_nlink==1)
        again=(root/'stat').read_bytes().rsplit(b') ',1)[1].split()
        status['pid_bound']=(fields[19]==again[19] and again[1]==fields[1] and again[3]==fields[3]
                             and again[0]!=b'Z')
        if bound_application(status):
            return pid,wid,sid
    except FileNotFoundError:
        status['gone']=True
    except OSError:
        status['process_unreadable']=True


def launch(profile, row, screen, audio=None):
    import tinglan_guest as native
    files = [str(audio)] if audio else []
    args = list(map(os.fsencode, (native.RUNTIME, native.APP, '--class=ming-music', *files, '')))
    start = monotonic()
    env = dict(native.env_for(profile), PULSE_SINK=SINK, PATH='/usr/local/bin:/usr/bin:/bin')
    with os.fdopen(os.memfd_create('qa-output'), 'w+b') as log:
        session, reported = start_gio(audio, env, log)
        diagnostics = {'gio_bound': True}
        while True:
            window = find_window(session, reported, args, profile, diagnostics, screen)
            if window:
                break
            if monotonic() - start > 55:
                diagnostics.update(classified(os.pread(log.fileno(),65536,0)))
                diagnostics.update(alive=bool(native.processes(session)),
                                   profile_created=(profile/'config/os.ming.Music').exists(),
                                   library_created=(profile/'config/os.ming.Music/music.db').exists(),
                                   default_created=(HOME/'.config/os.ming.Music/music.db').exists())
                row['diagnostics'] = diagnostics
                ended(session, diagnostics)
                if not diagnostics['alive'] and not audio:
                    try:
                        direct_contrast(screen, diagnostics)
                    except Exception:
                        diagnostics['direct_inconclusive'] = True
                raise TimeoutError()
            sleep(.04 if monotonic() - start < 1 else .2)
    pid, wid, session = window
    row.update(window_ms=round((monotonic() - start) * 1000), gio_pid_verified=True, runtime_inode=True,
               window_verified=True, argv_exact=diagnostics['cmdline_match'], argv_flattened=diagnostics['joined'])
    sleep(1.5)
    sample = {}
    native.sample(session, sample)
    check(sample['renderer_restricted'] and pid in native.processes(session))
    row.update(renderers=sample['max_renderers'], processes=sample['max_processes'], restricted=True,
               pss_kib=sample['last_pss_kib'], pss_processes=sample['pss_processes'],
               partial_pss=sample['partial_pss'], cpu_tenths_pct=round(sample['cpu_peak_pct'] * 10))
    if audio:
        deadline = monotonic() + 24
        hits = 0
        while hits < 3:
            check(monotonic() < deadline and music_frame(screen, pid, diagnostics) == wid)
            left, right = monitor()
            if min(left, right) > 30:
                hits += 1
                row.update(signal_samples=hits, left_peak=left, right_peak=right)
    check(music_frame(screen, pid, diagnostics) == wid and 'WM_DELETE_WINDOW' in native.cmd('xprop', '-id', wid, 'WM_PROTOCOLS'))
    native.cmd('wmctrl', '-i', '-c', wid)
    deadline = monotonic() + 20
    while monotonic() < deadline:
        if 'zero_exit' not in row:
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                check(child == pid and os.waitstatus_to_exitcode(status) == 0)
                row['zero_exit'] = True
        if row.get('zero_exit') and not native.processes(session):
            row['drained'] = True
            return
        sleep(.2)
    raise TimeoutError()


def desktop(data, stage):
    import tinglan_guest as native
    from coco_guest import test_wave
    from ab_guest import Screen
    from gi.repository import Gio
    info = Gio.DesktopAppInfo.new(native.DESKTOP.name)
    check(info and info.should_show() and info.get_filename() == str(native.DESKTOP)
          and info.get_commandline() == 'ming-music %F' and 'ming-music' in info.get_icon().get_names())
    # GIO double forks. Adopt orphaned descendants of this probe only, allowing
    # waitpid on the actual Electron main process after closing its window.
    check(ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0)  # PR_SET_CHILD_SUBREAPER
    profile = OUT / 'desktop'
    profile.mkdir(mode=0o700)
    for key in ('config', 'cache', 'data', 'state'):
        (profile / key).mkdir(mode=0o700)
    tone = profile / 'Calibration.wav'
    test_wave(tone, 95)
    stage('audio-route')
    screen = Screen()
    module = native.cmd('pactl', 'load-module', 'module-null-sink', 'sink_name=' + SINK, 'channels=2')
    check(re.fullmatch('[0-9]{1,10}', module))
    try:
        deadline = monotonic() + 8
        while not any(line.split()[1] == SINK for line in native.cmd('pactl', 'list', 'short', 'sinks').splitlines()):
            check(monotonic() < deadline)
            sleep(.2)
        for label in ('first', 'warm', 'play', 'retained'):
            stage(label)
            data[label] = {}
            launch(profile, data[label], screen, tone if label == 'play' else None)
            check(native.data_files(profile))
            if label == 'play':
                track = native.retained_track(profile, tone)
            elif label == 'retained':
                check(native.retained_track(profile, tone) == track)
        stage('release-route')
    finally:
        screen.display.close()
        native.cmd('pactl', 'unload-module', module)


def ui(label):
    from tinglan_guest import RUNTIME
    folder = OUT / label
    folder.mkdir(mode=0o700)
    script = TESTS[0 if label == 'local' else 1]
    # No test flag in the product. Separate, pinned entry points each require
    # the existing installed main.cjs. Their own process owns the ephemeral CA.
    result = subprocess.run([str(RUNTIME), str(ROOT / 'test' / script), str(folder)],
                            timeout=92, start_new_session=True, **QUIET)
    return result.returncode == 0


def run():
    isolation()
    from workspace_guest import session_ready
    from tinglan_guest import package
    os.umask(0o077)
    OUT.mkdir(mode=0o700)
    data = {'failures': {}, 'stage': 'session'}

    def stage(key):
        data['stage'] = key
        temp = OUT / 'tmp'
        temp.write_text(json.dumps(data, allow_nan=False))
        temp.replace(OUT / 'report')

    def failure(exc):
        name = type(exc).__name__
        data['failures'][data['stage']] = name if name in ERRORS else 'other'

    try:
        stage('session')
        deadline = monotonic() + 65
        while not session_ready():
            check(monotonic() < deadline)
            sleep(.4)
        stage('package')
        check(package('ming-music', VERSION, 'all'))
        data['installed'] = True
        try:
            stage('desktop')
            desktop(data, stage)
            data['desktop'] = True
        except Exception as exc:
            failure(exc)
        for label in ('local', 'providers'):
            stage(label)
            check(session_ready() and set(os.listdir('/sys/class/net')) == {'lo'})
            try:
                data[label] = ui(label)
                check(data[label])
            except Exception as exc:
                failure(exc)
        stage('final')
        check(session_ready() and set(os.listdir('/sys/class/net')) == {'lo'})
        data['session'] = True
    except Exception as exc:
        failure(exc)
    finally:
        stage('complete' if not data['failures'] else data['stage'])
        (OUT / 'done').touch()


if __name__ == '__main__':
    try:
        if sys.argv[1:2] == ['gio']:
            gio_child(int(sys.argv[2]),sys.argv[3])
        else:
            run()
    except Exception:
        raise SystemExit(1) from None
