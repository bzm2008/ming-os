import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
from unittest.mock import Mock
import zlib

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/ming-recorder'))


@pytest.fixture
def screenshots():
    pytest.importorskip('gi')
    from lib import screenshot
    return screenshot


@pytest.fixture
def capture_module():
    gi = pytest.importorskip('gi')
    try:
        gi.require_version('Gst', '1.0')
    except ValueError as error:
        pytest.skip(str(error))
    from lib import capture
    return capture


def _png():
    def chunk(kind, data):
        return struct.pack('>I4s', len(data), kind) + data + struct.pack('>I', zlib.crc32(kind + data))

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b'\x00\xff\x00\x00'))
            + chunk(b'IEND', b''))


def test_screenshot_only_publishes_complete_local_png(screenshots, tmp_path, monkeypatch):
    source = tmp_path / 'portal source.png'
    source.write_bytes(_png())
    destination = tmp_path / 'screenshot.png'
    portal = Mock()
    portal.screenshot.return_value = source.as_uri()
    monkeypatch.setattr(screenshots, 'ScreenshotPortal', Mock(return_value=portal))
    assert screenshots.save_screenshot(destination, mode='area') == destination
    portal.screenshot.assert_called_once_with('area')
    assert destination.read_bytes() == source.read_bytes()
    assert not list(tmp_path.glob('.ming-recorder-*'))
    with pytest.raises(screenshots.ScreenshotError, match='already exists'):
        screenshots.save_screenshot(destination)
    assert portal.screenshot.call_count == 1


@pytest.mark.parametrize('reason', ['denied', 'cancelled', 'unavailable_wayland', 'unavailable_without_opt_in'])
def test_no_screenshot_fallback_after_denial_or_without_explicit_x11(screenshots, tmp_path, monkeypatch, reason):
    monkeypatch.setenv('DISPLAY', ':100')
    monkeypatch.setenv('XDG_SESSION_TYPE', 'x11')
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    capture_directly = Mock(side_effect=AssertionError('not authorized to use X11 fallback'))
    monkeypatch.setattr(screenshots, 'capture_x11', capture_directly)
    portal = Mock()
    monkeypatch.setattr(screenshots, 'ScreenshotPortal', Mock(return_value=portal))
    if reason == 'denied':
        portal.screenshot.side_effect = screenshots.CaptureDenied('denied')
        expected = screenshots.ScreenshotError
    elif reason == 'cancelled':
        portal.screenshot.side_effect = screenshots.CaptureCancelled
        expected = screenshots.CaptureCancelled
    else:
        portal.screenshot.side_effect = screenshots.PortalUnavailable
        expected = screenshots.PortalUnavailable
        if reason == 'unavailable_wayland':
            monkeypatch.setenv('WAYLAND_DISPLAY', 'wayland-1')
    with pytest.raises(expected):
        screenshots.save_screenshot(tmp_path / 'test.png', allow_x11_fallback=reason != 'unavailable_without_opt_in')
    capture_directly.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_explicit_x11_area_uses_only_private_temporary_png(screenshots, tmp_path, monkeypatch):
    monkeypatch.setenv('DISPLAY', ':100')
    monkeypatch.setenv('XDG_SESSION_TYPE', 'x11')
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    portal = Mock()
    portal.screenshot.side_effect = screenshots.PortalUnavailable
    monkeypatch.setattr(screenshots, 'ScreenshotPortal', Mock(return_value=portal))
    temporary_files = []

    def direct(path, mode, cancelled):
        assert mode == 'area' and not cancelled()
        assert path.parent.stat().st_mode & 0o777 == 0o700
        path.write_bytes(_png())
        temporary_files.append(path)

    monkeypatch.setattr(screenshots, 'capture_x11', direct)
    destination = tmp_path / 'test.png'
    assert screenshots.save_screenshot(destination, mode='area', allow_x11_fallback=True) == destination
    assert destination.read_bytes() == _png()
    assert temporary_files and not temporary_files[0].parent.exists()


