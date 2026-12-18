"""Opt-in anonymous download of the published Ming OS system ISO.

Linux GitHub Actions (no token or third-party Python packages required)::

    MING_OTA_LIVE_ASSET=1 python3 -B -m unittest -v tests.test_ota_live_asset

This downloads about 2 GiB into /tmp, removes its own temporary files, and
never mounts, boots, executes, or publishes the ISO. The sidecar is a checksum,
not evidence of an OTA signature. No repository files contain downloaded data.
"""

import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

from assets.ming_ota_mirrors import download_parts


FILENAME = "ming-os-26.4.0-home-amd64-formal.iso"
RELEASE_URL = (
    "https://github.com/bzm2008/ming-os/releases/download/v26.4.0.1/"
    + FILENAME
)
# Read anonymously from RELEASE_URL + '.sha256', 2026-12-18. Pin the full
# original sidecar value; do not trust a newly fetched checksum as the oracle.
EXPECTED_SHA256 = "13ba69a727f28563a812f824f503ce0815cbd205523e9f488d4536e2d5d47a6e"
EXPECTED_SIZE = 2063597568
PREFIX_SIZE = 4096
CHUNK_SIZE = 1024 * 1024
SOCKET_TIMEOUT = 60


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _anonymous_opener():
    # No cookies, netrc, token, or environment proxy credentials. Redirects are
    # disabled for both GitHub and the subsequent asset request.
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect()
    )


def _open(opener, url, **headers):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Ming-OS-live-asset-test",
            "Accept-Encoding": "identity",
            **headers,
        },
    )
    try:
        return opener.open(request, timeout=SOCKET_TIMEOUT)
    except urllib.error.HTTPError as error:
        # Return the status for explicit assertions, without following Location.
        return error
    except urllib.error.URLError:
        # Do not print the CDN's signed query string in test failure output.
        raise AssertionError("anonymous HTTPS request failed") from None


def _release_location(opener, url):
    with _open(opener, url) as response:
        if response.status != 302:
            raise AssertionError(f"GitHub must return anonymous 302, got {response.status}")
        locations = response.headers.get_all("Location", [])
    if len(locations) != 1:
        raise AssertionError("GitHub must return exactly one Location")
    location = locations[0]
    parsed = urllib.parse.urlsplit(location)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "release-assets.githubusercontent.com"
        or not parsed.path.startswith("/github-production-release-asset/1247300741/")
        or parsed.fragment
        or any(ord(char) <= 32 or ord(char) == 127 for char in location)
    ):
        raise AssertionError("GitHub redirected outside the pinned HTTPS asset origin")
    return location


def _assert_range(response, start, end):
    if response.status != 206:
        raise AssertionError(f"asset must return 206 for Range, got {response.status}")
    if response.headers.get("Content-Range") != f"bytes {start}-{end}/{EXPECTED_SIZE}":
        raise AssertionError("asset Content-Range differs from the pinned ISO range")
    if response.headers.get("Content-Length") != str(end - start + 1):
        raise AssertionError("asset Content-Length differs from the requested range")
    if response.headers.get("Content-Encoding", "identity") != "identity":
        raise AssertionError("asset unexpectedly encoded the ISO bytes")


@unittest.skipUnless(
    os.environ.get("MING_OTA_LIVE_ASSET") == "1",
    "set MING_OTA_LIVE_ASSET=1 to download the real 2 GiB system ISO",
)
class TestLiveSystemISO(unittest.TestCase):
    def test_anonymous_release_range_resume_and_sha256(self):
        opener = _anonymous_opener()
        sidecar_url = _release_location(opener, RELEASE_URL + ".sha256")
        with _open(opener, sidecar_url) as response:
            self.assertEqual(response.status, 200, "sidecar must not redirect again")
            sidecar = response.read(4097)
        self.assertLessEqual(len(sidecar), 4096)
        self.assertEqual(
            sidecar.decode("ascii").split(), [EXPECTED_SHA256, FILENAME],
            "official sidecar differs from the pinned checksum",
        )

        location = _release_location(opener, RELEASE_URL)
        with _open(opener, location, Range=f"bytes=0-{PREFIX_SIZE - 1}") as response:
            _assert_range(response, 0, PREFIX_SIZE - 1)
            prefix = response.read(PREFIX_SIZE + 1)
        self.assertEqual(len(prefix), PREFIX_SIZE)

        # /tmp is outside the checkout on Linux Actions and macOS. Fail rather
        # than put the ISO into a checkout configured as its own temp directory.
        repository = Path(__file__).resolve().parents[1]
        temp_root = Path("/tmp").resolve()
        self.assertFalse(temp_root == repository or repository in temp_root.parents)
        self.assertGreater(
            shutil.disk_usage(temp_root).free, EXPECTED_SIZE + 64 * CHUNK_SIZE,
            "live ISO test needs about 2 GiB of temporary disk space",
        )
        with tempfile.TemporaryDirectory(prefix="ming-ota-live-", dir=temp_root) as folder:
            target = Path(folder) / FILENAME
            target.write_bytes(prefix)
            download_parts([dict(url=RELEASE_URL, size=EXPECTED_SIZE, sha256=EXPECTED_SHA256)], target)
            digest = hashlib.sha256()
            with target.open('rb') as image:
                for block in iter(lambda: image.read(CHUNK_SIZE), b''):
                    digest.update(block)
            self.assertEqual(target.stat().st_size, EXPECTED_SIZE)
            self.assertEqual(digest.hexdigest(), EXPECTED_SHA256)


if __name__ == "__main__":
    unittest.main()
