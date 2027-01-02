"""Drive the unmodified Recorder UI in a fresh, synthetic Xvfb Ming session.

No host desktop, portal grant, physical device, login or external media is used.
Only numeric summaries of decoded frames leave the private temporary directory.
"""
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
import time


EVIDENCE = Path('/home/mingrecqa/evidence/recording.json')
SIZE = (1280, 800)
NORMAL = (218, 140, 840, 510)
FULL = (0, 0, *SIZE)
BARS = {'Ming 开始', 'Ming dock', 'Ming 状态'}
PHASES = ('window', 'full', 'dock', 'hidden', 'restored')
BEFORE, DURING, AFTER = (24, 109, 88), (35, 77, 162), (132, 61, 89)


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def private_ci():
    return (sys.platform == 'linux' and sys.flags.isolated and Path('/.dockerenv').is_file()
            and os.getuid() == os.geteuid() >= 1000 and pwd.getpwuid(os.getuid()).pw_name == 'mingrecqa'
            and os.getenv('CI') == os.getenv('GITHUB_ACTIONS') == 'true'
            and os.getenv('MING_PRIVATE_RECORDER_QA') == '1' and not os.getenv('WAYLAND_DISPLAY'))


def check_xvfb():
    match = re.fullmatch(r':(\d+)(?:\.0)?', os.getenv('DISPLAY', ''))
    require(private_ci() and match and os.getenv('XDG_SESSION_TYPE') == 'x11'
            and os.getenv('GDK_BACKEND') == 'x11', 'isolated X11 required')
    pid = int(Path(f'/tmp/.X{match[1]}-lock').read_text().strip())
    proc = Path('/proc') / str(pid)
    require(proc.stat().st_uid == os.getuid() and (proc / 'comm').read_text().strip() == 'Xvfb'
            and Path.home().parent == Path('/tmp') and Path.home().name.startswith('ming-recorder-')
            and Path.home().stat().st_uid == os.getuid()
            and Path.home().resolve(strict=True) == Path.home(), 'not a private synthetic display')


def classify(im):
    """Classify a decoded 160x100 thumbnail, allowing for YUV conversion."""
    from PIL import ImageStat

    def near(box, target):
        rgb = ImageStat.Stat(im.crop(box)).mean
        return max(abs(x-y) for x, y in zip(rgb, target)) <= 18

    center = (69, 39, 91, 60)
    if near(center, BEFORE):
        return 'window'
    if near(center, AFTER):
        return 'restored'
    if not near(center, DURING) or not all(near(box, DURING) for box in (
            (2, 2, 12, 12), (147, 2, 158, 14), (2, 74, 14, 85), (147, 74, 158, 85))):
        return None
    # Test the central Dock and both companion panels independently.
    covered = [not near(box, DURING) for box in ((4, 92, 21, 97), (73, 92, 87, 97), (129, 92, 156, 97))]
    return 'dock' if all(covered) else 'full' if not any(covered) else None


def decode(path, result):
    from PIL import Image

    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 128 * 1024**2
            and Path.home() in path.resolve().parents, 'invalid temporary recording')
    info = subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_entries',
                           'stream=codec_type,codec_name,width,height,duration,nb_read_frames',
                           '-of', 'json', str(path)], capture_output=True, timeout=30, check=True)
    streams = json.loads(info.stdout)['streams']
    require(len(streams) == 1 and streams[0]['codec_type'] == 'video'
            and streams[0]['codec_name'] == 'h264', 'expected a single silent H.264 track')
    stream = streams[0]
    count, seconds = int(stream['nb_read_frames']), float(stream['duration'])
    require((stream['width'], stream['height']) == SIZE and 12 <= count <= 1500 and 3 <= seconds <= 50,
            'invalid recording extent')
    raw = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-threads', '2',
                          '-i', str(path), '-map', '0:v:0', '-an', '-vf', 'scale=160:100:flags=area',
                          '-fps_mode', 'passthrough', '-frames:v', '1500', '-pix_fmt', 'rgb24',
                          '-f', 'rawvideo', 'pipe:1'], capture_output=True, timeout=30, check=True).stdout
    stride = 160 * 100 * 3
    require(len(raw) == count * stride, 'incomplete decode')
    result.update(codec='h264', audio_tracks=0, size=SIZE, decoded=count,
                  duration_s=round(seconds, 3), measured_fps=round(count / seconds, 2),
                  blank_frames=0, phase_start_frames={})
    consecutive = 0
    order = iter(PHASES)
    expected = next(order)
    for n in range(count):
        image = Image.frombytes('RGB', (160, 100), raw[n * stride:(n+1) * stride])
        lo, hi = image.convert('L').getextrema()
        result['blank_frames'] += int(lo > 245 or hi < 10)
        if expected is None:
            continue
        label = classify(image)
        match = label == ('full' if expected == 'hidden' else expected)
        consecutive = consecutive + 1 if match else 0
        if consecutive >= 3:
            result['phase_start_frames'][expected] = n - 2
            expected = next(order, None)
            consecutive = 0
    require(expected is None and result['blank_frames'] == 0, 'recorded display transitions missing or blank')


