"""Capture quality presets. Raw output and preview caps are intentionally separate."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RecordingProfile:
    key: str
    label: str
    fps: int
    max_width: int
    max_height: int
    preview_fps: int
    preview_width: int
    preview_height: int

    @property
    def preview_size(self):
        return self.preview_width, self.preview_height


PROFILES = (
    RecordingProfile('standard', '标准（最高 1080p / 30 帧）', 30, 1920, 1080, 10, 480, 270),
    RecordingProfile('light', '省资源（最高 720p / 15 帧）', 15, 1280, 720, 3, 320, 180),
)


def get_profile(key):
    for profile in PROFILES:
        if key == profile.key:
            return profile
    raise ValueError('Unsupported recording quality preset.')


def audio_pipeline(source):
    # Keep a bounded half-second of input for short encoder hiccups. Eight
    # buffers alone can mean just 80 ms for a 10 ms PulseAudio quantum.
    # Measure before the queue so a static screen holding up the muxer
    # doesn't look like a disconnected audio device.
    return (source +
            'identity name=audio_progress silent=true signal-handoffs=false ! '
            'queue max-size-time=500000000 max-size-buffers=64 max-size-bytes=524288 leaky=downstream ! '
            'audioconvert ! audioresample ! audio/x-raw,format=S16LE,rate=48000,channels=2 ! mux. ')


def capture_pipeline(source, audio, fd, quality='standard'):
    profile = get_profile(quality)
    # A fixed output frequency would reject a slower source in drop-only mode.
    # Both profiles decimate before conversion without manufacturing frames.
    rate = f'(fraction)[0/1,{profile.fps}/1]'
    if profile.key == 'light' and source.startswith('ximagesrc '):
        # Preserve the light preset's lower request to the X11 source.
        # Portal-backed capture retains its compositor-negotiated source rate.
        source += f'video/x-raw,framerate={profile.fps}/1 ! '
    video = (f'videorate drop-only=true max-rate={profile.fps} ! '
             f'video/x-raw,framerate={rate} ! videoconvertscale ! ')
    return (
        source + video +
        f'video/x-raw,format=I420,framerate={rate},'
        f'width=(int)[2,{profile.max_width}],height=(int)[2,{profile.max_height}] ! '
        'tee name=capture '
        'capture. ! queue max-size-time=250000000 max-size-bytes=8388608 '
        'max-size-buffers=3 leaky=downstream ! mux. '
        'capture. ! queue leaky=downstream max-size-buffers=1 max-size-bytes=4194304 '
        'max-size-time=150000000 ! identity name=preview_gate ! '
        f'videoconvertscale ! video/x-raw,format=RGBA,width={profile.preview_width},height={profile.preview_height} '
        '! appsink name=preview_sink max-buffers=1 drop=true sync=false wait-on-eos=false '
        + audio + 'matroskamux name=mux streamable=true ! fdsink fd=' + str(fd) + ' sync=false'
    )


def preview_timestamp_allowed(previous, current, fps):
    """Throttle a preview branch only; tolerate discontinuities after resume."""
    return previous is None or current < previous or (current - previous) * fps >= 1_000_000_000
