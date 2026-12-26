"""A bounded settings round trip for the installed, offline visual QA account."""
import ctypes
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import time


GUARD = '/usr/lib/ming-os/visual-guard.py'
CACHE = Path('/home/mingtester/.cache')
REPORT = CACHE / 'ming-visual-display.json'
CONFIG = Path('/home/mingtester/.config/ming/settings.json')
SETTINGS = '/usr/local/bin/ming-settings'
SCHEMA = 'org.gnome.desktop.interface'
KEY = 'text-scaling-factor'
BASE = (1280, 800)
SMALL = (1024, 768)
HOLD = 44
PREFS = {'appearance.theme': 'dark', 'dock.size_mode': 'compact'}


def check(value):
    if not value:
        raise RuntimeError('unexpected visual test environment')


def display():
    result = subprocess.run(['/usr/bin/xrandr', '--current'], check=True, timeout=5,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=dict(os.environ, LC_ALL='C'), universal_newlines=True)
    return parse_display(result.stdout)


def parse_display(text):
    # A single connected output at the origin. Never create or force a modeline.
    current = re.search(r'^Screen 0: .*current (\d+) x (\d+),', text, re.M)
    connected = re.findall(r'^(\S+) connected\b', text, re.M)
    check(current and len(connected) == 1 and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,39}', connected[0]))
    size = int(current[1]), int(current[2])
    check(size in (BASE, SMALL))
    head = re.search('^' + re.escape(connected[0]) +
                     r' connected (?:primary )?%dx%d\+0\+0 .*' % size, text, re.M)
    check(head)
    modes = set()
    for line in text[head.end():].splitlines()[1:]:
        if not line.startswith((' ', '\t')):
            break
        match = re.match(r'\s+(\d+)x(\d+)\s+[0-9]', line)
        if match:
            modes.add((int(match[1]), int(match[2])))
    return connected[0], size, {BASE, SMALL}.issubset(modes)


def set_mode(output, size):
    check(size in (BASE, SMALL) and display() == (output, BASE if size == SMALL else SMALL, True))
    subprocess.run(['/usr/bin/xrandr', '--output', output, '--mode', '%dx%d' % size], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=7)
    check(display() == (output, size, True))


def composited():
    # Read only the standard compositor ownership bit. No X events or window data.
    x = ctypes.CDLL('libX11.so.6')
    ptr, atom = ctypes.c_void_p, ctypes.c_ulong
    x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [ctypes.c_char_p], ptr
    x.XInternAtom.argtypes, x.XInternAtom.restype = [ptr, ctypes.c_char_p, ctypes.c_int], atom
    x.XGetSelectionOwner.argtypes, x.XGetSelectionOwner.restype = [ptr, atom], atom
    x.XCloseDisplay.argtypes = [ptr]
    conn = x.XOpenDisplay(None)
    check(conn)
    try:
        cm = x.XInternAtom(conn, b'_NET_WM_CM_S0', 1)
        return bool(cm and x.XGetSelectionOwner(conn, cm))
    finally:
        x.XCloseDisplay(conn)


def original_keys(data):
    return {key: data.get(key, data.get(section, {}).get(name))
            for key in PREFS for section, name in [key.split('.')]}


def restore_preferences(read, previous):
    # Restore absent keys as absent. Merge unrelated changes using the product's lock.
    lock = os.open(str(CONFIG) + '.lock', os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(lock, 'r') as fp:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = read(CONFIG)
        for key in PREFS:
            section, name = key.split('.')
            if key in previous:
                data[key] = previous[key]
            else:
                data.pop(key, None)
            group = data.setdefault(section, {})
            if name in previous.get(section, {}):
                group[name] = previous[section][name]
            else:
                group.pop(name, None)
            if not group and section not in previous:
                del data[section]
        with tempfile.NamedTemporaryFile(mode='w', dir=CONFIG.parent, encoding='utf-8', delete=False) as out:
            json.dump(data, out, allow_nan=False, ensure_ascii=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, CONFIG)
        check(read(CONFIG) == data and original_keys(data) == original_keys(previous))


def exercise(report):
    # Use Ming Settings' native save API without constructing a window or launching a command.
    settings = runpy.run_path(SETTINGS)
    read, write = settings['read_preferences'], settings['save_preference']
    check(settings['native_config']('settings.json') == CONFIG)
    previous = read(CONFIG)
    original = original_keys(previous)
    check(original['appearance.theme'] in (None, 'auto', 'light') and
          original['dock.size_mode'] in (None, 'normal', 'auto'))
    gio = settings['Gio']
    schema = gio.SettingsSchemaSource.get_default().lookup(SCHEMA, True)
    check(schema and schema.has_key(KEY))
    text = gio.Settings.new_full(schema, None, None)
    prior = text.get_user_value(KEY)
    check(text.is_writable(KEY) and text.get_double(KEY) == 1.0)
    output, size, small = display()
    check(size == BASE)
    report['mode_1024'] = small
    start = time.monotonic()

    def sample(expected, enlarged):
        prefs = original_keys(read(CONFIG))
        name, geometry, _ = display()
        factor = gio.Settings.new_full(schema, None, None).get_double(KEY)
        active = composited()
        report['samples'].append([
            round((time.monotonic()-start)*1000), *geometry, round(factor*100),
            int(prefs['appearance.theme'] == 'dark'), int(prefs['dock.size_mode'] == 'compact'),
            int(active)])
        check(name == output and geometry == expected and active
              and factor == (2.0 if enlarged else 1.0) and prefs == (PREFS if enlarged else original))

    def hold(geometry):
        # Keep each phase stable through multiple independent QMP observations.
        time.sleep(2)
        sample(geometry, True)
        time.sleep(HOLD)
        sample(geometry, True)

    sample(BASE, False)
    try:
        for key, value in PREFS.items():
            write(CONFIG, key, value)
        check(text.set_double(KEY, 2.0))
        gio.Settings.sync()
        hold(BASE)
        if small:
            set_mode(output, SMALL)
            hold(SMALL)
    finally:
        try:
            if small and display()[1] == SMALL:
                set_mode(output, BASE)
        finally:
            try:
                if prior is None:
                    text.reset(KEY)
                else:
                    check(text.set_value(KEY, prior))
                gio.Settings.sync()
                check(text.get_user_value(KEY) == prior)
            finally:
                restore_preferences(read, previous)
    time.sleep(2)
    sample(BASE, False)
    report['restored'] = True


def main():
    if (sys.platform != 'linux' or not sys.flags.isolated or os.getuid() < 1000
            or os.getenv('HOME') != str(CACHE.parent) or not runpy.run_path(GUARD)['permitted']()):
        return
    receipt = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    if (receipt.get('source_commit') != '@SOURCE_COMMIT@' or REPORT.exists()
            or CONFIG.parent.resolve(strict=True) != CONFIG.parent
            or CONFIG.parent.stat().st_uid != os.getuid()
            or CONFIG.is_symlink() or not CONFIG.is_file() or CONFIG.stat().st_uid != os.getuid()):
        return
    os.umask(0o077)
    with REPORT.open('x', encoding='ascii') as fp:
        report = dict(mode_1024=False, restored=False, samples=[])
        try:
            # The host first confirms a settled, freshly signed-in 100% desktop.
            time.sleep(20)
            exercise(report)
        finally:
            json.dump(report, fp)


if __name__ == '__main__':
    main()
