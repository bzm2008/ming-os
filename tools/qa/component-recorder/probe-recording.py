#!/usr/bin/env python3
"""Check a real X11 QA capture without confusing nominal FPS with decoded FPS."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import sys

def invoke(argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=120)

def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

def probe(path, *, min_seconds, max_seconds, audio, min_spread):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("capture is not a regular file")
    # Absolute operands prevent ffmpeg from treating a filename as a protocol or option.
    path = path.absolute()
    js = invoke(['ffprobe', '-v', 'error', '-count_frames', '-show_entries',
                 'stream=codec_type,codec_name,width,height,nb_read_frames,duration:format=duration',
                 '-of', 'json', str(path)])
    meta = json.loads(js.stdout)
    video = [s for s in meta['streams'] if s['codec_type'] == 'video']
    sound = [s for s in meta['streams'] if s['codec_type'] == 'audio']
    if len(video) != 1 or video[0]['codec_name'] != 'h264' or len(sound) != int(audio):
        raise ValueError('unexpected video codec or audio stream count')
    v = video[0]
    sec = float(v['duration'])
    frames = int(v['nb_read_frames'])
    if not (min_seconds <= sec <= max_seconds and frames >= 2 and v['width'] > 0 and v['height'] > 0):
        raise ValueError('decoded frames, dimensions or elapsed video out of bounds')
    # Decoding to framemd5 sees repeated pixels even when a container claims a high frame rate.
    hashes = invoke(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(path),
                     '-map', '0:v:0', '-fps_mode', 'passthrough', '-f', 'framemd5', '-']).stdout
    decoded = [ln.rsplit(',', 1)[-1].strip() for ln in hashes.splitlines() if not ln.startswith('#')]
    unique = len(set(decoded))
    if len(decoded) != frames or unique < min_spread:
        raise ValueError('the expected motion was not decoded')
    mean_db = None
    if audio:
        if sound[0]['codec_name'] != 'aac':
            raise ValueError('expected AAC audio')
        log = invoke(['ffmpeg', '-nostdin', '-hide_banner', '-xerror', '-i', str(path),
                      '-map', '0:a:0', '-af', 'volumedetect', '-f', 'null', '-']).stderr
        result = re.search(r'mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB\b', log)
        if not result or not -55 <= float(result[1]) <= -1:
            raise ValueError('expected non-silent, non-clipped synthetic audio')
        mean_db = float(result[1])
    return dict(sha256=sha(path), frames=frames, unique_frames=unique,
                seconds=sec, decoded_fps=round(frames/sec, 3),
                width=v['width'], height=v['height'], synthetic_audio_db=mean_db)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('path', type=Path)
    p.add_argument('--min-seconds', type=float, required=True)
    p.add_argument('--max-seconds', type=float, required=True)
    p.add_argument('--audio', action='store_true')
    p.add_argument('--min-distinct-frames', type=int, default=2)
    args = p.parse_args()
    if not 0 < args.min_seconds <= args.max_seconds <= 600 or args.min_distinct_frames < 2:
        p.error('recording interval or minimum distinct-frame count is invalid')
    try:
        result = probe(args.path, min_seconds=args.min_seconds, max_seconds=args.max_seconds,
                       audio=args.audio, min_spread=args.min_distinct_frames)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print(f"recorder evidence rejected: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0

if __name__ == '__main__':
    sys.exit(main())
