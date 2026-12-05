import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .encoder import OutputFile, video_stats

FPS = 30
PROFILE = 'atsc_720p_30'


@dataclass(frozen=True)
class Clip:
    path: Path
    length: int
    start: int
    end: int

    def __post_init__(self):
        if not 0 <= self.start < self.end <= self.length:
            raise ValueError('Expected 0 <= in < out <= source length.')

    @property
    def duration(self):
        return self.end - self.start


class Timeline:
    def __init__(self):
        self.clips = []

    def append(self, clip):
        self.clips.append(clip)

    def trim(self, index, start, end):
        self.clips[index] = replace(self.clips[index], start=start, end=end)

    def split(self, index, frame):
        clip = self.clips[index]
        self.clips[index:index + 1] = [replace(clip, end=frame), replace(clip, start=frame)]

    def remove(self, index):
        del self.clips[index]

    def move(self, index, target):
        if not 0 <= index < len(self.clips) or not 0 <= target < len(self.clips):
            raise IndexError('Clip index out of range.')
        self.clips.insert(target, self.clips.pop(index))

    @property
    def duration(self):
        return sum(clip.duration for clip in self.clips)


EXPORT_SETTINGS = {
    '.mp4': {'f': 'mp4', 'vcodec': 'libx264', 'preset': 'veryfast', 'crf': 20,
             'acodec': 'aac', 'movflags': '+faststart'},
    '.webm': {'f': 'webm', 'vcodec': 'libvpx-vp9', 'deadline': 'realtime',
              'cpu-used': 4, 'vb': '2500k', 'acodec': 'libopus'},
}


class MltBackend:
    def __init__(self):
        import mlt7

        self.mlt = mlt7
        self.factory = mlt7.Factory()
        self.repository = self.factory.init()
        self.profile = mlt7.Profile(PROFILE)
        if not self.profile.is_valid() or self.profile.fps() != FPS:
            raise RuntimeError(f'MLT profile unavailable: {PROFILE}')
        self.profile.set_explicit(1)

    def producer(self, source):
        producer = self.mlt.Producer(self.profile, 'avformat', str(source))
        if not producer.is_valid() or producer.get_length() <= 0:
            raise ValueError(f'MLT could not open {source.name}.')
        producer.set('threads', 2)
        return producer

    def import_clip(self, path):
        source = Path(path).resolve(strict=True)
        if not source.is_file():
            raise ValueError('Only local video files can be imported.')
        video_stats(source)
        length = self.producer(source).get_length()
        return Clip(source, length, 0, length)

    def playlist(self, clips):
        playlist = self.mlt.Playlist(self.profile)
        producers = {}
        for clip in clips:
            if clip.path not in producers:
                producers[clip.path] = self.producer(clip.path)
            producer = producers[clip.path]
            if clip.end > producer.get_length():
                raise ValueError(f'Source length changed: {clip.path.name}')
            playlist.append(producer, clip.start, clip.end - 1)
        return playlist

    def export(self, clips, destination):
        if not clips:
            raise ValueError('The timeline is empty.')
        destination = Path(destination)
        if any(clip.path == destination.resolve() for clip in clips):
            raise ValueError('Export cannot replace a source clip.')
        settings = EXPORT_SETTINGS.get(destination.suffix.lower())
        if settings is None:
            raise ValueError('Choose an MP4 or WebM output.')

        with OutputFile(destination) as output:
            playlist = self.playlist(clips)
            self.render(playlist, output.path, settings)
            stats = video_stats(output.path)
            expected_codec = 'h264' if settings['f'] == 'mp4' else 'vp9'
            if stats.get('codec_name') != expected_codec:
                raise RuntimeError('MLT did not write the requested video codec.')
            duration = sum(clip.duration for clip in clips) / FPS
            if stats.get('nb_frames', 'N/A') != 'N/A':
                if int(stats['nb_frames']) != sum(clip.duration for clip in clips):
                    raise RuntimeError('MLT wrote an incomplete timeline.')
            elif stats.get('duration', 'N/A') != 'N/A':
                if abs(float(stats['duration']) - duration) > 1 / FPS:
                    raise RuntimeError('MLT wrote an incomplete timeline.')
            output.publish()

    def render(self, playlist, path, settings):
        consumer = self.mlt.Consumer(self.profile, 'avformat', str(path))
        if not consumer.is_valid():
            raise RuntimeError('MLT avformat consumer is unavailable.')
        for name, value in (settings | {
            'real_time': -1, 'buffer': 4, 'threads': 2, 'terminate_on_pause': 1,
            'pix_fmt': 'yuv420p', 'ar': 48000, 'ac': 2, 'ab': '128k',
        }).items():
            consumer.set(name, value)
        playlist.set('eof', 'pause')
        if consumer.connect(playlist) != 0 or consumer.start() != 0:
            raise RuntimeError('MLT could not start the export.')
        try:
            while not consumer.is_stopped():
                time.sleep(0.05)
        finally:
            consumer.stop()