@pytest.mark.parametrize('corruption', ['wrong_uri', 'truncated', 'crc', 'symlink', 'cancelled'])
def test_invalid_or_cancelled_screenshot_never_leaves_file(screenshots, tmp_path, monkeypatch, corruption):
    source = tmp_path / 'source.png'
    source.write_bytes(_png())
    portal = Mock()
    monkeypatch.setattr(screenshots, 'ScreenshotPortal', Mock(return_value=portal))
    portal.screenshot.return_value = source.as_uri()
    destination = tmp_path / 'test.png'
    passed = lambda: False
    expected = screenshots.ScreenshotError
    if corruption == 'wrong_uri':
        portal.screenshot.return_value = 'https://untrusted.example.test/image.png'
    elif corruption == 'truncated':
        source.write_bytes(_png()[:-5])
    elif corruption == 'crc':
        source.write_bytes(_png()[:-1] + b'x')
    elif corruption == 'symlink':
        alias = tmp_path / 'alias.png'
        alias.symlink_to(source)
        portal.screenshot.return_value = alias.as_uri()
    elif corruption == 'cancelled':
        passed = lambda: True
        expected = screenshots.CaptureCancelled
    with pytest.raises(expected):
        screenshots.save_screenshot(destination, cancelled=passed)
    assert not destination.exists() and not list(tmp_path.glob('.ming-recorder-*'))


def test_audio_respects_only_explicit_choices(capture_module, tmp_path, monkeypatch):
    capture = capture_module.Capture(tmp_path / 'out.mp4', Mock())
    pactl = Mock(side_effect=AssertionError('no audio service must be contacted by default'))
    monkeypatch.setattr(capture, 'pactl', pactl)
    assert capture.audio_description() == ''
    pactl.assert_not_called()

    def audio_server(*args):
        return {('list', 'short', 'sources'): '3\tmic.USB\tfixture\n5\tmix.monitor\tfixture\n',
                ('get-default-sink',): 'mix\n', ('get-default-source',): 'mic.USB\n'}[args]

    monkeypatch.setattr(capture_module.Capture, 'pactl', staticmethod(audio_server))
    assert 'device="mix.monitor"' in capture_module.Capture(tmp_path / 'out.mp4', Mock(), audio='system').audio_description()
    assert 'device="mic.USB"' in capture_module.Capture(tmp_path / 'out.mp4', Mock(), audio='mic').audio_description()
    for mode, wrong_name in [('system', 'mic.USB'), ('mic', 'mix.monitor'), ('mic', 'absent')]:
        with pytest.raises(capture_module.AudioUnavailable):
            capture_module.Capture(tmp_path / 'out.mp4', Mock(), audio=mode, audio_device=wrong_name).audio_description()
    with pytest.raises(ValueError):
        capture_module.Capture(tmp_path / 'out.mp4', Mock(), audio='mic', audio_device='bad" ! fakesink')
    with pytest.raises(ValueError):
        capture_module.Capture(tmp_path / 'out.mp4', Mock(), audio='none', audio_device='mic.USB')


@pytest.mark.parametrize('quality', ['standard', 'light'])
@pytest.mark.parametrize('portal_error,env_type,permit', [
    ('denied', 'x11', True),
    ('cancelled', 'x11', True),
    ('unavailable', 'wayland', True),
    ('unavailable', 'x11', False),
])
def test_recording_cannot_fallback_without_permission(capture_module, tmp_path, monkeypatch, portal_error, env_type, permit, quality):
    from lib.portal import CaptureCancelled, CaptureDenied, PortalUnavailable
    monkeypatch.setenv('XDG_SESSION_TYPE', env_type)
    monkeypatch.setenv('DISPLAY', ':100')
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    portal = Mock()
    portal.open_stream.side_effect = {'denied': CaptureDenied('denied'),
                                    'cancelled': CaptureCancelled(), 'unavailable': PortalUnavailable('unavailable')}[portal_error]
    monkeypatch.setattr(capture_module, 'ScreenCast', Mock(return_value=portal))
    encoder = Mock(side_effect=AssertionError('recording was not authorized'))
    monkeypatch.setattr(capture_module, 'Encoder', encoder)
    on_error = Mock()
    capture = capture_module.Capture(tmp_path / 'out.mp4', on_error, allow_x11_fallback=permit, quality=quality)
    capture.start()
    capture.thread.join(timeout=4)
    assert not capture.thread.is_alive()
    assert capture.state == ('idle' if portal_error == 'cancelled' else 'error')
    assert on_error.call_count == (0 if portal_error == 'cancelled' else 1)
    encoder.assert_not_called()
    assert not list(tmp_path.iterdir())


