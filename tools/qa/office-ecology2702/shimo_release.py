#!/usr/bin/env python3
"""Verify a public official release by streaming bytes; never install or execute it."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import time
import urllib.request


PAGE = "https://shimooffice.com/download/"
DEB = ("https://mo-assets.obs.cn-north-4.myhuaweicloud.com/shimo-office/releases/1.0.0/linux-x64/"
       "shimo-office_v1.0.0-release.41e3cb8.shimo_linux-amd64.deb")
BYTES = 400387544
SHA = "0962e951814ab881dd4dece4a9483e53ccd79a434848da44d8a047095a11aacb"
PREFIX_LIMIT = 131072


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("publisher URL changed")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def deb_identity(prefix):
    require(prefix.startswith(b"!<arch>\n"), "not a Debian ar archive")
    cursor = 8
    for _ in range(4):
        header = prefix[cursor:cursor + 60]
        require(len(header) == 60 and header.endswith(b"`\n"), "invalid ar header")
        name = header[:16].strip().rstrip(b"/")
        size = int(header[48:58])
        start = cursor + 60
        require(0 < size <= PREFIX_LIMIT and start + size <= len(prefix), "invalid control prefix")
        if name == b"control.tar.xz":
            with tarfile.open(fileobj=io.BytesIO(prefix[start:start + size]), mode="r:xz") as control:
                fields = control.getmember("./control")
                require(fields.isfile() and 0 < fields.size <= 16384, "invalid DEB control record")
                with control.extractfile(fields) as stream:
                    values = dict(line.split(": ", 1) for line in stream.read(16384).decode().splitlines()
                                  if ": " in line and not line.startswith((" ", "\t")))
            return dict(package=values["Package"], version=values["Version"], architecture=values["Architecture"],
                        installed_kib=int(values["Installed-Size"]))
        cursor = start + size + (size % 2)
    raise ValueError("missing DEB control record")


def verify():
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(PAGE, timeout=20) as response:
        require(response.status == 200 and response.geturl() == PAGE, "publisher page changed")
        html = response.read(524289)
    require(len(html) <= 524288 and DEB.encode() in html and SHA.encode() in html, "website pin changed")
    sha = hashlib.sha256()
    prefix = bytearray()
    total = 0
    started = time.monotonic()
    with opener.open(DEB, timeout=25) as response:
        require(response.status == 200 and response.geturl() == DEB
                and int(response.headers.get("Content-Length", "0")) == BYTES, "archive identity changed")
        while block := response.read(512 * 1024):
            total += len(block)
            require(total <= BYTES and time.monotonic() - started <= 240, "transfer exceeds limit")
            if len(prefix) < PREFIX_LIMIT:
                prefix.extend(block[:PREFIX_LIMIT - len(prefix)])
            sha.update(block)
    require(total == BYTES and sha.hexdigest() == SHA, "archive bytes or SHA256 changed")
    identity = deb_identity(bytes(prefix))
    require(identity == dict(package="shimo-office", version="1.0.0-844", architecture="amd64",
                             installed_kib=1300809), "package identity changed")
    return dict(identity, archive_bytes=total, sha256=sha.hexdigest(), matches_publisher_sha256=True)


def main(output):
    require(os.geteuid() != 0 and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/dot/2702-apps-office-20270101",
            "unprivileged test branch hosted runner required")
    result = dict(passed=False, publisher=PAGE, agreement="https://shimooffice.com/agreements/user/",
                  license_accepted=False, installed=False, launched=False, vendor_signature_verified=False,
                  binary_saved=False, full_runtime_verified=False)
    try:
        result.update(verify(), passed=True)
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        result["error"] = str(error) if type(error) is ValueError else type(error).__name__
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(result, sort_keys=True))
    return int(not result["passed"])


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
