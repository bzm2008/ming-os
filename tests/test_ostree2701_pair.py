"""These contracts never contact GitHub, a release endpoint, or a disk."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/ostree2701/pair"
spec = importlib.util.spec_from_file_location("tree_pair_pins", QA / "pins.py")
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)
NEW = ("52912345678", "b" * 40, "c" * 64, "1870000000")


class PairContracts(unittest.TestCase):
    def test_unsigned_input_never_changes_old_release(self):
        pair = pins.request(" ".join(NEW) + "\n")
        self.assertEqual(pair["old"], pins.BASE)
        self.assertEqual(pair["new"], NEW[:3] + (int(NEW[-1]),))
        self.assertEqual(pins.VERSIONS, {"old": "27.0.0", "new": "27.0.1"})

    def test_reject_conflicting_or_unbounded_inputs(self):
        old = [str(field) for field in pins.BASE]
        for value in (" ".join(old), " ".join(NEW) + "\nother", " ".join(NEW[:3]) + " 9999999999",
                      " ".join(NEW[:2] + (old[2], NEW[3])), " ".join((old[0],) + NEW[1:]),
                      " ".join((NEW[0], old[1]) + NEW[2:]), " ".join(NEW) + "; echo test"):
            with self.assertRaises(ValueError):
                pins.request(value)


if __name__ == "__main__":
    unittest.main()