def _wait(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() <= deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize('scenario', ['normal', 'paused', 'source_lost', 'collision', 'disk_low'])
def test_recording_stop_or_source_loss_keeps_verified_video_without_audio(capture_module, tmp_path, monkeypatch, scenario):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg with H.264 support and FFprobe required')
    for element in ('videotestsrc', 'videoconvertscale', 'matroskamux', 'appsink'):
        if not capture_module.Gst.ElementFactory.find(element):
            pytest.skip(f'GStreamer plugin missing: {element}')
    errors = []
    destination = tmp_path / 'silent.mp4'
    capture = capture_module.Capture(destination, errors.append)
    monkeypatch.setattr(capture, 'source_description', lambda: (
        'videotestsrc is-live=true ! video/x-raw,width=320,height=180,framerate=30/1 ! '
    ))
    starts = []
    if scenario == 'disk_low':
        disk = Mock()
        disk.disk_usage.side_effect = [Mock(free=capture_module.RESERVE_BYTES * 2), Mock(free=1024)]
        monkeypatch.setattr(capture_module, 'shutil', disk)
    if scenario == 'source_lost':
        normal = capture._change_pause
        def source_loss(pipeline):
            if not starts:
                starts.append(time.monotonic())
            if time.monotonic() - starts[0] > 1:
                raise RuntimeError('test source lost')
            return normal(pipeline)
        monkeypatch.setattr(capture, '_change_pause', source_loss)
    capture.start()
    try:
        assert _wait(lambda: capture.state == 'recording')
        if scenario not in ('source_lost', 'disk_low'):
            assert _wait(lambda: capture.preview_frame() is not None)
            time.sleep(0.65)
            capture.pause()
            assert _wait(lambda: capture.state == 'paused')
            if scenario != 'paused':
                capture.pause()
                assert _wait(lambda: capture.state == 'recording')
            if scenario == 'collision':
                destination.write_bytes(b'preexisting file must survive')
            capture.stop()
        capture.thread.join(timeout=15)
        assert not capture.thread.is_alive()
        assert capture.state == 'finished', errors
        assert errors == []
        assert bool(capture.warning) is (scenario in ('collision', 'source_lost', 'disk_low'))
        if scenario == 'disk_low':
            assert '存储空间不足' in capture.notice
        if scenario == 'collision':
            assert destination.read_bytes() == b'preexisting file must survive'
            assert capture.destination != destination
            assert capture.destination.parent == destination.parent
        assert int(capture_module.video_stats(capture.destination)['nb_frames']) > 0
        tracks = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type',
                                          '-of', 'csv=p=0', str(capture.destination)], text=True, timeout=5)
        assert tracks.splitlines() == ['video']
        assert not list(tmp_path.glob('.ming-recorder-*'))
    finally:
        capture.stop()


@pytest.mark.parametrize('mode, options', [('screen', []), ('area', ['--select'])])
def test_x11_scrot_arguments(screenshots, tmp_path, monkeypatch, mode, options):
    target = tmp_path / 'capture.png'
    target.write_bytes(_png())
    process = Mock(returncode=0)
    process.poll.return_value = 0
    launch = Mock(return_value=process)
    monkeypatch.setattr(screenshots.subprocess, 'Popen', launch)
    screenshots.capture_x11(target, mode, lambda: False)
    assert launch.call_args.args[0] == ['scrot', *options, str(target)]


def test_scrot_escape_never_publishes_a_result(screenshots, tmp_path, monkeypatch):
    process = Mock(returncode=1)
    process.poll.return_value = 1
    monkeypatch.setattr(screenshots.subprocess, 'Popen', Mock(return_value=process))
    with pytest.raises(screenshots.CaptureCancelled):
        screenshots.capture_x11(tmp_path / 'capture.png', 'area', lambda: False)
