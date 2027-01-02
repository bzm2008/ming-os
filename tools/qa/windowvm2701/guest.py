"""Ordinary synthetic user in an already installed, private Ming session."""
import ctypes as ct
import hashlib
import threading
import json
import os
from pathlib import Path
import pwd
import socket
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract import BODY, CYCLES, HOME, ICON, KINDS, MODES, OUT, OVERLAY, ROOT, ROI, SIZE, changed_pixels, check, occupancy, summarize

WX, WY, WW, WH = 210, 165, 310, 205
BODY_PIXEL = (BODY[0] << 16) | (BODY[1] << 8) | BODY[2]
REPORT = {'accepted': False, 'rows': [], 'checks': {}, 'clips': {}, 'dock_clips': []}


def guard(sha):
    account = pwd.getpwuid(os.getuid())
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    dmi = Path('/sys/class/dmi/id')
    check(sys.platform == 'linux' and sys.flags.isolated and 1000 <= os.getuid() == os.geteuid() < 60000
          and account.pw_name == 'mingtester' and Path.home() == HOME and HOME.resolve() == HOME
          and HOME.stat().st_uid == os.getuid() and Path(__file__) == ROOT / 'guest.py'
          and Path(__file__).stat().st_uid == 0 and not Path(__file__).stat().st_mode & 0o022
          and (dmi / 'sys_vendor').read_text().strip() == 'QEMU' and (dmi / 'product_name').read_text().strip() == 'MingQAApps'
          and socket.if_nameindex() == [(1, 'lo')] and not Path('/run/live/medium').exists()
          and Path('/etc/ming-ota-slot').read_text().strip() == 'A' and build['source_commit'] == sha
          and build['architecture'] == 'amd64' and os.getenv('XDG_CURRENT_DESKTOP') == 'Ming'
          and OUT.parent.resolve() == OUT.parent and not OUT.exists() and not OUT.is_symlink())


def checkpoint():
    tmp = OUT / 'report.tmp'
    tmp.write_text(json.dumps(REPORT))
    tmp.replace(OUT / 'report.json')


def settings_path():
    path = HOME / '.config/ming/settings.json'
    check(path.is_file() and path.resolve() == path and path.stat().st_uid == os.getuid())
    return path


def read_pref(data, key, default=None):
    if key in data:
        return data[key]
    group, sep, item = key.partition('.')
    return data.get(group, {}).get(item, default) if sep else data.get(group, default)


def update_motion_pref(data, original, enabled=None):
    key = 'appearance.animations'
    # Dotted keys take priority in the native reader. Preserve their existing
    # representation, including an initially absent preference.
    if key in original:
        data[key] = enabled if enabled is not None else original[key]
    elif enabled is not None:
        data.setdefault('appearance', {})['animations'] = enabled
    elif 'animations' in original.get('appearance', {}):
        data.setdefault('appearance', {})['animations'] = original['appearance']['animations']
    else:
        data.setdefault('appearance', {}).pop('animations', None)
    return data


def atomic_write(path, data):
    tmp = path.with_name('settings.motion-qa.tmp')
    check(not tmp.exists() and not tmp.is_symlink())
    tmp.write_bytes(data)
    tmp.chmod(0o600)
    tmp.replace(path)


def witnesses():
    # Resolve just once. Reading all processes between successive X11 samples
    # can consume most of a short transition on the 2 GiB guest.
    import psutil
    found = {}
    for proc in psutil.process_iter(['name']):
        try:
            name = proc.info['name']
            tokens = [Path(token).name for token in proc.cmdline()[:3]]
            if name.startswith('Xorg'):
                label = 'xorg'
            elif 'ming-wm' in tokens or name == 'ming-wm':
                label = 'ming-wm'
            elif 'ming-shell' in tokens or name == 'ming-shell':
                label = 'ming-shell'
            else:
                continue
            found[label] = proc
        except (psutil.Error, OSError):
            continue
    check('ming-wm' in found and 'ming-shell' in found, 'native process unavailable')
    return found


def proc_metrics(targets):
    import psutil
    rows = {}
    for label, proc in targets.items():
        try:
            check(proc.is_running(), 'native witness restarted')
            cpu = proc.cpu_times()
            rss = proc.memory_info().rss // 1024
            try:
                pss = proc.memory_full_info().pss // 1024
            except (psutil.Error, AttributeError, OSError):
                pss = None
            rows[label] = {'cpu_ms': round((cpu.user + cpu.system) * 1000, 3),
                           'rss_kib': rss, 'pss_kib': pss}
        except (psutil.Error, OSError):
            check(label == 'xorg', 'missing native process metrics')
    return rows


