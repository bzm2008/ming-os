"""Quality controls preserve the standard path and never upsample low-rate input."""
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
    def test_default_keeps_standard_caps_preview_and_encoder(self):
        self.assertEqual(PROFILES[0].key, 'standard')
        pipeline = capture_pipeline('ximagesrc ! ', '', 8)
        self.assertTrue(pipeline.startswith('ximagesrc ! videoconvertscale ! videorate ! '))
        self.assertIn('framerate=30/1,width=(int)[2,1920],height=(int)[2,1080]', pipeline)
        self.assertIn('framerate=10/1', pipeline)
        self.assertNotIn('-fps_mode', recording_command('clip.mp4'))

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
            for input_rate, expected_rate in ((30, 15), (6, 6)):
                with self.subTest(input_rate=input_rate):
                    raw = Path(directory, f'{input_rate}.mkv')
                    output = raw.with_suffix('.mp4')
                    source = ('videotestsrc pattern=ball num-buffers=' + str(input_rate * 2) +
                              f' ! video/x-raw,width=1280,height=800,framerate={input_rate}/1 ! ')
                    with raw.open('wb') as handle:
                        pipeline = Gst.parse_launch(capture_pipeline(source, '', handle.fileno(), 'light'))
                        Capture(output, self.fail, quality='light')._configure_preview(pipeline)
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
                    self.assertLessEqual(video['width'], 1280)
                    self.assertLessEqual(video['height'], 720)
                    self.assertEqual(int(video['nb_read_frames']), expected_rate * 2)
                    self.assertAlmostEqual(float(video['duration']), 2, delta=0.05)
