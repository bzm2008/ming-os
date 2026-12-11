import os
import re
import subprocess
import threading

import gi

gi.require_version('Gst', '1.0')
from gi.repository import GLib, Gst

from .encoder import Encoder, OutputFile, video_stats
from .portal import CaptureCancelled, PortalUnavailable, ScreenCast

Gst.init(None)


def capture_pipeline_description(source, audio, encoder_fd):
    return (
        # Constrain the source before tee so the 10 FPS preview cannot negotiate
        # the recording input down to 10 FPS and make videorate duplicate frames.
        source + 'videorate ! video/x-raw,framerate=30/1 ! '
        'tee name=capture capture. ! queue max-size-time=300000000 max-size-buffers=8 ! '
        'videoconvert ! videoscale ! '
        'video/x-raw,format=I420,framerate=30/1,width=(int)[2,1920],height=(int)[2,1080] '
        '! queue max-size-buffers=8 ! '
        'mux. capture. ! queue leaky=downstream max-size-buffers=2 ! '
        'videorate drop-only=true ! video/x-raw,framerate=10/1 ! '
        'videoconvertscale ! video/x-raw,format=RGBA,width=480,height=270 '
        '! appsink name=preview_sink max-buffers=1 drop=true sync=false wait-on-eos=false '
        + audio +
        'matroskamux name=mux streamable=true ! fdsink fd=' + str(encoder_fd) +
        ' sync=false'
    )


class Capture:
    def __init__(self, destination, on_error):
        self.destination = destination
        self.on_error = on_error
        self.lock = threading.RLock()
        self.cancel_event = threading.Event()
        self.stop_event = threading.Event()
        self.state = 'idle'
        self.thread = None
        self.pipeline = None
        self.bus = None

    @staticmethod
    def source_description():
        if (os.environ.get('DISPLAY') and os.environ.get('XDG_SESSION_TYPE') != 'wayland'
                and not os.environ.get('WAYLAND_DISPLAY')):
            return 'ximagesrc use-damage=false show-pointer=true ! '
        return 'pipewiresrc do-timestamp=true ! '

    @staticmethod
    def audio_description():
        monitor = None
        try:
            result = subprocess.run(
                ['pactl', 'list', 'short', 'sources'], check=True,
                capture_output=True, text=True, timeout=3,
            )
            sources = (line.split('\t') for line in result.stdout.splitlines())
            monitor = next((fields[1] for fields in sources
                            if len(fields) > 1 and fields[1].endswith('.monitor')), None)
        except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        if monitor and re.fullmatch(r'[a-zA-Z0-9_.-]+', monitor):
            source = f'pulsesrc device="{monitor}" do-timestamp=true'
        else:
            source = 'audiotestsrc is-live=true wave=silence'
        return (source + ' ! queue ! audioconvert ! audioresample ! '
                'audio/x-raw,format=S16LE,rate=48000,channels=2 ! mux. ')

    def start(self):
        with self.lock:
            if self.state not in ('idle', 'finished', 'error'):
                raise RuntimeError('A recording is already active.')
            self.cancel_event.clear()
            self.stop_event.clear()
            self.state = 'starting'
            self.thread = threading.Thread(target=self._record, daemon=True)
            self.thread.start()

    def pause(self):
        with self.lock:
            if self.state == 'recording':
                if self.pipeline and self.pipeline.set_state(Gst.State.PAUSED) == Gst.StateChangeReturn.FAILURE:
                    raise RuntimeError('Capture source could not pause.')
                self.state = 'paused'
            elif self.state == 'paused':
                if self.pipeline and self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                    raise RuntimeError('Capture source could not resume.')
                self.state = 'recording'

    def stop(self):
        with self.lock:
            if self.state == 'starting':
                self.cancel_event.set()
            self.stop_event.set()

    def _record(self):
        context = GLib.MainContext.new()
        context.push_thread_default()
        portal = None
        encoder = output = None
        try:
            source = self.source_description()
            if source.startswith(('pipewiresrc', 'ximagesrc')):
                portal = ScreenCast(context, self.cancel_event.is_set)
                try:
                    fd, node_id = portal.open_stream()
                    source = f'pipewiresrc fd={fd} path={node_id} do-timestamp=true ! '
                except PortalUnavailable:
                    if not source.startswith('ximagesrc'):
                        raise
            if self.cancel_event.is_set():
                raise CaptureCancelled()
            output = OutputFile(self.destination).__enter__()
            encoder = Encoder(output.path)
            pipeline = Gst.parse_launch(capture_pipeline_description(
                source, self.audio_description(), encoder.process.stdin.fileno(),
            ))
            with self.lock:
                self.pipeline = pipeline
                self.bus = pipeline.get_bus()
            if self.cancel_event.is_set():
                raise CaptureCancelled()
            startup_result = pipeline.set_state(Gst.State.PLAYING)
            with self.lock:
                if self.cancel_event.is_set():
                    raise CaptureCancelled()
                if startup_result == Gst.StateChangeReturn.FAILURE:
                    raise RuntimeError('GStreamer could not start the capture pipeline.')
                self.state = 'recording'
            message = None
            while not self.stop_event.is_set() and not self.cancel_event.is_set():
                if portal:
                    portal.dispatch()
                    if portal.closed:
                        raise RuntimeError('The desktop ended screen sharing.')
                if encoder.process.poll() is not None:
                    raise RuntimeError(encoder.error())
                message = self.bus.timed_pop_filtered(
                    100 * Gst.MSECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS
                )
                if message:
                    if message.type == Gst.MessageType.ERROR:
                        error, debug = message.parse_error()
                        raise RuntimeError(f'{error.message} {debug or ""}'.strip())
                    break
            if self.cancel_event.is_set():
                raise CaptureCancelled()
            with self.lock:
                self.state = 'finishing'
            if not message:
                pipeline.set_state(Gst.State.PLAYING)
                pipeline.send_event(Gst.Event.new_eos())
                message = self.bus.timed_pop_filtered(10 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
            if not message:
                raise RuntimeError('Capture did not finish before the timeout.')
            if message.type == Gst.MessageType.ERROR:
                error, debug = message.parse_error()
                raise RuntimeError(f'{error.message} {debug or ""}'.strip())
            pipeline.set_state(Gst.State.NULL)
            with self.lock:
                self.pipeline = None
            encoder.finish()
            if int(video_stats(output.path).get('nb_frames', 0)) <= 0:
                raise RuntimeError('No screen frames were recorded.')
            output.publish()
            with self.lock:
                self.state = 'finished'
        except CaptureCancelled:
            with self.lock:
                self.state = 'idle'
        except Exception as error:
            with self.lock:
                self.state = 'error'
            self.on_error(str(error))
        finally:
            with self.lock:
                pipeline = self.pipeline
                self.pipeline = None
                self.bus = None
            if pipeline:
                pipeline.set_state(Gst.State.NULL)
            if encoder:
                encoder.__exit__(None, None, None)
            if output:
                output.__exit__(None, None, None)
            if portal:
                portal.__exit__(None, None, None)
            context.pop_thread_default()

    def preview_frame(self):
        with self.lock:
            if self.pipeline is None:
                return None
            sink = self.pipeline.get_by_name('preview_sink')
        sample = sink.emit('try-pull-sample', 0)
        if sample:
            buffer = sample.get_buffer()
            return GLib.Bytes.new(buffer.extract_dup(0, buffer.get_size()))
        return None
