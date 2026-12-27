"""Unprivileged, offline RC2 music-comparison probe in a disposable login."""
import configparser
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree

ROOT = Path('/usr/local/lib/ming-qa-tinglan')
HOME = Path('/home/mingtester')
STATE = HOME / '.cache/ming-qa-tinglan'
RESULT = STATE / 'result.json'
WIRE = '/run/ming-qa-tinglan/events'
PROFILE = STATE / 'profile'
UI = STATE / 'ui'
RUNTIME = Path('/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron')
APP = Path('/usr/share/ming-music')
LAUNCHER = Path('/usr/bin/ming-music')
DESKTOP = Path('/usr/share/applications/ming-music.desktop')
VERSION = '0.1.8+ming1-1'
SCENARIOS = ('pair', 'tinglan', 'coco')
CHECKS = ('ready', 'local-playback', 'sandbox', 'pause', 'seek', 'next', 'library',
          'no-direct-create', 'keyboard-focus', 'search', 'preview-before-cancel', 'cancel-no-write',
          'preview', 'playlist', 'undo-preview', 'undo', 'agent-local-preview', 'agent-cancel-no-write',
          'dark', 'large-text', 'compact-navigation', 'narrow', 'missing-file', 'local-recovery')


def require(ok):
    if not ok:
        raise RuntimeError('guest gate stopped')


def guarded(mode, scenario, source, relay=False):
    uid = os.getuid()
    dmi = Path('/sys/class/dmi/id')
    require(sys.platform == 'linux' and sys.flags.isolated and mode in ('short', 'hour')
            and scenario in SCENARIOS and (scenario == 'pair') == (mode == 'short')
            and Path(__file__).resolve() == ROOT / 'tinglan_guest.py'
            and uid == os.geteuid() and uid >= 1000 and pwd.getpwuid(uid).pw_name == 'mingtester'
            and Path.home() == HOME == HOME.resolve(strict=True) and HOME.stat().st_uid == uid
            and (dmi / 'sys_vendor').read_text().strip() == 'QEMU'
            and (dmi / 'product_name').read_text().strip() == 'MingQATinglan'
            and not Path('/run/live/medium').exists() and not Path('/run/live').exists()
            and Path('/etc/ming-ota-slot').read_text().strip() == 'A'
            and set(os.listdir('/sys/class/net')) == {'lo'})
    receipt = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    require(receipt['profile'] == 'vm-test' and receipt['release_eligible'] is False
            and receipt['architecture'] == 'amd64' and receipt['source_commit'] == source
            and receipt['version'] == '27.0.0-rc.2' and re.fullmatch('[a-f0-9]{40}', source))
    if not relay:
        require(os.environ.get('XDG_CURRENT_DESKTOP') == 'Ming' and not os.environ.get('WAYLAND_DISPLAY')
                and re.fullmatch(r':[0-9]+(?:[.][0-9]+)?', os.environ.get('DISPLAY', ''))
                and STATE.parent.resolve(strict=True) == STATE.parent and not os.path.lexists(STATE))


