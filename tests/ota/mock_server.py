#!/usr/bin/env python3
"""Mock Ming OS OTA server — Python 3 stdlib only, HTTPS + Range support.

Endpoint paths come from modules/06_ota_update.sh (do not guess):
    OTA_UPDATE_SERVER   = https://ming.sca-hub.cn
    OTA_API_ENDPOINT    = /api/onion-update
    api_url()           -> <server><endpoint>/check?version=<v>&channel=<c>
    legacy_api_url()    -> <server><endpoint>/check.php?version=<v>&channel=<c>
Manifest download lives under the same server as download_url entries.

Fault injection (choose ONE via --fault or MING_OTA_FAULT):
    truncate       declare full Content-Length but send half then close
    slow           sleep 0.5s per 1KB sent (timeout/retry testing)
    bad_hash       serve payload that mismatches the manifest sha256
    bad_signature  serve a manifest whose signature does not verify
    expired        serve a manifest whose time fields are in the past
    downgrade      serve a version lower than the client's current version
    error500       return HTTP 500 for everything
    redirect       302 to an out-of-domain URL (security boundary test)

Each request logs one line:  <method> <path> <range-header> -> <status> <bytes>
"""

import argparse
import hashlib
import json
import os
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

API_ENDPOINT = "/api/onion-update"          # modules/06_ota_update.sh:116
UPDATE_SERVER = "https://ming.sca-hub.cn"   # modules/06_ota_update.sh:114
DISCOVERY_SCHEMA = "ming.update.discovery.v1"

FAULTS = (
    "truncate", "slow", "bad_hash", "bad_signature",
    "expired", "downgrade", "error500", "redirect",
)

STATE = {
    "payload": None,        # bytes of the OTA payload
    "payload_sha256": None, # real sha256 of STATE['payload']
    "manifest": None,       # signed manifest dict
    "fault": None,
    "redirect_url": "https://evil.example.com/ming-os-26.4.1.iso",
    "downgrade_version": "25.0.0",
}


def load_manifest(path):
    with open(path, "r") as f:
        return json.load(f)


def load_payload(path):
    with open(path, "rb") as f:
        data = f.read()
    return data, hashlib.sha256(data).hexdigest()


def tampered_manifest(manifest):
    """Return a copy of the manifest whose signature will NOT verify."""
    m = json.loads(json.dumps(manifest))
    m["sha256"] = "0" * 64
    m["checksum"] = "0" * 64
    return m


def expired_manifest(manifest):
    m = json.loads(json.dumps(manifest))
    m["published_at"] = "2020-01-01T00:00:00Z"
    m["expires_at"] = "2020-01-02T00:00:00Z"
    return m


def downgraded_manifest(manifest):
    m = json.loads(json.dumps(manifest))
    m["version"] = STATE["downgrade_version"]
    m["filename"] = "ming-os-%s.iso" % STATE["downgrade_version"]
    return m


class OTAHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ming-ota-mock/1.0"

    # ------------------------------------------------------------------ util
    def log_message(self, fmt, *args):  # silence default stderr noise
        pass

    def _log(self, status, nbytes):
        rng = self.headers.get("Range", "-")
        print("%s %s %s -> %s %s" % (
            self.command, self.path, rng, status, nbytes), flush=True)

    def _send(self, status, body, ctype="application/json", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        return status, len(body)

    # ----------------------------------------------------------------- verbs
    def do_GET(self):
        fault = STATE["fault"]
        if fault == "error500":
            st, n = self._send(500, b'{"error":"internal fault injected"}\n')
            self._log(st, n)
            return
        if fault == "redirect" and self.path.startswith(API_ENDPOINT):
            body = b""
            self.send_response(302)
            self.send_header("Location", STATE["redirect_url"])
            self.send_header("Content-Length", "0")
            self.end_headers()
            self._log(302, 0)
            return
        if self.path.startswith(API_ENDPOINT) and \
                ("check" in self.path or ".php" in self.path):
            self._serve_manifest()
            return
        self._serve_payload()
        return

    def do_HEAD(self):
        self.do_GET()

    # -------------------------------------------------------------- serving
    def _serve_manifest(self):
        fault = STATE["fault"]
        m = STATE["manifest"]
        if fault == "bad_signature":
            m = tampered_manifest(m)
        elif fault == "expired":
            m = expired_manifest(m)
        elif fault == "downgrade":
            m = downgraded_manifest(m)
        body = (json.dumps(m, indent=2, sort_keys=True) + "\n").encode()
        st, n = self._send(200, body)
        self._log(st, n)

    def _serve_payload(self):
        fault = STATE["fault"]
        data = STATE["payload"]
        if data is None:
            st, n = self._send(404, b'{"error":"no payload fixture loaded"}\n')
            self._log(st, n)
            return
        if fault == "bad_hash":
            data = data[:-1] + bytes([data[-1] ^ 0xFF]) if data else b"corrupt"

        rng = self.headers.get("Range")
        if rng:
            # only "bytes=N-" / "bytes=N-M" single ranges are supported
            try:
                unit, spec = rng.split("=", 1)
                if unit.strip().lower() != "bytes":
                    raise ValueError
                first, _, last = spec.partition("-")
                start = int(first)
                end = int(last) if last else len(data) - 1
                if start > end or start >= len(data):
                    raise ValueError
                end = min(end, len(data) - 1)
            except ValueError:
                st, n = self._send(416, b'{"error":"bad range"}\n')
                self._log(st, n)
                return
            chunk = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Content-Range",
                             "bytes %d-%d/%d" % (start, end, len(data)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self._write_chunked(chunk)
            self._log(206, len(chunk))
            return

        total = len(data)
        if fault == "truncate":
            # declare the full length but only send half, then drop the conn
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(total))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            half = total // 2
            self._write_chunked(data[:half], declared_total=total, sent=half)
            self._log(200, half)
            try:
                self.connection.close()
            except OSError:
                pass
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(total))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self._write_chunked(data)
        self._log(200, total)

    def _write_chunked(self, chunk, declared_total=None, sent=None):
        """Write in 1KB slices so the ``slow`` fault can throttle per-KB."""
        fault = STATE["fault"]
        step = 1024
        for i in range(0, len(chunk), step):
            piece = chunk[i:i + step]
            self.wfile.write(piece)
            self.wfile.flush()
            if fault == "slow":
                time.sleep(0.5)


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--cert", required=True, help="TLS certificate PEM path")
    ap.add_argument("--key", required=True, help="TLS private key PEM path")
    ap.add_argument("--manifest", help="signed OTA manifest JSON path")
    ap.add_argument("--payload", help="OTA payload file to serve (e.g. ISO)")
    ap.add_argument("--fault", choices=FAULTS, default=None,
                    help="inject a failure mode")
    ap.add_argument("--redirect-url", default=STATE["redirect_url"],
                    help="target of the ``redirect`` fault")
    ap.add_argument("--downgrade-version", default=STATE["downgrade_version"],
                    help="version served by the ``downgrade`` fault")
    return ap


def main():
    args = build_parser().parse_args()
    STATE["fault"] = args.fault or os.environ.get("MING_OTA_FAULT")
    if STATE["fault"] and STATE["fault"] not in FAULTS:
        print("error: unknown fault %r" % STATE["fault"], file=sys.stderr)
        return 2
    STATE["redirect_url"] = args.redirect_url
    STATE["downgrade_version"] = args.downgrade_version
    if args.manifest:
        STATE["manifest"] = load_manifest(args.manifest)
    if args.payload:
        STATE["payload"], STATE["payload_sha256"] = load_payload(args.payload)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(args.cert, args.key)
    httpd = ThreadingHTTPServer((args.host, args.port), OTAHandler)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

    print("ming-ota-mock listening on https://%s:%d (fault=%s)"
          % (args.host, args.port, STATE["fault"] or "none"), flush=True)
    print("endpoints: %s/check?version=V&channel=C  %s/check.php?... "
          "(from modules/06_ota_update.sh)" % (API_ENDPOINT, API_ENDPOINT),
          flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
