import re
import shutil
import subprocess
import threading
import time
from uuid import uuid4

import gi

gi.require_version('Gst', '1.0')
from gi.repository import GLib, Gst

from .encoder import Encoder, OutputFile, has_audio_stream, video_stats
from .portal import CaptureCancelled, PortalUnavailable, ScreenCast, explicit_x11

from .profiles import audio_pipeline, capture_pipeline, get_profile, preview_timestamp_allowed

Gst.init(None)

AUDIO_MODES = {'none', 'system', 'mic'}
DEVICE_NAME = re.compile(r'[A-Za-z0-9_.-]{1,200}\Z')
AUDIO_ERRORS = {
    'system': '无法录制系统声音。请检查默认播放设备及其监听通道，或选择“不录声音”。',
    'mic': '无法录制麦克风。请检查默认麦克风是否已连接，或选择“不录声音”。',
    'service': '声音服务不可用。请检查声音服务，或选择“不录声音”。',
}
LOW_SPACE = '保存位置的可用空间不足。请腾出空间后再录制。'
RESERVE_BYTES = 64 * 1024 * 1024


class AudioUnavailable(RuntimeError):
    pass


def capture_pipeline_description(source, audio, encoder_fd):
    """Compatibility entry point using the same pre-tee rate policy as Capture."""
    return Capture.pipeline_description(source, audio, encoder_fd)