def exercise(result):
    check_xvfb()
    from Xlib import X, display, error, protocol

    d = display.Display()
    root = d.screen().root
    require((d.screen().width_in_pixels, d.screen().height_in_pixels) == SIZE
            and not root.query_tree().children, 'expected an empty Xvfb')
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'apps/ming-recorder'))
    import main as studio
    from gi.repository import GLib

    require(Path.home() in studio.RECORD_DIR.resolve().parents, 'unexpected recording directory')
    atom = d.intern_atom
    fs = atom('_NET_WM_STATE_FULLSCREEN')
    stage = result['stages'] = []
    context = GLib.MainContext.default()
    app = studio.Recorder()
    session = subprocess.Popen(['ming-session'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    recording = False

    def prop(w, key):
        value = w.get_full_property(atom(key), X.AnyPropertyType)
        return list(value.value) if value else []

    def bars():
        found = set()
        for w in root.query_tree().children:
            try:
                if w.get_attributes().map_state != X.IsViewable:
                    continue
                if 'ming-shell' not in (w.get_wm_class() or ()):
                    continue
                label = bytes(prop(w, '_NET_WM_NAME')).decode('utf-8', 'replace')
                if label in BARS:
                    found.add(label)
            except error.BadWindow:
                continue
        return found

    def pump():
        for _ in range(24):
            if not context.iteration(False):
                break
        require(session.poll() is None, 'desktop session stopped')
        if recording:
            require(app.record_state() == 'recording', 'capture interrupted')
        time.sleep(.012)

    def wait(name, test, timeout=12):
        result['step'] = name
        until = time.monotonic() + timeout
        while not test():
            require(time.monotonic() < until, 'timeout at ' + name)
            pump()

    def state(full, shown):
        geom = window.get_geometry()
        return (prop(root, '_NET_ACTIVE_WINDOW') == [window.id]
                and (fs in prop(window, '_NET_WM_STATE')) == full
                and (geom.x, geom.y, geom.width, geom.height) == (FULL if full else NORMAL)
                and bars() == (BARS if shown else set()))

    def paint(name, color, full, shown):
        wait(name, lambda: state(full, shown))
        pixel = int.from_bytes(bytes(color), 'big')
        window.change_attributes(background_pixel=pixel)
        window.clear_area()
        gc = window.create_gc(foreground=0xffd650)
        # Generate visible changes throughout each dwell. Keep all marker
        # motion away from the decoder's corner, center and Dock samples.
        for index in range(12):
            window.clear_area(12, 26, 232, 56)
            window.fill_rectangle(gc, 20 + 15 * index, 30, 38, 40)
            d.flush()
            end = time.monotonic() + .095
            while time.monotonic() < end:
                pump()
        gc.free()
        require(state(full, shown), 'unexpected display state at ' + name)
        stage.append(name)

    def xdo(*args):
        subprocess.run(['xdotool', *args], timeout=4, check=True)

    try:
        wait('desktop', lambda: bars() == BARS and bool(prop(root, '_NET_SUPPORTING_WM_CHECK')), 45)
        require(app.register(None) and not app.get_is_remote(), 'unexpected recorder service')
        app.activate()
        wait('mapped', lambda: app.start_button.get_mapped() and bool(prop(root, '_NET_ACTIVE_WINDOW')))
        require(not app.x11_fallback.get_active() and app.audio.get_selected() == 0
                and app.quality.get_selected() == 0 and app.capture is None, 'unsafe recorder defaults')
        check_xvfb()
        app.x11_fallback.set_active(True)
        app.start_button.emit('clicked')
        wait('first-preview', lambda: app.record_state() == 'recording'
             and app.stop_button.get_sensitive() and app.preview.get_visible_child_name() == 'media', 20)
        recording = True
        require(not app.x11_fallback.get_active() and app.capture.audio == 'none'
                and app.capture.profile.key == 'standard' and app.capture.pipeline is not None
                and app.capture.pipeline.get_by_name('ximagesrc0') is not None, 'unexpected capture route')
        result.update(source='Xvfb ximagesrc', one_shot=True, profile='standard')
        window = root.create_window(*NORMAL, 0, X.CopyFromParent, background_pixel=0x186d58)
        window.set_wm_class('ming-qa-canvas', 'MingQACanvas')
        window.change_property(atom('_GTK_FRAME_EXTENTS'), atom('CARDINAL'), 32, [0] * 4)
        window.change_property(atom('_NET_WM_WINDOW_TYPE'), atom('ATOM'), 32,
                               [atom('_NET_WM_WINDOW_TYPE_NORMAL')])
        window.map()
        d.flush()
        wait('canvas', lambda: window.id in prop(root, '_NET_CLIENT_LIST'))
        root.send_event(protocol.event.ClientMessage(
            window=window, client_type=atom('_NET_ACTIVE_WINDOW'), data=(32, [2, 0, 0, 0, 0])),
            event_mask=X.SubstructureNotifyMask | X.SubstructureRedirectMask)
        d.flush()
        # Within the overlay's vertical band but outside every control.
        xdo('mousemove', '211', '750')
        paint('window', BEFORE, False, True)
        xdo('key', 'F11')
        paint('full', DURING, True, False)
        xdo('key', 'Super_L+h')
        paint('dock', DURING, True, True)
        xdo('key', 'Escape')
        paint('hidden', DURING, True, False)
        xdo('key', 'F11')
        paint('restored', AFTER, False, True)
        window.destroy()
        d.flush()
        wait('studio', lambda: bool(prop(root, '_NET_ACTIVE_WINDOW'))
             and window.id not in prop(root, '_NET_CLIENT_LIST') and app.stop_button.get_sensitive())
        recording = False
        app.stop_button.emit('clicked')
        wait('saved', lambda: not app.is_busy() and app.last_result and len(app.timeline.clips) == 1, 40)
        require(not app.capture.warning and app.edit_result.get_sensitive(), 'partial recording')
        result['step'] = 'decode'
        decode(Path(app.last_result), result)
        result.update(step='complete', passed=True)
    finally:
        recording = False
        if app.capture and app.record_state() in ('starting', 'paused', 'recording'):
            app.stop_capture()
        app.quit()
        d.close()
        if session.poll() is None:
            session.terminate()
            session.wait(timeout=25)


def main():
    require(private_ci(), 'requires the dedicated disposable Debian CI account')
    if sys.argv[1:] == ['--private']:
        result = dict(passed=False, step='isolation')
        try:
            exercise(result)
        finally:
            EVIDENCE.write_text(json.dumps(result, indent=2))
        return
    require(not sys.argv[1:] and not os.environ.get('DISPLAY') and not os.environ.get('XAUTHORITY')
            and not os.environ.get('DBUS_SESSION_BUS_ADDRESS'), 'no ambient session allowed')
    with tempfile.TemporaryDirectory(prefix='ming-recorder-', dir='/tmp') as home:
        config = Path(home) / '.config/ming/settings.json'
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({'oobe': {'completed': True}}))
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home+'/.config',
                   XDG_DATA_HOME=home+'/.local/share', XDG_CACHE_HOME=home+'/.cache',
                   XDG_STATE_HOME=home+'/.local/state', XDG_SESSION_TYPE='x11', GDK_BACKEND='x11',
                   MING_SESSION_DISABLE_POWER_SYSCALL='1', GTK_A11Y='none', GSK_RENDERER='cairo')
        subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 1280x800x24 -nolisten tcp',
                        'dbus-run-session', '--', sys.executable, '-IB', __file__, '--private'],
                       env=env, timeout=170, check=True)


if __name__ == '__main__':
    main()
