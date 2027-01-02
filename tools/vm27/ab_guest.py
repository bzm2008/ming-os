"""One-shot X11 measurements. Never installed on the ISO."""
import json
import math
import os
from pathlib import Path
import pwd
import re
import runpy
import subprocess
import sys
from time import monotonic, sleep

ROOT = Path('/usr/local/lib/ming-qa-ab')
HOME = Path('/home/mingtester')
OUT = HOME / '.cache/ming-qa-ab'
PRIMARY = ('search', 'files', 'settings', 'store', 'papyrus', 'music', 'tea', 'recorder', 'browser')
OTHER = ('terminal', 'calculator', 'notes', 'calendar', 'photos', 'archive', 'video', 'print',
         'media-assist', 'reader', 'share', 'care', 'monitor', 'backup', 'migrate', 'ime',
         'checksum', 'compat', 'open-package', 'feedback', 'updates')
TOOLS = ('notes', 'calendar', 'photos', 'archive', 'video', 'print')
SERVICES = ('ming-session', 'ming-wm', 'ming-shell', 'ming-powerd', 'ming-updated', 'fcitx5',
            'pipewire', 'pipewire-pulse', 'wireplumber', 'lxpolkit')
ROTATION = ('search', 'files', 'settings', 'store', 'papyrus', 'music', 'tea', 'recorder', 'browser', 'search')
AUTOSTART = ('ming-cursor', 'ming-ime-upgrade', 'ming-polkit', 'fcitx5', 'org.fcitx.Fcitx5',
             'ming-updated', 'ming-notify', 'ming-account', 'ming-update-check')
SOURCES = ('ab_guest', 'workspace_guest', 'performance_agent', 'candidate_identity')
STAGES = ('entry', 'launch', 'window', 'paint', 'active', 'measure', 'close', 'closed')


def check(ok):
    if not ok:
        raise RuntimeError('application measurement stopped')


def identity(sha):
    uid = os.getuid()
    check(sys.platform == 'linux' and sys.flags.isolated and uid == os.geteuid() and 1000 <= uid < 60000
          and Path(__file__) == ROOT / 'ab_guest.py' and pwd.getpwuid(uid).pw_name == 'mingtester'
          and HOME.resolve(strict=True) == HOME and HOME.stat().st_uid == uid
          and Path('/sys/class/dmi/id/sys_vendor').read_text().strip() == 'QEMU'
          and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQAApps'
          and set(os.listdir('/sys/class/net')) == {'lo'} and not Path('/run/live/medium').exists()
          and Path('/etc/ming-ota-slot').read_text().strip() == 'A')
    for source in SOURCES:
        path = ROOT / (source + '.py')
        check(path.resolve(strict=True) == path and path.is_file() and path.stat().st_uid == 0
              and not path.stat().st_mode & 0o022)
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    check(runpy.run_path(str(ROOT / 'candidate_identity.py'))['match'](build, sha)
          and build['profile'] in ('beta-candidate', 'release-candidate'))


def desktop(name):
    return ('papyrus-workbench' if name == 'papyrus' else 'ming-' + name) + '.desktop'


def owns(name, args):
    """Only accept the reviewed UI process, never a shared Electron or Python executable alone."""
    if not args:
        return False
    tokens = [Path(item).name for item in args]
    if name in TOOLS:
        return 'ming-tools' in tokens and ['--page', name] in [args[i:i+2] for i in range(len(args))]
    if name == 'migrate':
        return 'ming-backup' in tokens and '--migrate' in args
    if name == 'backup':
        return 'ming-backup' in tokens and '--migrate' not in args
    if name == 'papyrus':
        return 'workbench' in args and '-m' in args and 'ui' in args
    if name == 'browser':
        return tokens[0] in ('firefox-esr', 'firefox') and 'ming-browser' in args
    if name in ('music', 'tea'):
        target = '/usr/share/ming-music' if name == 'music' else '/usr/lib/ming-tea/app-chat'
        return tokens[0] == 'electron' and target in args
    if name == 'terminal':
        return 'ming-term' in tokens
    if name == 'checksum':
        return '/usr/share/ming-checksum/app.py' in args
    if name == 'open-package':
        return 'ming-open-package' in tokens or '/usr/local/lib/ming-os/ming-compat/center.py' in args
    return ('ming-' + name in tokens or '/usr/local/lib/ming-os/ming-' + name + '/main.py' in args)


def process(pid):
    import psutil
    p = psutil.Process(pid)
    return p if p.uids().real == os.getuid() else None


