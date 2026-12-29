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
SOURCES = ('candidate_identity', 'workspace_guest', 'tinglan_guest', 'coco_guest', 'listening_guest')
COMMIT = '440aedc03eaa275eddc9db274a25287a568b6c40'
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


def find_window(session, args):
    import tinglan_guest as native
    # GIO's reported success alone is insufficient. Match the exact production
    # exec and a viewable X window owned by that PID in the fresh launch session.
    for pid in native.processes(session):
        try:
            root = Path('/proc') / str(pid)
            if (root / 'cmdline').read_bytes().split(b'\0') != args:
                continue
            check((root / 'exe').resolve(strict=True) == native.RUNTIME.resolve(strict=True))
            wid = native.window(pid)
            if wid:
                return pid, wid
        except (FileNotFoundError, ProcessLookupError, subprocess.CalledProcessError):
            continue


def launch(profile, row, audio=None):
    import tinglan_guest as native
    files = [str(audio)] if audio else []
    args = list(map(os.fsencode, (native.RUNTIME, native.APP, '--class=ming-music', *files, '')))
    start = monotonic()
    env = dict(native.env_for(profile), PULSE_SINK=SINK, PATH='/usr/local/bin:/usr/bin:/bin')
    with subprocess.Popen(['/usr/bin/gio', 'launch', str(native.DESKTOP), *files], env=env,
                          start_new_session=True, **QUIET) as launcher:
        check(launcher.wait(timeout=12) == 0)
        session = launcher.pid
    while True:
        window = find_window(session, args)
        if window:
            break
        if monotonic() - start > 55:
            raise TimeoutError()
        sleep(.2)
    pid, wid = window
    row['window_ms'] = round((monotonic() - start) * 1000)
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
            check(monotonic() < deadline and native.window(pid) == wid)
            left, right = monitor()
            if min(left, right) > 30:
                hits += 1
                row.update(signal_samples=hits, left_peak=left, right_peak=right)
    check(native.window(pid) == wid and 'WM_DELETE_WINDOW' in native.cmd('xprop', '-id', wid, 'WM_PROTOCOLS'))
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
            launch(profile, data[label], tone if label == 'play' else None)
            check(native.data_files(profile))
            if label == 'play':
                track = native.retained_track(profile, tone)
            elif label == 'retained':
                check(native.retained_track(profile, tone) == track)
        stage('release-route')
    finally:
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
        run()
    except Exception:
        raise SystemExit(1) from None
