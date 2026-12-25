"""Local Firefox ESR / Chromium comparison for a disposable Debian 13 X session."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


PAGE = b"""<!doctype html><meta charset="utf-8"><title>Ming OS 27</title>
<style>td {padding: 4px 12px; border-bottom: 1px solid #bbb}</style>
<svg width="240" height="60"><circle cx="30" cy="30" r="26" fill="teal"/></svg>
<canvas width="640" height="360"></canvas><table></table>
<script>
addEventListener('load', () => {
  const table = document.querySelector('table');
  for (let i=0; i<300; i++) {
    const row = table.insertRow();
    for (let j=0; j<6; j++) row.insertCell().textContent = String(i*6+j);
  }
  const ctx = document.querySelector('canvas').getContext('2d');
  ctx.fillStyle = 'teal';
  for (let i=0; i<320; i++) ctx.fillRect(i*2,0,1,i);
  if (table.rows.length !== 300 || !table.offsetHeight ||
      !ctx.getImageData(10,1,1,1).data[3]) return;
  function ready() { fetch(location.pathname+'/ready', {method:'POST'}); }
  ready();
  setInterval(ready, 1000);
});
</script>"""
TABS = 5
SECONDS = 6


def handler_for(paths, beats):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path not in paths:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(PAGE)

        def do_POST(self):
            path = self.path[:-6] if self.path.endswith("/ready") else self.path
            if path == self.path or path not in paths:
                return self.send_error(404)
            beats[path] = time.monotonic()
            self.send_response(204)
            self.end_headers()

    return Handler


def read_stat(directory):
    # comm can contain spaces and ')' characters. Field 3 starts after its last ')'.
    fields = (directory / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    return (int(fields[1]), int(fields[3]), fields[0], sum(map(int, fields[11:15])))


def snapshot(leader, root=Path("/proc")):
    stats = {}
    for entry in root.iterdir():
        if entry.name.isdigit():
            try:
                stats[int(entry.name)] = read_stat(entry)
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
    if leader not in stats:
        raise RuntimeError("browser leader disappeared")
    members = {pid for pid, (_, sid, _, _) in stats.items() if sid == leader}
    while True:
        children = {pid for pid, (parent, *_) in stats.items() if parent in members}
        if children <= members:
            break
        members |= children
    pss = ticks = count = missing = 0
    for pid in members:
        _, _, state, cpu = stats[pid]
        ticks += cpu
        if state == b"Z":
            continue
        directory = root / str(pid)
        try:
            lines = (directory / "smaps_rollup").read_bytes().splitlines()
            value = next((int(line.split()[1]) for line in lines if line.startswith(b"Pss:")), None)
        except (FileNotFoundError, ProcessLookupError):
            if not directory.exists():
                continue
            value = None
        except PermissionError:
            value = None
        count += 1
        if value is None:
            missing += 1
        else:
            pss += value
    if not count:
        raise RuntimeError("no live browser processes")
    return {"processes": count, "cpu_ticks": ticks, "pss_missing": missing,
            "pss_kib": None if missing else pss}


def command(name, profile, urls):
    if name == "firefox-esr":
        return [name, "-no-remote", "-profile", str(profile), *urls]
    return [name, "--user-data-dir=" + str(profile), "--no-first-run",
            "--no-default-browser-check", *urls]


def measure(proc, paths, beats, result, start):
    def check():
        if proc.poll() is not None:
            raise RuntimeError(f"browser exited early ({proc.returncode})")

    while not paths.issubset(beats):
        check()
        if time.monotonic() - start > 45:
            raise TimeoutError("page readiness timeout")
        time.sleep(.1)
    ready = time.monotonic()
    result["load_seconds"] = round(ready - start, 3)
    samples = result["samples"]
    while True:
        check()
        now = time.monotonic()
        sample = snapshot(proc.pid)
        sample["seconds"] = round(now - ready, 4)
        samples.append(sample)
        if now - ready >= SECONDS:
            break
        time.sleep(.5)
    check()
    if any(beats[path] < now - 3 for path in paths):
        raise RuntimeError("page heartbeat stopped")
    ticks = samples[-1]["cpu_ticks"] - samples[0]["cpu_ticks"]
    if ticks < 0:
        raise RuntimeError("CPU counters regressed")
    result["cpu_percent_one_core"] = round(100 * ticks / os.sysconf("SC_CLK_TCK") / (now - ready), 2)
    if any(s["pss_missing"] for s in samples):
        raise RuntimeError("incomplete PSS coverage in /proc/*/smaps_rollup")
    result["sampled_peak_pss_kib"] = max(s["pss_kib"] for s in samples)


def stop(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=4)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=4)


def run(name):
    beats = {}
    result = {"browser": name, "samples": [], "ok": False}
    prefix = "/" + secrets.token_hex(16)
    paths = {f"{prefix}/{i}" for i in range(TABS)}
    try:
        with tempfile.TemporaryDirectory() as home, ThreadingHTTPServer(
                ("127.0.0.1", 0), handler_for(paths, beats)) as server:
            profile = Path(home) / "profile"
            profile.mkdir()
            env = {k: os.environ[k] for k in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
                                              "XDG_RUNTIME_DIR") if k in os.environ}
            env.update(PATH="/usr/bin:/bin", HOME=home, LANG="C.UTF-8", TMPDIR=home)
            result["version"] = subprocess.check_output(
                [name, "--version"], universal_newlines=True, env=env, timeout=10).strip()
            urls = [f"http://127.0.0.1:{server.server_port}{p}" for p in sorted(paths)]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                start = time.monotonic()
                proc = subprocess.Popen(command(name, profile, urls), env=env, cwd=home,
                                        start_new_session=True, stdout=subprocess.DEVNULL)
                try:
                    measure(proc, paths, beats, result, start)
                finally:
                    stop(proc)
            finally:
                server.shutdown()
        result["ok"] = True
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        result["error"] = str(error)
    result["loaded_tabs"] = len(beats)
    return result


def main():
    if (sys.platform != "linux" or os.geteuid() == 0 or not os.getenv("DISPLAY")
            or os.getenv("MING_DISPOSABLE_X11") != "1"):
        sys.exit("Requires a disposable non-root Linux Xvfb session")
    runs = []
    engines = ("firefox-esr", "chromium")
    for pair in range(3):
        order = engines if pair % 2 == 0 else engines[::-1]
        for name in order:
            result = run(name)
            result["pair"] = pair + 1
            runs.append(result)
            if not result["ok"]:
                break
        if not runs[-1]["ok"]:
            break
    print(json.dumps({"schema": "ming.browser27.v1", "workload": "local-table-svg-canvas",
                      "sha256": hashlib.sha256(PAGE).hexdigest(), "tabs": TABS,
                      "sample_window_seconds": SECONDS, "runs": runs}, indent=2))
    return int(not all(r["ok"] for r in runs))


if __name__ == "__main__":
    sys.exit(main())
