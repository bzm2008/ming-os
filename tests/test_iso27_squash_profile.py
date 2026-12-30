"""Keep compressed media small without changing the boot/runtime format."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1] / "tools" / "iso27"
CHECK = TOOLS / "squash-profile.py"


def image(*, level=None, compressor=6, block_size=131072, block_log=17,
          major=4, minor=0, used=4096, option_length=4):
    flags = 0x400 if level is not None else 0
    options = b"" if level is None else struct.pack("<HI", 0x8000 | option_length, level)
    header = struct.pack(
        "<5I6H8Q", 0x73717368, 1, 0, block_size, 0, compressor, block_log,
        flags, 1, major, minor, 0, used, 0, 0, 0, 0, 0, 0,
    )
    return (header + options).ljust(4096, b"\0")


class SquashProfileTest(unittest.TestCase):
    def check(self, data):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "filesystem.squashfs"
            path.write_bytes(data)
            return subprocess.run(
                [sys.executable, "-IB", str(CHECK), str(path)],
                check=False, capture_output=True, text=True,
            )

    def test_real_builder_pins_the_existing_block_size_and_new_level(self):
        source = (TOOLS / "build").read_text()
        command = next(line for line in source.splitlines() if line.startswith("mksquashfs "))
        self.assertIn("-comp zstd -b 131072 -Xcompression-level 15", command)
        self.assertIn("-e var/cache/apt/archives var/log/installer", command)
        gate = "python3 -IB tools/iso27/squash-profile.py /disc/live/filesystem.squashfs"
        self.assertIn(gate, source)
        self.assertLess(source.index(gate), source.index("bash tools/iso27/package-check"))
        self.assertIn('cmp "/disc/live/$component" "/tmp/read-$component"', source)

    def test_default_zstd_15_wire_format_and_explicit_option(self):
        for payload in (image(), image(level=15)):
            with self.subTest(explicit=payload != image()):
                result = self.check(payload)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("zstd level 15", result.stdout)

    def test_rejects_previous_level_or_changed_block_size(self):
        for payload in (image(level=8), image(block_size=262144, block_log=18)):
            with self.subTest(payload=payload[:32]):
                result = self.check(payload)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("squash-profile:", result.stderr)

    def test_rejects_malformed_or_unsupported_image(self):
        for payload in (image(compressor=1), image(major=3), image(minor=1),
                        image(block_log=18), image(used=8192),
                        image(level=15, option_length=8), image()[:80]):
            with self.subTest(payload=payload[:32]):
                result = self.check(payload)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("squash-profile:", result.stderr)


if __name__ == "__main__":
    unittest.main()
