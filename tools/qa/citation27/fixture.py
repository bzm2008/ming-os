"""One in-memory, static HTTPS response for a disconnected MingQAWorkspace guest."""
import contextlib
import os
from pathlib import Path
import socket
import socketserver
import ssl
import threading

SITE = 'example.com'
TITLE = 'CEDAR FIELD NOTES'
QUOTE = 'ALPINE paths open at noon. Preserve this quotation.'
EXCLUDED = ('MAPLEOUTSIDE', 'QUERYCANARY', 'HASHCANARY')
SOURCE = 'https://example.com/field'
URL = SOURCE + '?sample=QUERYCANARY#HASHCANARY'
SEED = Path('/var/lib/ming-qa-citation')
PAGE = f"""<!doctype html><meta charset="utf-8"><title>{TITLE}</title>
<style>body{{margin:40px;background:#f5fbfe;color:#173458;font:18px sans-serif}}
p{{padding:16px;background:#f6d892;color:#162540;user-select:all;line-height:32px}}
h1{{font-size:28px}}</style>
<h1>{TITLE}</h1>Offline synthetic page for Ming OS
<p>{QUOTE}</p><div>Unselected note MAPLEOUTSIDE</div>""".encode()


def headers(stream):
    data = b''
    while len(data) < 16384:
        block = stream.recv(2048)
        if not block:
            break
        data += block
        if b'\r\n\r\n' in data:
            return data.split(b'\r\n\r\n', 1)[0].split(b'\r\n')
    return []


class Fixture(socketserver.BaseRequestHandler):
    def handle(self):
        conn = self.request
        conn.settimeout(5)
        try:
            request = headers(conn)
            if request[:1] != [b'CONNECT example.com:443 HTTP/1.1']:
                conn.sendall(b'HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
                return
            # Terminate *here*. No DNS lookup, upstream connection or forwarding.
            conn.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            with self.server.context.wrap_socket(conn, server_side=True) as channel:
                query = headers(channel)
                if (query[:1] != [b'GET /field?sample=QUERYCANARY HTTP/1.1']
                        or [h.lower() for h in query if h.lower().startswith(b'host:')] != [b'host: example.com']):
                    channel.sendall(b'HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
                    return
                channel.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n'
                                b"Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'\r\n"
                                b'Cache-Control: no-store\r\nConnection: close\r\nContent-Length: '
                                + str(len(PAGE)).encode() + b'\r\n\r\n' + PAGE)
                self.server.served.set()
        except OSError:
            return


@contextlib.contextmanager
def fixture():
    if (set(os.listdir('/sys/class/net')) != {'lo'} or os.getuid() < 1000
            or Path('/sys/class/dmi/id/product_name').read_text().strip() != 'MingQAWorkspace'
            or SEED.resolve(strict=True) != SEED or SEED.stat().st_uid != os.getuid()
            or SEED.stat().st_mode & 0o077):
        raise RuntimeError('unexpected environment')
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(SEED/'leaf.crt', SEED/'leaf.key')
    ctx.set_servername_callback(lambda _, name, __: None if name == SITE else ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME)
    with socketserver.ThreadingTCPServer(('127.0.0.1', 0), Fixture) as server:
        server.daemon_threads = True
        server.context = ctx
        server.served = threading.Event()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)


def preflight():
    # A synthetic client proves that other hosts are refused and that the
    # unmodified system trust store does not accept this temporary chain.
    with fixture() as server:
        for target in (b'example.org:443', b'example.com:8443'):
            with socket.create_connection(server.server_address, timeout=5) as client:
                client.sendall(b'CONNECT ' + target + b' HTTP/1.1\r\n\r\n')
                assert headers(client)[0].startswith(b'HTTP/1.1 403 ')
        for trusted in (False, True):
            ctx = ssl.create_default_context(cafile=str(SEED/'ca.crt') if trusted else None)
            with socket.create_connection(server.server_address, timeout=5) as client:
                client.sendall(b'CONNECT example.com:443 HTTP/1.1\r\n\r\n')
                assert headers(client)[0].startswith(b'HTTP/1.1 200 ')
                try:
                    with ctx.wrap_socket(client, server_hostname=SITE) as channel:
                        assert trusted
                        channel.sendall(b'GET /field?sample=QUERYCANARY HTTP/1.1\r\nHost: example.com\r\n\r\n')
                        assert channel.makefile('rb').read(16384).partition(b'\r\n\r\n')[2] == PAGE
                except ssl.SSLCertVerificationError:
                    assert not trusted
        assert server.served.wait(2)
