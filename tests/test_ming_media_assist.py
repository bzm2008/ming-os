"""Synthetic local files only. No account, real microphone or network access."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import wave

import pytest

APP = Path(__file__).resolve().parents[1] / "apps" / "ming-media-assist"
sys.path.insert(0, str(APP))
import media_assist as media
import cloud as assistant
sys.path.pop(0)


@pytest.fixture
def tools(monkeypatch):
    for name in ("ffmpeg", "ffprobe"):
        path = shutil.which(name)
        if not path:
            pytest.skip(name + " is required for synthetic media integration")
        monkeypatch.setattr(media, name.upper(), path)
    return threading.Event()


class FakeBroker:
    class AccountError(Exception):
        pass

    def __init__(self):
        self.history = []
        self.rev = "a" * 64
        self.after = self.rev
        self.speech = "合成字幕"
        self.chat = "章节与摘要"

    def session(self):
        return {"loggedIn": bool(self.rev), "username": "离线样本", "revision": self.rev}

    def _request(self, method, path, data, **kwargs):
        self.history.append((method, path, data, kwargs))
        self.rev = self.after
        return {"text": self.speech, "choices": [{"message": {"content": self.chat}}]}


def test_synthetic_video_selection_and_redaction(tmp_path, tools):
    video = tmp_path / "private-seminar--.mp4"
    subprocess.run([media.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=teal:s=128x96:r=10",
                    "-f", "lavfi", "-i", "anullsrc=mono:r=16000", "-t", "3", "-c:v", "mpeg4",
                    "-metadata", "title=private-tag", "-c:a", "aac", str(video)], check=True, timeout=15)
    original = video.read_bytes()
    video.chmod(0o400)
    source = media.probe(video, tools, 200, 2700)
    assert source.start == 200 and source.end == 2700
    with pytest.raises(media.MediaError):
        media.extract(source, 199, 2400, tools)
    with pytest.raises(media.MediaError):
        media.extract(source, 2400, 2701, tools)
    payload = media.extract(source, 410, 1710, tools)
    assert len(payload) == 44 + 1300 * 32
    assert b"private" not in payload
    broker = FakeBroker()
    assert assistant.request("speech", payload, broker.rev, broker) == {"answer": "合成字幕"}
    assert broker.history == [("POST", "/speech/transcribe", payload,
                               dict(timeout=42, app="ming-media-assist", revision=broker.rev, content_type="audio/wav"))]
    assert video.read_bytes() == original


def test_selection_content_duration_and_source_replacement(tmp_path, tools):
    # Distinct constant sample values at either side of the interval, no music.
    src = tmp_path / "-new recording.wav"
    src.write_bytes(media.make_wav(b"\xff\x01" * 16000 + b"\x00\x00" * 16000 + b"\x99\x02" * 16000))
    source = media.probe(src, tools)
    assert media.extract(source, 1000, 2000, tools) == media.make_wav(bytes(32000))
    src.rename(tmp_path / "old.wav")
    src.write_bytes(media.make_wav(bytes(16000)))
    with pytest.raises(media.MediaError, match="变化"):
        media.extract(source, 0, 200, tools)


def test_reject_playlist_even_with_media_extension(tmp_path, tools):
    inner = tmp_path / "ordinary.wav"
    inner.write_bytes(media.make_wav(bytes(32000)))
    playlist = tmp_path / "pretend.mp4"
    playlist.write_text("ffconcat version 1.0\nfile 'ordinary.wav'\nduration 1\n")
    with pytest.raises(media.MediaError):
        media.probe(playlist, tools)


def test_local_srt_roundtrip_never_replace(tmp_path):
    first = media.cue("", 1200, 9000, "原视频保持不变")
    second = media.cue(first, 9010, 12020, "第二段\n内容")
    assert first == "1\n00:00:01,200 --> 00:00:09,000\n原视频保持不变"
    assert second == "\n\n2\n00:00:09,010 --> 00:00:12,020\n第二段 内容"
    assert media.stamp(3600001) == "01:00:00,001"
    path = media.export(tmp_path / "edited", first + second, ".srt")
    assert path.name == "edited.srt" and path.stat().st_mode & 0o777 == 0o600
    assert media.read_srt(path) == first + second + "\n"
    with pytest.raises(FileExistsError):
        media.export(path, "不可覆盖", ".srt")
    assert path.read_text() == first + second + "\n"
    shortcut = tmp_path / "link.srt"
    shortcut.symlink_to(path)
    with pytest.raises(FileExistsError):
        media.export(shortcut, "不可覆盖", ".srt")
    assert media.export(tmp_path / "notes.txt", "章节", ".txt").read_text() == "章节\n"
    fifo = tmp_path / "pipe.srt"
    os.mkfifo(fifo)
    for invalid in (tmp_path, shortcut, fifo, Path("relative"), Path("/dev/null")):
        with pytest.raises(media.MediaError):
            media.read_srt(invalid)
    assert not list(tmp_path.glob(".ming-media-*"))


def test_audio_canonical_and_bounded():
    largest = media.make_wav(bytes(960000))
    assert len(largest) == 960044 < 1024 * 1024
    media.validate_wav(largest)
    with wave.open(io.BytesIO(largest)) as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getnframes()) == (1, 16000, 480000)
    broker = FakeBroker()
    for bad in (b"", largest[:-2], b"tag!" + largest[4:], largest + b"metadata", bytes(media.MAX_WAV + 1)):
        with pytest.raises(media.MediaError):
            assistant.request("speech", bad, broker.rev, broker)
    assert not broker.history
    with pytest.raises(media.MediaError):
        media.extract(media.Source(Path("ignored"), (), 0, 50000), 0, 30001, threading.Event())


def test_account_switch_before_and_after_dispatch():
    broker = FakeBroker()
    data = media.make_wav(bytes(32000))
    with pytest.raises(broker.AccountError, match="conflict"):
        assistant.request("speech", data, "b" * 64, broker)
    broker.rev = None
    with pytest.raises(broker.AccountError, match="auth"):
        assistant.request("summary", b"sample", None, broker)
    assert not broker.history
    broker.rev = "a" * 64
    broker.after = "c" * 64
    with pytest.raises(broker.AccountError, match="conflict"):
        assistant.request("speech", data, broker.rev, broker)
    assert len(broker.history) == 1


def test_explicit_text_only_and_plain_reply(tmp_path):
    broker = FakeBroker()
    selected = "00:00:01,200 --> 00:00:09,000\n只发送选中的字幕。"
    target = tmp_path / "untouched"
    broker.chat = f"$(touch {target}) <b>纯文本</b>"
    reply = assistant.request("summary", selected.encode(), broker.rev, broker)
    assert reply == {"answer": broker.chat} and not target.exists()
    assert broker.history == [("POST", "/v1/chat/completions", assistant.summary(selected),
                               dict(timeout=70, app="ming-media-assist", revision=broker.rev))]
    assert broker.history[0][2]["messages"][-1] == {"role": "user", "content": selected}
    for invalid in ("", " ", "字" * 6001, "字\0"):
        with pytest.raises(media.MediaError):
            assistant.request("summary", invalid.encode(), broker.rev, broker)
    assert len(broker.history) == 1
    for malformed in ("", None, "\x00", [], "字" * 16001):
        broker.chat = malformed
        with pytest.raises(media.MediaError):
            assistant.request("summary", selected.encode(), broker.rev, broker)


def test_cancel_before_or_during_process(tmp_path):
    marker = tmp_path / "unexpected"
    stop = threading.Event()
    stop.set()
    with pytest.raises(media.MediaError, match="取消"):
        media.run([sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", str(marker)], stop)
    assert not marker.exists()
    stop.clear()
    timer = threading.Timer(.2, stop.set)
    timer.start()
    start = time.monotonic()
    try:
        with pytest.raises(media.MediaError, match="取消"):
            media.run([sys.executable, "-c", "import time; time.sleep(8)"], stop, timeout=4)
        assert time.monotonic() - start < 3
    finally:
        timer.cancel()
