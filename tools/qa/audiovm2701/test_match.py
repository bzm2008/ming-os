"""Local matcher calibration using only the project's original source assets in memory."""
from pathlib import Path
import hashlib
import json
import sys
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from match import RATE, MATCH_THRESHOLD, locate, pcm, within_observation


def main():
    root = Path(sys.argv[1])
    if len(sys.argv) == 3:
        verified = json.loads(Path(sys.argv[2]).read_bytes())['verified_installed']
        for name in ('login', 'notify', 'warning', 'volume', 'test'):
            asset = name + '.wav'
            assert hashlib.sha256((root / asset).read_bytes()).hexdigest() == verified['usr/share/sounds/ming/' + asset]
    ref = pcm(root / 'login.wav', 1, 6)
    stereo = np.repeat(ref, 2, axis=1)
    pause = np.zeros((RATE//4, 2), dtype=np.int16)
    fixtures = [('silence', np.zeros_like(stereo), 0),
                ('one', np.vstack((pause, stereo, pause)), 1),
                ('two', np.vstack((pause, stereo, pause, stereo, pause)), 2),
                ('attenuated', np.vstack((pause, (stereo*0.2).astype(np.int16), pause)), 1)]
    # This only tests the matcher numerically; no test file is rendered or
    # played. Preserve all original source bytes, and test each other real
    # cue as a negative example (the similar test.wav matters especially).
    for path in sorted(root.glob('*.wav')):
        if path.name != 'login.wav':
            candidate = pcm(path, 1, 6)
            fixtures.append((path.name, np.vstack((pause, np.repeat(candidate, 2, axis=1), pause)), 0))
    for label, samples, expected in fixtures:
        peaks, result = locate(ref, samples)
        assert len(peaks) == expected and not result['overflow'], (label, result, peaks)
        if expected:
            assert all(peak['correlation'] >= MATCH_THRESHOLD for peak in peaks)
        if expected == 1:
            first = peaks[0]
            tolerance = int(RATE * .15)
            assert within_observation(peaks, 0, len(samples), tolerance)
            assert not within_observation(peaks, first['start_frame'] + tolerance + 1, len(samples), tolerance)
            assert not within_observation(peaks, 0, first['end_frame'] - tolerance - 1, tolerance)
        else:
            assert not within_observation(peaks, 0, len(samples), int(RATE * .15))
        print(label, len(peaks), result['best_match'])


if __name__ == '__main__':
    main()
