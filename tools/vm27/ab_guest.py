"""One-shot X11 measurements. Never installed on the ISO."""
import json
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
         'checksum', 'compat', 'feedback', 'updates')
TOOLS = ('notes', 'calendar', 'photos', 'archive', 'video', 'print')
SERVICES = ('ming-session', 'ming-wm', 'ming-shell', 'ming-powerd', 'ming-updated', 'fcitx5')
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
                    result[name] = [round(1000 * (cpu.user + cpu.system)), proc.memory_full_info().pss // 1024]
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
    sample = image.crop((20, 50, w-20, h-18)).resize((160, 96)).convert('L')
    hist = sample.histogram()
    return sum(hist[:120]) > 35 and sum(hist[150:]) > 35


def ms(start):
    return round((monotonic() - start) * 1000)


def change(a, b):
    from PIL import ImageChops
    check(a.size == b.size)
    return sum(ImageChops.difference(a, b).convert('L').histogram()[28:])


def interact(screen, win, name, item):
    """Bracket a sustained paint following real XTEST events; do not identify a repaint as a semantic pass."""
    from Xlib import X, XK
    from Xlib.ext import xtest
    display = screen.display
    scroll = name == 'store'
    if scroll:
        w, h = screen.pixels(win).size
        run_command('/usr/bin/xdotool', 'mousemove', '--window', str(win.id), str(w*3//4), str(h//2))
        sleep(.4)
    key = display.keysym_to_keycode(XK.string_to_keysym('m' if name == 'search' else 'Tab'))
    check(screen.active(win))
    before = screen.pixels(win)
    sleep(.14)
    control = screen.pixels(win)
    baseline = change(before, control)
    item['control_pixels'] = baseline
    threshold = max(450 if scroll else 48, 4 * baseline)
    start = monotonic()
    for kind in ((X.ButtonPress, X.ButtonRelease) if scroll else (X.KeyPress, X.KeyRelease)):
        xtest.fake_input(display, kind, 5 if scroll else key)
    display.flush()
    first = None
    low = 0
    while ms(start) < 1500 and screen.active(win):
        prior = ms(start)
        image = screen.pixels(win)
        stamp = ms(start)
        if change(control, image) > threshold:
            if first is not None:
                item.update(response_low_ms=low, response_ms=first)
                return
            first = stamp
        else:
            low, first = prior, None
        sleep(.008)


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
            if painted(screen.pixels(win)):
                item['paint_ms'] = ms(start)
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
        check(painted(image))
        item.update(family(p))
        if iteration == 0:
            image.save(OUT / (name + '.png'))
            item['screenshot'] = 1
        if name in PRIMARY:
            interact(screen, win, name, item)
        item['stage'] = 'close'
    finally:
        if win.id in screen.ids(screen.root, 'CLIENT_LIST') and p.is_running() and owns(name, p.cmdline()):
            run_command('/usr/bin/wmctrl', '-ic', hex(win.id))
            end = monotonic() + 6
            while monotonic() < end and win.id in screen.ids(screen.root, 'CLIENT_LIST'):
                sleep(.1)
            check(win.id not in screen.ids(screen.root, 'CLIENT_LIST'))
        sleep(.9)
    item['stage'] = 'closed'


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
    data = dict(initial=initial, start_services=service_sample(), apps={})
    for name in PRIMARY + (() if mode == 'pilot' else OTHER):
        samples = data['apps'][name] = []
        for i in range(2 if name in PRIMARY else 1):
            check(ready() and counters()[0] == generation)
            row = {'stage': 'entry'}
            samples.append(row)
            try:
                attempt(screen, name, i, row)
            except Exception as error:
                row['error'] = type(error).__name__
            (OUT / 'next').write_text(json.dumps(data))
            (OUT / 'next').replace(OUT / 'report')
            if row['stage'] != 'closed':
                break
    current, final = counters()
    check(ready() and current == generation)
    data.update(final=final, end_services=service_sample(), elapsed_ms=ms(start))
    (OUT / 'next').write_text(json.dumps(data))
    (OUT / 'next').replace(OUT / 'report')
    (OUT / 'done').touch(exist_ok=False)


if __name__ == '__main__':
    try:
        identity(sys.argv[1])
        check(sys.argv[2] in ('pilot', 'full'))
        run(sys.argv[2])
    except Exception:
        raise SystemExit(1) from None
