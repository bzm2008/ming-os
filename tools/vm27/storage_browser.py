"""One local Firefox download using the shipped desktop file and user defaults."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

HOME = Path("/home/mingtester")
ROOT = Path("/mnt/extra/Library")
FOLDER = ROOT / "Ming Downloads"
FILENAME = "StorageCheck.txt"
CONTENT = b"Ming OS 27, disposable Firefox storage fixture.\n" * 16384
BUTTON = (93, 46, 199)
PAGE = f"""<!doctype html>
<meta charset="utf-8">
<title>Storage Dossier</title>
<style>
body {{text-align:center; font:18px sans-serif; margin:74px auto}}
a {{display:inline-block; width:240px; line-height:64px; color:white;
background:rgb{BUTTON}; border-radius:12px; text-decoration:none}}
</style>
<h1>Storage Dossier</h1>
<a download="{FILENAME}" href="/fixture">Download sample</a>
""".encode()


class Sample(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if (self.client_address[0] != "127.0.0.1" or self.headers.get("Host") != self.server.authority
                or "Firefox/" not in self.headers.get("User-Agent", "")):
            self.send_error(403)
            return
        if self.path == "/":
            data = PAGE
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
            self.server.seen.set()
        elif self.path == "/fixture" and self.server.seen.is_set():
            data = CONTENT
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename=" + FILENAME)
        else:
            self.send_error(404)
            return
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
        if self.path == "/fixture":
            self.server.sent.set()


def check(ok):
    if not ok:
        raise RuntimeError("unexpected storage browser fixture")


def main():
    check(sys.flags.isolated and os.getuid() == os.geteuid() >= 1000 and Path.home() == HOME)
    check(Path("/run/ming-storage-joined").lstat().st_uid == 0
          and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAStorage"
          and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
          and set(os.listdir("/sys/class/net")) == {"lo"} and not Path("/run/live/medium").exists())
    check(ROOT.resolve(strict=True) == ROOT and ROOT.stat().st_dev != HOME.stat().st_dev)
    state = json.loads(subprocess.check_output(
        ["/usr/local/bin/ming-storage-plan", "status"], timeout=15))
    check(state["pinned"] and state["paths"]["browser"] == str(FOLDER))
    locations = [HOME / name / FILENAME for name in ("Downloads", "下载", "")]
    target = FOLDER / FILENAME
    check(not any(os.path.lexists(p) for p in [target, *locations]))
    with ThreadingHTTPServer(("127.0.0.1", 0), Sample) as server:
        server.authority = "127.0.0.1:" + str(server.server_port)
        server.seen, server.sent = threading.Event(), threading.Event()
        server.timeout = .5
        subprocess.run(["/usr/bin/gio", "launch", "/usr/share/applications/ming-browser.desktop",
                        "http://" + server.authority + "/"], timeout=15, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 130
        while not server.sent.is_set() and time.monotonic() < end:
            server.handle_request()
        check(server.sent.is_set())
    deadline = time.monotonic() + 60
    while not any(os.path.lexists(p) and p.stat().st_size == len(CONTENT)
                  for p in [target, *locations]) and time.monotonic() < deadline:
        time.sleep(.4)
    check(target.resolve(strict=True) == target and target.is_file() and target.stat().st_nlink == 1)
    check(target.stat().st_dev == ROOT.stat().st_dev and target.read_bytes() == CONTENT)
    check(not any(os.path.lexists(p) for p in locations))
    result = dict(loopback=True, firefox_get=True, payload_sha256=hashlib.sha256(CONTENT).hexdigest(),
                  bytes=len(CONTENT), secondary_device=True, original_locations_untouched=True)
    with (HOME/".qa-storage-browser.json").open("x") as stream:
        json.dump(result, stream)
        stream.flush()
        os.fsync(stream.fileno())
    subprocess.run(["/usr/bin/zenity", "--info", "--title=Verified", "--text=Browser storage verified"],
                   timeout=65, check=False)


if __name__ == "__main__":
    main()
