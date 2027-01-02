"""Exercise the shipped R2 shell downloader with GNU wget over local TLS."""

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import threading

import pytest


OTA = Path(__file__).resolve().parents[1] / "modules/06_ota_update.sh"
PAYLOAD = b"Ming OS R2 resume fixture\n" * 4096
PREFIX_SIZE = 8192
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or any(
        not shutil.which(tool) for tool in ("bash", "wget", "openssl", "sha256sum")
    ),
    reason="Linux with Bash, GNU wget, OpenSSL and sha256sum required",
)


@pytest.fixture
def tls_download(tmp_path):
    cert = tmp_path / "localhost.crt"
    key = tmp_path / "localhost.key"
    config = tmp_path / "openssl.cnf"
    config.write_text(
        "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n"
        "[dn]\nCN=localhost\n[ext]\nsubjectAltName=IP:127.0.0.1\n"
        "basicConstraints=critical,CA:TRUE\n"
    )
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-config", str(config)],
        check=True, capture_output=True, timeout=30,
    )
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            byte_range = self.headers.get("Range")
            offset = int(byte_range[len("bytes="):-1]) if byte_range else 0
            partial = self.path == "/range.iso" and offset > 0
            body = PAYLOAD[offset:] if partial else PAYLOAD
            status = 206 if partial else 200
            requests.append({"path": self.path, "range": byte_range, "status": status})
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            if partial:
                self.send_header("Content-Range", f"bytes {offset}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    shell = OTA.read_text().split("\ndownload_ota_iso() {\n", 1)[1].split("\n}\n", 1)[0]
    # Trust the fixture certificate only in the extracted test function's
    # process. Production TLS flags and certificate validation stay active.
    script = tmp_path / "download.sh"
    script.write_text(
        'set -euo pipefail\n'
        'log_warn() { printf "%s\\n" "$*" >&2; }\n'
        'log_error() { printf "%s\\n" "$*" >&2; }\n'
        'wget() { command wget --ca-certificate="$TEST_CA" --no-proxy "$@"; }\n'
        'download_ota_iso() {\n' + shell + '\n}\n'
        'download_ota_iso "$@"\n'
    )

    def download(path, prefix, *, trust=True):
        target = tmp_path / "image.iso.tmp"
        target.write_bytes(prefix)
        result = subprocess.run(
            ["bash", str(script), f"https://127.0.0.1:{server.server_port}/{path}",
             str(target), str(len(PAYLOAD)), DIGEST, "1"],
            env={**os.environ, "TEST_CA": str(cert) if trust else "/dev/null"},
            text=True, capture_output=True, timeout=15,
        )
        return result, target, requests

    try:
        yield download
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("path", ["range.iso", "ignore-range.iso"])
def test_r2_wget_resumes_206_or_safely_restarts_on_200(tls_download, path):
    result, target, requests = tls_download(path, PAYLOAD[:PREFIX_SIZE])
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == PAYLOAD
    assert hashlib.sha256(target.read_bytes()).hexdigest() == DIGEST
    assert requests == [{
        "path": "/" + path, "range": f"bytes={PREFIX_SIZE}-",
        "status": 206 if path == "range.iso" else 200,
    }]


def test_r2_wget_corrupt_prefix_retries_from_zero_after_206(tls_download):
    result, target, requests = tls_download("range.iso", b"X" * PREFIX_SIZE)
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == PAYLOAD
    assert hashlib.sha256(target.read_bytes()).hexdigest() == DIGEST
    assert requests == [
        {"path": "/range.iso", "range": f"bytes={PREFIX_SIZE}-", "status": 206},
        {"path": "/range.iso", "range": None, "status": 200},
    ]


def test_r2_wget_rejects_untrusted_local_certificate(tls_download):
    result, target, requests = tls_download("range.iso", PAYLOAD[:PREFIX_SIZE], trust=False)
    assert result.returncode != 0
    assert requests == []
    assert target.read_bytes() == PAYLOAD[:PREFIX_SIZE]
