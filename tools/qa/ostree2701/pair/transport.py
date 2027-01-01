"""Bounded HTTP origin inside a networkless CI container. Count actual body bytes."""
import collections
import contextlib
import hashlib
import http.server
import re
import socket
import socketserver
import threading
import urllib.parse

from pins import REFS, require

PAIR_REFS = "|".join(re.escape(ref) for ref in REFS.values())
ALLOW = re.compile(r"(?:config|summary(?:\.sig)?|refs/heads/(?:" + PAIR_REFS + r")|"
                   r"objects/[0-9a-f]{2}/[0-9a-f]{62}\.(?:filez|dirmeta|dirtree|commit|commitmeta))")


class Ledger:
    def __init__(self, mode, target):
        self.mode = mode
        self.target = "objects/" + target[:2] + "/" + target[2:] + ".commit"
        self.objects = {}
        self.sizes = collections.Counter()
        self.injected = 0

    def add(self, path, length):
        self.sizes["responses"] += 1
        self.sizes["body_bytes"] += length
        if path.startswith("objects/"):
            self.objects[path] = length
            self.sizes["object_body_bytes"] += length

    def summary(self):
        digest = hashlib.sha256()
        for path in sorted(self.objects):
            digest.update((path + " " + str(self.objects[path]) + "\n").encode("ascii"))
        return dict(self.sizes, distinct_objects=len(self.objects), objects_sha256=digest.hexdigest())


def savings(old, upgraded, fresh):
    shared = set(old.objects).intersection(fresh.objects)
    new = set(fresh.objects).difference(shared)
    require(shared and new and set(upgraded.objects) == new, "incremental object set mismatch")
    require(all(upgraded.objects[k] == fresh.objects[k] for k in new), "object length changed")
    saved = sum(fresh.objects[key] for key in shared)
    require(fresh.sizes["object_body_bytes"] - upgraded.sizes["object_body_bytes"] == saved,
            "unaccounted requests")
    require(0 < upgraded.sizes["body_bytes"] < fresh.sizes["body_bytes"], "no measured savings")
    return dict(shared_objects=len(shared), new_objects=len(new),
                saved_compressed_object_bytes=saved,
                saved_http_body_bytes=fresh.sizes["body_bytes"] - upgraded.sizes["body_bytes"])


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path.lstrip("/")
        file = self.server.folder / path
        if not ALLOW.fullmatch(path) or file.is_symlink() or not file.is_file():
            self.send_error(404)
            return
        record = self.server.record
        size = file.stat().st_size
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with file.open("rb") as stream:
            if record.mode == "interrupt" and path == record.target:
                self.wfile.write(stream.read(32))
                self.wfile.flush()
                record.injected += 1
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            if ((record.mode == "damage" and path == record.target)
                    or (record.mode == "summary" and path == "summary")):
                raw = bytearray(stream.read())
                raw[len(raw) // 2] ^= 1
                record.injected += 1
                self.wfile.write(raw)
            else:
                while True:
                    data = stream.read(256 * 1024)
                    if not data:
                        break
                    self.wfile.write(data)
        with self.server.lock:
            record.add(path, size)


class Origin(socketserver.ThreadingMixIn, http.server.HTTPServer):
    request_queue_size = 64
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Connections can be closed while other in-flight requests are
        # being cancelled after a deliberate fault.
        self.aborts += 1


@contextlib.contextmanager
def serve(folder, mode, digest, port=38402):
    require(mode in ("old", "incremental", "fresh", "wrong-key", "summary", "interrupt", "damage"),
            "unknown transport phase")
    with Origin(("127.0.0.1", port), Handler) as origin:
        origin.record = Ledger(mode, digest)
        origin.record.port = origin.server_port
        origin.folder = folder
        origin.lock = threading.Lock()
        origin.aborts = 0
        worker = threading.Thread(target=origin.serve_forever, daemon=True)
        worker.start()
        try:
            yield origin.record
        finally:
            origin.shutdown()
            worker.join(3)
        if mode in ("old", "incremental", "fresh"):
            require(origin.aborts == 0, "unexpected response abort")
