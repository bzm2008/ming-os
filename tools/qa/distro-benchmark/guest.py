#!/usr/bin/env python3
"""Identical offline Live-session probe. This program runs only inside a tagged test VM."""
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import random
import re
import subprocess
import threading
import time


ROOT = Path.cwd()
PORT = Path("/dev/virtio-ports/org.ming.bench")
START = time.monotonic()
GATE = None
base = {
    "schema": 1,
    "phase": "stock live",
    "desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""),
    "session_type": os.environ.get("XDG_SESSION_TYPE", ""),
    "display": os.environ.get("DISPLAY", "") or os.environ.get("WAYLAND_DISPLAY", ""),
}


def event(name, **fields):
    value = {"event": name, "gate_nonce": GATE, "guest_elapsed_ms": round((time.monotonic() - START) * 1000),
             "guest_epoch_ns":time.time_ns(), **fields}
    line = json.dumps(value, ensure_ascii=True) + "\n"
    with (ROOT / "events.jsonl").open("a", encoding="ascii") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())
    try:
        # Optional observation stream only. It is not required, nor are any
        # sudo/permission changes made in the stock Live user.
        fd = os.open(PORT, os.O_WRONLY | os.O_NONBLOCK)
        try:os.write(fd,line.encode("ascii"))
        finally:os.close(fd)
    except OSError:
        pass


def write_result(result):
    tmp = ROOT / "result.tmp"
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(ROOT / "result.json")


def text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def mem():
    data = {}
    for line in text("/proc/meminfo").splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            number = value.split()[0] if value.split() else ""
            if number.isdecimal():
                data[key] = int(number)
    names = ("MemTotal", "MemAvailable", "MemFree", "Cached", "Buffers",
             "Shmem", "SwapTotal", "SwapFree", "SReclaimable")
    return {k: data.get(k) for k in names}


def cpu():
    row = text("/proc/stat").splitlines()[0].split()[1:9]
    return [int(v) for v in row]


def pressure():
    return {kind: text("/proc/pressure/" + kind).strip().splitlines()
            for kind in ("cpu", "memory", "io")}


def command_output(args, timeout=5):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        return r.stdout[:8000]
    except (OSError, subprocess.TimeoutExpired):
        return None


def launch(url):
    try:
        with open(os.devnull, "wb") as sink:
            p = subprocess.Popen(["xdg-open", url], stdin=subprocess.DEVNULL,
                                 stdout=sink, stderr=sink, start_new_session=True)
        return p
    except OSError:
        return None


PAGE = b"""<!doctype html><meta charset=utf-8><title>Stock Live local benchmark</title>
<style>body{font-family:sans-serif;background:#e7f1f7;margin:0;color:#123049}
main{margin:8vh auto;max-width:65vw;padding:4vh;background:#fff;border:5px solid #0476ae;text-align:center}
h1{font-size:5vw}p{font-size:2vw}</style>
<main><h1>LOCAL DESKTOP TEST</h1><p>BENCHMARK 27 &bull; OFFLINE ONLY</p></main>
<script>requestAnimationFrame(()=>requestAnimationFrame(()=>fetch('/paint',{cache:'no-store'})))</script>"""


def browser_probe():
    observed = {}
    started = time.monotonic()
    lock = threading.Lock()
    paint = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            return
        def do_GET(self):
            if self.path == "/index.html":
                with lock:
                    observed.setdefault("request_ms", round((time.monotonic() - started) * 1000))
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(PAGE)))
                self.end_headers()
                self.wfile.write(PAGE)
            elif self.path == "/paint":
                with lock:
                    observed.setdefault("paint_marker_ms", round((time.monotonic() - started) * 1000))
                self.send_response(204)
                self.end_headers()
                paint.set()
            else:
                self.send_response(404)
                self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        event("browser_start")
        started = time.monotonic()
        p = launch(f"http://127.0.0.1:{server.server_port}/index.html")
        if p is None:
            observed["status"] = "xdg-open unavailable"
        elif paint.wait(45):
            observed["status"] = "local page paint marker received"
        else:
            observed["status"] = "no paint marker within 45s"
        event("browser_observed", **observed)
        time.sleep(7)  # host captures the actual rendered or blocked UI
        return observed
    finally:
        server.shutdown()
        server.server_close()


