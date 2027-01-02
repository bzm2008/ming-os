"""Production cue envelope and release readback coverage."""
import array
import ast
import math
from pathlib import Path
import sys
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]


class CueAssets(unittest.TestCase):
    def test_assets(self):
        durations = {'login': 1930, 'notify': 390, 'warning': 560, 'volume': 150, 'test': 860,
                     'screenshot': 185, 'storage-ready': 345, 'storage-ejected': 295,
                     'task-complete': 460}
        folder = ROOT / 'assets/sounds27'
        self.assertEqual({f.stem for f in folder.glob('*.wav')}, set(durations))
        assignments = ast.parse((ROOT/'tools/iso27/beta_profile.py').read_text()).body
        match, = [ast.literal_eval(stmt.value) for stmt in assignments if isinstance(stmt, ast.Assign)
                  and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == 'MUST_MATCH']
        total = 0
        for cue, duration in durations.items():
            with self.subTest(cue=cue):
                path = folder/(cue+'.wav')
                self.assertEqual(match['usr/share/sounds/ming/'+path.name], str(path.relative_to(ROOT)))
                self.assertFalse(path.is_symlink())
                total += path.stat().st_size
                with wave.open(str(path)) as f:
                    self.assertEqual(f.getparams()[:5], (1, 2, 32000, duration*32, 'NONE'))
                    samples = array.array('h', f.readframes(f.getnframes()))
                if sys.byteorder == 'big':
                    samples.byteswap()
                self.assertEqual(len(samples), duration*32)
                self.assertTrue(0.01 < math.sqrt(sum(s*s for s in samples)/len(samples))/32768 < 0.1)
                self.assertTrue(0.05 < max(map(abs,samples))/32768 < 0.35)
                self.assertLess(max(abs(samples[0]),abs(samples[-1])), 64)
        self.assertLess(total, 333000)
