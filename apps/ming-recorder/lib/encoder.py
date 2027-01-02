from contextlib import ExitStack
import os
import sys
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path


PORTABLE_X264 = ('-x264-params', 'asm=0')


def _cpu_info():
    try:
        return Path('/proc/cpuinfo').read_text(encoding='ascii', errors='replace')
    except OSError:
        return ''


def _family_15h_avx(cpuinfo):
    """Screen only the observed AMD AVX generation. Probe before any fallback."""
    for unit in cpuinfo.strip().split('\n\n'):
        data = dict((k.strip(), v.strip()) for k, sep, v in
                    (line.partition(':') for line in unit.splitlines()) if sep)
        flags = set(data.get('flags', '').split())
        if (data.get('vendor_id') == 'AuthenticAMD' and data.get('cpu family') == '21'
                and 'avx' in flags and 'avx2' not in flags):
            return True
    return False


def _test_picture(tuning):
    """Encode a generated color pattern, then check it with a scalar decoder.
    This runs on the capture/export worker, never on real frames or files.
    """
    def run(arguments, payload=b''):
        proc = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-filter_threads', '1', *arguments],
                              input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=True, timeout=10)
        return proc.stdout
    packet = run(['-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=25',
                  '-frames:v', '3', '-an', '-c:v', 'libx264', '-preset', 'ultrafast',
                  '-threads:v', '2', '-pix_fmt', 'yuv420p', *tuning, '-f', 'h264', 'pipe:1'])
    if not 0 < len(packet) < 4 * 1024 * 1024:
        return False
    data = run(['-cpuflags', '0', '-threads', '1', '-protocol_whitelist', 'pipe',
                '-f', 'h264', '-i', 'pipe:0', '-frames:v', '1', '-an', '-vf', 'scale=96:54',
                '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'], packet)
    if len(data) != 96 * 54 * 3:
        return False
    colors = zip(data[0::3], data[1::3], data[2::3])
    hues = [0] * 8
    for pixel in colors:
        low, high = min(pixel), max(pixel)
        if high - low >= 64:
            hues[sum(1 << i for i, value in enumerate(pixel) if value * 2 >= low + high)] += 1
    return sum(hues[1:7]) > 96 * 54 // 2 and sum(n >= 48 for n in hues[1:7]) >= 5


@lru_cache(maxsize=1)
def x264_tuning():
    """Use the portable path only after an affected CPU fails color readback."""
    if not _family_15h_avx(_cpu_info()):
        return ()
    for tuning in ((), PORTABLE_X264):
        try:
            if _test_picture(tuning):
                return tuning
        except (OSError, subprocess.SubprocessError):
            continue
    raise RuntimeError('视频编码自检未能保留测试图颜色。请检查 FFmpeg 组件，原文件已保留。')


def recording_command(output, *, audio=True, variable_rate=False):
    return [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
        '-f', 'matroska', '-probesize', '32768', '-analyzeduration', '100000',
        '-i', 'pipe:0', '-map', '0:v:0',
        *(['-map', '0:a:0'] if audio else ['-an']),
        '-filter_threads', '1', '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2',
        '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '20', *x264_tuning(),
        '-pix_fmt', 'yuv420p', '-threads:v', '2',
        *(['-c:a', 'aac', '-threads:a', '1', '-b:a', '128k'] if audio else []),
        *(['-fps_mode', 'vfr'] if variable_rate else []),
        # Live VFR recordings can span hours. Leave the index at EOF so a
        # slow disk never needs a full second pass within the stop timeout.
        *([] if variable_rate else ['-movflags', '+faststart']),
        '-f', 'mp4', str(output),
    ]


def storage_lease(stack, purpose):
    # Allow this app to be installed independently on older slots.
    base = Path('/usr/local/lib/ming-os')
    if not purpose or not (base / 'ming_storage_routes.py').is_file():
        return None
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))
    from ming_storage_routes import lease, MIB
    return stack.enter_context(lease(Path.home(), purpose, (128 if purpose == 'videos' else 16) * MIB))


class OutputFile:
    def __init__(self, destination, *, overwrite=True, purpose=None):
        self.destination = Path(destination).absolute()
        self.overwrite = overwrite
        self.path = None
        self.purpose = purpose
        self.stack = ExitStack()
        self.managed = None
        self.fds = ()

    def __enter__(self):
        try:
            self.managed = storage_lease(self.stack, self.purpose)
            if self.managed:
                self.destination = self.managed.pinned / self.destination.name
                self.fds = (self.managed.directory,)
            with tempfile.NamedTemporaryFile(
                dir=self.destination.parent, prefix='.ming-recorder-',
                suffix=self.destination.suffix, delete=False,
            ) as temporary:
                self.path = Path(temporary.name)
            return self
        except BaseException:
            self.stack.close()
            raise

    def publish(self):
        if not self.path.stat().st_size:
            raise RuntimeError('The output file is empty.')
        if self.managed:
            self.managed.verify(Path.home())
            with self.path.open('rb') as stream:
                os.fsync(stream.fileno())
        if self.overwrite:
            os.replace(self.path, self.destination)
        else:
            # Exclusive, atomic publication within the same destination directory.
            os.link(self.path, self.destination, follow_symlinks=False)
            self.path.unlink()
        if self.managed:
            os.fsync(self.managed.directory)
            self.managed.verify(Path.home())
            return self.managed.path / self.destination.name
        return self.destination

    def __exit__(self, *_):
        try:
            if self.path is not None:
                self.path.unlink(missing_ok=True)
        finally:
            self.stack.close()


class Encoder:
    def __init__(self, output, *, audio=True, variable_rate=False, pass_fds=()):
        self.log = tempfile.TemporaryFile()
        try:
            self.process = subprocess.Popen(
                recording_command(output, audio=audio, variable_rate=variable_rate), stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=self.log, pass_fds=pass_fds,
            )
        except BaseException:
            self.log.close()
            raise

    def __enter__(self):
        return self

    def error(self):
        self.log.seek(0, os.SEEK_END)
        self.log.seek(max(0, self.log.tell() - 4096))
        return self.log.read().decode(errors='replace').strip() or 'FFmpeg stopped unexpectedly.'

    def finish(self):
        self.process.stdin.close()
        try:
            if self.process.wait(timeout=20):
                raise RuntimeError(self.error())
        except subprocess.TimeoutExpired as error:
            self.process.kill()
            self.process.wait(timeout=3)
            raise RuntimeError('FFmpeg did not finish in time.') from error

    def __exit__(self, *_):
        try:
            if self.process.poll() is None:
                self.process.kill()
            self.process.stdin.close()
            self.process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            self.log.close()


def video_stats(path, *, pass_fds=()):
    result = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
         'stream=codec_name,nb_frames,duration', '-of', 'default=nw=1', '-i', str(path)],
        check=True, capture_output=True, text=True, pass_fds=pass_fds, timeout=15,
    )
    fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if not fields:
        raise RuntimeError('The output contains no readable video stream.')
    return fields


def has_audio_stream(path, *, pass_fds=()):
    result = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0',
         '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', '-i', str(path)],
        check=True, capture_output=True, text=True, pass_fds=pass_fds, timeout=10,
    )
    return result.stdout.strip() == 'audio'
