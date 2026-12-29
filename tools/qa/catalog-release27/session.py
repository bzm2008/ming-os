"""Launch package-owned desktop entries twice in a fresh, offline X11 desktop."""
import configparser
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import struct
import sys
import tempfile
import time
import wave

import gi
import psutil
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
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
    file_only = (item.get('launch_mode') == 'open-file' and item.get('file_mime_types')
                 and set(item['file_mime_types']).issubset(entry.get('MimeType', '').split(';')))
    require(entry.get('Type') == 'Application' and not entry.getboolean('Hidden', fallback=False)
            and (not entry.getboolean('NoDisplay', fallback=False) or file_only) and 'Exec' in entry,
            'desktop entry is hidden or not an application')
    info = Gio.DesktopAppInfo.new_from_filename(str(path))
    require(info and (info.should_show() or (file_only and info.get_boolean('NoDisplay')
            and not info.get_is_hidden() and (info.supports_files() or info.supports_uris())
            and set(item['file_mime_types']).issubset(info.get_supported_types() or ()))),
            'desktop entry is not available in the ordinary Ming Store launch path')
    tokens = shlex.split(entry['Exec'])
    require(bool(tokens), 'no desktop executable')
    classes = {package.casefold(), path.stem.casefold(), Path(tokens[0]).name.casefold()}
    if entry.get('StartupWMClass'):
        classes.add(entry['StartupWMClass'].casefold())
    # TkGate's ordinary Tcl/Tk window exposes the installed script name as
    # its WM_CLASS and omits an attributable EWMH PID. Confirm that exact
    # script belongs to its required Debian data package, and later require
    # the actual package-owned TkGate executable's lifetime as well.
    if package == 'tkgate' and '/usr/bin/tkgate' in owned:
        script = '/usr/share/tkgate/scripts/tkgate.tcl'
        proof = run(['dpkg-query', '-S', script])
        if proof.returncode == 0 and proof.stdout.strip() == 'tkgate-data: ' + script:
            classes.add(Path(script).name.casefold())
    if package == 'transcriber' and '/usr/bin/transcriber' in owned:
        classes.add('main.tcl')
    if package == 'links2' and '/usr/bin/links2' in owned:
        # The graphical Links application uses the exact legacy WM_CLASS
        # `links`, confirmed by the actual historical post-update window.
        classes.add('links')
    return path, owned, classes


def make_fixture(package):
    """Only generated non-personal material, and only for apps needing an input."""
    if package == 'transcriber':
        path = HOME / 'fixture.wav'
        # An original constant-frequency technical test signal, not music or
        # any external audio. Alternate tone/silence to make a visible waveform.
        samples = [int(3000*math.sin(2*math.pi*440*n/16000)) if n//4000 % 2 == 0 else 0
                   for n in range(32000)]
        with wave.open(str(path), 'wb') as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(16000)
            stream.writeframes(struct.pack('<' + 'h'*len(samples), *samples))
        return path
    if package in {'links2', 'vimb'}:
        path = HOME / 'fixture.html'
        path.write_text('<!doctype html><html><head><title>Ming local page</title></head>'
                        '<body><h1>Ming Local Test Page</h1><table><tr>'
                        '<td bgcolor="red" width="140" height="120">Red</td>'
                        '<td bgcolor="lime" width="140" height="120">Green</td>'
                        '<td bgcolor="blue" width="140" height="120">Blue</td>'
                        '</tr></table></body></html>', encoding='utf-8')
        return path
    if package not in {'feh', 'nsxiv', 'imv', 'imview', 'mupdf', 'viewpdf.app', 'pdf-presenter-console',
                       'dspdfviewer', 'xine-ui', 'gmerlin'}:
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
    if package in {'xine-ui', 'gmerlin'}:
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
            title = window.get_wm_name()
            # Only the exact synthetic first-run dialogs observed in real QA
            # are classified. Never use an arbitrary title as app identity.
            setup = None
            if title == 'Claws Mail Setup Wizard' and 'claws-mail' in classes:
                setup = 'claws-mail-onboarding'
            elif title == 'Session preferences - New session' and 'x2goclient' in classes:
                setup = 'x2go-empty-session'
            entries[int(wid)] = {'pid': pid, 'classes': classes, 'setup': setup,
                                 'primary': transient is None and (not types or dialog not in types.value)}
        except (error.XError, TypeError, ValueError):
            continue
    return entries


