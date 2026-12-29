from contextlib import ExitStack
import json
import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from .encoder import OutputFile, storage_lease, video_stats, x264_tuning

FPS = 30
PROFILE = 'atsc_720p_30'
PROJECT_SUFFIX = '.mingrec'
MAX_PROJECT_BYTES = 512 * 1024
MAX_CLIPS = 256
MAX_HISTORY = 32
MAX_FRAMES = 24 * 60 * 60 * FPS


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
        self._undo = []
        self._redo = []

    def _apply(self, clips):
        if clips == self.clips:
            return
        if len(clips) > MAX_CLIPS:
            raise ValueError(f'时间线最多容纳 {MAX_CLIPS} 个片段。')
        self._undo.append(tuple(self.clips))
        del self._undo[:-MAX_HISTORY]
        self._redo.clear()
        self.clips[:] = clips

    def append(self, clip):
        self._apply([*self.clips, clip])

    def trim(self, index, start, end):
        clips = list(self.clips)
        clips[index] = replace(clips[index], start=start, end=end)
        self._apply(clips)

    def split(self, index, frame):
        if not 0 <= index < len(self.clips):
            raise IndexError('片段索引超出范围。')
        clips = list(self.clips)
        clip = clips[index]
        if not clip.start < frame < clip.end:
            raise ValueError('拆分点必须位于所选片段内。')
        clips[index:index + 1] = [replace(clip, end=frame), replace(clip, start=frame)]
        self._apply(clips)

    def remove(self, index):
        clips = list(self.clips)
        del clips[index]
        self._apply(clips)

    def move(self, index, target):
        if not 0 <= index < len(self.clips) or not 0 <= target < len(self.clips):
            raise IndexError('片段索引超出范围。')
        clips = list(self.clips)
        clips.insert(target, clips.pop(index))
        self._apply(clips)

    @property
    def duration(self):
        return sum(clip.duration for clip in self.clips)

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def undo(self):
        if not self._undo:
            return False
        self._redo.append(tuple(self.clips))
        self.clips[:] = self._undo.pop()
        return True

    def redo(self):
        if not self._redo:
            return False
        self._undo.append(tuple(self.clips))
        self.clips[:] = self._redo.pop()
        return True

    def save_project(self, destination):
        if len(self.clips) > MAX_CLIPS:
            raise ValueError(f'时间线最多容纳 {MAX_CLIPS} 个片段。')
        path = Path(destination)
        if path.suffix.lower() != PROJECT_SUFFIX:
            raise ValueError(f'项目文件需要使用 {PROJECT_SUFFIX} 扩展名。')
        source = []
        for clip in self.clips:
            actual = clip.path.resolve(strict=True)
            if not actual.is_file() or clip.length > MAX_FRAMES:
                raise ValueError('片段必须引用有效的本地视频，且源文件不能超过 24 小时。')
            source.append({'path': str(actual), 'length': clip.length,
                           'start': clip.start, 'end': clip.end})
        raw = (json.dumps({'version': 1, 'fps': FPS, 'clips': source},
                          ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        if len(raw) > MAX_PROJECT_BYTES:
            raise ValueError('项目文件超出大小限制。')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.mingrec-',
                                             delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            # Atomic publication, with no chance to replace an existing project.
            os.link(temporary, path)
        except FileExistsError as error:
            raise FileExistsError('已有同名项目，请选一个新文件名。') from error
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return path

    @classmethod
    def load_project(cls, source):
        path = Path(source)
        if path.suffix.lower() != PROJECT_SUFFIX:
            raise ValueError(f'只支持 {PROJECT_SUFFIX} 项目文件。')
        # Reading a FIFO cannot block the UI. Only regular local project files are parsed.
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError('项目必须是普通本地文件。')
            raw = handle.read(MAX_PROJECT_BYTES + 1)
        if len(raw) > MAX_PROJECT_BYTES:
            raise ValueError('项目文件超出大小限制。')
        try:
            document = json.loads(raw)
        except (ValueError, RecursionError) as error:
            raise ValueError('项目格式无效。') from error
        if (not isinstance(document, dict) or set(document) != {'version', 'fps', 'clips'}
                or type(document['version']) is not int or document['version'] != 1
                or type(document['fps']) is not int or document['fps'] != FPS
                or not isinstance(document['clips'], list) or len(document['clips']) > MAX_CLIPS):
            raise ValueError('项目版本、帧率或片段列表不受支持。')
        result = cls()
        for record in document['clips']:
            if (not isinstance(record, dict) or set(record) != {'path', 'length', 'start', 'end'}
                    or not isinstance(record['path'], str) or '\0' in record['path']
                    or any(type(record[k]) is not int for k in ('length', 'start', 'end'))
                    or not 0 < record['length'] <= MAX_FRAMES):
                raise ValueError('项目的片段格式不正确。')
            actual = Path(record['path'])
            if not actual.is_absolute():
                raise ValueError('片段必须引用本地绝对路径。')
            if not actual.is_file():
                raise FileNotFoundError(f'找不到片段：{actual.name}。请恢复原文件位置。')
            result.clips.append(Clip(actual.resolve(strict=True), record['length'],
                                     record['start'], record['end']))
        return result


EXPORT_SETTINGS = {
    '.mp4': ('h264', ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
                      '-bf', '0', '-g', '60'], ['-c:a', 'aac', '-movflags', '+faststart']),
    '.webm': ('vp9', ['-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '4',
                      '-b:v', '2500k', '-lag-in-frames', '0', '-g', '60'], ['-c:a', 'libopus']),
}
VIDEO_FILTER = ('scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,'
                'pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1')


def run_media(command, timeout, pass_fds=()):
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True,
                                timeout=timeout, pass_fds=pass_fds)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError('媒体处理超时，未发布不完整的文件。') from error
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[-1200:] or '媒体处理未完成。')
    return result.stdout


