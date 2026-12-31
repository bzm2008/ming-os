"""Bounded PCM waveform comparison for the installed VM login witness."""
import hashlib
from pathlib import Path
import struct
import wave

import numpy as np

RATE = 32000
FACTOR = 4
ANALYSIS_RATE = RATE // FACTOR
MATCH_THRESHOLD = 0.92
MAX_CAPTURE_SECONDS = 600
MAX_MATCHES = 64


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with Path(path).open('rb') as stream:
        hasher = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            hasher.update(chunk)
        return hasher.hexdigest()


def data_offset(path):
    """Locate the PCM data boundary from the final RIFF header, not a fixed offset."""
    with Path(path).open('rb') as f:
        require(f.read(4) == b'RIFF', 'invalid RIFF')
        f.read(4)
        require(f.read(4) == b'WAVE', 'invalid WAVE')
        for _ in range(32):
            header = f.read(8)
            require(len(header) == 8, 'missing PCM chunk')
            tag, length = struct.unpack('<4sI', header)
            if tag == b'data':
                return f.tell()
            require(f.tell() + length < 65536, 'oversized WAVE header')
            f.seek(length + length % 2, 1)
    raise ValueError('missing PCM data chunk')


def pcm(path, channels, max_seconds):
    require(Path(path).is_file() and not Path(path).is_symlink(), 'missing or linked audio file')
    require(Path(path).stat().st_size <= max_seconds * RATE * channels * 2 + 65536, 'oversized audio file')
    with wave.open(str(path), 'rb') as source:
        require((source.getframerate(), source.getnchannels(), source.getsampwidth(), source.getcomptype()) ==
                (RATE, channels, 2, 'NONE'), 'unexpected fixed PCM format')
        frames = source.getnframes()
        require(0 <= frames <= max_seconds * RATE, 'unexpected PCM length')
        raw = source.readframes(frames)
        require(len(raw) == frames * channels * 2, 'truncated PCM witness')
    return np.frombuffer(raw, dtype='<i2').reshape((-1, channels))


def mono_analysis(samples):
    """Average stereo and anti-alias with a simple fixed four-frame mean.

    QEMU/guest resampling may alter the high frequencies; the same operation
    on both waveforms preserves time-aligned low-frequency structure.
    """
    usable = len(samples) // FACTOR * FACTOR
    return samples[:usable].astype(np.float64).reshape((-1, FACTOR, samples.shape[1])).mean(axis=(1, 2))


