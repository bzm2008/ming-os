import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from core import Cancelled, VerificationError, expected_from_file, expected_from_text, verify

D = hashlib.sha256(b"hello").hexdigest()
X = "0" * 64

class VerificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name, "铭 OS.iso")
        self.path.write_bytes(b"hello")

    def test_pasted_upper_case(self):
        self.assertEqual(expected_from_text("  " + D.upper() + "\n", self.path.name), D)

    def test_manifest_formats_utf8(self):
        m = self.path.with_suffix(".sha256")
        for text in (f"{X}  other.iso\n{D} *releases/{self.path.name}\n",
                     f"SHA256 ({self.path.name}) = {D}\n"):
            m.write_text(text, encoding="utf-8-sig")
            self.assertEqual(expected_from_file(m, self.path.name), D)

    def test_absent_or_ambiguous_names(self):
        for text in (f"{D} *else.iso", f"{D} *one/{self.path.name}\n{X} *two/{self.path.name}"):
            with self.assertRaises(VerificationError):
                expected_from_text(text, self.path.name)

    def test_binary_invalid_large(self):
        manifest = self.path.with_suffix(".sha256")
        for data in (b"\xff\x00", b"not a hash", b"a" * 1048577):
            manifest.write_bytes(data)
            with self.assertRaises(VerificationError):
                expected_from_file(manifest, self.path.name)

    def test_multichunk_and_mismatch(self):
        data = b"Ming OS." * 1000000
        self.path.write_bytes(data)
        progress = []
        result = verify(self.path, hashlib.sha256(data).hexdigest(), lambda *a: progress.append(a))
        self.assertTrue(result.matches)
        self.assertEqual(progress[-1], (len(data), len(data)))
        self.assertGreater(len(progress), 3)
        self.assertFalse(verify(self.path, X).matches)

    def test_cancel_after_chunk(self):
        seen = []
        with self.assertRaises(Cancelled):
            verify(self.path, D, lambda done, total: seen.append(done), lambda: 5 in seen)

    def test_changed_file_not_accepted(self):
        replacement = self.path.with_suffix(".new")
        replacement.write_bytes(b"hello")
        def progress(done, _):
            if done:
                replacement.replace(self.path)
        with self.assertRaises(VerificationError):
            verify(self.path, D, progress)

    def test_fifo_and_missing_file(self):
        fifo = self.path.with_suffix(".fifo")
        os.mkfifo(fifo)
        with self.assertRaises(VerificationError):
            verify(fifo, D)
        with self.assertRaises(FileNotFoundError):
            verify(self.path.with_suffix(".absent"), D)

    def test_empty_file(self):
        self.path.write_bytes(b"")
        self.assertTrue(verify(self.path, hashlib.sha256(b"").hexdigest()).matches)
