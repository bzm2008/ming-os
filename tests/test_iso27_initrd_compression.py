"""The target and Live medium must not silently fall back to gzip."""
import gzip
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1] / "tools" / "iso27"
CHECK = TOOLS / "initrd-check.py"
ZSTD = bytes.fromhex("28b52ffd2000010000")  # a valid empty zstd frame


def aligned(data, length=4):
    return data + b"\0" * (-len(data) % length)


def newc(name, data=b""):
    path = name.encode("ascii") + b"\0"
    fields = [1, 0o100644, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(path), 0]
    return aligned(b"070701" + b"".join(f"{field:08x}".encode("ascii") for field in fields) + path) + aligned(data)


class InitrdCompressionTest(unittest.TestCase):
    def run_check(self, archive, *, expected=None, kernel_support=True):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            boot = root / "boot"
            boot.mkdir()
            path = boot / "initrd.img-6.12-test"
            path.write_bytes(archive)
            (root / "initrd.img").symlink_to(Path("boot") / path.name)
            (boot / "config-6.12-test").write_text(
                "CONFIG_RD_ZSTD=y\n" if kernel_support else "# CONFIG_RD_ZSTD is not set\n",
                encoding="ascii",
            )
            live = root / "live-initrd.img"
            live.write_bytes(archive if expected is None else expected)
            return subprocess.run(
                [sys.executable, "-IB", str(CHECK), str(root), str(live)],
                capture_output=True, text=True, check=False,
            )

    def test_target_packages_supply_genuine_compressor(self):
        self.assertIn("zstd", (TOOLS / "packages").read_text().split())

    def test_recognizes_zstd_after_both_uncompressed_archives(self):
        first = aligned(newc("kernel/x86/microcode/GenuineIntel.bin", b"1111") + newc("TRAILER!!!"), 512)
        second = aligned(newc("usr/lib/modules/kernel.ko.xz", b"22222") + newc("TRAILER!!!"), 512)
        result = self.run_check(first + second + ZSTD)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_gzip_even_when_a_cpio_file_contains_zstd_magic(self):
        early = newc("test.bin", ZSTD) + newc("TRAILER!!!")
        result = self.run_check(early + gzip.compress(newc("TRAILER!!!")))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not zstd", result.stderr)

    def test_rejects_truncated_archive(self):
        result = self.run_check(newc("test.bin", b"sample")[:-1])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("truncated", result.stderr)

    def test_rejects_wrong_live_copy_and_kernel_without_zstd(self):
        for kwargs, diagnostic in [({"expected": ZSTD + b"!"}, "differ"),
                                   ({"kernel_support": False}, "CONFIG_RD_ZSTD")]:
            with self.subTest(kwargs=kwargs):
                result = self.run_check(ZSTD, **kwargs)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)


if __name__ == "__main__":
    unittest.main()
