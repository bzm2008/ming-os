"""Launch package-owned desktop entries twice in a fresh, offline X11 desktop."""
import configparser
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import psutil
from PIL import Image, ImageDraw
from Xlib import X, Xatom, display, error

UID = 10001
HOME = Path('/home/catalogfixture')
OUT = Path('/evidence/session')


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def run(args, timeout=10):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, universal_newlines=True, timeout=timeout)


def wait_until(probe, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(.25)
    return None


def guard():
    require(Path('/.dockerenv').is_file() and Path('/etc/ming-catalog-release27-disposable').is_file()
            and Path(__file__).resolve() == Path('/opt/catalog/session.py') and os.getuid() == os.geteuid() == UID
            and Path.home() == HOME and set(os.listdir('/sys/class/net')) == {'lo'},
            'private ordinary-user offline fixture required')


def package_entry(package):
    data = json.loads(Path('/usr/share/ming-os/store/catalog/debian-apt.json').read_text())
    item = next(row for row in data['applications'] if row['package_name'] == package
                and row.get('origin') == 'debian-main' and row.get('catalog_round') == '27-release')
    require(len(item['desktop_ids']) == 1, 'catalog identity has no unique entry')
    path = Path('/usr/share/applications') / item['desktop_ids'][0]
    owned = set(run(['dpkg-query', '-L', package]).stdout.splitlines())
    require(str(path) in owned and path.is_file(), 'desktop entry is not package-owned')
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read(str(path), encoding='utf-8')
    entry = parser['Desktop Entry']
    require(entry.get('Type') == 'Application' and not entry.getboolean('Hidden', fallback=False)
            and not entry.getboolean('NoDisplay', fallback=False) and 'Exec' in entry,
            'desktop entry is hidden or not an application')
    tokens = shlex.split(entry['Exec'])
    require(bool(tokens), 'no desktop executable')
    classes = {package.casefold(), path.stem.casefold(), Path(tokens[0]).name.casefold()}
    if entry.get('StartupWMClass'):
        classes.add(entry['StartupWMClass'].casefold())
    return path, owned, classes


def make_fixture(package):
    """Only generated non-personal material, and only for apps needing an input."""
    if package not in {'feh', 'nsxiv', 'imv', 'imview', 'mupdf', 'viewpdf.app', 'pdf-presenter-console',
                       'dspdfviewer', 'xine-ui', 'gmerlin', 'kylin-video'}:
        return None
    image = Image.new('RGB', (480, 320))
    draw = ImageDraw.Draw(image)
    for x, color in enumerate(('red', 'lime', 'blue')):
        draw.rectangle((x*160, 0, (x+1)*160-1, 319), fill=color)
    image.save(HOME / 'fixture.png')
    if package in {'mupdf', 'viewpdf.app', 'pdf-presenter-console', 'dspdfviewer'}:
        path = HOME / 'fixture.pdf'
        image.save(path, 'PDF')
        return path
    if package in {'xine-ui', 'gmerlin', 'kylin-video'}:
        path = HOME / 'fixture.mp4'
        result = run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-loop', '1', '-i', str(HOME/'fixture.png'),
                      '-t', '15', '-r', '10', '-an', '-threads', '2', '-c:v', 'mpeg4', '-pix_fmt', 'yuv420p', str(path)], 40)
        require(result.returncode == 0 and path.is_file(), 'synthetic video unavailable')
        return path
    return HOME / 'fixture.png'


def process_owned(pid, owned):
    try:
        process = psutil.Process(pid)
        if process.uids().real != UID:
            return False
        paths = [process.exe(), *process.cmdline()]
        # Exact owned file path, including scripts launched by interpreters.
        return any(value.startswith('/') and (value in owned or os.path.realpath(value) in owned)
                   for value in paths)
    except (OSError, psutil.Error):
        return False


def tree(conn):
    managed = conn.screen().root.get_full_property(conn.intern_atom('_NET_CLIENT_LIST'), Xatom.WINDOW)
    entries = {}
    for wid in managed.value if managed else ():
        try:
            window = conn.create_resource_object('window', wid)
            if window.get_attributes().map_state != X.IsViewable:
                continue
            geometry = window.get_geometry()
            if geometry.width < 120 or geometry.height < 80:
                continue
            classes = {value.casefold() for value in window.get_wm_class() or ()}
            prop = window.get_full_property(conn.intern_atom('_NET_WM_PID'), Xatom.CARDINAL)
            pid = int(prop.value[0]) if prop and len(prop.value) else 0
            transient = window.get_wm_transient_for()
            types = window.get_full_property(conn.intern_atom('_NET_WM_WINDOW_TYPE'), Xatom.ATOM)
            dialog = conn.intern_atom('_NET_WM_WINDOW_TYPE_DIALOG')
            # A transient dialog by itself does not establish a functioning app.
            entries[int(wid)] = {'pid': pid, 'classes': classes,
                                 'primary': transient is None and (not types or dialog not in types.value)}
        except (error.XError, TypeError, ValueError):
            continue
    return entries