def file_probe():
    directory = Path("/tmp/desktop-benchmark-27")
    directory.mkdir(mode=0o700, exist_ok=False)
    source, copy, renamed = directory / "benchmark-original.bin", directory / "benchmark-copy.bin", directory / "benchmark-renamed.bin"
    block = random.Random(270000).randbytes(1024 * 1024)
    with source.open("wb") as f:
        for _ in range(16):
            f.write(block)
        f.flush()
        os.fsync(f.fileno())
    begin = time.monotonic()
    with source.open("rb") as a, copy.open("wb") as b:
        while True:
            chunk = a.read(1024 * 1024)
            if not chunk:
                break
            b.write(chunk)
        b.flush()
        os.fsync(b.fileno())
    copy_ms = round((time.monotonic() - begin) * 1000, 2)
    before = time.monotonic()
    copy.rename(renamed)
    rename_ms = round((time.monotonic() - before) * 1000, 2)
    ok = hashlib.sha256(source.read_bytes()).digest() == hashlib.sha256(renamed.read_bytes()).digest()
    event("file_manager_start")
    p = launch(str(directory))
    time.sleep(12)
    event("file_manager_observed", copy_ok=ok)
    return {"bytes": source.stat().st_size, "copy_fsync_ms": copy_ms, "rename_ms": rename_ms,
            "sha256_equal": ok, "target": "live /tmp (not installed-disk speed)",
            "manager_launch_requested": p is not None, "manager_visual_ready_requires_screenshot": True}


def main():
    global GATE
    # This test never runs in a user's actual installed desktop.
    if text("/sys/class/dmi/id/product_name").strip() != "MingCrossDistroLive":
        raise SystemExit("not the isolated comparison VM")
    cmdline = text("/proc/cmdline").strip()
    if "boot=live" not in cmdline and "boot=casper" not in cmdline and not Path("/run/casper").exists():
        raise SystemExit("stock Live session not proven")
    if not base["display"] or not base["desktop"]:
        raise SystemExit("not a graphical desktop session")
    GATE=text(ROOT / "gate.txt").strip()
    if not re.fullmatch(r"[A-HJ-NP-Z2-9]{16}",GATE):
        raise SystemExit("unique lab evidence nonce absent")
    result = dict(base,gate_nonce=GATE)
    result.update(proc_cmdline=cmdline, os_release=text("/etc/os-release"),
                  version=command_output(["uname", "-a"]),
                  browser_default=command_output(["xdg-mime", "query", "default", "x-scheme-handler/http"]),
                  xrandr=command_output(["xrandr", "--current"]),
                  swaps=text("/proc/swaps"),
                  meminfo_start=mem())
    event("desktop_session_verified", desktop=base["desktop"], session_type=base["session_type"])
    write_result(result)
    # Host verifies that the terminal actually closed and the clean desktop
    # returned before this fixed original 20s settle finishes. On failure the
    # host stops its disposable guest and never treats partial data as valid.
    time.sleep(20)
    event("idle_start")
    start_cpu = cpu()
    start = time.monotonic()
    samples = []
    for j in range(31):
        time.sleep(max(0, start + j * 2 - time.monotonic()))
        samples.append({"elapsed_ms": round((time.monotonic() - start) * 1000),
                        "memory_kib": mem(), "pressure": pressure()})
    end_cpu = cpu()
    delta = [b-a for a,b in zip(start_cpu,end_cpu)]
    total = sum(delta)
    result["idle"] = {"samples": samples,
                      "cpu_delta_ticks": delta,
                      "cpu_active_pct": round(100 * (total - delta[3] - delta[4]) / total, 2) if total > 0 else None,
                      "cpu_iowait_pct": round(100 * delta[4] / total, 2) if total > 0 else None}
    event("idle_end")
    write_result(result)
    result["browser"] = browser_probe()
    write_result(result)
    result["file"] = file_probe()
    result["complete"] = True
    write_result(result)
    event("complete")
    os.sync()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        try:
            event("instrumentation_error", exception=type(error).__name__)
            write_result({"complete": False, "instrumentation_error": type(error).__name__})
        finally:
            raise
