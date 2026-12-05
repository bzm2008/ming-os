import os
import subprocess
import tempfile
from pathlib import Path


def recording_command(output):
    return [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
        '-f', 'matroska', '-probesize', '32768', '-analyzeduration', '100000',
        '-i', 'pipe:0', '-map', '0:v:0', '-map', '0:a:0',
        '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2',
        '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '20',
        '-pix_fmt', 'yuv420p', '-threads:v', '2', '-c:a', 'aac', '-b:a', '128k',
        '-movflags', '+faststart', '-f', 'mp4', str(output),
    ]


class OutputFile:
    def __init__(self, destination):
        self.destination = Path(destination).absolute()

    def __enter__(self):
        with tempfile.NamedTemporaryFile(
            dir=self.destination.parent, prefix='.ming-recorder-',
            suffix=self.destination.suffix, delete=False,
        ) as temporary:
            self.path = Path(temporary.name)
        return self

    def publish(self):
        if not self.path.stat().st_size:
            raise RuntimeError('No video was written.')
        os.replace(self.path, self.destination)

    def __exit__(self, *_):
        self.path.unlink(missing_ok=True)


class Encoder:
    def __init__(self, output):
        self.log = tempfile.TemporaryFile()
        try:
            self.process = subprocess.Popen(
                recording_command(output), stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=self.log,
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
        if self.process.wait(timeout=60):
            raise RuntimeError(self.error())

    def __exit__(self, *_):
        self.process.stdin.close()
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self.log.close()


def video_stats(path):
    result = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
         'stream=codec_name,nb_frames,duration', '-of', 'default=nw=1', '-i', str(path)],
        check=True, capture_output=True, text=True, timeout=15,
    )
    fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if not fields:
        raise RuntimeError('The output contains no readable video stream.')
    return fields