class FrameReader:
    # The observation machine is always a little-endian 24-bit Xorg screen.
    # Keep the raw XImage header private, never retain an Xlib-owned pointer.
    class Header(ct.Structure):
        _fields_ = [(key, ct.c_int) for key in ('width', 'height', 'xoffset', 'format')] + [
            ('data', ct.c_void_p)] + [(key, ct.c_int) for key in
            ('byte_order', 'bitmap_unit', 'bitmap_bit_order', 'bitmap_pad', 'depth', 'stride', 'bpp')]

    def __init__(self, root_id):
        self.lib = lib = ct.CDLL('libX11.so.6')
        lib.XOpenDisplay.argtypes, lib.XOpenDisplay.restype = [ct.c_char_p], ct.c_void_p
        lib.XCloseDisplay.argtypes = [ct.c_void_p]
        lib.XGetImage.argtypes = [ct.c_void_p, ct.c_ulong, ct.c_int, ct.c_int, ct.c_uint,
                                  ct.c_uint, ct.c_ulong, ct.c_int]
        lib.XGetImage.restype = ct.POINTER(self.Header)
        lib.XDestroyImage.argtypes = [ct.POINTER(self.Header)]
        self.dpy = lib.XOpenDisplay(None)
        check(self.dpy, 'display unavailable')
        self.root = root_id

    def read(self, rect=ROI):
        from PIL import Image
        x, y, right, bottom = rect
        width, height = right-x, bottom-y
        raw = self.lib.XGetImage(self.dpy, self.root, x, y, width, height, 0xffffff, 2)
        check(raw, 'empty capture')
        try:
            header = raw.contents
            check((header.width, header.height, header.stride, header.depth, header.bpp, header.byte_order)
                  == (width, height, width*4, 24, 32, 0) and header.data, 'unexpected XImage')
            pixels = ct.string_at(header.data, header.stride*height)
        finally:
            self.lib.XDestroyImage(raw)
        return Image.frombytes('RGB', (width, height), pixels, 'raw', 'BGRX')

    def close(self):
        self.lib.XCloseDisplay(self.dpy)


