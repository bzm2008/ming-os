"""Quality controls preserve real source frames in both presets."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / 'apps' / 'ming-recorder'
sys.path.insert(0, str(APP))
from lib.encoder import recording_command
from lib.profiles import PROFILES, capture_pipeline, get_profile, preview_timestamp_allowed


class RecordingProfileTests(unittest.TestCase):
    def test_standard_keeps_size_and_rate_cap_without_padding_slow_sources(self):
        self.assertEqual(PROFILES[0].key, 'standard')
        self.assertEqual(PROFILES[0].preview_fps, 10)
        self.assertEqual(PROFILES[0].preview_size, (480, 270))
        pipeline = capture_pipeline('ximagesrc ! ', '', 8)
        self.assertTrue(pipeline.startswith('ximagesrc ! videorate drop-only=true max-rate=30 ! '))
        self.assertIn('framerate=(fraction)[0/1,30/1],width=(int)[2,1920],height=(int)[2,1080]', pipeline)
        self.assertIn('identity name=preview_gate ! videoconvertscale', pipeline)
        self.assertIn('format=RGBA,width=480,height=270', pipeline)
        self.assertIn('max-size-buffers=3 leaky=downstream ! mux.', pipeline)

    def test_light_caps_gate_and_vfr_do_not_change_source_authorization(self):
        portal = 'pipewiresrc fd=7 path=42 do-timestamp=true ! '
        audio = 'pulsesrc device="fixture.monitor" ! mux. '
        pipeline = capture_pipeline(portal, audio, 8, 'light')
        self.assertTrue(pipeline.startswith(portal + 'videorate drop-only=true max-rate=15'))
        self.assertIn('framerate=(fraction)[0/1,15/1]', pipeline)
        self.assertIn('width=(int)[2,1280],height=(int)[2,720]', pipeline)
        self.assertIn('max-size-buffers=3 leaky=downstream', pipeline)
        self.assertIn('identity name=preview_gate ! videoconvertscale', pipeline)
        self.assertIn('format=RGBA,width=320,height=180', pipeline)
        self.assertIn(audio, pipeline)
        self.assertNotIn('ximagesrc', pipeline)
        self.assertTrue(capture_pipeline('ximagesrc ! ', '', 8, 'light')
                        .startswith('ximagesrc ! video/x-raw,framerate=15/1 ! '))
        command = recording_command('clip.mp4', audio=False, variable_rate=True)
        self.assertEqual(command[command.index('-fps_mode') + 1], 'vfr')
        self.assertIn('-an', command)
        with self.assertRaises(ValueError):
            get_profile('unsupported')

    def test_live_recordings_never_rewrite_the_entire_file_on_stop(self):
        command = recording_command('long.mp4', audio=True, variable_rate=True)
        self.assertNotIn('+faststart', command)
        self.assertEqual(command[command.index('-filter_threads') + 1], '1')
        self.assertEqual(command[command.index('-threads:a') + 1], '1')
        self.assertEqual(command[command.index('-threads:v') + 1], '2')
        self.assertIn('0:a:0', command)

    def test_preview_is_sampled_independently_of_recording(self):
        self.assertTrue(preview_timestamp_allowed(None, 0, 3))
        self.assertFalse(preview_timestamp_allowed(0, 300_000_000, 3))
        self.assertTrue(preview_timestamp_allowed(0, 334_000_000, 3))
        self.assertTrue(preview_timestamp_allowed(999_000_000, 0, 3))

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Requires FFmpeg')
    def test_native_pipeline_preserves_sparse_real_frames(self):
        try:
            import gi
            gi.require_version('Gst', '1.0')
        except (ImportError, ValueError):
            self.skipTest('Requires PyGObject GStreamer typelib')
        from gi.repository import Gst
        Gst.init(None)
        for element in ('videotestsrc', 'videorate', 'videoconvertscale', 'matroskamux', 'appsink'):
            if not Gst.ElementFactory.find(element):
                self.skipTest(f'GStreamer plugin unavailable: {element}')
        from lib.capture import Capture

        with tempfile.TemporaryDirectory() as directory:
            for quality, input_rate, expected_rate in (
                ('standard', 30, 30), ('standard', 6, 6), ('light', 30, 15), ('light', 6, 6),
            ):
                with self.subTest(quality=quality, input_rate=input_rate):
                    raw = Path(directory, f'{quality}-{input_rate}.mkv')
                    output = raw.with_suffix('.mp4')
                    source = ('videotestsrc is-live=true pattern=ball num-buffers=' + str(input_rate * 2) +
                              f' ! video/x-raw,width=1280,height=800,framerate={input_rate}/1 ! ')
                    with raw.open('wb') as handle:
                        pipeline = Gst.parse_launch(capture_pipeline(source, '', handle.fileno(), quality))
                        Capture(output, self.fail, quality=quality)._configure_preview(pipeline)
                        try:
                            self.assertNotEqual(pipeline.set_state(Gst.State.PLAYING), Gst.StateChangeReturn.FAILURE)
                            msg = pipeline.get_bus().timed_pop_filtered(10 * Gst.SECOND,
                                                                        Gst.MessageType.EOS | Gst.MessageType.ERROR)
                            self.assertIsNotNone(msg, 'GStreamer pipeline exceeded test timeout')
                            self.assertEqual(msg.type, Gst.MessageType.EOS,
                                             msg.parse_error() if msg.type == Gst.MessageType.ERROR else '')
                        finally:
                            pipeline.set_state(Gst.State.NULL)
                    with raw.open('rb') as handle:
                        subprocess.run(recording_command(output, audio=False, variable_rate=True),
                                       stdin=handle, check=True, timeout=20)
                    result = json.loads(subprocess.check_output(
                        ['ffprobe', '-v', 'error', '-count_frames', '-show_streams', '-of', 'json', str(output)],
                        timeout=15,
                    ))
                    video, = result['streams']
                    self.assertEqual((video['width'], video['height']),
                                     (1280, 800 if quality == 'standard' else 720))
                    self.assertEqual(int(video['nb_read_frames']), expected_rate * 2)
                    self.assertAlmostEqual(float(video['duration']), 2, delta=0.08)
                    frames = subprocess.check_output(
                        ['ffmpeg', '-v', 'error', '-i', str(output), '-map', '0:v:0',
                         '-fps_mode', 'passthrough', '-f', 'framemd5', '-'],
                        text=True, timeout=15,
                    )
                    checksums = [line.rsplit(',', 1)[-1].strip() for line in frames.splitlines()
                                 if line and not line.startswith('#')]
                    self.assertEqual(len(checksums), expected_rate * 2)
                    self.assertGreater(len(set(checksums)), 2, 'the ball should actually move')