def has_audio(path):
    streams = run_media(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file',
                         '-select_streams', 'a:0', '-show_entries', 'stream=index',
                         '-of', 'csv=p=0', '-i', str(path)], timeout=15)
    return bool(streams.strip())


def encode_segment(source, clip, target, video, audio, scratch=None):
    # Leave a bounded decode lead-in. With a 15 Hz source an odd frame
    # on the 30 Hz timeline can lie halfway between two input timestamps.
    # Seeking directly there discards the frame still on screen, which
    # previously made FFmpeg deliver one fewer frame for that segment.
    seek_seconds = max(0, clip.start // FPS - 1)
    trim_frames = clip.start - seek_seconds * FPS
    video_filter = (f'fps={FPS}:start_time=0,trim=start_frame={trim_frames},'
                    f'setpts=PTS-STARTPTS,{VIDEO_FILTER}')
    audio_filter = (f'atrim=start={trim_frames / FPS:.9f},'
                    f'asetpts=PTS-{trim_frames}/({FPS}*TB),apad') if audio else 'apad'
    duration = f'{clip.duration / FPS:.6f}'
    args = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
            '-filter_threads', '2', '-threads', '2', '-ss', str(seek_seconds),
            '-protocol_whitelist', 'file', '-i', str(source)]
    if not audio:
        args += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
    args += ['-map', '0:v:0', '-map', '0:a:0' if audio else '1:a:0',
             '-t', duration, '-frames:v', str(clip.duration), '-vf', video_filter,
             '-pix_fmt', 'yuv420p', '-threads:v', '2', *video,
             *(x264_tuning() if 'libx264' in video else ()),
             '-af', audio_filter, '-ac', '2', '-ar', '48000', '-c:a', 'pcm_s16le', str(target)]
    fds = ()
    if scratch:
        scratch.verify(Path.home(), 16 << 20)
        fs = os.fstatvfs(scratch.directory)
        available = fs.f_bavail * (fs.f_frsize or fs.f_bsize)
        reserve = max(512 << 20, scratch.target.root.total // 10)
        if available - reserve < 16 << 20:
            raise ValueError('剪辑缓存空间不足，请释放空间后重试。')
        # Bound the intermediate file. A truncated stream cannot pass the
        # existing output frame-count check, so it will never be published.
        args[-1:-1] = ['-fs', str(available - reserve - (1 << 20))]
        fds = (scratch.directory,)
    run_media(args, timeout=max(120, int(clip.duration / FPS * 10) + 60), pass_fds=fds)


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
        expected_codec, video, audio = settings
        # MLT defines the timeline's source frames. A bounded FFmpeg worker
        # encodes one clip at a time: Debian MLT 7.30's direct AAC path can
        # emit invalid audio and leave an audio-only MP4. Moving native work
        # out of the UI process also contains encoder failures.
        with OutputFile(destination, overwrite=False) as output, ExitStack() as stack:
            scratch = storage_lease(stack, 'scratch')
            stage = Path(stack.enter_context(tempfile.TemporaryDirectory(
                dir=scratch.pinned if scratch else destination.parent, prefix='.ming-edit-')))
            records = ['ffconcat version 1.0']
            inspected = {}
            for index, clip in enumerate(clips):
                source = clip.path.resolve(strict=True)
                if not source.is_file():
                    raise ValueError(f'Invalid local source: {source.name}')
                if source not in inspected:
                    inspected[source] = (self.producer(source).get_length(), has_audio(source))
                length, present = inspected[source]
                if clip.end > length:
                    raise ValueError(f'Source length changed: {source.name}')
                relative = f'clip-{index:04d}.mkv'
                encode_segment(source, clip, stage / relative, video, present, scratch)
                records.extend((f'file {relative}', f'duration {clip.duration / FPS:.9f}'))
            manifest = stage / 'clips.ffconcat'
            if scratch:
                scratch.verify(Path.home(), 1 << 20)
            manifest.write_text('\n'.join(records) + '\n', encoding='ascii')
            frames = sum(clip.duration for clip in clips)
            run_media(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
                       '-f', 'concat', '-safe', '1', '-protocol_whitelist', 'file', '-i', str(manifest),
                       '-map', '0:v:0', '-map', '0:a:0', '-c:v', 'copy', *audio,
                       '-b:a', '128k', str(output.path)],
                      timeout=max(120, int(frames / FPS) + 60),
                      pass_fds=(scratch.directory,) if scratch else ())
            stats = video_stats(output.path)
            if stats.get('codec_name') != expected_codec:
                raise RuntimeError('未生成指定的视频编码。')
            count = run_media(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                               '-count_packets', '-show_entries', 'stream=nb_read_packets',
                               '-of', 'csv=p=0', '-i', str(output.path)], timeout=max(30, int(frames / FPS)))
            if count.strip() != str(frames):
                raise RuntimeError('导出视频的帧数与时间线不一致。')
            output.publish()