def run(side):
    from PIL import Image
    from Xlib import X, XK, display, protocol
    from Xlib.ext import xtest
    from workspace_guest import session_ready
    import psutil

    deadline = monotonic() + 60
    while not session_ready():
        check(monotonic() < deadline, 'session wait')
        sleep(.2)
    d = display.Display()
    root = d.screen().root
    atom = d.intern_atom
    check((d.screen().width_in_pixels, d.screen().height_in_pixels) == SIZE, 'unexpected resolution')
    settings = settings_path()
    original = settings.read_bytes()
    prefs = json.loads(original)
    wm, = [p for p in psutil.process_iter(['name']) if p.info['name'] == 'ming-wm' and p.uids().real == os.getuid()]
    REPORT['wm_binary_sha256'] = hashlib.sha256(Path(wm.exe()).read_bytes()).hexdigest()
    env = wm.environ()
    REPORT['default_preferences'] = {'animations': read_pref(prefs, 'appearance.animations', True),
                                    'lightweight': read_pref(prefs, 'appearance.lightweight', False),
                                    'reduced_motion': prefs.get('reduced_motion', False),
                                    'care_enabled': read_pref(prefs, 'care.enabled', False),
                                    'compositor_enabled': read_pref(prefs, 'compositor.enabled', True),
                                    'wm_low_memory_env': env.get('MING_WM_LOW_MEMORY') == '1',
                                    'wm_reduced_env': env.get('MING_REDUCED_MOTION') == '1',
                                    'low_resource_env': env.get('MING_LOW_RESOURCE') == '1',
                                    'lightweight_env': env.get('MING_LIGHTWEIGHT') == '1',
                                    'memavailable_at_probe_kib': psutil.virtual_memory().available // 1024}

    def prop(win, name):
        value = win.get_full_property(atom(name), X.AnyPropertyType)
        return list(value.value) if value else []

    def active(win):
        return prop(root, '_NET_ACTIVE_WINDOW') == [win.id] and getattr(d.get_input_focus().focus, 'id', None) == win.id

    def managed(win):
        return win.id in prop(root, '_NET_CLIENT_LIST')

    def mapped(win):
        return win.get_attributes().map_state == X.IsViewable

    def wait(test, label, seconds=4):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            if test():
                return
            sleep(.01)
        raise RuntimeError(label)

    reader = FrameReader(root.id)
    capture = reader.read
    targets = witnesses()

    def reduce(img):
        return img.resize((img.width//2, img.height//2), Image.Resampling.NEAREST)

    def shape(img):
        return occupancy(reduce(img), tolerance=24)

    def request(win, name, *values):
        event = protocol.event.ClientMessage(window=win, client_type=atom(name),
                                             data=(32, list(values) + [0]*(5-len(values))))
        root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()

    def key(name, modifier=None):
        code = d.keysym_to_keycode(XK.string_to_keysym(name))
        mod = d.keysym_to_keycode(XK.string_to_keysym(modifier)) if modifier else None
        if mod:
            xtest.fake_input(d, X.KeyPress, mod)
        xtest.fake_input(d, X.KeyPress, code)
        xtest.fake_input(d, X.KeyRelease, code)
        if mod:
            xtest.fake_input(d, X.KeyRelease, mod)
        d.flush()

    def event_for(win, predicate):
        while d.pending_events():
            event = d.next_event()
            if getattr(getattr(event, 'window', None), 'id', None) == win.id and predicate(event):
                return True
        return False

    def window(peer=False):
        x, y, w, h, color = (1000, 33, 200, 90, 0x22446A) if peer else (WX, WY, WW, WH, BODY_PIXEL)
        item = root.create_window(x, y, w, h, 0, X.CopyFromParent, background_pixel=color,
                                  event_mask=X.KeyPressMask | X.StructureNotifyMask)
        name = 'ming-qa-motion-peer' if peer else 'ming-qa-window2701'
        item.set_wm_class(name, name)
        item.set_wm_name('Synthetic motion peer' if peer else 'Synthetic motion witness')
        item.set_wm_protocols([atom('WM_DELETE_WINDOW')])
        item.change_property(atom('_GTK_FRAME_EXTENTS'), atom('CARDINAL'), 32, [0]*4)
        item.change_property(atom('_NET_WM_WINDOW_TYPE'), atom('ATOM'), 32, [atom('_NET_WM_WINDOW_TYPE_NORMAL')])
        item.change_property(atom('_NET_WM_PID'), atom('CARDINAL'), 32, [os.getpid()])
        item.clear_area()
        d.sync()
        return item

    def icon_center(win):
        # Candidate publishes the actual button allocation; base23 lacks it.
        # Verify the unique rendered green fixture icon in either case.
        frame = capture((0, 712, SIZE[0], SIZE[1]))
        located = occupancy(frame, ICON, 10)
        bounds = located['bbox']
        if not bounds or not 100 <= located['pixels'] <= 4000:
            return None
        result = ((bounds[0]+bounds[2])//2, 712+(bounds[1]+bounds[3])//2)
        rect = prop(win, '_NET_WM_ICON_GEOMETRY')
        REPORT['checks']['last_icon'] = dict(center=result, geometry=rect[:4], count=len(rect))
        if len(rect) == 4:
            if not (rect[2] > 0 and rect[3] > 0 and rect[0] <= result[0] < rect[0]+rect[2]
                    and rect[1] <= result[1] < rect[1]+rect[3]):
                return None
        elif side != 'baseline' or rect:
            return None
        return result, bool(rect)

    def confirmed_icon(win, reason):
        # GTK layout and X11 presentation may occur on separate frames.
        last = None
        def settled():
            nonlocal last
            point = icon_center(win)
            ready = point is not None and point == last
            last = point
            return ready
        wait(settled, reason)
        return last

    def click(pos):
        xtest.fake_input(d, X.MotionNotify, x=pos[0], y=pos[1])
        xtest.fake_input(d, X.ButtonPress, 1)
        xtest.fake_input(d, X.ButtonRelease, 1)
        d.flush()

    def measure(mode, kind, cycle, action, end, focus, activate=False):
        # Sample only the app and flight path above the taskbar; the actual
        # button is located using a separate narrow strip immediately before clicking.
        first = capture()
        start_stats = shape(first)
        previous = proc_metrics(targets)
        peaks = {name: dict(rss_kib=value['rss_kib'], pss_kib=value['pss_kib']) for name, value in previous.items()}
        stamps, images = [], []
        stop = threading.Event()
        metrics_times = []
        def sample():
            while not stop.wait(.05):
                values = proc_metrics(targets)
                metrics_times.append(round((monotonic() - start) * 1000, 3))
                for name, value in values.items():
                    if name in peaks:
                        for field in ('pss_kib', 'rss_kib'):
                            if value[field] is not None:
                                peaks[name][field] = max(peaks[name][field] or 0, value[field])
        thread = threading.Thread(target=sample, daemon=True)
        focus_ms = key_ms = None
        activated = False
        start = monotonic()
        action()
        d.flush()
        next_sample = start
        thread.start()
        while monotonic()-start < .40:
            if focus_ms is None:
                if activate and managed(focus) and not activated:
                    request(focus, '_NET_ACTIVE_WINDOW', 2)
                    activated = True
                if active(focus):
                    focus_ms = (monotonic()-start)*1000
                    key('z')
            if focus_ms is not None and key_ms is None and event_for(focus, lambda event: event.type == X.KeyPress):
                key_ms = (monotonic()-start)*1000
            image = capture()
            stamps.append(round((monotonic()-start)*1000, 3))
            images.append(image if cycle == 0 else reduce(image))
            next_sample += .012
            sleep(max(0, next_sample-monotonic()))
        last = capture()
        last_time = round((monotonic() - start) * 1000, 3)
        stop.set()
        thread.join(1)
        check(not thread.is_alive() and len(metrics_times) >= 2, 'resource samples missing')
        after = proc_metrics(targets)
        reduced_images = [reduce(im) for im in images] if cycle == 0 else images
        signatures = [occupancy(img, tolerance=24) for img in reduced_images]
        expected = shape(last)
        REPORT['checks']['last_measure'] = dict(mode=mode, kind=kind, cycle=cycle, pixels=expected['pixels'],
            key_ms=key_ms, focus_ms=focus_ms, samples=len(stamps))
        wait(end, 'window state')
        check((abs(expected['pixels'] - WW*WH//4) <= WW if kind in ('open', 'restore') else expected['pixels'] < 20), 'final body pixels')
        # Nearest-neighbor sampling can vary one row for an odd height.
        check(start_stats != expected and key_ms is not None and key_ms <= 200, 'focus/input blocked')
        reduced_first, reduced_last = reduce(first), reduce(last)
        # Compare actual RGB images as well as the synthetic-color silhouette:
        # a translucent frame remains evidence even below the exact color cut.
        color_diffs = [(changed_pixels(im, reduced_first), changed_pixels(im, reduced_last)) for im in reduced_images]
        middle = {hashlib.sha256(im.tobytes()).digest() for im, (a, b) in zip(reduced_images, color_diffs)
                  if a > 64 and b > 64}
        last_other = max([t for t, (_, delta) in zip(stamps, color_diffs) if delta > 16] or [0])
        settled = next((t for t in stamps if t > last_other), None)
        check(settled is not None and settled <= 380, 'transition did not settle')
        results = {'mode': mode, 'kind': kind, 'cycle': cycle, 'settled_ms': settled,
                   'key_ms': key_ms, 'focus_ms': focus_ms, 'intermediate_frames': len(middle),
                   'sample_count': len(stamps), 'timestamps_ms': stamps, 'body_samples': signatures, 'resource_samples_ms': metrics_times,
                   'changed_from_start_and_final_pixels': color_diffs,
                   'processes': {name: {'cpu_ms': round(after[name]['cpu_ms']-v['cpu_ms'], 3), **peaks[name]}
                                 for name, v in previous.items() if name in after}}
        REPORT['rows'].append(results)
        if cycle == 0:
            clip = f'{mode}-{kind}'
            folder = OUT / clip
            folder.mkdir()
            frames = [first, *images, last]
            for i, frame in enumerate(frames):
                frame.save(folder / f'{i:03d}.png')
            REPORT['clips'][clip] = {'frames': len(frames), 'timestamps_ms': [0, *stamps, last_time]}
        checkpoint()

    peer = window(True)
    peer.map()
    d.flush()
    wait(lambda: managed(peer), 'focus witness')
    request(peer, '_NET_ACTIVE_WINDOW', 2)
    wait(lambda: active(peer), 'peer focus')
    sleep(1)
    check(shape(capture())['pixels'] < 20, 'ambiguous synthetic color')
    try:
        for mode in MODES:
            if mode == 'disabled':
                updated = json.loads(settings.read_bytes())
                update_motion_pref(updated, prefs, False)
                atomic_write(settings, json.dumps(updated).encode())
                sleep(.4)
            for cycle in range(CYCLES[mode]):
                client = window()
                measure(mode, 'open', cycle, client.map, lambda: mapped(client) and active(client), client, activate=True)
                confirmed_icon(client, 'real taskbar icon missing')
                measure(mode, 'minimize', cycle, lambda: key('comma', 'Super_L'),
                        lambda: managed(client) and not mapped(client) and active(peer), peer)
                position, published = confirmed_icon(client, 'iconified taskbar icon missing')
                if cycle == 0:
                    capture((0, 712, SIZE[0], SIZE[1])).save(OUT / f'dock-target-{mode}.png')
                    REPORT['dock_clips'].append(mode)
                measure(mode, 'restore', cycle, lambda: click(position), lambda: mapped(client) and active(client), client)
                REPORT['checks'].setdefault('real_dock_clicks', []).append({'mode': mode, 'cycle': cycle, 'published': published,
                                                                          'position': position})
                for attempt in range(2):
                    key('F4', 'Alt_L')
                    wait(lambda: event_for(client, lambda e: e.type == X.ClientMessage and e.client_type == atom('WM_PROTOCOLS')
                                            and e.data[1][0] == atom('WM_DELETE_WINDOW')), 'close confirmation protocol')
                    sleep(.14)
                    check(mapped(client) and active(client) and shape(capture())['pixels'] > 10000, 'close request disappeared early')
                measure(mode, 'close', cycle, client.destroy, lambda: not managed(client) and active(peer), peer)
            rows = [r for r in REPORT['rows'] if r['mode'] == mode]
            if mode == 'disabled':
                check(all(r['intermediate_frames'] <= 1 for r in rows), 'disabled mode still animates')
            if mode == 'default' and side != 'baseline':
                availability = {kind: sum(r['intermediate_frames'] >= 2 for r in rows if r['kind'] == kind) for kind in KINDS}
                REPORT['checks']['motion_default_observed_counts'] = availability
                # No forced override. If zero, retain this as measured default
                # degradation, without certifying enabled animation for the VM.
                REPORT['checks']['default_motion_proven'] = all(v >= 6 for v in availability.values())
                observed_default = REPORT['checks']['default_motion_proven']
                defaults = REPORT['default_preferences']
                indicated = (not defaults['animations'] or not defaults['compositor_enabled'] or defaults['lightweight']
                             or defaults['reduced_motion'] or defaults['care_enabled'] or defaults['wm_low_memory_env']
                             or defaults['wm_reduced_env'] or defaults['low_resource_env'] or defaults['lightweight_env']
                             or defaults['memavailable_at_probe_kib'] < 512*1024)
                REPORT['checks']['default_degradation_indicated'] = indicated
                check(observed_default or (not any(availability.values()) and indicated), 'default motion unproven without degradation indicator')
        REPORT['checks']['close_cancel_verified'] = True
        REPORT['checks']['default_settings_restored'] = False
        REPORT['summary'] = summarize(REPORT['rows'])
        REPORT['accepted'] = True
    finally:
        # Only restore the animation value, preserve other concurrent shell state.
        updated = json.loads(settings.read_bytes())
        update_motion_pref(updated, prefs)
        atomic_write(settings, json.dumps(updated).encode())
        REPORT['checks']['default_settings_restored'] = read_pref(json.loads(settings.read_text()), 'appearance.animations') == read_pref(prefs, 'appearance.animations')
        peer.destroy()
        d.flush()
        reader.close()
        d.close()


if __name__ == '__main__':
    armed = False
    try:
        guard(sys.argv[1])
        check(sys.argv[2] in ('baseline', 'overlay', 'native'))
        armed = True
        os.umask(0o077)
        OUT.mkdir(mode=0o700)
        run(sys.argv[2])
    except Exception as exc:
        REPORT['accepted'] = False
        REPORT['error_type'] = type(exc).__name__
        import traceback
        REPORT['checks']['failure_lines'] = [entry.lineno for entry in traceback.extract_tb(exc.__traceback__)
                                             if entry.filename == __file__][-6:]
        # All RuntimeError text in this script is a fixed check label, but avoid
        # exporting even an unexpected external exception message.
        raise SystemExit(1) from None
    finally:
        if armed:
            checkpoint()
            (OUT / 'done').write_text('pass' if REPORT['accepted'] else 'fail')