def app_processes(owned):
    """Identify executable or script paths owned by the actual Debian package."""
    result = {}
    for process in psutil.process_iter(['pid', 'create_time']):
        try:
            if process_owned(process.pid, owned):
                result[process.pid] = process.info['create_time']
        except (psutil.Error, KeyError):
            continue
    return result


def process_alive(pid, started):
    try:
        process = psutil.Process(pid)
        return process.create_time() == started and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True


def geometry(wid):
    result = run(['xwininfo', '-id', hex(wid)])
    values = {}
    fields = ('Absolute upper-left X', 'Absolute upper-left Y', 'Width', 'Height')
    for line in result.stdout.splitlines():
        key, separator, value = line.partition(':')
        if separator and key.strip() in fields:
            values[key.strip()] = int(value.strip())
    require(result.returncode == 0 and len(values) == len(fields), 'application window geometry unavailable')
    x, y, width, height = (values[field] for field in fields)
    visible_width = max(0, min(1024, x + width) - max(0, x))
    visible_height = max(0, min(768, y + height) - max(0, y))
    return {'x': x, 'y': y, 'width': width, 'height': height,
            'visible_width': visible_width, 'visible_height': visible_height,
            'fits_screen': visible_width == width and visible_height == height}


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


def verified_onboarding(package, conn, wid, label):
    """Perform only visually verified, known local first-run choices."""
    if package not in {'krusader', 'noblenote', 'kphotoalbum', 'minizinc-ide'}:
        return None
    target = OUT / f'{label}-setup.png'
    if target.exists():
        return None
    box = geometry(wid)
    if not box['fits_screen']:
        return None
    window = conn.create_resource_object('window', wid)
    title = (window.get_wm_name() or '').casefold()
    if package == 'minizinc-ide':
        if title != 'automatic check for updates':
            return None
    elif package not in title:
        return None
    if package == 'krusader' and not ('信息' in title or 'information' in title):
        return None
    if package == 'noblenote' and title != 'welcome to noblenote':
        return None
    with tempfile.TemporaryDirectory(prefix='catalog-onboarding-') as directory:
        image = Path(directory) / 'screen.png'
        if run(['scrot', str(image)]).returncode != 0:
            return None
        with Image.open(image) as screenshot:
            x, y = box['x'], box['y']
            screenshot.crop((x, y, x + box['width'], y + box['height'])).save(target)
    ocr = run(['tesseract', str(target), 'stdout', '-l', 'chi_sim+eng', '--psm', '6'], 20)
    if ocr.returncode != 0:
        return None
    text = re.sub(r'\s+', '', ocr.stdout).casefold()
    if package == 'minizinc-ide':
        if not all(token in text for token in ('minizincide', 'googleanalytics', 'automaticupdatecheck')):
            return None
        tsv = run(['tesseract', str(target), 'stdout', '-l', 'eng', '--psm', '6', 'tsv'], 20)
        words = [line.split('\t', 11) for line in tsv.stdout.splitlines()]
        no_buttons = [word for word in words if len(word) == 12 and word[0] == '5' and word[11].casefold() == 'no']
        if tsv.returncode != 0 or len(no_buttons) != 1:
            return None
        left, top, width, height = map(int, no_buttons[0][6:10])
        run(['wmctrl', '-ia', hex(wid)])
        if run(['xdotool', 'getactivewindow']).stdout.strip() != str(wid):
            return None
        require(run(['xdotool', 'mousemove', '--sync', str(box['x']+left+width//2),
                     str(box['y']+top+height//2), 'click', '1']).returncode == 0,
                'could not decline optional update telemetry')
        return {'action': 'decline-MiniZinc-optional-update-telemetry',
                'screenshot_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                'no_account_or_license_accepted': True}
    # A generic OK button is never sufficient evidence. Licenses, consent,
    # login, billing and privacy dialogs must remain untouched by this lane.
    forbidden = ('license', 'agreement', 'termsandconditions', 'privacy', 'signin', 'login', 'payment',
                 '许可', '协议', '隐私', '登录', '付款', '购买')
    if any(word in text for word in forbidden):
        return None
    if package == 'krusader':
        verified = ('krusader' in text and 'konfigurator' in text and 'ok' in text and
                    ('首次运行' in text or 'firsttime' in text) and ('欢迎' in text or 'welcome' in text))
        action = 'acknowledge-known-Krusader-local-tool-setup'
    elif package == 'noblenote':
        verified = all(token in text for token in ('welcometonoblenote', 'directory', '/home/catalogfixture/noblenote', 'ok'))
        action = 'select-synthetic-default-nobleNote-directory'
    else:
        verified = ('welcometokphotoalbum' in text and 'createmyowndatabase' in text and
                    ('创建我的数据库' in text or 'create' in text))
        action = 'open-local-KPhotoAlbum-database-selection'
    if not verified:
        return None
    run(['wmctrl', '-ia', hex(wid)])
    active = run(['xdotool', 'getactivewindow']).stdout.strip()
    if active != str(wid) or wid not in tree(conn):
        return None
    require(run(['xdotool', 'key', 'Return']).returncode == 0, 'verified local setup action failed')
    return {'action': action, 'screenshot_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
            'no_account_or_license_accepted': True}


def verified_quit_prompt(package, conn, wid, label):
    """Confirm only the apps' known local-save or normal-exit questions."""
    if package not in {'gworldclock', 'wiredpanda'}:
        return None
    target = OUT / f'{label}-quit.png'
    if target.exists():
        return None
    box = geometry(wid)
    if not box['fits_screen']:
        return None
    window = conn.create_resource_object('window', wid)
    title = str(window.get_wm_name() or '').casefold()
    if package == 'wiredpanda' and not ('exit' in title and 'wiredpanda' in title):
        return None
    with tempfile.TemporaryDirectory(prefix='catalog-quit-') as directory:
        image = Path(directory) / 'screen.png'
        if run(['scrot', str(image)]).returncode != 0:
            return None
        with Image.open(image) as screenshot:
            x, y = box['x'], box['y']
            screenshot.crop((x, y, x + box['width'], y + box['height'])).save(target)
    ocr = run(['tesseract', str(target), 'stdout', '-l', 'chi_sim+eng', '--psm', '6', 'tsv'], 20)
    if ocr.returncode != 0:
        return None
    words = []
    for line in ocr.stdout.splitlines():
        fields = line.split('\t', 11)
        if len(fields) == 12 and fields[0] == '5' and fields[11].strip():
            words.append(fields)
    text = ''.join(word[11].casefold() for word in words)
    forbidden = ('license', 'agreement', 'termsandconditions', 'privacy', 'signin', 'login', 'payment',
                 '许可', '协议', '隐私', '登录', '付款', '购买')
    if any(word in text for word in forbidden):
        return None
    if package == 'gworldclock':
        # Debian main.c worldclock_quit: save the local modified timezone list.
        verified = 'saveyourmodifiedzonelist' in text and 'cancel' in text and 'no' in text
        action = 'save-synthetic-local-timezone-list-and-quit'
    else:
        # Debian MainWindow::closeEvent: explicit normal exit confirmation.
        verified = 'areyousure' in text and 'cancel' in text
        action = 'confirm-normal-WiRedPanda-exit'
    matches = [word for word in words if word[11].casefold() in {'yes', '是'}]
    if not verified or len(matches) != 1:
        return None
    button = matches[0]
    left, top, width, height = map(int, button[6:10])
    require(width > 0 and height > 0, 'quit button geometry unavailable')
    run(['wmctrl', '-ia', hex(wid)])
    if run(['xdotool', 'getactivewindow']).stdout.strip() != str(wid) or wid not in tree(conn):
        return None
    x, y = box['x'] + left + width//2, box['y'] + top + height//2
    require(run(['xdotool', 'mousemove', '--sync', str(x), str(y), 'click', '1']).returncode == 0,
            'verified normal quit action failed')
    return {'action': action, 'screenshot_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
            'no_account_or_license_accepted': True}


def launch_desktop(path, fixture, log):
    # Match the real installed Store's DesktopAppInfo.launch() entry point.
    # Redirect descriptors only during the asynchronous launch, so the actual
    # application can write diagnostics without blocking a subprocess pipe.
    info = Gio.DesktopAppInfo.new_from_filename(str(path))
    require(info is not None, 'desktop entry could not be loaded by Gio')
    files = [Gio.File.new_for_path(str(fixture))] if fixture else []
    stdout, stderr = os.dup(1), os.dup(2)
    try:
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
        return info.launch(files, None)
    except GLib.Error as exc:
        raise RuntimeError('desktop AppInfo launch failed') from exc
    finally:
        os.dup2(stdout, 1)
        os.dup2(stderr, 2)
        os.close(stdout)
        os.close(stderr)


def launch(package, conn, path, owned, classes, fixture, label, report, log):
    report.update({'visible_primary_window': False, 'normal_window_close': False,
              'normal_application_exit': False, 'passed': False})
    baseline = set(tree(conn))
    original_processes = app_processes(owned)
    before_rss, before_cpu = resource_sample()
    started = time.monotonic()
    report['desktop_launch_method'] = 'Gio.DesktopAppInfo.launch'
    report['desktop_launch_accepted'] = launch_desktop(path, fixture, log)
    require(report['desktop_launch_accepted'], 'desktop launch request declined')

    def matches():
        return {wid: row for wid, row in tree(conn).items() if wid not in baseline and
                (process_owned(row['pid'], owned) or (bool(row['classes'] & classes) and
                 (row['pid'] == 0 or process_uid(row['pid']) == UID)))}

    def primary():
        return {wid: row for wid, row in matches().items() if row['primary'] or
                (row['setup'] == 'claws-mail-onboarding' and path.stem == 'claws-mail'
                 and process_owned(row['pid'], owned))}

    def observed_primary():
        windows = primary()
        for window_id, row in matches().items():
            if not row['primary'] and process_owned(row['pid'], owned):
                action = verified_onboarding(package, conn, window_id, label)
                if action:
                    report.setdefault('verified_local_onboarding_actions', []).append(action)
                    return None
        if not windows and time.monotonic() - started > 15 and not app_processes(owned):
            raise RuntimeError('desktop launched but package process exited or never started')
        return windows

    found = wait_until(observed_primary, 40)
    require(bool(found), 'no attributable visible primary application window')
    report['first_window_seconds'] = round(time.monotonic() - started, 3)
    time.sleep(2)
    found = primary()
    require(bool(found), 'application window disappeared during observation')
    wid = next(iter(found))
    report['geometry'] = geometry(wid)
    require(report['geometry']['visible_width'] >= 120 and report['geometry']['visible_height'] >= 80,
            'application window unavailable on the screen')
    report['visible_primary_window'] = True
    report['first_run_setup_only'] = found[wid]['setup'] == 'claws-mail-onboarding'
    report['fixture_input'] = fixture.name if fixture else None
    report['window_attribution'] = 'package-owned-executable' if process_owned(found[wid]['pid'], owned) else 'desktop-window-class'
    processes = {pid: started for pid, started in app_processes(owned).items() if pid not in original_processes}
    for row in found.values():
        pid = row['pid']
        if pid > 0 and process_uid(pid) == UID and pid not in original_processes:
            try:
                processes[pid] = psutil.Process(pid).create_time()
            except psutil.Error:
                pass
    report['identified_application_processes'] = len(processes)
    require(bool(processes), 'application process identity could not be tracked for restart')
    after_rss, after_cpu = resource_sample()
    report['fixture_uid_rss_delta_bytes'] = max(0, after_rss - before_rss)
    report['fixture_uid_cpu_seconds_delta'] = round(max(0.0, after_cpu - before_cpu), 3)
    screenshot = OUT / f'{label}.png'
    run(['wmctrl', '-ia', hex(wid)])
    require(run(['scrot', str(screenshot)]).returncode == 0 and screenshot.is_file(), 'screenshot unavailable')
    with Image.open(screenshot) as image:
        require(image.size == (1024, 768), 'unexpected capture geometry')
        if fixture and fixture.suffix in {'.html', '.pdf', '.png', '.mp4'}:
            counts = [0, 0, 0]
            for pixel in image.convert('RGB').getdata():
                for channel in range(3):
                    if pixel[channel] > 170 and max(pixel[(channel+1)%3], pixel[(channel+2)%3]) < 90:
                        counts[channel] += 1
            report['local_file_fixture_colours_visible'] = min(counts) >= 1000
            if fixture.suffix == '.html':
                report['local_page_fixture_colours_visible'] = report['local_file_fixture_colours_visible']
            if package in {'mupdf', 'feh', 'pdf-presenter-console'}:
                require(report['local_file_fixture_colours_visible'], 'file-viewer synthetic content not observed')
    report['screenshot_sha256'] = hashlib.sha256(screenshot.read_bytes()).hexdigest()
    # Dismiss the observed blank account/session setup using Cancel, never
    # submit credentials or accept a license. Close transient windows before
    # their parent to avoid sending quit shortcuts behind a modal dialog.
    for window_id, row in matches().items():
        if row['setup'] and process_owned(row['pid'], owned):
            run(['wmctrl', '-ia', hex(window_id)])
            run(['xdotool', 'key', 'Escape'])
            time.sleep(.5)
    for window_id, row in matches().items():
        if not row['primary']:
            run(['wmctrl', '-ic', hex(window_id)])
    time.sleep(1)
    remaining = matches()
    if remaining:
        # Prefer explicit Quit so a tray application has an opportunity to
        # exit rather than merely hiding its primary window.
        primary_id = next(iter(remaining))
        run(['wmctrl', '-ia', hex(primary_id)])
        run(['xdotool', 'key', 'ctrl+q'])
        time.sleep(1)
        if package not in {'gworldclock', 'wiredpanda'}:
            for window_id in matches():
                run(['wmctrl', '-ic', hex(window_id)])
        elif set(matches()) == {wid}:
            run(['wmctrl', '-ic', hex(wid)])

    def close_confirmed():
        remaining_windows = matches()
        for window_id, row in remaining_windows.items():
            if (not row['primary'] or window_id != wid) and process_owned(row['pid'], owned):
                action = verified_quit_prompt(package, conn, window_id, label)
                if action:
                    report.setdefault('verified_normal_quit_actions', []).append(action)
                    return False
        return not remaining_windows

    require(wait_until(close_confirmed, 15), 'application window did not close normally')
    report['normal_window_close'] = True
    require(wait_until(lambda: not any(process_alive(pid, created) for pid, created in processes.items()), 15),
            'primary application process remained running after window close')
    report['normal_application_exit'] = True
    report['passed'] = True
    return report


def launch_diagnostics(conn, owned, classes, log, target):
    windows = tree(conn)
    diagnostics = {
        'visible_managed_windows': len(windows),
        'package_owned_window_pids': sum(process_owned(row['pid'], owned) for row in windows.values()),
        'matching_desktop_classes': sum(bool(row['classes'] & classes) for row in windows.values()),
        'package_owned_processes': len(app_processes(owned)),
        'window_classes': sorted({value for row in windows.values() for value in row['classes']
                                  if re.fullmatch(r'[a-z0-9._+-]{1,128}', value)})[:32],
    }
    log.seek(0, os.SEEK_END)
    size = log.tell()
    log.seek(max(0, size - 128*1024))
    message = log.read(128*1024).decode('utf-8', errors='replace').casefold()
    patterns = {
        'display': r'cannot open display|could not connect to display|xcb connection',
        'qt_platform': r'platform plugin|qt.qpa|libxcb.*not found',
        'missing_library': r'cannot open shared object|undefined symbol|not found',
        'dbus': r'dbus|d-bus', 'locale': r'locale|encoding', 'permission': r'permission denied|not permitted',
        'crash': r'segmentation fault|segfault|aborted|assertion.*failed|fatal',
        'graphics': r'failed to create.*context|egl|opengl|libgl error',
        'configuration': r'configuration|config.*failed|first.run',
    }
    diagnostics['application_log_categories'] = sorted(name for name, pattern in patterns.items()
                                                       if re.search(pattern, message))
    diagnostics['missing_shared_libraries'] = sorted(set(re.findall(
        r'([a-z0-9_.+-]+\.so(?:\.\d+)*):\s*cannot open shared', message)))[:20]
    # Capture the disposable, synthetic display even when no attributable
    # window exists. This review image is evidence of failure, not a pass.
    if not target.exists():
        run(['scrot', str(target)])
    if target.is_file():
        diagnostics['screen_sample_sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    return diagnostics


def direct_exec_diagnostic(package, path, owned, log, target):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read(str(path), encoding='utf-8')
    tokens = shlex.split(parser['Desktop Entry']['Exec'])
    executable = shutil.which(tokens[0]) if tokens else None
    result = {'diagnostic_only': True, 'counted_as_desktop_launch': False}
    reviewed = {'cherrytree': (['--new_window', '%f'], ['--new_window']),
                'kylin-video': (['%U'], []), 'kernelshark': ([], [])}
    expected, arguments = reviewed[package]
    if not executable or executable not in owned or tokens[1:] != expected:
        result['status'] = 'unexpected-desktop-entry'
        return result
    with subprocess.Popen([executable, *arguments], stdout=log, stderr=log,
                          stdin=subprocess.DEVNULL) as process:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and process.poll() is None:
            time.sleep(.25)
        result['exit_code'] = process.poll()
        result['process_still_running_after_10s'] = process.poll() is None
        if process.poll() is None:
            run(['scrot', str(target)])
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        if target.is_file():
            result['diagnostic_screenshot_sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    return result


def process_uid(pid):
    try:
        return psutil.Process(pid).uids().real
    except psutil.Error:
        return None


def main():
    guard()
    package, stage = sys.argv[1:]
    require(stage in {'initial', 'post-update'}, 'invalid test phase')
    factor = os.environ.get('GDK_SCALE', '1')
    require(factor in {'1', '2'} and os.environ.get('QT_SCALE_FACTOR', '1') == factor,
            'unexpected toolkit scale fixture')
    report = {'package': package, 'stage': stage, 'offline': True, 'ordinary_user': True,
              'requested_toolkit_scale_percent': int(factor) * 100, 'fixture_screen_pixels': [1024, 768],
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
            launch_report = {}
            report['launches'].append(launch_report)
            label = f'{stage}-{index}'
            with tempfile.TemporaryFile() as app_log:
                try:
                    launch(package, conn, path, owned, classes, fixture, label, launch_report, app_log)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as failure:
                    launch_report['failure'] = str(failure) if type(failure) is RuntimeError else type(failure).__name__
                    observed = OUT / f'{label}.png'
                    target = OUT / f'{label}-failure.png' if observed.exists() else observed
                    launch_report['diagnostics'] = launch_diagnostics(conn, owned, classes, app_log, target)
                    if package in {'cherrytree', 'kylin-video', 'kernelshark'} and not app_processes(owned):
                        with tempfile.TemporaryFile() as direct_log:
                            target = OUT / f'{label}-direct.png'
                            launch_report['direct_diagnostic'] = direct_exec_diagnostic(package, path, owned, direct_log, target)
                            launch_report['direct_diagnostic']['log'] = launch_diagnostics(
                                conn, owned, classes, direct_log, target)
                    if package == 'kylin-video':
                        # Debian source sends its startup messages to this
                        # specific synthetic fixture log rather than stderr.
                        log_path = HOME / '.cache/kylin-video/kylin-video.log'
                        if log_path.is_file() and not log_path.is_symlink() and log_path.resolve() == log_path:
                            with log_path.open('rb') as native_log:
                                native_log.seek(max(0, log_path.stat().st_size - 128*1024))
                                message = native_log.read(128*1024).decode('utf-8', errors='replace').casefold()
                            launch_report['kylin_log_categories'] = [label for label, pattern in {
                                'graphics': r'mpv|egl|opengl|libgl|glcontext', 'dbus': r'dbus|d-bus',
                                'configuration': r'config|gsettings|schema', 'failure': r'error|failed|fatal',
                                'permission': r'permission|not permitted|denied',
                            }.items() if re.search(pattern, message)]
                    raise

        report['passed'] = (len(report['launches']) == 2 and all(
            result['passed'] and result['normal_application_exit'] for result in report['launches']))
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