def resource_sample():
    rss = 0
    cpu = 0.0
    for process in psutil.process_iter(['uids', 'memory_info', 'cpu_times']):
        try:
            if process.info['uids'].real == UID:
                rss += process.info['memory_info'].rss
                times = process.info['cpu_times']
                cpu += times.user + times.system
        except (psutil.Error, AttributeError, TypeError):
            continue
    return rss, cpu


def launch(conn, path, owned, classes, fixture, label):
    report = {'visible_primary_window': False, 'normal_window_close': False, 'passed': False}
    baseline = set(tree(conn))
    before_rss, before_cpu = resource_sample()
    started = time.monotonic()
    invocation = ['gio', 'launch', str(path)]
    if fixture:
        invocation.append(str(fixture))
    result = run(invocation, 20)
    report['desktop_launch_exit_code'] = result.returncode
    require(result.returncode == 0, 'desktop launch command failed')

    def matches():
        return {wid: row for wid, row in tree(conn).items() if wid not in baseline and
                (process_owned(row['pid'], owned) or (bool(row['classes'] & classes) and
                 (row['pid'] == 0 or process_uid(row['pid']) == UID)))}

    def primary():
        return {wid: row for wid, row in matches().items() if row['primary']}

    found = wait_until(primary, 40)
    require(bool(found), 'no attributable visible primary application window')
    report['first_window_seconds'] = round(time.monotonic() - started, 3)
    time.sleep(2)
    found = primary()
    require(bool(found), 'application window disappeared during observation')
    wid = next(iter(found))
    report['visible_primary_window'] = True
    report['window_attribution'] = 'package-owned-executable' if process_owned(found[wid]['pid'], owned) else 'desktop-window-class'
    after_rss, after_cpu = resource_sample()
    report['fixture_uid_rss_delta_bytes'] = max(0, after_rss - before_rss)
    report['fixture_uid_cpu_seconds_delta'] = round(max(0.0, after_cpu - before_cpu), 3)
    screenshot = OUT / f'{label}.png'
    run(['wmctrl', '-ia', hex(wid)])
    require(run(['scrot', str(screenshot)]).returncode == 0 and screenshot.is_file(), 'screenshot unavailable')
    with Image.open(screenshot) as image:
        require(image.size == (1024, 768), 'unexpected capture geometry')
    report['screenshot_sha256'] = hashlib.sha256(screenshot.read_bytes()).hexdigest()
    for window_id in matches():
        run(['wmctrl', '-ic', hex(window_id)])
    require(wait_until(lambda: not matches(), 15), 'application did not close normally')
    report['normal_window_close'] = True
    report['passed'] = True
    return report


def process_uid(pid):
    try:
        return psutil.Process(pid).uids().real
    except psutil.Error:
        return None


def main():
    guard()
    package, stage = sys.argv[1:]
    require(stage in {'initial', 'post-update'}, 'invalid test phase')
    report = {'package': package, 'stage': stage, 'offline': True, 'ordinary_user': True,
              'passed': False, 'launches': []}
    wm = conn = None
    try:
        path, owned, classes = package_entry(package)
        config = HOME / '.config'
        report['home_owned_by_fixture'] = HOME.stat().st_uid == UID
        report['config_owned_by_fixture'] = config.is_dir() and config.stat().st_uid == UID
        report['evidence_dir_writable'] = os.access(str(OUT), os.W_OK)
        require(report['home_owned_by_fixture'] and report['config_owned_by_fixture']
                and report['evidence_dir_writable'], 'private user or evidence directories not accessible')
        initialized = run(['xdg-user-dirs-update'])
        report['user_dirs_init_exit_code'] = initialized.returncode
        require(initialized.returncode == 0 and (config / 'user-dirs.dirs').is_file(),
                'private user folders failed to initialize')
        fixture = make_fixture(package)
        wm = subprocess.Popen(['openbox'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(wait_until(lambda: run(['wmctrl', '-m']).returncode == 0, 8), 'window manager unavailable')
        conn = display.Display()
        for index in (1, 2):
            report['launches'].append(launch(conn, path, owned, classes, fixture, f'{stage}-{index}'))
        report['passed'] = all(result['passed'] for result in report['launches']) and len(report['launches']) == 2
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, StopIteration) as error:
        report['failure'] = str(error) if type(error) is RuntimeError else type(error).__name__
    finally:
        if conn:
            conn.close()
        if wm and wm.poll() is None:
            wm.terminate()
        (OUT / (stage + '.json')).write_text(json.dumps(report, indent=2) + '\n')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
