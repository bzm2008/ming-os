"""Opt-in Debian integration test. Never connect to a desktop or sound server."""
import array
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import pytest


@pytest.mark.skipif(os.getenv('MING_RECORDER_TEST_SUSTAINED') != '1',
                    reason='Opt in on Linux under xvfb-run for a real-time recording')
def test_sustained_light_recording_with_synthetic_audio(tmp_path, monkeypatch):
    assert sys.platform == 'linux'
    display = re.fullmatch(r':(\d+)(?:\.0)?', os.getenv('DISPLAY', ''))
    assert display, 'Requires a private xvfb-run display'
    pid = int(Path(f'/tmp/.X{display[1]}-lock').read_text().strip())
    assert Path(f'/proc/{pid}/comm').read_text().strip() == 'Xvfb'
    seconds = int(os.getenv('MING_RECORDER_SECONDS', '60'))
    assert 10 <= seconds <= 3600

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'apps/ming-recorder'))
    from lib import capture
    from lib.profiles import audio_pipeline

    def forbidden(*_):
        raise AssertionError('No desktop portal or sound service in the synthetic test')

    monkeypatch.setattr(capture, 'ScreenCast', forbidden)
    errors = []
    path = tmp_path / 'sustained.mp4'
    session = capture.Capture(path, errors.append, quality='light', audio='mic')
    monkeypatch.setattr(session, 'pactl', forbidden)
    monkeypatch.setattr(session, 'source_description', lambda: (
        'videotestsrc is-live=true pattern=ball ! video/x-raw,width=1280,height=720,framerate=30/1 ! '))
    # Exercise production conversion and queueing with a mono 44.1 kHz source.
    monkeypatch.setattr(session, 'audio_description', lambda: audio_pipeline(
        'audiotestsrc is-live=true wave=sine freq=517 volume=0.3 ! '
        'audio/x-raw,format=F32LE,rate=44100,channels=1 ! '))

    def wait_for(state):
        deadline = time.monotonic() + 8
        while session.state != state:
            assert session.thread.is_alive() and time.monotonic() < deadline, (session.state, errors)
            time.sleep(0.02)

    session.start()
    try:
        wait_for('recording')
        for segment in range(3):
            if segment:
                session.pause()
                wait_for('paused')
                time.sleep(1)
                session.pause()
                wait_for('recording')
            deadline = time.monotonic() + seconds / 3
            preview = False
            while time.monotonic() < deadline:
                assert session.state == 'recording', (session.state, errors)
                if session.preview_frame() is not None:
                    preview = True
                time.sleep(0.1)
            assert preview
    finally:
        session.stop()
        session.thread.join(timeout=45)
    assert not session.thread.is_alive()
    assert session.state == 'finished' and not errors and not session.warning, (errors, session.warning)
    assert not list(tmp_path.glob('.ming-recorder-*'))
    streams = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-count_frames', '-show_streams', '-of', 'json', str(path),
    ], timeout=max(60, seconds)))['streams']
    video, audio = streams
    assert (video['codec_name'], video['width'], video['height']) == ('h264', 1280, 720)
    assert (audio['codec_name'], audio['sample_rate'], audio['channels']) == ('aac', '48000', 2)
    duration = float(video['duration'])
    fps = int(video['nb_read_frames']) / duration
    skew = abs(float(audio['duration']) - duration)
    print(f'Synthetic light capture: video={duration:.3f}s fps={fps:.2f} A/V delta={skew:.3f}s')
    assert abs(duration - seconds) < 1.25 and skew < 0.5
    assert 1 < fps <= 15.2
    # Check real decoded samples both before and after the pauses, in bounded windows.
    for offset in (1, duration / 2, duration - 1):
        samples = array.array('h', subprocess.check_output([
            'ffmpeg', '-v', 'error', '-ss', str(offset), '-i', str(path), '-t', '0.4',
            '-map', '0:a:0', '-ac', '1', '-ar', '8000', '-f', 's16le', '-',
        ], timeout=15))
        assert len(samples) >= 3000 and max(samples) > 1000 and min(samples) < -1000