class Capture:
    def __init__(self, destination, on_error, *, audio='none', audio_device=None, allow_x11_fallback=False,
                 quality='standard', automatic=False):
        if audio not in AUDIO_MODES:
            raise ValueError('Unsupported recording audio mode.')
        if audio_device is not None and (audio == 'none' or not isinstance(audio_device, str)
                                         or not DEVICE_NAME.fullmatch(audio_device)):
            raise ValueError('Invalid recording audio device.')
        self.destination = destination
        self.automatic = automatic
        self.reserve = RESERVE_BYTES
        self.on_error = on_error
        self.profile = get_profile(quality)
        self.audio = audio
        self.audio_device = audio_device
        self.allow_x11_fallback = allow_x11_fallback
        self.lock = threading.RLock()
        self.cancel_event = threading.Event()
        self.stop_event = threading.Event()
        self.state = 'idle'
        self.warning = None
        self.notice = None
        self.thread = None
        self.pipeline = None
        self.bus = None
        self._desired_pause = False

    @staticmethod
    def source_description():
        if explicit_x11():
            return 'ximagesrc use-damage=false show-pointer=true ! '
        return 'pipewiresrc do-timestamp=true ! '

    @staticmethod
    def pactl(*args):
        return subprocess.run(
            ['pactl', *args], check=True, capture_output=True, text=True, timeout=3,
        ).stdout

    def audio_description(self):
        if self.audio == 'none':
            return ''
        try:
            sources = {line.split('\t')[1] for line in self.pactl('list', 'short', 'sources').splitlines()
                       if len(line.split('\t')) > 1}
            if not any(source.endswith('.monitor') == (self.audio == 'system') for source in sources):
                raise AudioUnavailable(AUDIO_ERRORS[self.audio])
            if self.audio_device:
                name = self.audio_device
            elif self.audio == 'system':
                name = self.pactl('get-default-sink').strip() + '.monitor'
            else:
                name = self.pactl('get-default-source').strip()
        except (OSError, UnicodeError, subprocess.SubprocessError) as error:
            raise AudioUnavailable(AUDIO_ERRORS['service']) from error

        # No fallback between audio modes: switching to a mic or a monitor is a
        # new user decision, and silently adding fake audio hides a real failure.
        monitor = name.endswith('.monitor')
        if not DEVICE_NAME.fullmatch(name) or name not in sources or monitor != (self.audio == 'system'):
            raise AudioUnavailable(AUDIO_ERRORS[self.audio])
        return audio_pipeline(f'pulsesrc name=audio_input device="{name}" do-timestamp=true ! ')

    def _progress_checker(self, pipeline, path):
        # Poll stats on the existing control thread, never on every sample.
        # A disconnected device can stall the muxer without posting ERROR.
        progress = pipeline.get_by_name('audio_progress') if self.audio != 'none' else None
        source = pipeline.get_by_name('audio_input') if progress is not None else None
        expected = source.get_property('device') if source is not None else None
        samples = 0
        last_audio = time.monotonic()
        next_check = last_audio + 1

        def check():
            nonlocal samples, last_audio, next_check
            now = time.monotonic()
            if self.state == 'paused':
                last_audio = now
            if now < next_check:
                return
            next_check = now + 1
            if shutil.disk_usage(path).free < self.reserve:
                raise RuntimeError(LOW_SPACE)
            if progress is not None and self.state == 'recording':
                # A sound server can move the live stream after a device is
                # unplugged. Never continue on an unrequested replacement.
                current = source.get_property('current-device') if source is not None else None
                if current and current != expected:
                    raise AudioUnavailable(AUDIO_ERRORS[self.audio])
                count = progress.get_property('stats').get_value('num-buffers')
                if count != samples:
                    samples, last_audio = count, now
                elif now - last_audio >= 8:
                    raise AudioUnavailable(AUDIO_ERRORS[self.audio])

        return check

    def start(self):
        with self.lock:
            if self.state not in ('idle', 'finished', 'error') or (self.thread and self.thread.is_alive()):
                raise RuntimeError('A recording is already active.')
            self.cancel_event.clear()
            self.stop_event.clear()
            self._desired_pause = False
            self.warning = None
            self.notice = None
            self.state = 'starting'
            self.thread = threading.Thread(target=self._record, name='ming-recorder-capture', daemon=True)
            self.thread.start()

    def pause(self):
        with self.lock:
            if self.state in ('recording', 'paused'):
                self._desired_pause = not self._desired_pause

    def stop(self):
        with self.lock:
            if self.state == 'starting':
                self.cancel_event.set()
            self.stop_event.set()

    pipeline_description = staticmethod(capture_pipeline)

    def _configure_preview(self, pipeline):
        # Throttle before conversion without imposing preview caps on the
        # shared source/recording branch. Tee and queues still retain PTS.
        gate = pipeline.get_by_name('preview_gate')
        previous = None

        def limit_frame(_pad, info):
            nonlocal previous
            buffer = info.get_buffer()
            timestamp = buffer.pts if buffer is not None else Gst.CLOCK_TIME_NONE
            if timestamp == Gst.CLOCK_TIME_NONE:
                timestamp = time.monotonic_ns()
            if not preview_timestamp_allowed(previous, timestamp, self.profile.preview_fps):
                return Gst.PadProbeReturn.DROP
            previous = timestamp
            return Gst.PadProbeReturn.OK

        gate.get_static_pad('sink').add_probe(Gst.PadProbeType.BUFFER, limit_frame)

    def _change_pause(self, pipeline):
        with self.lock:
            desired = self._desired_pause
            effective = self.state == 'paused'
        if desired != effective:
            target = Gst.State.PAUSED if desired else Gst.State.PLAYING
            if pipeline.set_state(target) == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError('Capture could not change its pause state.')
            with self.lock:
                self.state = 'paused' if desired else 'recording'

    def _bus_error(self, message):
        if self.audio != 'none' and message.src and message.src.get_name() == 'audio_input':
            return AudioUnavailable(AUDIO_ERRORS[self.audio])
        error, _debug = message.parse_error()
        return RuntimeError(error.message)

    def _end_pipeline(self, pipeline, bus):
        # Source tasks can be blocked on a full encoder pipe. Do not send EOS
        # synchronously on the worker's control path; bound the wait for it.
        def send_eos(element, _context):
            element.send_event(Gst.Event.new_eos())

        pipeline.set_state(Gst.State.PLAYING)
        pipeline.call_async(send_eos, None)
        message = bus.timed_pop_filtered(8 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
        if not message:
            raise RuntimeError('Capture did not finish before the timeout.')
        if message.type == Gst.MessageType.ERROR:
            raise self._bus_error(message)

    def _record(self):
        context = None
        context_pushed = False
        portal = encoder = output = pipeline = None
        failure = None
        final = 'error'
        try:
            context = GLib.MainContext.new()
            context.push_thread_default()
            context_pushed = True
            output = OutputFile(self.destination, overwrite=False, purpose='videos' if self.automatic else None)
            output.__enter__()
            if self.automatic and output.managed:
                target = output.managed.target
                self.reserve = max(self.reserve, target.root.available - target.budget)
            if output.destination.exists() or output.destination.is_symlink():
                raise FileExistsError('The recording destination already exists.')
            if shutil.disk_usage(output.destination.parent).free < self.reserve:
                raise RuntimeError(LOW_SPACE)
            source = self.source_description()
            if source.startswith(('pipewiresrc', 'ximagesrc')):
                try:
                    portal = ScreenCast(context, self.cancel_event.is_set)
                    fd, node_id = portal.open_stream()
                    source = f'pipewiresrc fd={fd} path={node_id} do-timestamp=true ! '
                except PortalUnavailable:
                    if not (self.allow_x11_fallback and explicit_x11() and source.startswith('ximagesrc')):
                        raise
                    if portal:
                        portal.__exit__(None, None, None)
                        portal = None
            if self.cancel_event.is_set():
                raise CaptureCancelled()
            audio = self.audio_description()
            if self.cancel_event.is_set():
                raise CaptureCancelled()
            if audio and audio.startswith('pulsesrc ') and not Gst.ElementFactory.find('pulsesrc'):
                raise AudioUnavailable(AUDIO_ERRORS['service'])
            encoder = Encoder(output.path, audio=bool(audio), variable_rate=True, pass_fds=output.fds)
            pipeline = Gst.parse_launch(
                self.pipeline_description(source, audio, encoder.process.stdin.fileno(), self.profile.key)
            )
            self._configure_preview(pipeline)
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
                    message = self.bus.timed_pop_filtered(0, Gst.MessageType.ERROR)
                    if message:
                        raise self._bus_error(message)
                    raise RuntimeError('GStreamer could not start the capture pipeline.')
                self.state = 'recording'

            eos = False
            try:
                check_progress = self._progress_checker(pipeline, output.path)
                while not self.stop_event.is_set():
                    if portal:
                        portal.dispatch()
                        if portal.closed:
                            raise RuntimeError('The desktop ended screen sharing.')
                    if encoder.process.poll() is not None:
                        raise RuntimeError(encoder.error())
                    self._change_pause(pipeline)
                    check_progress()
                    message = self.bus.timed_pop_filtered(
                        100 * Gst.MSECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
                    if message:
                        if message.type == Gst.MessageType.ERROR:
                            raise self._bus_error(message)
                        eos = True
                        break
                with self.lock:
                    paused = self.state == 'paused'
                # Do not restart a paused screen or microphone after Stop.
                # Closing the raw producer gives FFmpeg EOF to finalize.
                if not eos and not paused:
                    self._end_pipeline(pipeline, self.bus)
            except Exception as error:
                failure = error

            with self.lock:
                self.state = 'finishing'
                self.pipeline = None
                self.bus = None
            # If a source or portal disappears, closing the producer and
            # letting FFmpeg read EOF can still yield a usable prefix.
            pipeline.set_state(Gst.State.NULL)
            pipeline = None
            try:
                encoder.finish()
            except Exception as error:
                failure = failure or error
            try:
                if int(video_stats(output.path, pass_fds=output.fds).get('nb_frames', 0)) <= 0:
                    raise RuntimeError('No screen frames were recorded.')
            except Exception as error:
                raise (failure or error) from None
            warnings = []
            if audio:
                try:
                    if not has_audio_stream(output.path, pass_fds=output.fds):
                        self.notice = '录屏未收到所选音源的声音，已保留画面'
                        warnings.append('The selected audio source produced no audio; the video was kept.')
                except (OSError, subprocess.SubprocessError):
                    warnings.append('The audio track could not be verified; the video was kept.')
            try:
                self.destination = output.publish()
            except FileExistsError:
                # If another writer won the race after recording started, keep
                # the playable clip under a fresh name in the chosen directory.
                destination = output.destination
                output.destination = destination.with_stem(destination.stem + '-' + uuid4().hex[:8])
                self.destination = output.publish()
                warnings.append('The requested filename was taken; kept the recording under a new name.')
            if failure is not None:
                if isinstance(failure, AudioUnavailable):
                    self.notice = '所选音源中断，已保留可播放的片段'
                elif str(failure) == LOW_SPACE:
                    self.notice = '存储空间不足，已提前结束并保留录屏'
                warnings.append(f'Recording interrupted; saved the playable portion. {failure}')
            self.warning = ' '.join(warnings) or None
            final = 'finished'
        except CaptureCancelled:
            final = 'idle'
        except Exception as error:
            failure = error
        finally:
            with self.lock:
                self.pipeline = None
                self.bus = None
            cleanups = [
                (lambda: pipeline.set_state(Gst.State.NULL)) if pipeline else None,
                (lambda: encoder.__exit__(None, None, None)) if encoder else None,
                (lambda: output.__exit__(None, None, None)) if output else None,
                (lambda: portal.__exit__(None, None, None)) if portal else None,
                context.pop_thread_default if context_pushed else None,
            ]
            for cleanup in cleanups:
                if cleanup:
                    try:
                        cleanup()
                    except Exception as error:
                        failure = failure or error
            with self.lock:
                self.state = final
            if final == 'error':
                self.on_error(str(failure) if failure else 'Capture failed.')

    def preview_frame(self):
        with self.lock:
            if self.pipeline is None:
                return None
            sink = self.pipeline.get_by_name('preview_sink')
        if sink is None:
            return None
        sample = sink.emit('try-pull-sample', 0)
        if sample:
            buffer = sample.get_buffer()
            width, height = self.profile.preview_size
            if buffer.get_size() == width * height * 4:
                return GLib.Bytes.new(buffer.extract_dup(0, buffer.get_size()))
        return None
