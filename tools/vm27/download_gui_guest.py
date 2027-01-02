"""One fixed loopback download in the installed, NIC-free Beta 2 test guest."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import runpy
import subprocess
import threading
import time
from urllib.parse import quote


GUARD = '/usr/lib/ming-os/download-guard.py'
SOURCE = '/usr/lib/ming-os/download-fixture.deb'
RECEIPT = '/home/mingtester/.cache/ming-qa-download-received'
FILENAME = 'mingcheck 测试.deb'
BUTTON = (93, 46, 199)
PAGE = f"""<!doctype html>
<meta charset="utf-8">
<title>Ming OS · 本机下载测试</title>
<style>
  body {{text-align:center; font:18px sans-serif; color:#18382f; margin:42px auto}}
  a {{display:inline-block; width:240px; line-height:64px; color:white;
      background:rgb{BUTTON}; border-radius:12px; text-decoration:none}}
</style>
<h1>Ming OS · 本机下载测试</h1>
<p>仅含一个说明文件，无安装脚本</p>
<a download="{FILENAME}" href="/mingcheck.deb">下载 {FILENAME}</a>
""".encode()


class LocalOnly(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # No access logs, browser details or request headers.

    def do_GET(self):
        if (self.client_address[0] != '127.0.0.1'
                or self.headers.get('Host') != self.server.authority
                or 'Firefox/' not in self.headers.get('User-Agent', '')):
            self.send_error(403)
            return
        if self.path == '/':
            data = PAGE
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'")
        elif self.path == '/mingcheck.deb' and self.server.page_seen.is_set():
            data = self.server.deb
            self.send_response(200)
            self.send_header('Content-Type', 'application/vnd.debian.binary-package')
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(FILENAME))
        else:
            self.send_error(404)
            return
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)
        if self.path == '/':
            self.server.page_seen.set()
        else:
            self.server.sent.set()


def main():
    if not runpy.run_path(GUARD)['permitted']():
        return
    os.umask(0o077)
    # Give the normal desktop time to settle after the one-shot login.
    time.sleep(15)
    with ThreadingHTTPServer(('127.0.0.1', 0), LocalOnly) as server:
        server.authority = '127.0.0.1:' + str(server.server_port)
        server.deb = Path(SOURCE).read_bytes()
        server.page_seen = threading.Event()
        server.sent = threading.Event()
        server.timeout = .5
        # The supplied launcher invokes Firefox ESR. No change to the profile,
        # file associations, download location, policy, or browser preferences.
        subprocess.Popen(['/usr/bin/gio', 'launch', '/usr/share/applications/ming-browser.desktop',
                          'http://' + server.authority + '/'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 135
        while not server.sent.is_set() and time.monotonic() < end:
            server.handle_request()
        if server.sent.is_set():
            with open(RECEIPT, 'xb') as f:
                f.write(b'firefox-loopback-get\n')


if __name__ == '__main__':
    main()
