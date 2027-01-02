import os
import importlib
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/ming-recorder'))
try:
    import gi
    gi.require_version('Gst', '1.0')
    GI_AVAILABLE = True
except (ModuleNotFoundError, ValueError):
    GI_AVAILABLE = False


def capture_library():
    if GI_AVAILABLE:
        return importlib.import_module('lib.capture')
    gi_module = types.ModuleType('gi')
    gi_module.require_version = lambda *_args: None
    repository_module = types.ModuleType('gi.repository')
    repository_module.GLib = types.SimpleNamespace()
    repository_module.Gio = types.SimpleNamespace()
    repository_module.Gst = types.SimpleNamespace(init=lambda _args: None)
    gi_module.repository = repository_module
    with patch.dict(sys.modules, {'gi': gi_module, 'gi.repository': repository_module}):
        return importlib.import_module('lib.capture')


class CapturePipelineDescriptionTests(unittest.TestCase):
    def test_source_rate_cap_precedes_split_without_preview_rate_negotiation(self):
        capture_module = capture_library()
        capture_pipeline_description = capture_module.capture_pipeline_description

        description = capture_pipeline_description('pipewiresrc ! ', '', 7)

        # The VFR profiles supersede forced 30 FPS, but retain 260a507's
        # invariant: preview sampling must not negotiate down recording input.
        self.assertTrue(description.startswith(
            'pipewiresrc ! videorate drop-only=true max-rate=30 ! '
        ))
        self.assertLess(description.index('framerate=(fraction)[0/1,30/1]'),
                        description.index('tee name=capture'))
        preview = description.split('capture. ! queue leaky=downstream', 1)[1]
        self.assertIn('identity name=preview_gate ! ', preview)
        self.assertNotIn('framerate=', preview)
        self.assertNotIn('videorate', preview)
        self.assertEqual(description, capture_module.Capture.pipeline_description('pipewiresrc ! ', '', 7))

    def test_missing_selected_source_or_service_never_falls_back(self):
        module = capture_library()
        for mode, available in [('mic', 'speaker.monitor'), ('system', 'usb.mic')]:
            with self.subTest(mode=mode):
                session = module.Capture(Path('unused.mp4'), self.fail, audio=mode)
                session.pactl = Mock(return_value=f'7\t{available}\tfixture')
                with self.assertRaisesRegex(module.AudioUnavailable, module.AUDIO_ERRORS[mode]):
                    session.audio_description()
                session.pactl.assert_called_once_with('list', 'short', 'sources')
                session.pactl = Mock(side_effect=subprocess.TimeoutExpired('pactl', 3))
                with self.assertRaisesRegex(module.AudioUnavailable, module.AUDIO_ERRORS['service']):
                    session.audio_description()

    def test_real_audio_pipeline_bounds_queue_and_keeps_selected_source(self):
        module = capture_library()
        for mode, device in [('mic', 'usb.mic'), ('system', 'speaker.monitor')]:
            session = module.Capture(Path('unused.mp4'), self.fail, audio=mode)
            session.pactl = Mock(side_effect=['7\tusb.mic\tfixture\n8\tspeaker.monitor\tfixture',
                                             'usb.mic' if mode == 'mic' else 'speaker'])
            description = session.audio_description()
            self.assertIn(f'pulsesrc name=audio_input device="{device}"', description)
            self.assertLess(description.index('audio_progress'), description.index('queue'))
            self.assertIn('max-size-time=500000000 max-size-buffers=64 max-size-bytes=524288', description)
            self.assertIn('format=S16LE,rate=48000,channels=2 ! mux.', description)

    def test_stalled_or_moved_audio_stops_but_a_long_pause_is_valid(self):
        module = capture_library()
        session = module.Capture(Path('unused.mp4'), self.fail, audio='mic')
        pipeline, progress, source = Mock(), Mock(), Mock()
        pipeline.get_by_name.side_effect = {'audio_progress': progress, 'audio_input': source}.get
        progress.get_property.return_value.get_value.return_value = 42
        source.get_property.return_value = 'usb.mic'
        with patch.object(module, 'time') as clock, patch.object(module.shutil, 'disk_usage') as usage:
            usage.return_value.free = module.RESERVE_BYTES * 2
            clock.monotonic.side_effect = [0, 1, 65, 66, 73, 74]
            check = session._progress_checker(pipeline, '.')
            session.state = 'recording'
            check()
            session.state = 'paused'
            check()
            session.state = 'recording'
            check()
            with self.assertRaises(module.AudioUnavailable):
                check()
            source.get_property.return_value = 'speaker.monitor'
            progress.get_property.return_value.get_value.return_value = 43
            with self.assertRaises(module.AudioUnavailable):
                check()

    def test_disk_reserve_stops_silent_recording_before_disk_is_full(self):
        module = capture_library()
        session = module.Capture(Path('unused.mp4'), self.fail)
        pipeline = Mock()
        with patch.object(module, 'time') as clock, patch.object(module.shutil, 'disk_usage') as usage:
            usage.return_value.free = module.RESERVE_BYTES - 1
            clock.monotonic.side_effect = [0, 0.1, 1]
            check = session._progress_checker(pipeline, '.')
            check()
            usage.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, module.LOW_SPACE):
                check()
            pipeline.get_by_name.assert_not_called()


