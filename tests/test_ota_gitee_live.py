"""Opt-in real three-repository Gitee ISO download acceptance tests.

Supply a local JSON index containing gitee_parts, filename, size and checksum::

    MING_OTA_GITEE_INDEX=/absolute/path/index.json python3 -B -m unittest \
        discover -s tests -p test_ota_gitee_live.py -v

Also set MING_OTA_GITEE_MIXED=1 to download the first two Gitee parts and
resume the ISO from GitHub. Each test downloads about 2 GiB into /tmp and
removes its temporary files. Both tests skip without MING_OTA_GITEE_INDEX.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlsplit

from assets import ming_ota_mirrors as mirrors


# Keep these pins identical to tests/test_ota_live_asset.py. The local index
# supplies part checksums, but cannot choose the accepted whole ISO checksum.
FILENAME = "ming-os-26.4.0-home-amd64-formal.iso"
EXPECTED_SIZE = 2063597568
EXPECTED_SHA256 = "13ba69a727f28563a812f824f503ce0815cbd205523e9f488d4536e2d5d47a6e"
RELEASE_URL = (
    "https://github.com/bzm2008/ming-os/releases/download/v26.4.0.1/"
    + FILENAME
)
CHUNK_SIZE = 1024 * 1024


@unittest.skipUnless(
    os.environ.get("MING_OTA_GITEE_INDEX"),
    "set MING_OTA_GITEE_INDEX to a local JSON index to download the real ISO",
)
class TestGiteeLiveISO(unittest.TestCase):
    def setUp(self):
        index = json.loads(Path(os.environ["MING_OTA_GITEE_INDEX"]).read_bytes())
        self.assertEqual(index["filename"], FILENAME)
        self.assertEqual(index["size"], EXPECTED_SIZE)
        self.assertEqual(index["checksum"].lower(), EXPECTED_SHA256)
        self.parts = index["gitee_parts"]
        mirrors.validate_parts(self.parts, index["filename"], index["size"], "gitee")
        self.assertEqual(sum(part["size"] for part in self.parts), EXPECTED_SIZE)
        self.assertSetEqual(
            {
                urlsplit(part["url"]).path.split("/releases/download/", 1)[0].lstrip("/")
                for part in self.parts
            },
            {
                "bai-sca/ming-os-updates",
                "bai-sca/ming-os-updates-2",
                "bai-sca/ming-os-updates-3",
            },
        )

        repository = Path(__file__).resolve().parents[1]
        temp_root = Path("/tmp").resolve()
        self.assertFalse(temp_root == repository or repository in temp_root.parents)
        self.assertGreater(
            shutil.disk_usage(temp_root).free,
            EXPECTED_SIZE + 64 * CHUNK_SIZE,
            "live ISO test needs about 2 GiB of temporary disk space",
        )
        folder = tempfile.TemporaryDirectory(prefix="ming-ota-gitee-live-", dir=temp_root)
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / FILENAME

    def assert_iso(self):
        self.assertEqual(self.target.stat().st_size, EXPECTED_SIZE)
        digest = hashlib.sha256()
        with self.target.open("rb") as image:
            for block in iter(lambda: image.read(CHUNK_SIZE), b""):
                digest.update(block)
        self.assertEqual(digest.hexdigest(), EXPECTED_SHA256)

    def test_three_repositories_full_iso(self):
        # wraps observes real downloads, including which repositories are used.
        with mock.patch.object(mirrors, "open_asset", wraps=mirrors.open_asset) as opened:
            mirrors.download_parts(self.parts, self.target)
        self.assertEqual(
            opened.call_args_list,
            [mock.call(part["url"], 0, part["size"]) for part in self.parts],
        )
        self.assert_iso()

    @unittest.skipUnless(
        os.environ.get("MING_OTA_GITEE_MIXED") == "1",
        "set MING_OTA_GITEE_MIXED=1 to test Gitee-to-GitHub resume",
    )
    def test_first_two_parts_then_github_resume(self):
        prefix = self.parts[:2]
        self.assertEqual(len(prefix), 2)
        prefix_size = sum(part["size"] for part in prefix)
        self.assertLess(prefix_size, EXPECTED_SIZE)
        github_parts = [
            dict(url=RELEASE_URL, size=EXPECTED_SIZE, sha256=EXPECTED_SHA256)
        ]
        mirrors.validate_parts(github_parts, FILENAME, EXPECTED_SIZE)
        with mock.patch.object(mirrors, "open_asset", wraps=mirrors.open_asset) as opened:
            mirrors.download_parts(prefix, self.target)
            self.assertEqual(self.target.stat().st_size, prefix_size)
            mirrors.download_parts(github_parts, self.target)
        self.assertEqual(
            opened.call_args_list,
            [mock.call(part["url"], 0, part["size"]) for part in prefix]
            + [mock.call(RELEASE_URL, prefix_size, EXPECTED_SIZE)],
        )
        self.assert_iso()


if __name__ == "__main__":
    unittest.main()
