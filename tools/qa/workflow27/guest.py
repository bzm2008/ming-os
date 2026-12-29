#!/usr/bin/python3
"""Offline installed-image check for the real system add-on and native Electron recipient.
The two citation envelopes are synthetic. This does not simulate an HTTPS selection click.
"""
import hashlib
import json
import contextlib
import errno
import os
from pathlib import Path
import pwd
import re
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import zipfile

HOME = Path('/home/mingtester')
OUT = HOME / '.cache/ming-workflow-vm'
XPI = Path('/usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/ming-browser@ming-os.xpi')
HOST = Path('/usr/lib/ming-os/ming-browser-host')
ELECTRON = Path('/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron')
REPORT = {'schema':1, 'passed':False, 'input':'synthetic citation envelopes',
          'not_tested':['HTTPS selection click', 'Scallion', 'manual approval or saving', 'physical hardware']}
QUIET = dict(stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def check(value):
    if not value:
        raise RuntimeError('workflow check stopped')


def offline():
    uid = os.getuid()
    check(sys.flags.isolated and sys.platform == 'linux' and uid == os.geteuid() and 1000 <= uid < 60000
          and pwd.getpwuid(uid).pw_name == 'mingtester' and Path(pwd.getpwuid(uid).pw_dir) == HOME
          and set(os.listdir('/sys/class/net')) == {'lo'} and os.environ.get('DISPLAY'))
    return True


def guard(sha):
    offline()
    product = Path('/sys/class/dmi/id/product_name').read_text().strip()
    check(Path('/sys/class/dmi/id/sys_vendor').read_text().strip() == 'QEMU'
          and product in ('MingQAWorkspace','MingQAWorkflow') and re.fullmatch('[0-9a-f]{40}',sha)
          and HOME == HOME.resolve() == Path.home() and HOME.stat().st_uid == os.getuid()
          and OUT.parent.resolve(strict=True) == OUT.parent and OUT.parent.stat().st_uid == os.getuid()
          and not Path('/run/live/medium').exists() and 'boot=live' not in Path('/proc/cmdline').read_text().split())
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    check(build['source_commit'] == sha and build['release_eligible'] is True
          and build['version'] == '27.0.0-rc.3' and build['profile'] == 'beta-candidate' and build['architecture'] == 'amd64')
    OUT.mkdir(mode=0o700)
    REPORT.update(source_commit=sha, product=product, ordinary_offline_before=True)


def phase(name):
    REPORT['phase'] = name
    temporary = OUT/'report.partial'
    temporary.write_text(json.dumps(REPORT, ensure_ascii=True) + '\n')
    temporary.replace(OUT/'report.json')


def wait(fn, seconds=40):
    limit = time.monotonic()+seconds
    while time.monotonic()<limit:
        try:
            result = fn()
            if result:
                return result
        except (FileNotFoundError, subprocess.CalledProcessError, json.JSONDecodeError):
            pass
        time.sleep(.4)
    raise TimeoutError


def stop(proc):
    if proc is None or proc.poll() is not None:
        return
    # Only our new session, started below with start_new_session.
    if os.getpgid(proc.pid) != proc.pid:
        raise RuntimeError('unexpected application process group')
    try:
        os.killpg(proc.pid,signal.SIGTERM)
        proc.wait(timeout=7)
    except ProcessLookupError:
        pass
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid,signal.SIGKILL)
        proc.wait(timeout=4)


def firefox(root):
    phase('system_extension')
    with zipfile.ZipFile(XPI) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        check(manifest['version'] == '0.7.7' and b'prepare-citation' in archive.read('background.js')
              and b'citation-workflow' in archive.read('sidebar/index.html')
              and b'Scallion' in archive.read('sidebar/index.html')
              and b'SiliconCloud' not in archive.read('sidebar/index.html'))
    config = json.loads(Path('/etc/firefox-esr/policies/policies.json').read_bytes())
    prefs = config['policies']['Preferences']
    check('xpinstall.signatures.required' not in prefs)
    profile = root/'firefox'
    profile.mkdir(mode=0o700)
    page = root/'fixture.html'
    page.write_text('<!doctype html><title>Offline QA</title><p>Sample text for an installed profile.</p>')
    proc = subprocess.Popen(['/usr/bin/firefox-esr','--no-remote','--new-instance','--profile',
                             str(profile),page.as_uri()],start_new_session=True,**QUIET)
    try:
        def active():
            check(proc.poll() is None)
            addons = json.loads((profile/'extensions.json').read_bytes())['addons']
            return any(entry.get('id') == 'ming-browser@ming-os' and entry.get('version') == manifest['version']
                       and entry.get('active') is True and not entry.get('appDisabled')
                       and not entry.get('userDisabled') for entry in addons)
        REPORT['firefox_active'] = bool(wait(active,55))
        REPORT['extension_version'] = manifest['version']
        REPORT['extension_sha256'] = hashlib.sha256(XPI.read_bytes()).hexdigest()
    finally:
        stop(proc)


def output(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                   universal_newlines=True,timeout=7).strip()


def owned(window, proc):
    check(proc.poll() is None and os.getpgid(proc.pid) == proc.pid
          and Path('/proc',str(proc.pid)).stat().st_uid == os.getuid()
          and Path('/proc',str(proc.pid),'exe').resolve() == ELECTRON
          and output('xdotool','getwindowpid',window) == str(proc.pid))


