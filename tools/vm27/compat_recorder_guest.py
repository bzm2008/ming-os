"""Drive the installed recorder in the isolated Family 15h X11 session.

The displayed canvas is generated locally with X11 drawing operations. Use the
product's normal Recorder actions, actual screen source, and timeline export.
No private display, host files, audio or network content is involved.
"""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

HOME = Path('/home/mingtester')
FIXTURE = HOME / '.cache/compat-recorder'
READY = HOME / '.cache/compat-recorder-ready'
EXPORTED = HOME / '.cache/compat-recorder-exported'
EXPORT_FAILED = HOME / '.cache/compat-recorder-export-failed'
EXPORT_DIAGNOSTICS = 'export-observation.json'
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
            and not EXPORT_FAILED.exists() and not EXPORT_FAILED.is_symlink()
            and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'MingQACpu'
            and Path('/sys/class/dmi/id/sys_vendor').read_text().strip() == 'QEMU'
            and Path('/etc/ming-ota-slot').read_text().strip() == 'A'
            and not {'boot=live', 'noxsave', 'ming.graphics=compat'}.intersection(Path('/proc/cmdline').read_text().split())
            and os.environ.get('XDG_CURRENT_DESKTOP') == 'Ming'
            and os.environ.get('XDG_SESSION_TYPE') == 'x11' and os.environ.get('DISPLAY', '').startswith(':')
            and not os.environ.get('WAYLAND_DISPLAY')
            and (build['version'], build['profile']) in (('27.0.0-rc.3', 'beta-candidate'),
                                                      ('27.0.0', 'release-candidate'))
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



# Diagnose the installed app without modifying its callbacks, encoder or files.
# Only these finite code labels and numbers may leave the throwaway guest.
ERROR_LABELS=(
    ('frame-count-mismatch',('导出视频的帧数与时间线不一致',)),
    ('codec-mismatch',('未生成指定的视频编码',)),
    ('media-timeout',('媒体处理超时','timed out','time out')),
    ('mlt-profile',('mlt profile unavailable',)),
    ('mlt-source',('mlt could not open','source length changed')),
    ('empty-output',('output file is empty','no readable video stream')),
    ('missing-path',('no such file','not found','invalid local source')),
    ('permission',('permission denied','operation not permitted')),
    ('output-exists',('file exists','already exists')),
    ('no-space',('no space left','disk full')),
    ('illegal-instruction',('illegal instruction','sigill','signal 4')),
    ('decoder',('error while decoding','invalid nal','error submitting packet','invalid data found')),
    ('encoder',('error while opening encoder','error initializing output stream','could not open codec','error initializing encoder')),
    ('filter',('failed to configure output pad','error reinitializing filters','failed to inject frame','error applying filters')),
    ('audio',('audio device','audio filter','audio stream')),
    ('probe-exit',('ffprobe',)),
    ('media-command-exit',('returned non-zero exit status',)),
)
TRACE_FUNCTIONS={
    'lib/timeline.py':{'export','producer','run_media','encode_segment','has_audio'},
    'lib/encoder.py':{'video_stats','x264_tuning','publish','_test_picture','__enter__','__exit__'},
    'main.py':{'work','export_to','export_complete','show_error'},
}
EXCEPTION_TYPES={'RuntimeError','ValueError','OSError','FileNotFoundError','FileExistsError','PermissionError',
                 'CalledProcessError','TimeoutExpired','TypeError','MemoryError','OverflowError','AttributeError'}


def error_label(detail):
    detail=str(detail).casefold()
    for label,patterns in ERROR_LABELS:
        if any(pattern in detail for pattern in patterns):
            return label
    return 'other-product-error'


def source_location(frame):
    filename=frame.f_code.co_filename
    prefix=str(PRODUCT)+'/'
    if not filename.startswith(prefix):
        return None
    relative=filename[len(prefix):]
    function=frame.f_code.co_name
    if function not in TRACE_FUNCTIONS.get(relative,()):
        return None
    return dict(module=relative,function=function,line=frame.f_lineno)


