import array
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/ming-recorder'))

from lib.encoder import OutputFile, recording_command
from lib.timeline import Clip, MltBackend, Timeline


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.timeline = Timeline()
        self.timeline.append(Clip(Path('/tmp/a.mp4'), 300, 0, 300))

    def test_trim_and_duration_use_source_frames(self):
        self.timeline.trim(0, 30, 240)
        self.assertEqual(self.timeline.duration, 210)

    def test_split_preserves_adjacent_source_ranges(self):
        self.timeline.split(0, 120)
        self.assertEqual([(clip.start, clip.end) for clip in self.timeline.clips], [(0, 120), (120, 300)])
        self.assertEqual(self.timeline.duration, 300)

    def test_remove_and_reorder_clips(self):
        self.timeline.append(Clip(Path('/tmp/b.mp4'), 90, 0, 90))
        self.timeline.move(1, 0)
        self.assertEqual(self.timeline.clips[0].path.name, 'b.mp4')
        self.timeline.remove(0)
        self.assertEqual(self.timeline.duration, 300)

    def test_invalid_trim_fails(self):
        with self.assertRaises(ValueError):
            self.timeline.trim(0, 0, 301)

    def test_playlist_uses_inclusive_mlt_end_frames(self):
        backend = MltBackend.__new__(MltBackend)
        backend.mlt = Mock()
        backend.profile = object()
        backend.producer = Mock()
        backend.producer.return_value.get_length.return_value = 300
        self.timeline.trim(0, 30, 240)
        self.timeline.split(0, 120)

        playlist = backend.playlist(self.timeline.clips)

        producer = backend.producer.return_value
        backend.producer.assert_called_once_with(self.timeline.clips[0].path)
        self.assertEqual(playlist.append.call_args_list, [call(producer, 30, 119), call(producer, 120, 239)])

    def test_recording_uses_h264_aac_and_faststart(self):
        command = recording_command('/tmp/out.mp4')
        self.assertEqual(command[command.index('-c:v') + 1], 'libx264')
        self.assertEqual(command[command.index('-c:a') + 1], 'aac')
        self.assertIn('+faststart', command)

    def test_failed_output_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'existing.mp4'
            path.write_bytes(b'original')
            with self.assertRaisesRegex(RuntimeError, 'No video|empty'):
                with OutputFile(path) as output:
                    output.publish()
            self.assertEqual(path.read_bytes(), b'original')
            self.assertEqual(list(Path(directory).iterdir()), [path])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
    def test_mlt_renders_trimmed_playlist_in_both_formats(self):
        try:
            backend = MltBackend()
        except ModuleNotFoundError as error:
            if error.name == 'mlt7':
                self.skipTest('MLT Python bindings required')
            raise
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'source.mp4'
            subprocess.run([
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=30',
                '-t', '2', '-c:v', 'libx264', str(source),
            ], check=True, timeout=30)
            clip = backend.import_clip(source)
            clips = [Clip(source, clip.length, 15, 30), Clip(source, clip.length, 40, 55)]
            for suffix, codec in (('.mp4', 'h264'), ('.webm', 'vp9')):
                with self.subTest(suffix=suffix):
                    output = folder / ('edit' + suffix)
                    backend.export(clips, output)
                    probe = subprocess.check_output([
                        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_frames',
                        '-show_entries', 'stream=codec_name,nb_read_frames', '-of', 'csv=p=0', str(output),
                    ], text=True, timeout=30)
                    self.assertEqual(probe.strip(), f'{codec},30')


    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
    def test_mixed_silent_and_audible_segments_remain_ordered_in_mp4(self):
        try:
            backend = MltBackend()
        except ModuleNotFoundError as error:
            if error.name == 'mlt7':
                self.skipTest('MLT Python bindings required')
            raise
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            inputs = []
            for name, extra in [('silent', []), ('tone', ['-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000'])]:
                source = folder / f'{name}.mp4'
                subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                'testsrc2=s=320x180:r=30', *extra, '-t', '1',
                                '-c:v', 'libx264', str(source)], timeout=30, check=True)
                inputs.append(backend.import_clip(source))
            output = folder / 'join.mp4'
            backend.export(inputs, output)
            before = array.array('h', subprocess.check_output(
                ['ffmpeg', '-v', 'error', '-ss', '0.2', '-i', str(output), '-t', '0.5',
                 '-vn', '-c:a', 'pcm_s16le', '-f', 's16le', 'pipe:1'], timeout=20))
            after = array.array('h', subprocess.check_output(
                ['ffmpeg', '-v', 'error', '-ss', '1.2', '-i', str(output), '-t', '0.5',
                 '-vn', '-c:a', 'pcm_s16le', '-f', 's16le', 'pipe:1'], timeout=20))
            self.assertEqual(len(before), len(after))
            self.assertLess(max(map(abs, before)), 32)
            self.assertGreater(max(map(abs, after)), 1000)
            self.assertEqual({p.name for p in folder.iterdir()}, {'silent.mp4', 'tone.mp4', 'join.mp4'})


if __name__ == '__main__':
    unittest.main()