def capture(window, proc, marker, name):
    import gi
    gi.require_version('Gdk','3.0')
    gi.require_version('GdkX11','3.0')
    from gi.repository import Gdk, GdkX11
    def activated():
        owned(window,proc)
        # A secondary Electron process may still be relinquishing focus.
        # Never select a new window, or use the foreground as proof of ownership.
        if output('xdotool','getactivewindow') != window:
            subprocess.run(['xdotool','windowactivate','--sync',window],check=True,timeout=6,**QUIET)
        return output('xdotool','getactivewindow') == window
    wait(activated,18)
    time.sleep(.8)
    display = Gdk.Display.get_default() or Gdk.Display.open(os.environ['DISPLAY'])
    check(display is not None)
    handle = GdkX11.X11Window.foreign_new_for_display(display,int(window))
    check(handle and handle.get_width()>400 and handle.get_height()>230)
    file = OUT/(name+'.png')
    for _ in range(4):
        owned(window,proc)
        wait(lambda: output('xdotool','getactivewindow')==window,6)
        image = Gdk.pixbuf_get_from_window(handle,0,0,handle.get_width(),handle.get_height())
        check(image and image.savev(str(file),'png',[],[]))
        owned(window,proc)
        ocr = subprocess.run(['tesseract',str(file),'stdout','-l','eng','--psm','11'],
                             timeout=14,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,universal_newlines=True)
        if marker in re.sub('[^A-Z]','',ocr.stdout.upper()):
            REPORT[name+'_verified'] = True
            REPORT[name+'_sha256'] = hashlib.sha256(file.read_bytes()).hexdigest()
            return
        time.sleep(.9)
    raise RuntimeError('expected synthetic marker missing')


def electron():
    phase('native_handoff')
    native = runpy.run_path(str(HOST))
    processes = []

    def start(cmd, **options):
        check(cmd == ['/usr/bin/ming-tea','--ming-citation-stdin'] and options['start_new_session'])
        child = subprocess.Popen(cmd, **options)
        processes.append(child)
        return child

    def send(marker):
        payload = {'type':'prepare-citation','record':{'schema':'os.ming.browser.citation.v1',
                   'source':{'url':'https://example.com/guide','title':marker + ' GUIDE'},
                   'quote':{'text':marker + ' WALK. ' + marker + ' TRAIL.', 'truncated':False}}}
        check(native['prepare_citation'](payload, launch=start) == {'ok':True})

    try:
        send('ALPINE')
        first = processes[0]

        def candidate():
            check(first.poll() is None)
            ids = output('xdotool','search','--onlyvisible','--pid',str(first.pid)).splitlines()
            for window in ids:
                if 'Ming Tea' in output('xdotool','getwindowname',window):
                    return window
        window = wait(candidate,55)
        phase('first_preview')
        capture(window,first,'ALPINE','first')
        send('FOREST')
        phase('single_instance')
        check(processes[-1].wait(timeout=40) == 0)
        phase('second_identity')
        wait(lambda:candidate()==window,20)
        owned(window,first)
        phase('second_preview')
        capture(window,first,'FOREST','second')
        REPORT['same_window'] = True
        REPORT['no_automatic_files'] = not (Path.home()/'.local/share/ming-papyrus/library.sqlite3').exists()
        check(REPORT['no_automatic_files'])
    finally:
        if REPORT.get('same_window') and REPORT.get('no_automatic_files'):
            phase('close_test_processes')
        for proc in reversed(processes):
            stop(proc)


@contextlib.contextmanager
def private_profile():
    """Let the dedicated Electron helper drain its profile before removal."""
    profile=tempfile.TemporaryDirectory(dir=OUT,prefix="test-")
    folder=Path(profile.name)
    check(folder.parent==OUT and folder.resolve()==folder and folder.stat().st_uid==os.getuid())
    try:
        yield str(folder)
    finally:
        # Only ENOTEMPTY is retryable. A late helper may finish an atomic
        # preference file shortly after its own parent exits.
        for attempt in range(5):
            time.sleep(.5)
            try:
                profile.cleanup()
                break
            except OSError as exc:
                if exc.errno!=errno.ENOTEMPTY or attempt==4:
                    raise
        check(not folder.exists())


def main():
    os.umask(0o077)
    guard(sys.argv[1])
    def terminate(*_):
        raise TimeoutError('probe deadline')
    signal.signal(signal.SIGTERM, terminate)
    phase('installed')
    try:
        for file in (XPI,HOST,ELECTRON,Path('/usr/bin/ming-tea'),Path('/usr/bin/ming-browserctl')):
            check(file.is_file() and file.resolve() == file and file.stat().st_uid == 0 and not file.stat().st_mode & 0o022)
        with private_profile() as tmp:
            root = Path(tmp)
            env = {k:os.environ[k] for k in ('DISPLAY','XAUTHORITY','DBUS_SESSION_BUS_ADDRESS',
                    'XDG_RUNTIME_DIR','LANG','XDG_CURRENT_DESKTOP') if k in os.environ}
            env.setdefault('XAUTHORITY',str(HOME/'.Xauthority'))
            os.environ.clear()
            os.environ.update(env, HOME=tmp, XDG_DATA_HOME=str(root/'.local/share'), XDG_CONFIG_HOME=str(root/'.config'),
                              XDG_CACHE_HOME=str(root/'.cache'), TMPDIR=tmp, PATH='/usr/local/bin:/usr/bin:/bin',
                              OMP_THREAD_LIMIT='1')
            firefox(root)
            electron()
            phase("profile_cleanup")
        REPORT.update(ordinary_offline_after=offline(),passed=True)
        phase('passed')
        return 0
    except Exception as exc:
        try:
            REPORT['ordinary_offline_after'] = offline()
        except Exception:
            REPORT['ordinary_offline_after'] = False
        REPORT['exception_type'] = type(exc).__name__
        phase(REPORT['phase'])
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
