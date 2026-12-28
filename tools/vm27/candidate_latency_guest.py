"""XTEST to X11 root pixels in the disposable offline Ming performance VM only."""
import ctypes as c
import json
import os
from pathlib import Path
import runpy
import select
import subprocess
import threading
import time

from PIL import Image, ImageChops


CACHE = Path('/home/mingtester/.cache')
REPORT = CACHE / 'ming-qa-candidate.json'
PROOF = CACHE / 'ming-qa-candidate.rgb'
GUARD = '/usr/lib/ming-os/candidate-guard.py'
ROUNDS = 51
SIZE = (226, 132)
GREEN = Image.new('RGB', SIZE, (0, 119, 97))
PATCH = (44, 34)
LUT = [bytes(int(abs(n-channel) <= 2) for n in range(256)) for channel in (97, 119, 0)]


def require(ok):
    if not ok:
        raise RuntimeError('unexpected QA state')


class XImage(c.Structure):
    _fields_ = [
        ('width', c.c_int), ('height', c.c_int), ('xoffset', c.c_int),
        ('format', c.c_int), ('data', c.c_void_p), ('byte_order', c.c_int),
        ('bitmap_unit', c.c_int), ('bitmap_bit_order', c.c_int),
        ('bitmap_pad', c.c_int), ('depth', c.c_int),
        ('bytes_per_line', c.c_int), ('bits_per_pixel', c.c_int),
        ('red_mask', c.c_ulong), ('green_mask', c.c_ulong), ('blue_mask', c.c_ulong)
    ]


def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = args, result
    return fn


def count(image):
    # Same per-channel tolerance as performance_beta2.Trial.candidate.
    r, g, b = ImageChops.difference(image, GREEN).split()
    delta = ImageChops.lighter(r, ImageChops.lighter(g, b))
    return max(sum(delta.crop((0, y, 226, y+94)).histogram()[:3]) for y in (0, 38))


def patch_count(raw):
    # BGRX, one flag per byte, same tolerance and absolute threshold as count().
    b, g, r = (int.from_bytes(raw[i::4].translate(table), 'little') for i, table in enumerate(LUT))
    return (b & g & r).to_bytes(PATCH[0] * PATCH[1], 'little').count(b'\x01')


def choose_patch(image):
    # Calibration only on the first cold, full read. Cover the normal and
    # commit-preview phonetic rows at each of the established placements.
    def hits(y):
        return patch_count(image.crop((37, y, 81, y+34)).tobytes('raw', 'BGRX'))
    best = max((15, 51, 53, 89), key=hits)
    if hits(best) <= 780:
        # In the RC2 theme text padding can move the first highlight.
        # Keep both the original area and the >780 absolute threshold.
        offsets = range(SIZE[1]-PATCH[1]+1)
        best = max(offsets, key=hits)
    require(hits(best) > 780)
    return (37, best)


def query(*argv):
    result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
    return result.stdout.strip() if result.returncode == 0 else b''


class MapEvent(c.Structure):
    # XMapEvent and XUnmapEvent share this prefix. Only MapNotify has
    # override_redirect in the last position.
    _fields_ = [('type', c.c_int), ('serial', c.c_ulong), ('synthetic', c.c_int),
                ('display', c.c_void_p), ('event', c.c_ulong), ('window', c.c_ulong),
                ('override', c.c_int)]


class MapObserver(threading.Thread):
    """Independent connection, only window map/unmap events. No input mask."""
    def __init__(self, x, root):
        super().__init__(daemon=True)
        D, I = c.c_void_p, c.c_int
        self.stop = threading.Event()
        self.events = []
        self.pending = bind(x, 'XPending', I, D)
        self.next = bind(x, 'XNextEvent', I, D, c.c_void_p)
        self.d = x.XOpenDisplay(None)
        require(self.d)
        self.fd = bind(x, 'XConnectionNumber', I, D)(self.d)
        bind(x, 'XSelectInput', I, D, c.c_ulong, c.c_long)(self.d, root, 1 << 19)
        bind(x, 'XSync', I, D, I)(self.d, 0)
        self.start()

    def run(self):
        event = (c.c_long * 24)()  # union XEvent
        item = MapEvent.from_buffer(event)
        while not self.stop.is_set() and len(self.events) < 512:
            if not self.pending(self.d):
                select.select([self.fd], [], [], .05)
                continue
            self.next(self.d, event)
            received = time.monotonic_ns()
            if not item.synthetic and (item.type == 18 or (item.type == 19 and item.override)):
                self.events.append((received, item.type, item.window))

    def candidate(self, start, xy):
        # Verify a single new override-redirect window encloses the exact
        # measured highlight, after the timed readback. Never export XIDs.
        possible = [(stamp, wid) for stamp, kind, wid in self.events if stamp >= start and kind == 19]
        if len(possible) != 1:
            return None
        stamp, wid = possible[0]
        data = query('xdotool', 'getwindowgeometry', '--shell', str(wid))
        if not data:
            return None
        geo = dict(line.split(b'=') for line in data.splitlines())
        x, y, w, h = (int(geo[k]) for k in (b'X', b'Y', b'WIDTH', b'HEIGHT'))
        if (110 <= w <= 1000 and 34 <= h <= 220
                and x <= xy[0] <= x+w-PATCH[0] and y <= xy[1] <= y+h-PATCH[1]):
            return stamp, wid

    def paired_us(self, candidate, start, hide):
        if candidate:
            stamp, target = candidate
            if stamp < hide and any(t >= hide and kind == 18 and wid == target
                                    for t, kind, wid in self.events):
                return (stamp - start + 999)//1000
        return 0  # Missing, ambiguous or unpaired events are never timings.