@unittest.skipUnless(GI_AVAILABLE, 'PyGObject is required for capture backend tests')
class CaptureSelectionTests(unittest.TestCase):
    def test_fixed_rate_sources_are_accepted_by_the_pre_split_rate_cap(self):
        from gi.repository import Gst
        from lib.capture import capture_pipeline_description

        for rate in (15, 60):
            with self.subTest(rate=rate), tempfile.TemporaryFile() as output:
                source = ('videotestsrc num-buffers=30 ! '
                          f'video/x-raw,width=320,height=180,framerate={rate}/1 ! ')
                pipeline = Gst.parse_launch(capture_pipeline_description(source, '', output.fileno()))
                try:
                    self.assertNotEqual(pipeline.set_state(Gst.State.PLAYING), Gst.StateChangeReturn.FAILURE)
                    message = pipeline.get_bus().timed_pop_filtered(
                        5 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR,
                    )
                    self.assertIsNotNone(message)
                    self.assertEqual(message.type, Gst.MessageType.EOS)
                finally:
                    pipeline.set_state(Gst.State.NULL)

    def test_x11_uses_ximagesrc(self):
        from lib.capture import Capture
        with patch.dict(os.environ, {'XDG_SESSION_TYPE': 'x11', 'DISPLAY': ':0'}, clear=True):
            self.assertTrue(Capture.source_description().startswith('ximagesrc'))

    def test_wayland_uses_pipewire(self):
        from lib.capture import Capture
        with patch.dict(os.environ, {'XDG_SESSION_TYPE': 'wayland'}, clear=True):
            self.assertTrue(Capture.source_description().startswith('pipewiresrc'))

    def test_stop_as_portal_authorization_completes_cancels_startup(self):
        from lib import capture as capture_module

        on_error = Mock()
        capture = capture_module.Capture(Path('capture.mp4'), on_error)
        gst = Mock()
        pipeline = gst.parse_launch.return_value
        portal_factory = MagicMock()
        portal = portal_factory.return_value
        portal.open_stream.return_value = (3, 42)
        encoder_factory = MagicMock()
        output_factory = MagicMock()
        output_factory.return_value.destination = Path('capture.mp4')
        output_factory.return_value.path = Path('capture.tmp')
        playing = threading.Event()
        release_startup = threading.Event()

        def set_state(state):
            if state == gst.State.PLAYING:
                playing.set()
                if not release_startup.wait(timeout=5):
                    raise RuntimeError('Timed out waiting for Stop in the test.')
                return gst.StateChangeReturn.FAILURE

        pipeline.set_state.side_effect = set_state
        with patch.multiple(capture_module, Gst=gst, ScreenCast=portal_factory,
                            Encoder=encoder_factory, OutputFile=output_factory), patch.multiple(
            capture, source_description=Mock(return_value='pipewiresrc ! '),
            audio_description=Mock(return_value=''),
        ):
            capture.start()
            try:
                self.assertTrue(playing.wait(timeout=5))
                capture.stop()
            finally:
                release_startup.set()
                capture.thread.join(timeout=5)

        self.assertFalse(capture.thread.is_alive())
        self.assertEqual(capture.state, 'idle')
        on_error.assert_not_called()
        output_factory.return_value.publish.assert_not_called()
        output_factory.return_value.__exit__.assert_called_once()
        encoder_factory.return_value.finish.assert_not_called()
        pipeline.set_state.assert_called_with(gst.State.NULL)
        portal.__exit__.assert_called_once()

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
    def test_synthetic_capture_produces_mp4(self):
        from lib.capture import Capture
        from lib.encoder import video_stats

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'capture.mp4'
            errors = []
            capture = Capture(output, errors.append, audio='system')
            with patch.object(Capture, 'source_description', return_value=(
                'videotestsrc num-buffers=45 is-live=true ! video/x-raw,width=320,height=180 ! '
            )), patch.object(Capture, 'audio_description', return_value=(
                'audiotestsrc num-buffers=71 is-live=true ! audio/x-raw,format=S16LE,rate=48000,channels=2 ! mux. '
            )):
                capture.start()
                capture.thread.join(timeout=20)
                self.assertFalse(capture.thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(capture.state, 'finished')
            stats = video_stats(output)
            self.assertGreaterEqual(int(stats['nb_frames']), 44)
            self.assertLessEqual(int(stats['nb_frames']), 46)
            self.assertAlmostEqual(float(stats['duration']), 1.5, delta=0.15)
            codecs = subprocess.check_output([
                'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name',
                '-of', 'csv=p=0', str(output),
            ], text=True, timeout=30)
            self.assertEqual(codecs.splitlines(), ['h264', 'aac'])

    def test_unknown_display_without_wayland_uses_portal(self):
        from lib.capture import Capture
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(Capture.source_description().startswith('pipewiresrc'))


if __name__ == '__main__':
    unittest.main()
