"""Bounded HTTPS CONNECT relay. No TLS interception, URL parsing or logging.

The Firefox network namespace has only loopback. Its proxy sends CONNECT to
a single runner-local Unix socket. Only this host process can reach the web.
"""
import ipaddress
import selectors
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path


PORT = 18443
ALLOWED = frozenset(("linux.wps.cn", "www.wps.cn", "dl.op.wpscdn.cn",
                     "cdnjs.cloudflare.com", "wps-linux-personal.wpscdn.cn"))
LIMIT = 740 * 1024 * 1024


def destination(line):
    for name in ALLOWED:
        if line in (b"CONNECT " + name.encode() + b":443 HTTP/1.1",
                    b"CONNECT " + name.encode() + b":443 HTTP/1.0"):
            return name
    return None


def upstream(name):
    for family, typ, proto, _, addr in socket.getaddrinfo(
            name, 443, socket.AF_INET, socket.SOCK_STREAM):
        ip = ipaddress.ip_address(addr[0])
        if not ip.is_global or ip.is_multicast:
            continue
        remote = socket.socket(family, typ, proto)
        remote.settimeout(12)
        try:
            remote.connect(addr)
            return remote
        except OSError:
            remote.close()
    raise ConnectionError()


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(12)
        if self.server.host:
            request = b""
            while b"\r\n\r\n" not in request and len(request) < 8192:
                part = client.recv(1024)
                if not part:
                    return
                request += part
            name = destination(request.split(b"\r\n", 1)[0])
            if not name or not request.endswith(b"\r\n\r\n"):
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                return
            peer = upstream(name)
        else:
            peer = socket.socket(socket.AF_UNIX)
            peer.connect("/gate/edge")
        with peer, selectors.DefaultSelector() as selector:
            peer.settimeout(30)
            if self.server.host:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            selector.register(client, selectors.EVENT_READ, peer)
            selector.register(peer, selectors.EVENT_READ, client)
            until = time.monotonic() + 390
            while time.monotonic() < until:
                events = selector.select(40)
                if not events:
                    return
                for key, _ in events:
                    data = key.fileobj.recv(65536)
                    if not data:
                        return
                    with self.server.lock:
                        self.server.remaining -= len(data)
                        if self.server.remaining < 0:
                            return
                    key.data.sendall(data)


class Limited:
    request_queue_size = 32
    daemon_threads = True

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Edge(Limited, socketserver.ThreadingUnixStreamServer):
    pass


class Loopback(Limited, socketserver.ThreadingTCPServer):
    pass


def server(path=None):
    if path:
        service = Edge(str(path), Relay)
        path.chmod(0o666)  # runner-only directory mounted read-only into the test container
    else:
        service = Loopback(("127.0.0.1", PORT), Relay)
    service.host = path is not None
    service.lock = threading.Lock()
    service.remaining = LIMIT
    service.slots = threading.BoundedSemaphore(32)
    service.handle_error = lambda *_: None
    return service


if __name__ == "__main__":
    with server(Path(sys.argv[1]) / "edge") as edge:
        edge.serve_forever()
