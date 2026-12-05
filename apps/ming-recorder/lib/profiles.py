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
    drop_only: bool = False

    @property
    def preview_size(self):
        return self.preview_width, self.preview_height


PROFILES = (
    RecordingProfile('standard', '标准（最高 1080p / 30 帧）', 30, 1920, 1080, 10, 480, 270),
    RecordingProfile('light', '省资源（最高 720p / 15 帧）', 15, 1280, 720, 3, 320, 180, True),
)


def get_profile(key):
    for profile in PROFILES:
        if key == profile.key:
            return profile
    raise ValueError('Unsupported recording quality preset.')


def capture_pipeline(source, audio, fd, quality='standard'):
    profile = get_profile(quality)
    rate = f'{profile.fps}/1'
    preview = f'videorate drop-only=true ! video/x-raw,framerate={profile.preview_fps}/1 ! '
    if profile.drop_only:
        # Keep slower streams legal; a fixed output rate and drop-only can
        # fail negotiation when the portal offers fewer frames than the cap.
        rate = f'(fraction)[0/1,{rate}]'
        preview = 'identity name=preview_gate ! '
        # Request a lower X11 acquisition rate, not just lower output caps.
        # Portal frames retain the format negotiated with the compositor.
        if source.startswith('ximagesrc '):
            source += f'video/x-raw,framerate={profile.fps}/1 ! '
        # Decimate before conversion/scaling; never invent missing frames.
        video = (f'videorate drop-only=true max-rate={profile.fps} ! '
                 f'video/x-raw,framerate={rate} ! videoconvertscale ! ')
    else:
        video = 'videoconvertscale ! videorate ! '
    return (
        source + video +
        f'video/x-raw,format=I420,framerate={rate},'
        f'width=(int)[2,{profile.max_width}],height=(int)[2,{profile.max_height}] ! '
        'tee name=capture '
        'capture. ! queue max-size-time=250000000 max-size-bytes=8388608 '
        'max-size-buffers=3 leaky=downstream ! mux. '
        'capture. ! queue leaky=downstream max-size-buffers=1 max-size-bytes=4194304 '
        'max-size-time=150000000 ! ' + preview +
        f'videoconvertscale ! video/x-raw,format=RGBA,width={profile.preview_width},height={profile.preview_height} '
        '! appsink name=preview_sink max-buffers=1 drop=true sync=false wait-on-eos=false '
        + audio + 'matroskamux name=mux streamable=true ! fdsink fd=' + str(fd) + ' sync=false'
    )


def preview_timestamp_allowed(previous, current, fps):
    """Throttle a preview branch only; tolerate discontinuities after resume."""
    return previous is None or current < previous or (current - previous) * fps >= 1_000_000_000