def relay(mode, scenario, source):
    # Only this exact user fixture process may tell the host authentication is ready.
    expected = [b'/usr/bin/python3', b'-IB', os.fsencode(ROOT / 'tinglan_guest.py'),
                mode.encode(), scenario.encode(), source.encode(), b'']
    allowed = {'pair': {'authorize-coco', 'authorize-tinglan'},
               'coco': {'authorize-coco'}, 'tinglan': {'authorize-tinglan'}}[scenario]
    seen = set()
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        server.bind(WIRE)
        server.settimeout(5300 if mode == 'hour' else 1650)
        while seen != allowed:
            body, metadata, flags, _ = server.recvmsg(64, socket.CMSG_SPACE(12))
            require(not flags and len(metadata) == 1)
            level, kind, data = metadata[0]
            require(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS)
            pid, uid, _gid = struct.unpack('iII', data)
            require(uid == os.getuid() and pid > 1 and
                    Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0') == expected)
            name = body.decode('ascii')
            require(name in allowed - seen)
            seen.add(name)
            print('MING_TINGLAN:' + name + ';', flush=True)


def mark_authorization(label):
    require(label in ('coco', 'tinglan'))
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sender.sendto(('authorize-' + label).encode('ascii'), WIRE)


def cmd(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=10, universal_newlines=True).strip()


def package(name, version, arch):
    result = subprocess.run(['dpkg-query', '-W', '-f=${Status} ${Version} ${Architecture}', name],
                            capture_output=True, timeout=10, universal_newlines=True)
    return result.returncode == 0 and result.stdout == f'install ok installed {version} {arch}'


def digest(path):
    require(path.is_file() and path.resolve(strict=True) == path and path.stat().st_uid == os.getuid())
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def atomic_report(data):
    with tempfile.NamedTemporaryFile(mode='w', dir=STATE, delete=False) as out:
        json.dump(data, out, allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, RESULT)


def processes(session):
    """Isolate the launched player from the shared Ming Tea Electron runtime."""
    found = {}
    for path in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields = path.read_text().rsplit(')', 1)[1].split()
            if fields[0] == 'Z' or int(fields[3]) != session:
                continue
            status = dict(line.split(':', 1) for line in (path.parent / 'status').read_text().splitlines() if ':' in line)
            if set(status['Uid'].split()) != {str(os.getuid())}:
                continue
            args = (path.parent / 'cmdline').read_bytes().split(b'\0')
            renderer = any(b'--type=renderer' in arg for arg in args)
            restricted = status.get('NoNewPrivs', '').strip() == '1' and status.get('Seccomp', '').strip() == '2'
            found[int(path.parent.name)] = (int(fields[11]) + int(fields[12]), renderer, restricted)
        except (OSError, ValueError, IndexError, KeyError):
            continue
    return found


def window(session):
    for row in cmd('wmctrl', '-lpGx').splitlines():
        parts = row.split(None, 9)
        if (len(parts) >= 9 and re.fullmatch('0x[0-9a-f]+', parts[0]) and parts[2] == str(session)
                and '听岚音乐' in row and int(parts[5]) >= 340 and int(parts[6]) >= 360):
            if 'IsViewable' in cmd('xwininfo', '-id', parts[0]):
                return parts[0]
    return None


def await_window(process, start, report):
    deadline = start + 55
    while time.monotonic() < deadline and process.poll() is None:
        wid = window(process.pid)
        if wid:
            ms = round((time.monotonic() - start) * 1000)
            report.setdefault('first_window_ms', ms)
            report['max_window_ms'] = max(report.get('max_window_ms', 0), ms)
            return wid
        time.sleep(.3)
    raise RuntimeError('window timeout')


def sample(session, report):
    start = time.monotonic()
    before = processes(session)
    time.sleep(1)
    after = processes(session)
    renderers = [v for v in after.values() if v[1]]
    require(renderers and all(v[2] for v in renderers) and (after.keys() & before.keys()))
    ticks = sum(max(0, after[pid][0] - before[pid][0]) for pid in after.keys() & before.keys())
    elapsed = time.monotonic() - start
    pss = []
    for pid in after:
        try:
            data = Path(f'/proc/{pid}/smaps_rollup').read_text()
            pss.append(int(re.search(r'^Pss:\s+(\d+)', data, re.M)[1]))
        except (OSError, TypeError):
            continue
    require(pss)
    report['renderer_restricted'] = True
    report['max_renderers'] = max(report.get('max_renderers', 0), len(renderers))
    report['max_processes'] = max(report.get('max_processes', 0), len(after))
    total = sum(pss)
    report.setdefault('first_pss_kib', total)
    report.update(max_pss_kib=max(report.get('max_pss_kib', 0), total), last_pss_kib=total,
                  pss_processes=len(pss), partial_pss=report.get('partial_pss', False) or len(pss) != len(after),
                  cpu_peak_pct=max(report.get('cpu_peak_pct', 0), round(100 * ticks / (os.sysconf('SC_CLK_TCK') * elapsed), 1)),
                  observations=report.get('observations', 0) + 1)


def close(process, wid):
    require('WM_DELETE_WINDOW' in cmd('xprop', '-id', wid, 'WM_PROTOCOLS'))
    cmd('wmctrl', '-i', '-c', wid)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None and not processes(process.pid):
            require(process.returncode == 0 and not window(process.pid))
            return
        time.sleep(.3)
    raise RuntimeError('close timeout')


def env_for(profile):
    return dict(os.environ, XDG_CONFIG_HOME=str(profile / 'config'), XDG_CACHE_HOME=str(profile / 'cache'),
                XDG_DATA_HOME=str(profile / 'data'), XDG_STATE_HOME=str(profile / 'state'))


def native_start(env, report, args=()):
    start = time.monotonic()
    process = subprocess.Popen([str(LAUNCHER), *map(str, args)], env=env, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return process, await_window(process, start, report)


def data_files(profile):
    directory = profile / 'config/os.ming.Music'
    db = directory / 'music.db'
    require(db.is_file() and not db.is_symlink() and db.stat().st_uid == os.getuid()
            and db.stat().st_mode & 0o777 == 0o600 and db.stat().st_size > 0)
    # Database was closed before this read. No state export, just a digest comparison.
    return {name: digest(directory / name) for name in ('music.db', 'music.db-wal') if (directory / name).exists()}


def retained_track(profile, tone):
    # Closed application. Read only the generated track row from the persisted DB.
    db = profile / 'config/os.ming.Music/music.db'
    connection = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)
    try:
        rows = connection.execute('SELECT id, path FROM library_tracks WHERE path=?', (str(tone),)).fetchall()
        require(len(rows) == 1 and rows[0][0] and rows[0][1] == str(tone))
        return rows[0][0]
    finally:
        connection.close()


def native(coco, report, mode):
    report['status'] = 'launcher'
    require(package('ming-music', VERSION, 'all') and LAUNCHER.is_file() and DESKTOP.is_file())
    config = configparser.ConfigParser(interpolation=None)
    config.read(DESKTOP)
    require(config['Desktop Entry']['Exec'] == 'ming-music %F' and config['Desktop Entry']['Icon'] == 'ming-music')
    report['desktop'] = True
    env = env_for(PROFILE)
    report['status'] = 'cycles'
    for i in range(coco.MODES[mode][0]):
        process, wid = native_start(env, report)
        report['opens'] = i + 1
        time.sleep(2)
        sample(process.pid, report)
        close(process, wid)
        report['exits'] = i + 1
    report['status'] = 'audio'
    duration = coco.MODES[mode][1]
    tone = PROFILE / 'stereo-test-tinglan.wav'
    coco.test_wave(tone, duration + 125)
    process, wid = native_start(env, report, (tone,))
    sink = cmd('pactl', 'get-default-sink')
    report['audio_hda'] = sink.startswith('alsa_output.')
    require(report['audio_hda'])
    start = None
    waiting = time.monotonic()
    while True:
        require(process.poll() is None and window(process.pid) == wid)
        left, right = coco.sink_peaks(sink)
        now = time.monotonic()
        if not left or not right:
            require(start is None and now < waiting + 45)
            time.sleep(.5)
            continue
        if start is None:
            start = now
            report['audio_first_signal_ms'] = round((start - waiting) * 1000)
        report.update(left_peak=left, right_peak=right, elapsed_s=int(now - start),
                      signal_samples=report.get('signal_samples', 0) + 1)
        sample(process.pid, report)
        if now - start >= duration:
            break
        time.sleep(8 if duration > 30 else .4)
    report['tone_verified'] = True
    close(process, wid)
    # Reopen through the production launcher with no explicit file. Its user DB
    # must already exist, and no fresh profile is substituted.
    before = data_files(PROFILE)
    track = retained_track(PROFILE, tone)
    process, wid = native_start(env, report)
    sample(process.pid, report)
    close(process, wid)
    report['reopened_existing_profile'] = bool(before and data_files(PROFILE) and retained_track(PROFILE, tone) == track)
    report['status'] = 'passed'


def ui_probe(report):
    UI.mkdir()
    result = subprocess.run([str(RUNTIME), str(ROOT / 'test/probe.cjs'), str(UI)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=100)
    record = json.loads((UI / 'report.json').read_bytes())
    # Keep only observations from the existing pinned test; no guest error text.
    checks = record.get('checks', [])
    require(type(checks) is list and all(item in CHECKS for item in checks))
    report.update(checks=checks, ready_ms=record.get('readyMs', 0), electron_45_4_1=record.get('electron') == '45.4.1',
                  decoded_bytes=(record.get('audio') or {}).get('decoded', 0),
                  duration_s=(record.get('audio') or {}).get('duration', 0),
                  elapsed_s=(record.get('audio') or {}).get('elapsed', 0),
                  profile_saved=record.get('saved') == {'queue':5, 'history':2, 'theme':'dark', 'scale':200},
                  passed=result.returncode == 0 and record.get('ok') is True)
    require(report['passed'] and report['electron_45_4_1'] and set(checks) == set(CHECKS)
            and report['duration_s'] == 16 and report['elapsed_s'] > .3 and report['decoded_bytes'] > 0
            and report['profile_saved'])


def install_coco(coco, report):
    report.update(status='package', offline=True, user=True, opens=0, exits=0)
    coco.verify_deb(coco.DEB)
    require(not coco.installed())
    report['package_verified'] = True
    offset = coco.JOURNAL.stat().st_size if coco.JOURNAL.is_file() else 0
    report['status'] = 'store'
    store = subprocess.Popen(['ming-store', '--local-deb', str(coco.DEB)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    report.update(store_started=True, store_state='not_observed', status='install')
    start = time.monotonic()
    while time.monotonic() - start < 240:
        event = coco.journal_update(offset)
        if event:
            report['store_state'], report['store_named_coco'] = event
            break
        time.sleep(1)
    report.update(store_wait_s=int(time.monotonic() - start), store_installed=coco.installed())
    if not report['store_installed']:
        coco.diagnose_install(report)
        raise RuntimeError('install incomplete')
    report['installed'] = True
    time.sleep(4)
    # The transaction is completed. Close the local-review application normally.
    if store.poll() is None:
        for row in cmd('wmctrl', '-lp').splitlines():
            parts = row.split(None, 4)
            if len(parts) >= 3 and parts[2] == str(store.pid):
                cmd('wmctrl', '-i', '-c', parts[0])


def coexist(coco, report):
    env = env_for(PROFILE)
    with tempfile.TemporaryFile(dir=STATE) as log:
        program = coco.launcher({})
        original = subprocess.Popen([program], env=env, stdout=log, stderr=log)
        wid = coco.await_window(42)
        require(wid and coco.processes())
        native_report = {}
        ming, ming_wid = native_start(env, native_report)
        require(ming_wid != wid and coco.main_window() == wid and window(ming.pid) == ming_wid)
        sample(ming.pid, native_report)
        report['simultaneous_views'] = True
        close(ming, ming_wid)
        require(coco.main_window() == wid and coco.close(wid, original))
        report['independent_close'] = True


def profiles():
    config = PROFILE / 'config'
    return {str(p.relative_to(config)): digest(p) for name in ('CoCo Music', 'cocomusic')
            for p in (config / name).rglob('*') if p.is_file() and not p.is_symlink()
            and p.name in ('app-settings.json', 'coco.db', 'preferences.json')}


def remove(app, provider, label):
    """Exercise the normal installed Store controller and its bounded polkit action."""
    from gi.repository import Atspi
    Atspi.init()
    owner = runpy.run_path(str(ROOT / 'owner_guest.py'))
    controller = runpy.run_path('/usr/local/bin/ming-store')['StoreController']()
    policy = ElementTree.parse('/usr/share/polkit-1/actions/org.mingos.store.manage.policy')
    action = policy.find("./action[@id='org.mingos.store.manage']")
    message = action.findtext('message')
    require(message and action.findtext("annotate[@key='org.freedesktop.policykit.exec.path']") == '/usr/local/sbin/ming-store-control')
    requested = controller.create_transaction('remove', provider, app)
    command = controller.authorization_command('remove', requested['request_id'])
    require(command == ['/usr/local/bin/ming-authorized-action', 'store', 'remove', requested['request_id']]
            and requested['uid'] == os.getuid() and requested['app_id'] == app and requested['provider'] == provider)
    with tempfile.TemporaryFile(dir=STATE) as out:
        process = subprocess.Popen(command, stdout=out, stderr=out)
        submitted = False
        deadline = time.monotonic() + 140
        while process.poll() is None and time.monotonic() < deadline:
            if not submitted and owner['inspect_prompt'](message) == 'ready':
                request = Path(os.environ['XDG_RUNTIME_DIR']) / 'ming-os/store/requests' / (requested['request_id'] + '.json')
                require(request.is_file() and request.resolve() == request and request.stat().st_uid == os.getuid()
                        and request.stat().st_mode & 0o077 == 0 and json.loads(request.read_bytes()) == requested)
                mark_authorization(label)
                submitted = True
            time.sleep(.25)
        require(process.poll() == 0)
        out.seek(0)
        result = json.loads(out.read(65536).splitlines()[-1])
        require(result.get('ok') is True and result.get('state') == 'succeeded'
                and result.get('installed_state', {}).get('installed') is False)
    return submitted


def run(report, mode, scenario, coco):
    PROFILE.mkdir()
    time.sleep(19)
    report['stage'] = 'installed_identity'
    report['native_installed'] = package('ming-music', VERSION, 'all')
    report['original_absent_before'] = not coco.installed()
    require(report['native_installed'] and report['original_absent_before'])
    if scenario in ('coco', 'pair'):
        report['stage'] = 'coco_install'
        original = report['coco'] = {}
        try:
            install_coco(coco, original)
            report['stage'] = 'coco_playback'
            coco.cycles(original, mode, PROFILE)
            original['status'] = 'passed'
        except Exception:
            pass
        atomic_report(report)
    original_before = profiles()
    if scenario in ('tinglan', 'pair'):
        report['stage'] = 'tinglan_playback'
        tinglan = report['tinglan'] = {'opens': 0, 'exits': 0}
        try:
            native(coco, tinglan, mode)
        except Exception:
            pass
        atomic_report(report)
        report['stage'] = 'tinglan_ui'
        report['ui'] = {}
        try:
            ui_probe(report['ui'])
        except Exception:
            pass
        atomic_report(report)
    if scenario == 'pair':
        report['stage'] = 'coexistence'
        report['original_profile_unchanged_by_tinglan'] = bool(original_before and profiles() == original_before)
        report['coexistence'] = {}
        try:
            require(coco.installed() and not coco.processes())
            coexist(coco, report['coexistence'])
        except Exception:
            pass
    if scenario in ('tinglan', 'pair'):
        report['stage'] = 'tinglan_removal'
        try:
            before = data_files(PROFILE)
            report['tinglan_remove_prompt'] = remove('ming-music', 'debian-apt', 'tinglan')
            report['tinglan_removed'] = not package('ming-music', VERSION, 'all') and not DESKTOP.exists() and not LAUNCHER.exists()
            report['tinglan_data_retained'] = bool(before and before == data_files(PROFILE))
        except Exception:
            pass
    if scenario in ('coco', 'pair'):
        report['stage'] = 'coco_removal'
        try:
            before = profiles()
            report['coco_remove_prompt'] = remove('cocomusic', 'vendor-official', 'coco')
            report['coco_removed'] = not coco.installed() and not coco.BINARY.exists()
            report['coco_data_retained'] = bool(before and before == profiles())
        except Exception:
            pass
    report['stage'] = 'done'
    report['dpkg_clean'] = not cmd('dpkg', '--audit')


def main():
    mode, scenario, source = sys.argv[1:4]
    os.umask(0o077)
    os.environ['PATH'] = '/usr/local/bin:/usr/bin:/bin'
    require(sys.argv[4:] in ([], ['relay']))
    guarded(mode, scenario, source, relay=bool(sys.argv[4:]))
    if sys.argv[4:]:
        relay(mode, scenario, source)
        return
    STATE.mkdir(mode=0o700)
    # The old test module is copied to this private fixture only. No edits to it.
    sys.path.insert(0, str(ROOT))
    import coco_guest as coco
    coco.DEB = ROOT / 'cocomusic.deb'
    report = {'stage': 'session', 'offline': True, 'mode': mode, 'scenario': scenario}
    try:
        run(report, mode, scenario, coco)
    except Exception:
        pass
    atomic_report(report)
    (STATE / 'done').touch(exist_ok=False)


if __name__ == '__main__':
    if sys.argv[4:] == ['relay']:
        main()
    else:
        with open(os.devnull, 'wb') as null:
            os.dup2(null.fileno(), 1)
            os.dup2(null.fileno(), 2)
            main()