class ExportWarningObserver(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.codes=[]

    def emit(self,record):
        try:
            message=record.getMessage()
            if message.startswith('视频导出失败。请检查输出位置与源文件。') and len(self.codes)<16:
                self.codes.append(error_label(message))
        except (TypeError,ValueError):
            pass


def path_measurement(path):
    try:
        info=path.lstat()
        if path.is_symlink() or not path.is_file() or info.st_uid!=os.getuid():
            return dict(state='unsafe',bytes=0)
        size=info.st_size
        return dict(state='regular' if size else 'empty',bytes=size)
    except FileNotFoundError:
        return dict(state='missing',bytes=0)
    except OSError:
        return dict(state='unsafe',bytes=0)


def file_progress(destination):
    staging=[]
    for path in FIXTURE.glob('.ming-edit-*'):
        try:
            if path.is_dir() and not path.is_symlink() and path.stat().st_uid==os.getuid():
                staging.append(path)
        except FileNotFoundError:
            continue
    temporaries=[path for path in FIXTURE.glob('.ming-recorder-*') if path.suffix=='.mp4']
    result=dict(destination=path_measurement(destination),staging_dirs=len(staging),temporary_outputs=len(temporaries),
                segment0={'state':'missing','bytes':0},segment1={'state':'missing','bytes':0},
                manifest={'state':'missing','bytes':0},temporary={'state':'missing','bytes':0})
    if len(staging)==1:
        result.update(segment0=path_measurement(staging[0]/'clip-0000.mkv'),
                      segment1=path_measurement(staging[0]/'clip-0001.mkv'),
                      manifest=path_measurement(staging[0]/'clips.ffconcat'))
    if len(temporaries)==1:
        result['temporary']=path_measurement(temporaries[0])
    return result


def process_stage(name,args):
    if name=='ffprobe':
        if '-count_packets' in args:
            return 'output-packet-count'
        if 'stream=index' in args:
            return 'source-audio-probe'
        if 'stream=codec_name,nb_frames,duration' in args:
            return 'output-video-stats'
        return 'other-probe'
    if args and Path(args[-1]).name in ('clip-0000.mkv','clip-0001.mkv'):
        return 'segment-0' if Path(args[-1]).name=='clip-0000.mkv' else 'segment-1'
    if 'concat' in args:
        return 'concat'
    if any(value.startswith('testsrc2=') for value in args):
        return 'encoder-probe'
    return 'other-encoder'


def media_children():
    # Do not enumerate unrelated user processes. These are only our own
    # recorder worker threads' direct children, normally FFmpeg or ffprobe.
    ids=set()
    for children in Path('/proc/self/task').glob('*/children'):
        try:
            ids.update(int(number) for number in children.read_text().split() if number.isdigit())
        except OSError:
            continue
    observations=[]
    for pid in sorted(ids):
        proc=Path('/proc')/str(pid)
        try:
            if proc.stat().st_uid!=os.getuid():
                continue
            name=(proc/'comm').read_text().strip()
            if name not in ('ffmpeg','ffprobe') or (proc/'exe').resolve()!=Path('/usr/bin')/name:
                continue
            args=(proc/'cmdline').read_bytes().decode(errors='replace').rstrip('\0').split('\0')
            fields=(proc/'stat').read_text().rsplit(')',1)[1].split()
            state=fields[0] if fields[0] in ('R','S','D','Z','T','I') else 'other'
            observations.append(dict(stage=process_stage(name,args),state=state,
                                     cpu_ticks=int(fields[11])+int(fields[12])))
        except (OSError,ValueError,IndexError):
            continue
    return sorted(observations,key=lambda row:(row['stage'],row['state']))


def worker_locations():
    locations=[]
    for tid,frame in sys._current_frames().items():
        if tid==threading.get_ident():
            continue
        while frame is not None:
            location=source_location(frame)
            if location is not None:
                locations.append(location)
                break
            frame=frame.f_back
    return sorted(locations,key=lambda row:(row['module'],row['function'],row['line']))


def export_ui(app):
    message=app.message.get_text()
    if message.startswith('正在导出视频'):
        return 'exporting'
    if message.startswith('已导出视频：'):
        return 'confirmed'
    if message.startswith('视频导出失败。'):
        return 'product-error'
    if message.startswith('请等待当前任务完成。'):
        return 'busy-rejected'
    if message.startswith('请使用 .mp4 或 .webm'):
        return 'format-rejected'
    return 'other'


def observe_export(app,destination,pump,report,seconds=315):
    """Observe normal export_to and its real completion callback, even on error."""
    require(destination.parent==FIXTURE and not destination.exists() and not destination.is_symlink(),
            'unexpected export destination')
    start=time.monotonic()
    root=logging.getLogger()
    observer=ExportWarningObserver()
    root.addHandler(observer)
    trace_errors=[]
    prior_trace=getattr(threading,'gettrace',lambda:None)()
    # Observe exceptions within exact installed source frames, without replacing
    # product functions or changing their return values. Normal FFmpeg work and
    # native MLT calls are untouched. Record only code locations and enums.
    def trace_call(frame,event,arg):
        if event!='call' or source_location(frame) is None:
            return None
        frame.f_trace_lines=False
        return trace_exception
    def trace_exception(frame,event,arg):
        if event=='exception' and len(trace_errors)<32:
            try:
                exception_type,exception,_=arg
                typ=exception_type.__name__
                trace_errors.append(dict(source_location(frame),
                    exception_type=typ if typ in EXCEPTION_TYPES else 'other',error_code=error_label(exception)))
            except (TypeError,ValueError):
                pass
        return trace_exception
    threading.settrace(trace_call)
    samples=[]
    trace_path=FIXTURE/EXPORT_DIAGNOSTICS
    next_sample=0
    previous=None
    outcome='running'
    def note(force=False):
        nonlocal next_sample,previous
        elapsed=round(1000*(time.monotonic()-start))
        row=dict(elapsed_ms=elapsed,ui=export_ui(app),exporting=bool(app.exporting),
                 modal_windows=sum(1 for window in app.get_windows() if window.get_modal() and window.get_visible()),
                 workers=worker_locations(),children=media_children(),files=file_progress(destination))
        state=(row['ui'],row['exporting'],row['modal_windows'],tuple((item['module'],item['function'],item['line']) for item in row['workers']),
               tuple(item['stage'] for item in row['children']),
               tuple((key,value['state']) for key,value in row['files'].items() if isinstance(value,dict)))
        if force or state!=previous or elapsed>=next_sample:
            if len(samples)<128:
                samples.append(row)
            previous=state
            next_sample=elapsed+5000
            payload=dict(version=1,outcome=outcome,samples=samples,warning_codes=observer.codes,trace_errors=trace_errors,
                         truncated=len(samples)>=128,synthetic=True,budget_seconds=seconds)
            temporary=trace_path.with_suffix('.tmp')
            with temporary.open('w') as stream:
                json.dump(payload,stream,separators=(',',':'))
            os.replace(temporary,trace_path)
    try:
        report['step']='export-start'
        note(force=True)
        app.export_to(destination)
        report['step']='exported'
        note(force=True)
        deadline=start+seconds
        while app.exporting and time.monotonic()<deadline:
            pump()
            note()
        pump()
        status=export_ui(app)
        if app.exporting:
            outcome='worker-still-active-timeout'
        elif status=='confirmed' and path_measurement(destination)['state']=='regular':
            outcome='confirmed'
        elif status=='product-error':
            outcome='product-error'
        elif status in ('busy-rejected','format-rejected'):
            outcome=status
        elif status=='confirmed':
            outcome='confirmed-output-missing'
        else:
            outcome='completion-unobserved'
        report['export_outcome']=outcome
        report['export_elapsed_ms']=round(1000*(time.monotonic()-start))
        if observer.codes:
            report['export_error_code']=observer.codes[-1]
        if outcome!='confirmed':
            with EXPORT_FAILED.open('x'):
                pass
            # Retain one actual safe UI screenshot of this failed export
            # before cleanup. No dialog dismissal or additional action.
            until=time.monotonic()+8
            while time.monotonic()<until:
                pump()
            raise RuntimeError('recorder export did not complete successfully')
    finally:
        try:
            note(force=True)
        finally:
            root.removeHandler(observer)
            threading.settrace(prior_trace)


def cadence_ranges(length):
    require(type(length) is int and length>=180,'recording shorter than six seconds on timeline')
    first=(length//6)|1
    second=(length//2)&~1
    duration=45
    require(first%2==1 and second%2==0 and first+duration<second and second+duration<=length,
            'invalid odd/even cadence test ranges')
    return first,second,duration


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
        if hasattr(app, 'privacy_pending'):
            def consent():
                return [w for w in studio.Gtk.Window.get_toplevels()
                        if isinstance(w, studio.Gtk.MessageDialog) and w.get_visible()
                        and w.get_transient_for() == app.window]
            wait('screen-consent', consent, 15)
            dialog, = consent()
            button = dialog.get_widget_for_response(2)
            require(app.capture is None and button.get_label() == '允许一次', 'unexpected media consent')
            button.emit('clicked')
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
        # Fixed positions derived from the recorded length, deliberately
        # covering both 15fps source cadence phases on the 30fps timeline.
        # The odd start formerly exposed a 44/45 frame export defect.
        first,second,duration=cadence_ranges(clip.length)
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
        report['timeline_start_parity']=['odd','even']
        require(report['timeline_ranges'] == [[first,first+duration],[second,second+duration]],
                'timeline UI did not preserve the selected edit ranges')
        destination = FIXTURE / 'export.mp4'
        try:
            observe_export(app,destination,pump,report)
        finally:
            report['original_preserved']=recording.is_file() and digest(recording)==report['recording_sha256']
            info=encoder.x264_tuning.cache_info()
            if info.currsize==1:
                report['encoder_selection']='portable' if encoder.x264_tuning()==encoder.PORTABLE_X264 else 'native'
                report['selector_misses']=info.misses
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
        name=type(error).__name__
        report['error_type']=name if name in EXCEPTION_TYPES else 'other'
        own=[frame.lineno for frame in traceback.extract_tb(error.__traceback__) if frame.filename==__file__]
        report['failure_line']=own[-1] if own else -1
        if isinstance(error, subprocess.CalledProcessError):
            report['exit_code'] = error.returncode
    finally:
        with (FIXTURE / 'report.json').open('x') as stream:
            json.dump(report, stream)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
