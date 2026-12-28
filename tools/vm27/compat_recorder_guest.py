"""Drive the installed recorder in the isolated Family 15h X11 session.

The displayed canvas is generated locally with X11 drawing operations. Use the
product's normal Recorder actions, actual screen source, and timeline export.
No private display, host files, audio or network content is involved.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

HOME = Path('/home/mingtester')
FIXTURE = HOME / '.cache/compat-recorder'
READY = HOME / '.cache/compat-recorder-ready'
EXPORTED = HOME / '.cache/compat-recorder-exported'
PRODUCT = Path('/usr/local/lib/ming-os/ming-recorder')
MODULES = ('main.py', 'lib/capture.py', 'lib/encoder.py', 'lib/timeline.py')
COLORS = (0xff0000, 0x00ff00, 0xffff00, 0x0000ff, 0xff00ff, 0x00ffff)


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def locked_fixture():
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    cpu = Path('/proc/cpuinfo').read_text()
    require(sys.flags.isolated and sys.platform == 'linux' and not sys.argv[1:]
            and os.getuid() == os.geteuid() == 1000 and Path.home() == HOME
            and HOME.resolve() == HOME and HOME.stat().st_uid == 1000
            and FIXTURE.parent.resolve() == FIXTURE.parent and not FIXTURE.exists()
            and not FIXTURE.is_symlink() and not READY.exists() and not READY.is_symlink()
            and not EXPORTED.exists() and not EXPORTED.is_symlink()
            and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQACpu'
            and Path('/sys/class/dmi/id/sys_vendor').read_text().strip() == 'QEMU'
            and Path('/etc/ming-ota-slot').read_text().strip() == 'A'
            and not {'boot=live', 'noxsave', 'ming.graphics=compat'}.intersection(Path('/proc/cmdline').read_text().split())
            and os.environ.get('XDG_CURRENT_DESKTOP') == 'Ming'
            and os.environ.get('XDG_SESSION_TYPE') == 'x11' and os.environ.get('DISPLAY', '').startswith(':')
            and not os.environ.get('WAYLAND_DISPLAY')
            and build['version'] == '27.0.0-rc.3' and build['profile'] == 'beta-candidate'
            and build['release_eligible'] is True and build['architecture'] == 'amd64'
            and len(re.findall(r'^vendor_id\s*:\s*AuthenticAMD$', cpu, re.M)) == 2
            and len(re.findall(r'^cpu family\s*:\s*21$', cpu, re.M)) == 2,
            'expected the private installed AMD virtual desktop')
    FIXTURE.mkdir(mode=0o700)
    return build


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def copy_recording(source, report):
    require(source.is_file() and not source.is_symlink() and source.resolve() == source
            and HOME in source.parents and source.stat().st_uid == os.getuid()
            and 32 < source.stat().st_size < 32*1024**2, 'unexpected recording output')
    saved = FIXTURE / 'recording.mp4'
    with saved.open('xb') as stream, source.open('rb') as original:
        shutil.copyfileobj(original, stream)
    report['recording_sha256'] = digest(source)
    require(digest(saved) == report['recording_sha256'], 'recording copy mismatch')


def exercise(report):
    from Xlib import X, display
    for name in MODULES:
        p = PRODUCT / name
        require(p.is_file() and not p.is_symlink() and p.stat().st_uid == 0
                and not p.stat().st_mode & 0o022, 'unexpected installed recorder source')
    report['installed_modules'] = {name: digest(PRODUCT / name) for name in MODULES}
    sys.path.insert(0, str(PRODUCT))
    import main as studio
    from lib import encoder
    from gi.repository import GLib

    require(HOME in studio.RECORD_DIR.resolve().parents, 'unexpected recording directory')
    app = studio.Recorder()
    ctx = GLib.MainContext.default()
    display_conn = display.Display()
    screen = display_conn.screen()
    width, height = screen.width_in_pixels, screen.height_in_pixels
    require((width, height) in ((1280, 800), (1024, 768)) and screen.root_depth == 24,
            'unexpected disposable display geometry')
    report['display'] = [width, height]
    canvas = None
    gc = None

    def pump():
        for _ in range(12):
            if not ctx.iteration(False):
                break
        time.sleep(.015)

    def wait(stage, condition, seconds):
        report['step'] = stage
        end = time.monotonic() + seconds
        while not condition():
            require(time.monotonic() < end, 'recorder stage timed out')
            if app.capture is not None:
                require(app.capture.state != 'error', 'recording failed')
            pump()

    def marker_position(index):
        return 20+(index*137)%(width-180),height//3+(index*67)%(height//3)

    def paint(index):
        for col, color in enumerate(COLORS):
            gc.change(foreground=color)
            left, right = width*col//len(COLORS), width*(col+1)//len(COLORS)
            canvas.fill_rectangle(gc, left, 0, right-left, height)
        # A large high-contrast marker moves through the actual X11 screen.
        # Its position changes even on slow instruction-level emulation.
        gc.change(foreground=0x000000 if index % 2 else 0xffffff)
        x,y=marker_position(index)
        canvas.fill_rectangle(gc, x, y, 150, 104)
        display_conn.sync()

    def visible_canvas(index):
        # Check actual desktop pixels, not the canvas's own X window buffer.
        # Three fixed rows span the screen and include the region previously
        # obscured by the recorder window. Check the painted marker as well.
        root=screen.root
        mx,my=marker_position(index)
        marker=0x000000 if index%2 else 0xffffff
        def pixel(data,offset):
            return int.from_bytes(data[offset:offset+3],'little')
        for y in (height//8,height//2,7*height//8):
            reply=root.get_image(0,y,width,1,X.ZPixmap,0xffffffff)
            if reply is None or len(reply.data)!=width*4:
                return False
            for col,color in enumerate(COLORS):
                x=width*(2*col+1)//(2*len(COLORS))
                expected=marker if mx<=x<mx+150 and my<=y<my+104 else color
                if pixel(reply.data,4*x)!=expected:
                    return False
        reply=root.get_image(mx+75,my+52,1,1,X.ZPixmap,0xffffffff)
        return reply is not None and len(reply.data)==4 and pixel(reply.data,0)==marker

    try:
        require(app.register(None) and not app.get_is_remote(), 'unexpected recorder session')
        app.activate()
        wait('recorder-window', lambda: app.start_button.get_mapped(), 35)
        require(app.audio.get_selected() == 0 and not app.x11_fallback.get_active()
                and app.quality.get_selected() == 0, 'unexpected capture defaults')
        # Explicitly select the existing low-resource profile and one-time X11
        # fallback for the synthetic display. Do not change portal service or
        # bypass a denied portal request.
        app.quality.set_selected(1)
        app.x11_fallback.set_active(True)
        app.start_button.emit('clicked')
        wait('recording', lambda: app.record_state() == 'recording' and app.capture.pipeline is not None, 65)
        capture_started=time.monotonic()
        source = app.capture.pipeline.get_by_name('ximagesrc0')
        require(source is not None and app.capture.audio == 'none' and app.capture.profile.key == 'light'
                and not app.x11_fallback.get_active(), 'unexpected capture source or profile')
        report.update(quality='light', source='actual guest X11 ximagesrc', one_shot=True, audio='none')
        # Start the product normally, then minimize its live-preview window
        # as a user would and expose the test pattern. The previous fixture
        # mapped behind the GTK window and accidentally recorded its preview.
        app.window.minimize()
        canvas = screen.root.create_window(0, 0, width, height, 0, X.CopyFromParent,
                   X.InputOutput, X.CopyFromParent, background_pixel=COLORS[0], override_redirect=True)
        canvas.map()
        canvas.configure(stack_mode=X.Above)
        gc = canvas.create_gc(foreground=COLORS[0])
        paint(0)
        wait('canvas-visible',lambda: visible_canvas(0),3.5)
        report['canvas_start_delay_ms']=round(1000*(time.monotonic()-capture_started))
        require(report['canvas_start_delay_ms']<=3500,'test canvas became visible too late for fixed sample positions')
        with READY.open('x'):
            pass
        report['step'] = 'moving-canvas'
        begin = time.monotonic()
        phases = 0
        while time.monotonic() - begin < 24:
            require(app.record_state() == 'recording', 'capture interrupted')
            paint(phases)
            wait('moving-canvas',lambda: visible_canvas(phases),2)
            phases += 1
            deadline = time.monotonic()+.60
            while time.monotonic() < deadline:
                pump()
        report['canvas_changes'] = phases
        report['verified_canvas_changes']=phases
        report['canvas_method']='minimized-recorder-verified-root-pixels'
        report['canvas_dwell_ms']=round(1000*(time.monotonic()-begin))
        require(phases >= 12, 'insufficient displayed motion')
        app.stop_button.emit('clicked')
        wait('recording-finalized', lambda: not app.is_busy() and app.last_result is not None
             and len(app.timeline.clips) == 1, 65)
        require(app.capture.state == 'finished' and not app.capture.warning
                and app.edit_result.get_sensitive(), 'partial or unsuccessful screen recording')
        recording = Path(app.last_result)
        copy_recording(recording, report)
        gc.free()
        gc=None
        canvas.destroy()
        canvas=None
        display_conn.sync()
        app.window.present()
        clip = app.timeline.clips[0]
        # Two non-adjacent ranges of the actual recorded moving canvas.
        require(clip.length >= 180, 'recording shorter than six seconds on timeline')
        first, second = clip.length//6, clip.length//2
        duration = 45
        require(first/30*1000>=report['canvas_start_delay_ms']+500,
                'fixed first edit range starts before the verified canvas')
        app.edit_result.emit('clicked')
        wait('timeline-ui', lambda: app.timeline_mode.get_active() and app.export_button.get_mapped(), 15)
        app.trim_in.set_value(first)
        app.trim_out.set_value(second+duration)
        app.edit_buttons[-1].emit('clicked')
        app.cut_point.set_value(second)
        app.edit_buttons[0].emit('clicked')
        app.trim_in.set_value(first)
        app.trim_out.set_value(first+duration)
        app.edit_buttons[-1].emit('clicked')
        report['timeline_ranges'] = [[part.start, part.end] for part in app.timeline.clips]
        report['timeline_frames'] = app.timeline.duration
        require(report['timeline_ranges'] == [[first,first+duration],[second,second+duration]],
                'timeline UI did not preserve the selected edit ranges')
        destination = FIXTURE / 'export.mp4'
        app.export_to(destination)
        wait('exported', lambda: not app.exporting and destination.is_file(), 315)
        require(destination.stat().st_uid == os.getuid() and not destination.is_symlink()
                and 32 < destination.stat().st_size < 32*1024**2
                and digest(recording) == report['recording_sha256'], 'export or preservation failed')
        report['ui_export_confirmed']=app.message.get_text().startswith('已导出视频：')
        require(report['ui_export_confirmed'], 'recorder did not report completed export in its UI')
        report['export_sha256'] = digest(destination)
        report['original_preserved'] = True
        report['encoder_selection'] = ('portable' if encoder.x264_tuning() == encoder.PORTABLE_X264 else 'native')
        report['selector_misses'] = encoder.x264_tuning.cache_info().misses
        require(report['selector_misses'] == 1, 'encoder probe was not shared')
        report.update(step='complete', passed=True)
        displayed=time.monotonic()+1.5
        while time.monotonic()<displayed:
            pump()
        with EXPORTED.open('x'):
            pass
        # Allow the host time to capture the finished actual recorder window.
        end = time.monotonic()+8
        while time.monotonic() < end:
            pump()
    finally:
        if gc is not None:
            gc.free()
        if canvas is not None:
            canvas.destroy()
            display_conn.sync()
        if app.capture and app.record_state() in ('starting', 'recording', 'paused'):
            app.stop_capture()
        app.quit()
        display_conn.close()


def main():
    build = locked_fixture()
    report = dict(passed=False, build_id=build['build_id'], synthetic=True, real_guest_screen=True, step='isolation')
    try:
        exercise(report)
    except Exception as error:
        report['error_type'] = type(error).__name__
        if isinstance(error, subprocess.CalledProcessError):
            report['exit_code'] = error.returncode
    finally:
        with (FIXTURE / 'report.json').open('x') as stream:
            json.dump(report, stream)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
