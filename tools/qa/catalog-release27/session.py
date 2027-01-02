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
gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, Gio, GLib
from dialog_actions import SETUP_PACKAGES, perform_dialog_action, window_title
from PIL import Image, ImageDraw
from Xlib import X, Xatom, display, error
from Xlib.ext import res
from process_identity import application_error_details, diagnostic_arguments, owned_launch_paths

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
    tokens = shlex.split(entry['Exec'])
    require(bool(tokens) and shutil.which(tokens[0]) is not None, 'desktop executable unavailable on fixture PATH')
    try:
        info = Gio.DesktopAppInfo.new_from_filename(str(path))
    except TypeError as failure:
        raise RuntimeError('desktop AppInfo construction failed') from failure
    require(info and (info.should_show() or (file_only and info.get_boolean('NoDisplay')
            and not info.get_is_hidden() and (info.supports_files() or info.supports_uris())
            and set(item['file_mime_types']).issubset(info.get_supported_types() or ()))),
            'desktop entry is not available in the ordinary Ming Store launch path')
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
        executable = process.exe()
        try:
            arguments = process.cmdline()
        except psutil.Error:
            arguments = []
        try:
            directory = process.cwd()
        except psutil.Error:
            directory = None
        return owned_launch_paths(executable, arguments, directory, owned)
    except (OSError, psutil.Error):
        return False


def xresource_client_pid(conn, wid):
    """Query the actual X-server client PID, also for legacy Tk/X11 windows."""
    query = getattr(conn, 'res_query_client_ids', None)
    if query is None:
        return 0
    try:
        reply = query([{'client': int(wid), 'mask': res.LocalClientPIDMask}])
        pids = {int(entry.value[0]) for entry in reply.ids
                if entry.spec.mask & res.LocalClientPIDMask and len(entry.value) == 1
                and int(entry.value[0]) > 1}
        return next(iter(pids)) if len(pids) == 1 else 0
    except (AttributeError, KeyError, TypeError, ValueError, error.XError):
        return 0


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
            declared_pid = int(prop.value[0]) if prop and len(prop.value) else 0
            server_pid = xresource_client_pid(conn, wid)
            pid = server_pid or declared_pid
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
            entries[int(wid)] = {'pid': pid, 'pid_source': 'x-resource-client' if server_pid else 'net-wm-pid',
                                 'classes': classes, 'setup': setup,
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

    dialog_attempts = {}

    def handle_dialog(phase, window_id, row):
        if not row['pid'] or not process_owned(row['pid'], owned):
            return None
        title = window_title(conn, window_id)
        key = (phase, window_id, title)
        attempts, previous = dialog_attempts.get(key, (0, 0))
        now = time.monotonic()
        if attempts >= 2 or now - previous < 1.5:
            return None
        dialog_attempts[key] = (attempts + 1, now)
        target = OUT / ('%s-%s-%d.png' % (label, phase, len(dialog_attempts)*2 + attempts))
        try:
            action = perform_dialog_action(package, phase, conn, window_id, row['pid'], target, geometry, run)
        except (RuntimeError, error.XError):
            if window_id not in tree(conn):
                return None
            raise
        if action:
            dialog_attempts[key] = (2, now)
        return action

    def observed_primary():
        windows = primary()
        if package in SETUP_PACKAGES:
            dialogs = {window_id: row for window_id, row in matches().items() if not row['primary']}
            for window_id, row in dialogs.items():
                action = handle_dialog('setup', window_id, row)
                if action:
                    report.setdefault('verified_local_onboarding_actions', []).append(action)
                    return None
            if dialogs:
                # A main window behind an unhandled modal setup is not yet
                # available to the ordinary user. Preserve the actual modal
                # failure instead of counting the obscured main window.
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
    report['window_attribution'] = 'desktop-window-class'
    if process_owned(found[wid]['pid'], owned):
        report['window_attribution'] = ('x-resource-package-process' if found[wid]['pid_source'] == 'x-resource-client'
                                        else 'package-owned-executable')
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
            if package in {'mupdf', 'feh', 'nsxiv', 'imv', 'pdf-presenter-console'}:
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
        remaining = matches()
        if remaining and all(row['primary'] for row in remaining.values()):
            for window_id in remaining:
                run(['wmctrl', '-ic', hex(window_id)])

    def close_confirmed():
        remaining_windows = matches()
        for window_id, row in remaining_windows.items():
            if (not row['primary'] or window_id != wid) and process_owned(row['pid'], owned):
                action = handle_dialog('quit', window_id, row)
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
        'xresource_client_pids': sum(row['pid_source'] == 'x-resource-client' for row in windows.values()),
        'matching_desktop_classes': sum(bool(row['classes'] & classes) for row in windows.values()),
        'package_owned_processes': len(app_processes(owned)),
        'window_classes': sorted({value for row in windows.values() for value in row['classes']
                                  if re.fullmatch(r'[a-z0-9._+-]{1,128}', value)})[:32],
    }
    log.seek(0, os.SEEK_END)
    size = log.tell()
    log.seek(max(0, size - 128*1024))
    message = log.read(128*1024).decode('utf-8', errors='replace')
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
                                                       if re.search(pattern, message, re.IGNORECASE))
    diagnostics.update(application_error_details(message))
    # Capture the disposable, synthetic display even when no attributable
    # window exists. This review image is evidence of failure, not a pass.
    if not target.exists():
        run(['scrot', str(target)])
    if target.is_file():
        diagnostics['screen_sample_sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    return diagnostics


def direct_exec_diagnostic(path, fixture, owned, log, target):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read(str(path), encoding='utf-8')
    arguments = diagnostic_arguments(parser['Desktop Entry'], path, fixture, owned)
    result = {'diagnostic_only': True, 'counted_as_desktop_launch': False}
    if arguments is None:
        result['status'] = 'no-exact-package-owned-desktop-executable'
        return result
    result['status'] = 'executed-package-owned-desktop-executable'
    working_directory = parser['Desktop Entry'].get('Path') or None
    if working_directory and not Path(working_directory).is_absolute():
        result['status'] = 'unsupported-relative-working-directory'
        return result
    with subprocess.Popen(arguments, stdout=log, stderr=log, cwd=working_directory,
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
    Atspi.init()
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
                    if not app_processes(owned):
                        with tempfile.TemporaryFile() as direct_log:
                            target = OUT / f'{label}-direct.png'
                            try:
                                diagnostic = direct_exec_diagnostic(path, fixture, owned, direct_log, target)
                            except (OSError, ValueError, subprocess.SubprocessError) as diagnostic_error:
                                diagnostic = {'diagnostic_only': True, 'counted_as_desktop_launch': False,
                                              'status': type(diagnostic_error).__name__}
                            diagnostic['log'] = launch_diagnostics(conn, owned, classes, direct_log, target)
                            launch_report['direct_diagnostic'] = diagnostic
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