class Probe:
    def __init__(self):
        x = c.CDLL('libX11.so.6')
        require(bind(x, 'XInitThreads', c.c_int)())
        self.x = x
        xt = c.CDLL('libXtst.so.6')
        D, W, I, U = c.c_void_p, c.c_ulong, c.c_int, c.c_uint
        self.d = bind(x, 'XOpenDisplay', D, c.c_char_p)(None)
        require(self.d)
        self.root = bind(x, 'XDefaultRootWindow', W, D)(self.d)
        self.close = bind(x, 'XCloseDisplay', I, D)
        self.flush = bind(x, 'XFlush', I, D)
        self.focus = bind(x, 'XGetInputFocus', I, D, c.POINTER(W), c.POINTER(I))
        self.get = bind(x, 'XGetImage', c.POINTER(XImage), D, W, I, I, U, U, W, I)
        self.destroy = bind(x, 'XDestroyImage', I, c.POINTER(XImage))
        self.fake = bind(xt, 'XTestFakeKeyEvent', I, D, U, I, W)
        test = bind(xt, 'XTestQueryExtension', I, D, *([c.POINTER(I)] * 4))
        require(test(self.d, *(c.byref(I()) for _ in range(4))))
        keycode = bind(x, 'XKeysymToKeycode', c.c_ubyte, D, W)
        self.codes = {k: keycode(self.d, ord(k)) for k in 'wangluo '}
        self.codes['backspace'] = keycode(self.d, 0xff08)
        require(all(self.codes.values()))

    def focused(self):
        xid, revert = c.c_ulong(), c.c_int()
        require(self.focus(self.d, c.byref(xid), c.byref(revert)) and xid.value > 1)
        return xid.value

    def arm(self):
        # The host first opens the official installed search and switches IM.
        # Do not collect keystrokes, listen for input or change any settings.
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            time.sleep(.25)
            xid = query('xdotool', 'search', '--onlyvisible', '--name', '^智能搜索$')
            if (xid.isdigit() and xid == query('xdotool', 'getactivewindow')
                    and query('fcitx5-remote', '-n') == b'pinyin'):
                break
        else:
            raise TimeoutError()
        time.sleep(1.25)
        require(query('fcitx5-remote', '-n') == b'pinyin'
                and query('xdotool', 'getwindowfocus') == xid
                and query('xdotool', 'getdisplaygeometry') == b'1280 800')
        self.target = self.focused()
        # The two centered placements differ by 38 px. Read only the union
        # of their candidate boxes, or the top-left placement on older WMs.
        geo = dict(row.split(b'=', 1) for row in
                   query('xdotool', 'getwindowgeometry', '--shell', xid.decode()).splitlines())
        x, y = int(geo[b'X']), int(geo[b'Y'])
        require(any(abs(x-a) <= 12 and abs(y-b) <= 12
                    for a, b in ((0, 0), (292, 99), (292, 137))))
        self.xy = (42, 94) if x < 20 else (334, 193)
        self.observer = MapObserver(self.x, self.root)
        self.patch = None
        self.deadline = time.monotonic_ns() + 32_000_000_000

    def press(self, key):
        require(self.focused() == self.target and time.monotonic_ns() < self.deadline)
        code = self.codes[key]
        start = time.monotonic_ns()
        require(self.fake(self.d, code, 1, 0))
        require(self.fake(self.d, code, 0, 0))
        self.flush(self.d)
        return start

    def capture(self, xy, size):
        begin = time.monotonic_ns()
        image = self.get(self.d, self.root, *xy, *size, 0xffffffff, 2)
        end = time.monotonic_ns()  # synchronous XGetImage returned, before classification
        require(image)
        try:
            v = image.contents
            require((v.width, v.height) == size and v.data and v.byte_order == 0 and v.format == 2
                    and v.depth == 24 and v.bits_per_pixel == 32 and v.bytes_per_line == 4 * size[0]
                    and (v.red_mask, v.green_mask, v.blue_mask) == (0xff0000, 0xff00, 0xff))
            raw = c.string_at(v.data, v.bytes_per_line * v.height)
        finally:
            self.destroy(image)
        return begin, end, raw

    def read(self):
        begin, end, raw = self.capture(self.xy, SIZE)
        return begin, end, Image.frombytes('RGB', SIZE, raw, 'raw', 'BGRX')

    def transition(self, start, present):
        previous = previous_end = longest = polls = 0
        while time.monotonic_ns() < min(start + 3_000_000_000, self.deadline):
            if self.patch:
                before, end, raw = self.capture(self.patch, PATCH)
                hits = patch_count(raw)
            else:
                before, end, image = self.read()
                hits = count(image)
            polls += 1
            longest = max(longest, (end-before+999)//1000)
            if (hits > 780) == present:
                # Keep the original completion time, independently confirm
                # in a second full read, and reject any disagreement.
                time.sleep(.002)
                _, confirmed, image = self.read()
                require((count(image) > 780) == present)
                times = [previous, (end-start+999)//1000, (confirmed-start+999)//1000]
                details = [previous_end, (before-start)//1000, longest, polls]
                return times, image, details
            previous, previous_end = (before-start)//1000, (end-start+999)//1000
            time.sleep(.001)
        raise TimeoutError()


def diagnostics():
    # Export only numeric quantities and a short allowlist of graphics classes.
    # No XIDs, process names, log text, key events or arbitrary guest output.
    mem = next(int(s.split()[1]) for s in Path('/proc/meminfo').read_text().splitlines()
               if s.startswith('MemTotal:'))
    graphics = set()
    for path in (Path('/var/log/Xorg.0.log'), CACHE.parent / '.local/share/xorg/Xorg.0.log'):
        if path.is_file() and path.stat().st_size <= 4*1024*1024:
            try:
                raw = path.read_bytes().lower()
                for token in ('modeset(0)', 'vesa(0)', 'fbdev(0)', 'shadowfb', 'glamor initialized',
                              'glamor initialization failed', 'llvmpipe', 'bochs'):
                    if token.encode() in raw:
                        graphics.add(token)
            except OSError:
                pass
    return {'memory_kib': mem, 'graphics': sorted(graphics),
            'clock_ns': round(time.get_clock_info('monotonic').resolution*1e9)}


def main():
    # Reuse all checks including Linux isolated mode, non-root mingtester,
    # MingQAPerformance DMI, loopback only, installed slot A and beta-candidate build.
    if (not runpy.run_path(GUARD)['permitted'](candidate_latency=True) or REPORT.exists() or PROOF.exists()):
        return
    os.umask(0o077)
    rows, details = [], []
    stage = 'x11'
    with REPORT.open('x') as output:
        try:
            p = Probe()
            stage = 'arm'
            p.arm()
            for index in range(ROUNDS):
                stage = 'baseline'
                require(count(p.read()[2]) <= 780)
                stage = 'show'
                start = p.press('w')
                show, proof, trace = p.transition(start, True)
                if index == 0:
                    p.patch = tuple(a+b for a, b in zip(p.xy, choose_patch(proof)))
                time.sleep(.08)
                require(count(p.read()[2]) > 780)
                candidate = p.observer.candidate(start, p.patch)
                stage = 'dismiss'
                back = p.press('backspace')
                hide, _, _ = p.transition(back, False)
                rows.append(show + hide)
                if index == 0:
                    with PROOF.open('xb') as stream:
                        stream.write(proof.tobytes())
                time.sleep(.08)
                details.append(trace + [p.observer.paired_us(candidate, start, back)])
            stage = 'convert'
            for key in 'wangluo':
                p.press(key)
                time.sleep(.12)
            time.sleep(.5)
            require(count(p.read()[2]) > 780)
            p.patch = None  # The wider preedit can shift the final candidate.
            p.transition(p.press(' '), False)
            require(p.focused() == p.target)
            p.observer.stop.set()
            p.observer.join(timeout=1)
            require(not p.observer.is_alive())
            p.close(p.observer.d)
            p.close(p.d)
            stage = 'complete'
        except Exception:
            pass  # Only a fixed stage and bounded numeric observations leave this process.
        json.dump([stage, rows, details, diagnostics()], output)


if __name__ == '__main__':
    main()