def locate(reference, recorded):
    """Normalized sliding cross-correlation, followed by nonoverlap peak counting."""
    ref = mono_analysis(reference)
    signal = mono_analysis(recorded)
    if len(signal) < len(ref) or not len(ref):
        return [], dict(best_match=0.0, best_start_seconds=None, overflow=False)
    ref -= ref.mean()
    energy_ref = float(ref @ ref)
    require(energy_ref > 0.0, 'silent reference WAV')
    width = len(ref)
    # An FFT match over every PCM offset. Normalize by centered local energy,
    # and reject tiny numerical peaks (including all-silence segments).
    fft_len = 1 << (len(signal) + width - 1).bit_length()
    dot = np.fft.irfft(np.fft.rfft(signal, fft_len) * np.fft.rfft(ref[::-1], fft_len), fft_len)[width-1:len(signal)]
    sums = np.r_[0.0, np.cumsum(signal)]
    squares = np.r_[0.0, np.cumsum(signal * signal)]
    sums = sums[width:] - sums[:-width]
    local = squares[width:] - squares[:-width] - sums ** 2 / width
    local = np.maximum(local, 0.0)
    scores = np.zeros_like(local)
    audible = local >= width * 8 ** 2
    scores[audible] = dot[audible] / np.sqrt(energy_ref * local[audible])
    best = int(np.argmax(scores))
    summary = dict(best_match=round(float(scores[best]), 5), best_start_seconds=round(best / ANALYSIS_RATE, 5), overflow=False)
    work = scores.copy()
    peaks = []
    while True:
        index = int(np.argmax(work))
        match = float(work[index])
        if match < MATCH_THRESHOLD:
            break
        if len(peaks) >= MAX_MATCHES:
            summary['overflow'] = True
            break
        start = index * FACTOR
        end = min(len(recorded), start + len(reference))
        peak = int(np.max(np.abs(recorded[start:end].astype(np.int32))))
        if peak >= 30 and dot[index] > 0:
            peaks.append(dict(start_frame=start, end_frame=end, start_seconds=round(start / RATE, 5),
                              end_seconds=round(end / RATE, 5), correlation=round(match, 5),
                              gain=round(float(dot[index] / energy_ref), 5), pcm_peak=peak))
        # Suppress alternate alignments of a single cue, but a true second
        # complete cue separated by its duration still produces another peak.
        left = max(0, index - width * 3 // 4)
        right = min(len(work), index + width * 3 // 4 + 1)
        work[left:right] = -1.0
    peaks.sort(key=lambda x: x['start_frame'])
    return peaks, summary


def clip(path, recorded, start, end):
    start = max(0, min(len(recorded), int(start)))
    end = max(start, min(len(recorded), int(end)))
    with wave.open(str(path), 'wb') as target:
        target.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
        target.writeframes(recorded[start:end].tobytes())
    return dict(file=Path(path).name, start_frame=start, end_frame=end, sha256=digest(path))


def preserve_clips(recorded, matches, summary, output, phase, reference_frames):
    results = []
    if not len(recorded):
        return [clip(output / (phase + '-empty.wav'), recorded, 0, 0)]
    if matches:
        for index, peak in enumerate(matches[:5]):
            results.append(clip(output / ('%s-login-%d.wav' % (phase, index+1)), recorded,
                                peak['start_frame']-RATE//4, peak['end_frame']+RATE//2))
    else:
        # Even a silent/mismatching capture is a retained witness. Prefer the
        # best waveform location if one exists; otherwise keep its first 3 s.
        center = summary['best_start_seconds']
        start = max(0, int(center * RATE) - RATE//2) if center is not None else 0
        results.append(clip(output / (phase + '-no-match.wav'), recorded, start,
                            min(len(recorded), start+max(2*RATE, reference_frames+RATE))))
    return results


def within_observation(matches, before, after, tolerance):
    return (len(matches) == 1 and after >= before and
            matches[0]['start_frame'] + tolerance >= before and
            matches[0]['end_frame'] <= after + tolerance)


def analyze(reference_path, recording_path, before_bytes, after_bytes, output, phase):
    reference = pcm(reference_path, 1, 6)
    recorded = pcm(recording_path, 2, MAX_CAPTURE_SECONDS)
    require(0 < len(reference) <= 6 * RATE, 'empty reference')
    matches, summary = locate(reference, recorded)
    offset = data_offset(recording_path)
    require(0 <= before_bytes <= after_bytes <= Path(recording_path).stat().st_size, 'invalid capture checkpoints')
    boundary = lambda size: min(len(recorded), max(0, (size-offset)//4))
    before = boundary(before_bytes)
    after = boundary(after_bytes)
    # Allow 150 ms of buffered host WAV writes around each checkpoint, not
    # another complete cue or a match during shutdown.
    tolerance = int(RATE * 0.15)
    between = within_observation(matches, before, after, tolerance)
    clips = preserve_clips(recorded, matches, summary, output, phase, len(reference))
    return dict(passed=bool(between and not summary['overflow'] and after >= before and len(recorded)),
                before_pam_frames=before, before_shutdown_frames=after, pcm_frames=len(recorded),
                recording_bytes=Path(recording_path).stat().st_size, recording_sha256=digest(recording_path),
                reference_frames=len(reference), reference_sha256=digest(reference_path),
                match_count=len(matches), matching_cues=matches, checkpoint_tolerance_frames=tolerance,
                between_pam_and_shutdown=bool(between), threshold=MATCH_THRESHOLD, clips=clips,
                fixed_format=dict(rate=RATE, channels=2, sample_width=2), **summary)
