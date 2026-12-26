"""XTEST to X11 root pixels in the disposable offline Ming performance VM only."""
import ctypes as c
import json
import os
from pathlib import Path
import runpy
import subprocess
import time

from PIL import Image, ImageChops


CACHE = Path('/home/mingtester/.cache')
REPORT = CACHE / 'ming-qa-candidate.json'
PROOF = CACHE / 'ming-qa-candidate.rgb'
GUARD = '/usr/lib/ming-os/candidate-guard.py'
ROUNDS = 51
SIZE = (226, 132)
GREEN = Image.new('RGB', SIZE, (0, 119, 97))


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


def query(*argv):
    result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
    return result.stdout.strip() if result.returncode == 0 else b''


class Probe:
    def __init__(self):
        x = c.CDLL('libX11.so.6')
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
        # Do not collect keystrokes, listen for events or change any settings.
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
        self.deadline = time.monotonic_ns() + 32_000_000_000

    def press(self, key):
        require(self.focused() == self.target and time.monotonic_ns() < self.deadline)
        code = self.codes[key]
        start = time.monotonic_ns()
        require(self.fake(self.d, code, 1, 0))
        require(self.fake(self.d, code, 0, 0))
        self.flush(self.d)
        return start

    def read(self):
        image = self.get(self.d, self.root, *self.xy, *SIZE, 0xffffffff, 2)
        end = time.monotonic_ns()  # synchronous XGetImage returned, before classification
        require(image)
        try:
            v = image.contents
            require((v.width, v.height) == SIZE and v.data and v.byte_order == 0 and v.format == 2
                    and v.depth == 24 and v.bits_per_pixel == 32 and v.bytes_per_line == 4 * SIZE[0]
                    and (v.red_mask, v.green_mask, v.blue_mask) == (0xff0000, 0xff00, 0xff))
            raw = c.string_at(v.data, v.bytes_per_line * v.height)
        finally:
            self.destroy(image)
        return end, Image.frombytes('RGB', SIZE, raw, 'raw', 'BGRX')

    def transition(self, start, present):
        previous = 0
        first = None
        while time.monotonic_ns() < min(start + 3_000_000_000, self.deadline):
            before = time.monotonic_ns()
            end, image = self.read()
            if (count(image) > 780) == present:
                if first is not None:
                    return [previous, first, (end-start+999)//1000], image
                first = (end-start+999)//1000
            else:
                previous, first = (before-start)//1000, None
            time.sleep(.002)
        raise TimeoutError()


def main():
    # Reuse all checks including Linux isolated mode, non-root mingtester,
    # MingQAPerformance DMI, loopback only, installed slot A and vm-test build.
    if (not runpy.run_path(GUARD)['permitted']() or REPORT.exists() or PROOF.exists()):
        return
    os.umask(0o077)
    rows = []
    stage = 'x11'
    with REPORT.open('x') as output:
        try:
            p = Probe()
            stage = 'arm'
            p.arm()
            for index in range(ROUNDS):
                stage = 'baseline'
                require(count(p.read()[1]) <= 780)
                stage = 'show'
                show, proof = p.transition(p.press('w'), True)
                time.sleep(.08)
                require(count(p.read()[1]) > 780)
                stage = 'dismiss'
                hide, _ = p.transition(p.press('backspace'), False)
                rows.append(show + hide)
                if index == 0:
                    with PROOF.open('xb') as stream:
                        stream.write(proof.tobytes())
                time.sleep(.08)
            stage = 'convert'
            for key in 'wangluo':
                p.press(key)
                time.sleep(.12)
            time.sleep(.5)
            require(count(p.read()[1]) > 780)
            p.transition(p.press(' '), False)
            require(p.focused() == p.target)
            p.close(p.d)
            stage = 'complete'
        except Exception:
            pass  # Only a fixed stage and bounded numeric observations leave this process.
        json.dump([stage, rows], output)


if __name__ == '__main__':
    main()