def family(parent):
    import psutil
    members = [parent, *parent.children(recursive=True)]
    values = dict(processes=0, pss_kib=0, pss_missing=0, cpu_ms=0, read_bytes=0, write_bytes=0, io_missing=0)
    for p in members:
        try:
            if p.uids().real != os.getuid():
                continue
            values['processes'] += 1
            cpu = p.cpu_times()
            values['cpu_ms'] += round(1000 * (cpu.user + cpu.system))
            try:
                values['pss_kib'] += p.memory_full_info().pss // 1024
            except (psutil.Error, OSError, AttributeError):
                values['pss_missing'] += 1
            try:
                io = p.io_counters()
                values['read_bytes'] += io.read_bytes
                values['write_bytes'] += io.write_bytes
            except (psutil.Error, OSError):
                values['io_missing'] += 1
        except (psutil.Error, OSError):
            continue
    return values


def resident(name):
    import psutil
    found = set()
    for p in psutil.process_iter():
        try:
            if p.uids().real == os.getuid() and p.cmdline() and owns(name, p.cmdline()):
                found.add((p.pid, p.create_time()))
        except (psutil.Error, IndexError, OSError):
            pass
    return found


def service_sample():
    import psutil
    result = {}
    for proc in psutil.process_iter():
        try:
            if proc.uids().real != os.getuid():
                continue
            tokens = [Path(s).name for s in proc.cmdline()[:3]]
            for name in SERVICES:
                if name in tokens or proc.name() == name:
                    cpu = proc.cpu_times()
                    pss = proc.memory_full_info().pss // 1024
                    totals = result.setdefault(name, [0, 0, 0])
                    totals[0] += round(1000 * (cpu.user + cpu.system))
                    totals[1] += pss
                    totals[2] += 1
                    break
        except (psutil.Error, OSError, AttributeError):
            continue
    return result


def run_command(*args):
    subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=4, check=True)


class Screen:
    def __init__(self):
        from Xlib.display import Display
        self.display = Display()
        self.root = self.display.screen().root
        self.atoms = {name: self.display.intern_atom('_NET_' + name)
                      for name in ('CLIENT_LIST', 'WM_PID', 'ACTIVE_WINDOW')}

    def ids(self, window, prop):
        data = window.get_full_property(self.atoms[prop], 0)
        return list(data.value) if data is not None else []

    def active(self, win):
        return self.ids(self.root, 'ACTIVE_WINDOW') == [win.id]

    def pixels(self, win):
        from PIL import Image
        from Xlib import X
        geom = win.get_geometry()
        check(220 <= geom.width <= 2000 and 110 <= geom.height <= 1400)
        raw = win.get_image(0, 0, geom.width, geom.height, X.ZPixmap, 0xffffffff)
        return Image.frombytes('RGB', (geom.width, geom.height), raw.data, 'raw', 'BGRX')

    def find(self, name, previous):
        import psutil
        from Xlib import X, error
        for wid in self.ids(self.root, 'CLIENT_LIST'):
            if wid in previous:
                continue
            win = self.display.create_resource_object('window', wid)
            try:
                pids = self.ids(win, 'WM_PID')
                if len(pids) != 1 or not pids[0] or win.get_attributes().map_state != X.IsViewable:
                    continue
                geom = win.get_geometry()
                if geom.width < 220 or geom.height < 110:
                    continue
                p = process(pids[0])
                if p and owns(name, p.cmdline()):
                    return win, p
            except (psutil.Error, error.XError, IndexError, OSError):
                pass
        return None


