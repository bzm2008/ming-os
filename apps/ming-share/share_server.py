"""Single-use, same-origin HTTPS endpoints for the bundled browser client."""
import contextlib
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import re
import secrets
import socket
from socketserver import ThreadingTCPServer
import threading

from ming_share import Session, ShareError, check, tls_context, token

PAGE = Path(__file__).with_name("phone.html").read_text(encoding="utf-8")


class Request(BaseHTTPRequestHandler):
    # One request per TLS connection. No access logs, version banner or HTML error echo.
    started = False

    def log_message(self, *args):
        pass

    def send_error(self, code, *args):
        if not self.started:
            self.headers_only(code, "text/plain", 0)

    def headers_only(self, code, kind, size, nonce=None):
        self.started = True
        self.send_response_only(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("X-Frame-Options", "DENY")
        policy = "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        if nonce:
            policy += f"; connect-src 'self'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'"
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()

    def reply(self, data):
        body = json.dumps(data).encode("ascii")
        self.headers_only(200, "application/json", len(body))
        self.wfile.write(body)

    def header(self, name):
        values = self.headers.get_all(name, [])
        check(len(values) == 1)
        return values[0]

    def interrupt(self):
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def do_GET(self):
        try:
            state = self.server.state
            with state.lock:
                check(self.header("Host") == self.server.authority and state.active()
                      and state.phase == "waiting" and secrets.compare_digest(self.path.encode(), state.page.encode()))
            nonce = token()
            data = PAGE.replace("MING_NONCE", nonce).encode("utf-8")
            self.headers_only(200, "text/html; charset=utf-8", len(data), nonce)
            self.wfile.write(data)
        except ShareError:
            self.send_error(404)

    def do_POST(self):
        try:
            check(self.header("Host") == self.server.authority and self.header("Origin") == self.server.origin)
            check("Transfer-Encoding" not in self.headers and "Expect" not in self.headers)
            auth = self.header("Authorization")
            check(re.fullmatch(r"Bearer [A-Za-z0-9_-]{32}", auth))
            raw_size = self.header("Content-Length")
            check(re.fullmatch(r"[0-9]{1,8}", raw_size))
            length = int(raw_size)
            check(length == 0 or self.path in ("/offer", "/upload"))
            self.dispatch(self.server.state, self.client_address[0], auth[7:], length)
        except ShareError:
            self.send_error(403)
        except (ValueError, TypeError, KeyError, RecursionError):
            self.send_error(400)
        except OSError:
            self.send_error(409)

    def dispatch(self, state, ip, secret, length):
        if self.path == "/pair":
            self.reply(state.pair(ip, secret))
            return
        state.authorize(ip, secret, pending=self.path in ("/status", "/disconnect"))
        if self.path == "/status":
            self.reply(state.status())
        elif self.path == "/disconnect":
            state.close("手机已断开，已停止共享。")
            self.reply({})
        elif self.path == "/offer":
            check(0 < length <= 2048)
            offer = json.loads(self.rfile.read(length).decode("utf-8"))
            check(isinstance(offer, dict))
            self.reply({"id": state.offer(offer["name"], offer["size"])})
        elif self.path == "/cancel":
            state.cancel(self.header("X-Ming-File"))
            self.reply({})
        elif self.path == "/download":
            def begin(size):
                self.headers_only(200, "application/octet-stream", size)
            state.download(self.header("X-Ming-File"), begin, self.wfile.write, self.interrupt)
        elif self.path == "/upload":
            state.upload(self.header("X-Ming-File"), length, self.rfile.read, self.interrupt)
            self.reply({})
        else:
            self.send_error(404)


class Host(ThreadingTCPServer):
    """Bound to just the selected address. Even TLS handshakes count against capacity."""
    daemon_threads = False
    timeout = .15

    def __init__(self, network):
        check(network.is_lan() or network.ip == "127.0.0.1", "请选择局域网地址。")
        self.network = network
        self.context, self.fingerprint, self.certificate = tls_context(network.ip)
        self.state = Session()
        self.sockets = set()
        self.guard = threading.Lock()
        self.slots = threading.BoundedSemaphore(8)
        super().__init__((network.ip, 0), Request)
        self.authority = "%s:%s" % self.server_address
        self.origin = "https://" + self.authority
        self.thread = threading.Thread(target=self.serve, daemon=True)

    @property
    def url(self):
        return self.origin + self.state.page + "#" + self.state.invite

    def verify_request(self, request, client_address):
        return self.network.permits(client_address[0]) and self.slots.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(8)
            with self.context.wrap_socket(request, server_side=True, do_handshake_on_connect=False) as tls:
                with self.guard:
                    if not self.state.active():
                        return
                    self.sockets.add(tls)
                try:
                    tls.do_handshake()
                    self.finish_request(tls, client_address)
                finally:
                    with self.guard:
                        self.sockets.discard(tls)
        except OSError:
            pass
        finally:
            request.close()
            self.slots.release()

    def start(self):
        self.thread.start()

    def serve(self):
        try:
            while self.state.active():
                self.handle_request()
        finally:
            self.state.close()
            with self.guard:
                for conn in self.sockets:
                    with contextlib.suppress(OSError):
                        conn.shutdown(socket.SHUT_RDWR)
            # Join workers after interrupting blocked reads, so partial files are cleaned up.
            self.server_close()

    def stop(self):
        self.state.close()
        if self.thread.ident is None:
            self.server_close()
        else:
            self.thread.join(timeout=1)
