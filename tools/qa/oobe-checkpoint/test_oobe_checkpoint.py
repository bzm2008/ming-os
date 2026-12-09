import runpy
from pathlib import Path
import unittest

classify = runpy.run_path(str(Path(__file__).with_name("classify-oobe-checkpoint.py")))["classify"]


class TestSanitization(unittest.TestCase):
    def test_ignores_raw_detail_and_unknown_lines(self):
        data = b'{"event":"form_accepted","detail":"DO_NOT_REPORT"}\n'
        data += b'{"event":"unknown","detail":"DO_NOT_REPORT"}\n'
        data += b'{"event":["form_accepted"]}\n{ malformed\n'
        self.assertEqual(classify(data), {"form_accepted": 1})

    def test_absent(self):
        self.assertEqual(classify(b""), {})

    def test_both_known_boundaries(self):
        self.assertEqual(classify('{"event":"form_accepted"}\n{"event":"bootstrap_returned_zero"}'),
                         {"form_accepted": 1, "bootstrap_returned_zero": 1})

if __name__ == "__main__":
    unittest.main()