def painted(image):
    # Exclude decorations, borders and isolated loading dots from the test.
    w, h = image.size
    # Do not downsample small text into the background, which rejects genuine
    # sparse windows and makes the comparison depend on the window dimensions.
    sample = image.crop((20, 50, w-20, h-18)).convert('L')
    hist = sample.histogram()
    minimum = max(180, sample.width * sample.height // 1400)
    return sum(hist[:120]) > minimum and sum(hist[150:]) > minimum


def ms(start):
    return round((monotonic() - start) * 1000)


def change(a, b):
    from PIL import ImageChops
    check(a.size == b.size)
    return sum(ImageChops.difference(a, b).convert('L').histogram()[28:])


def search_text(pid):
    """Only the synthetic entry of the active search process is queried, never a password field."""
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
    Atspi.init()
    Atspi.set_timeout(250, 500)
    root = Atspi.get_desktop(0)
    for i in range(min(96, root.get_child_count())):
        app = root.get_child_at_index(i)
        if not app or app.get_process_id() != pid:
            continue
        stack = [app]
        for _ in range(100):
            if not stack:
                break
            item = stack.pop()
            if not item or item.get_role() == Atspi.Role.PASSWORD_TEXT:
                continue
            if item.get_name() == '搜索内容' and item.get_role() in (Atspi.Role.ENTRY, Atspi.Role.TEXT):
                text = item.get_text_iface()
                return bool(text and text.get_character_count() == 1 and text.get_text(0, 1) == 'm')
            stack.extend(item.get_child_at_index(k) for k in reversed(range(min(24, item.get_child_count()))))
    return False


def scroll_delta(before, after):
    """Estimate vertical translation, rejecting stationary pixels and unrelated animations."""
    from PIL import ImageChops, ImageStat
    if before.size != after.size:
        return 0
    w, h = before.size
    region = (w*2//5, h//4, w-50, h-55)
    if region[2] <= region[0] or region[3] - region[1] < 150:
        return 0
    x, y = [im.crop(region).convert('L').resize((90, region[3]-region[1])) for im in (before, after)]
    distance = min(150, x.height // 3)
    sample = y.crop((0, 0, x.width, x.height - distance))

    def error(offset):
        candidate = x.crop((0, offset, x.width, sample.height + offset))
        return ImageStat.Stat(ImageChops.difference(candidate, sample)).mean[0]

    still = error(0)
    if still < 3:
        return 0
    score, shift = min((error(i), i) for i in range(5, distance+1))
    return shift if score < .55 * still else 0


def gpu_busy():
    # Std VGA normally exposes no engine counter. Never use CPU time or 0 as a fallback.
    cards = [path for path in Path('/sys/class/drm').glob('card*') if re.fullmatch('card[0-9]+', path.name)]
    if len(cards) == 1:
        try:
            value = int((cards[0] / 'device/gpu_busy_percent').read_text())
            if 0 <= value <= 100:
                return value
        except (OSError, ValueError):
            pass
    return None


def autostart():
    """Inventory XDG declarations separately from processes actually observed."""
    import configparser
    import shutil
    paths = {}
    for folder in (Path('/etc/xdg/autostart'), HOME / '.config/autostart'):
        for path in folder.glob('*.desktop'):
            if path.name != 'ming-qa-ab.desktop':
                paths[path.name] = path
    result = dict(declared=len(paths), eligible=0, missing_or_invalid=0, reviewed={})
    for name, path in paths.items():
        try:
            app = configparser.ConfigParser(interpolation=None, strict=False)
            app.read_string(path.read_text())
            entry = app['Desktop Entry']
            allowed = entry.get('OnlyShowIn', '')
            denied = entry.get('NotShowIn', '')
            command = entry.get('TryExec')
            eligible = int(bool(entry.get('Exec')) and entry.get('Type', 'Application') == 'Application'
                           and not entry.getboolean('Hidden', fallback=False)
                           and entry.getboolean('X-GNOME-Autostart-enabled', fallback=True)
                           and (not allowed or 'Ming' in allowed.split(';'))
                           and 'Ming' not in denied.split(';')
                           and (not command or shutil.which(command) is not None))
        except (OSError, configparser.Error, KeyError, ValueError):
            result['missing_or_invalid'] += 1
            continue
        result['eligible'] += eligible
        if name[:-8] in AUTOSTART:
            result['reviewed'][name[:-8]] = eligible
    return result


def checkpoint(data):
    (OUT / 'next').write_text(json.dumps(data))
    (OUT / 'next').replace(OUT / 'report')


def exercise_hour(data, ready, counters, generation, screen):
    """36 seconds per round, no idle-policy changes. Stop at the first missed deadline."""
    start = monotonic()
    data['endurance'] = []
    data['quiet'] = []
    for i in range(100):
        check(ready() and counters()[0] == generation)
        name = ROTATION[i % len(ROTATION)]
        row = {'stage': 'entry'}
        data['endurance'].append(row)
        try:
            attempt(screen, name, None, row)
        except Exception as error:
            row['error'] = type(error).__name__
            checkpoint(data)
            raise
        target = start + (i+1)*36
        check(monotonic() < target - 3)
        sleep(max(0, target - monotonic()))
        current, sample = counters()
        check(current == generation)
        data['quiet'].append([ms(start), *sample])
        checkpoint(data)


def response_region(name, image):
    # The right-hand assistant animation and the homepage's body can change
    # independently of keyboard activity. Limit the observation to the control.
    if name == 'tea':
        return image.crop((0, 0, image.width * 3 // 4, image.height))
    if name == 'browser':
        return image.crop((0, 0, image.width, 115))
    if name == 'search':
        return image.crop((50, 55, 380, 103))
    return image


def interact(screen, win, name, item, launched, iteration):
    """Bracket a sustained paint following real XTEST events; do not identify a repaint as a semantic pass."""
    from Xlib import X, XK
    from Xlib.ext import xtest
    display = screen.display
    scroll = name == 'store'
    if scroll:
        w, h = screen.pixels(win).size
        run_command('/usr/bin/xdotool', 'mousemove', '--window', str(win.id), str(w*3//4), str(h//2))
        sleep(.4)
    keys = {'search': ('m',), 'browser': ('Control_L', 'l')}.get(name, ('Tab',))
    codes = [display.keysym_to_keycode(XK.string_to_keysym(key)) for key in keys]
    check(all(codes) and screen.active(win))
    before = response_region(name, screen.pixels(win))
    sleep(.14)
    control = response_region(name, screen.pixels(win))
    baseline = change(before, control)
    item['control_pixels'] = baseline
    threshold = max(450 if scroll else 48, 4 * baseline)
    start = monotonic()
    item["action_at_ms"] = math.ceil(1000 * (start - launched))
    if scroll:
        xtest.fake_input(display, X.ButtonPress, 5)
        xtest.fake_input(display, X.ButtonRelease, 5)
    else:
        for key in codes:
            xtest.fake_input(display, X.KeyPress, key)
        for key in reversed(codes):
            xtest.fake_input(display, X.KeyRelease, key)
    display.flush()
    first = None
    low = 0
    while ms(start) < 1500 and screen.active(win):
        prior = math.floor(1000 * (monotonic() - start))
        image = response_region(name, screen.pixels(win))
        stamp = math.ceil(1000 * (monotonic() - start))
        if change(control, image) > threshold:
            if first is not None:
                item.update(response_low_ms=low, response_ms=first)
                if scroll:
                    sleep(.55)
                    item['scroll_px'] = scroll_delta(control, screen.pixels(win))
                elif name == 'search':
                    sleep(.25)
                    try:
                        item['search_m'] = int(search_text(screen.ids(win, 'WM_PID')[0]))
                    except Exception:
                        item['search_m'] = 0
                    if not item['search_m'] and iteration is not None and screen.active(win):
                        # GTK may expose the labelled entry and its actual text
                        # through separate AT-SPI objects. Establish the typed
                        # prefix visually, without reading the clipboard or submitting.
                        run_command('/usr/bin/xdotool', 'key', '--delay', '55', *'ingcalculator')
                        sleep(.45)
                        if screen.active(win):
                            frame = screen.pixels(win)
                            if frame.size == (696, 526):
                                frame.crop((61, 59, 325, 99)).save(OUT / f'input-{iteration}.png')
                                item['search_patch'] = 1
                return
            first = stamp
        else:
            low, first = prior, None
        sleep(.008)


def terminal_region(image):
    return image.crop((8, 25, image.width - 8, min(176, image.height))).convert("RGB")


def terminal_paint(screen, win, proc, item, started):
    # Only the synthetic installed session has this unsubmitted keyboard check.
    import psutil
    if not screen.active(win):
        return False
    def owns_terminal(child):
        try:
            return (child.is_running() and child.status() != psutil.STATUS_ZOMBIE
                    and child.uids().real == os.getuid() and (child.terminal() or "").startswith("/dev/pts/")
                    and child.name() in ("bash", "sh", "zsh", "dash"))
        except psutil.Error:
            return False
    if not any(owns_terminal(child) for child in proc.children(recursive=True)):
        return False
    before = terminal_region(screen.pixels(win))
    check(screen.active(win) and owns("terminal", proc.cmdline()))
    run_command("/usr/bin/xdotool", "key", "--delay", "24", *"mingterminal")
    sleep(.2)
    typed = terminal_region(screen.pixels(win))
    upper = ms(started)
    check(screen.active(win) and owns("terminal", proc.cmdline()))
    run_command("/usr/bin/xdotool", "key", "ctrl+u")
    sleep(.2)
    cleared = terminal_region(screen.pixels(win))
    check(change(before, typed) > 180 and change(typed, cleared) > 180)
    typed.save(OUT / "terminal-input.png")
    item["terminal_input_upper_ms"] = upper
    item["paint_ms"] = upper
    return True


def attempt(screen, name, iteration, item):
    from gi.repository import Gio
    item['stage'] = 'entry'
    entry = Gio.DesktopAppInfo.new(desktop(name))
    check(entry and entry.get_filename() == '/usr/share/applications/' + desktop(name))
    prior = resident(name)
    item['resident_before'] = len(prior)
    previous = screen.ids(screen.root, 'CLIENT_LIST')
    item['stage'] = 'launch'
    start = monotonic()
    check(entry.launch([], None))
    item['stage'] = 'window'
    match = None
    while ms(start) < 28000:
        match = screen.find(name, previous)
        if match:
            break
        sleep(.018)
    check(match)
    win, p = match
    item.update(mapped_ms=ms(start), reused=int((p.pid, p.create_time()) in prior))
    try:
        item['stage'] = 'paint'
        while ms(start) < 31000:
            if name == "terminal":
                if terminal_paint(screen, win, p, item, start):
                    break
            elif painted(screen.pixels(win)):
                item["paint_ms"] = ms(start)
                break
            sleep(.02)
        check('paint_ms' in item)
        item['stage'] = 'active'
        if not screen.active(win):
            run_command('/usr/bin/xdotool', 'windowactivate', str(win.id))
        sleep(1.2)
        check(screen.active(win) and owns(name, p.cmdline()))
        item['stage'] = 'measure'
        image = screen.pixels(win)
        if name != "terminal":
            check(painted(image))
        item.update(family(p))
        gpu = gpu_busy()
        if gpu is not None:
            item['gpu_busy_pct'] = gpu
        if iteration == 0:
            image.save(OUT / (name + '.png'))
            item['screenshot'] = 1
        if name in PRIMARY:
            interact(screen, win, name, item, start, iteration)
        item['stage'] = 'close'
    finally:
        if item['stage'] == 'close':
            check(win.id in screen.ids(screen.root, 'CLIENT_LIST') and p.is_running() and owns(name, p.cmdline()))
        if win.id in screen.ids(screen.root, 'CLIENT_LIST') and p.is_running() and owns(name, p.cmdline()):
            check(screen.display.intern_atom('WM_DELETE_WINDOW') in (win.get_wm_protocols() or []))
            run_command('/usr/bin/wmctrl', '-ic', hex(win.id))
            end = monotonic() + 6
            while monotonic() < end and win.id in screen.ids(screen.root, 'CLIENT_LIST'):
                sleep(.1)
            check(win.id not in screen.ids(screen.root, 'CLIENT_LIST'))
        sleep(.9)
    item['stage'] = 'closed'


def attempts(name, mode):
    return (2 if mode == 'pilot' else 4) if name in PRIMARY else 1


def run(mode):
    check(os.getenv('XDG_CURRENT_DESKTOP') == 'Ming' and Path.home() == HOME
          and re.fullmatch(r':[0-9]+(?:[.][0-9]+)?', os.getenv('DISPLAY', '')))
    ready = runpy.run_path(str(ROOT / 'workspace_guest.py'))['session_ready']
    counters = runpy.run_path(str(ROOT / 'performance_agent.py'))['counters']
    end = monotonic() + 60
    while not ready():
        check(monotonic() < end)
        sleep(.4)
    os.umask(0o077)
    OUT.mkdir()
    sleep(10)
    screen = Screen()
    start = monotonic()
    generation, initial = counters()
    check(generation)
    data = dict(initial=initial, start_services=service_sample(), xdg=autostart(), apps={})
    if mode != 'pilot':
        sleep(20)
        current, data['idle'] = counters()
        check(current == generation)
        data['idle_ms'] = ms(start)
        data['idle_services'] = service_sample()
    checkpoint(data)
    for name in PRIMARY + (() if mode == 'pilot' else OTHER):
        samples = data['apps'][name] = []
        for i in range(attempts(name, mode)):
            check(ready() and counters()[0] == generation)
            row = {'stage': 'entry'}
            samples.append(row)
            try:
                attempt(screen, name, i, row)
            except Exception as error:
                row['error'] = type(error).__name__
            checkpoint(data)
            if row['stage'] != 'closed':
                break
    if mode == 'hour':
        exercise_hour(data, ready, counters, generation, screen)
    current, final = counters()
    check(ready() and current == generation)
    data.update(final=final, end_services=service_sample(), elapsed_ms=ms(start))
    checkpoint(data)


if __name__ == '__main__':
    try:
        identity(sys.argv[1])
        check(sys.argv[2] in ('pilot', 'full', 'hour'))
        try:
            run(sys.argv[2])
        finally:
            if OUT.is_dir() and OUT.resolve(strict=True) == OUT and OUT.stat().st_uid == os.getuid():
                (OUT / 'done').touch(exist_ok=False)
    except Exception:
        raise SystemExit(1) from None
