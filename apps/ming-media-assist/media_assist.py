"""Local audio selection and subtitle editing. No GTK or account dependencies."""
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import wave


MAX_DURATION = 24 * 3600 * 1000
MAX_CLIP = 30_000
RATE = 16_000
MAX_WAV = 1024 * 1024
MAX_TEXT = 512 * 1024
FFMPEG = "/usr/bin/ffmpeg"
FFPROBE = "/usr/bin/ffprobe"
# Disallow playlist, concat and other demuxers which may open additional inputs.
INPUT = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
         "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,mpeg,mpegts,flv,wav,ogg,flac,mp3,aac"]


class MediaError(Exception):
    pass


def run(argv, cancel, *, data=None, timeout=35, fds=()):
    """Stop a single child promptly, including during decode or a broker call."""
    if cancel.is_set():
        raise MediaError("已取消。")
    with subprocess.Popen(argv, pass_fds=fds, stdin=subprocess.PIPE if data else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        done = threading.Event()

        def watch():
            while not done.wait(.08):
                if cancel.is_set():
                    child.kill()
                    return

        # A timed-out communicate() cannot reliably resume a partial stdin
        # write. Keep a single writer, including for 30s WAVs on slow machines.
        threading.Thread(target=watch, daemon=True).start()
        try:
            out, _ = child.communicate(data, timeout=timeout)
            if cancel.is_set():
                raise MediaError("已取消。")
            if child.returncode:
                raise MediaError("无法完成操作。请检查媒体格式、音轨或播放设备。")
            return out
        except subprocess.TimeoutExpired:
            raise MediaError("操作超时，请缩短片段或稍后重试。") from None
        finally:
            done.set()
            if child.poll() is None:
                child.kill()


@contextmanager
def ordinary(path):
    """Pin one regular file, keeping its name and any FFmpeg options out of argv."""
    path = Path(path)
    if not path.is_absolute() or not stat.S_ISREG(path.lstat().st_mode):
        raise MediaError("请选择本机的普通文件，不能使用链接或目录。")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise MediaError("无法读取空文件或特殊文件。")
        yield fd, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    finally:
        os.close(fd)


def fd_path(fd):
    root = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    return f"{root}/{fd}"


@dataclass(frozen=True)
class Source:
    path: Path
    identity: tuple
    start: int
    end: int


def probe(path, cancel, start=0, end=None):
    with ordinary(path) as (fd, identity):
        result = run([FFPROBE, *INPUT, "-show_entries", "format=duration", "-of", "csv=p=0",
                      "-i", fd_path(fd)], cancel, timeout=15, fds=(fd,))
    try:
        duration = round(float(result.strip()) * 1000)
    except (ValueError, OverflowError):
        raise MediaError("无法确定媒体时长，请选择有时间轴的音视频。") from None
    if duration <= 0 or duration > MAX_DURATION:
        raise MediaError("请选择时长在 24 小时以内的音视频。")
    end = duration if end is None else min(end, duration)
    if not 0 <= start < end:
        raise MediaError("所选片段超出媒体范围。")
    return Source(Path(path), identity, start, end)


def make_wav(pcm):
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_CLIP * RATE // 1000 * 2:
        raise MediaError("选区内没有可转写的音频，或音频长度不正确。")
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    return output.getvalue()


def validate_wav(audio):
    # Accept only our exact, metadata-free 44-byte header and bounded signed PCM.
    if not isinstance(audio, bytes) or len(audio) > MAX_WAV or make_wav(audio[44:]) != audio:
        raise MediaError("音频预览已失效，请重新选择。")


def extract(source, start, end, cancel):
    if not source.start <= start < end <= source.end or end - start > MAX_CLIP:
        raise MediaError("请选择媒体范围内的片段，每次最多 30 秒。")
    with ordinary(source.path) as (fd, identity):
        if source.identity != identity:
            raise MediaError("源文件已变化，请重新打开。")
        raw = run([FFMPEG, "-nostdin", *INPUT, "-ss", f"{start/1000:.3f}", "-i", fd_path(fd),
                   "-t", f"{(end-start)/1000:.3f}", "-map", "0:a:0", "-vn", "-sn", "-dn",
                   "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", "-ar", str(RATE),
                   "-c:a", "pcm_s16le", "-map_metadata", "-1", "-fs", str(MAX_WAV),
                   "-f", "wav", "pipe:1"], cancel, fds=(fd,))
    # A pipe cannot backpatch the WAV size. Only retain the bounded sample data,
    # and build a fresh canonical WAV without carrying any optional chunks.
    with wave.open(BytesIO(raw), "rb") as stream:
        if (stream.getnchannels(), stream.getframerate(), stream.getsampwidth()) != (1, RATE, 2):
            raise MediaError("音频格式不正确，请重新选择。")
        return make_wav(stream.readframes((end-start) * RATE // 1000))


def stamp(ms):
    seconds, ms = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"


def cue(text, start, end, contents):
    if not 0 <= start < end <= MAX_DURATION:
        raise MediaError("结束时间必须晚于开始时间。")
    numbers = re.findall(r"(?m)^([0-9]{1,8})[ \t]*\n(?=[0-9]{2}:)", text)
    index = max(map(int, numbers), default=0) + 1
    body = " ".join(contents.split())
    gap = "" if not text or text.endswith("\n\n") else "\n" if text.endswith("\n") else "\n\n"
    return gap + f"{index}\n{stamp(start)} --> {stamp(end)}\n{body}"


def read_srt(path):
    with ordinary(path) as (fd, identity):
        if identity[2] > MAX_TEXT:
            raise MediaError("请选择不超过 512 KiB 的 UTF-8 字幕。")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_TEXT + 1)
    if len(data) > MAX_TEXT or b"\0" in data:
        raise MediaError("字幕文件无效。")
    return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def export(path, text, suffix):
    path = Path(path)
    if not path.is_absolute() or suffix not in (".srt", ".txt") or not text.strip():
        raise MediaError("请选择本机保存位置，并先填写内容。")
    if path.suffix.lower() != suffix:
        path = path.with_name(path.name + suffix)
    content = (text.rstrip() + "\n").encode("utf-8")
    if len(content) > MAX_TEXT:
        raise MediaError("请分批保存，每份不超过 512 KiB。")
    # Exclusive publication even when the file chooser has offered to replace.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".ming-media-") as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path, follow_symlinks=False)
    return path
