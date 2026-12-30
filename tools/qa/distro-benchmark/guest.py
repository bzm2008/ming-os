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
def graphical_metadata(env):
    source=next((k for k in ("XDG_CURRENT_DESKTOP","XDG_SESSION_DESKTOP","DESKTOP_SESSION","GDMSESSION")
                 if env.get(k)),"")
    return {"desktop":env.get(source,"") if source else "",
            "desktop_source":source,
            "session_type":env.get("XDG_SESSION_TYPE",""),
            "display":env.get("DISPLAY","") or env.get("WAYLAND_DISPLAY","")}


base = {"schema":1,"phase":"stock live",**graphical_metadata(os.environ)}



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
    # Durable result name, not just data, before the host tears down the
    # disposable VM. Some FAT implementations may not support directory fsync.
    try:
        fd=os.open(ROOT,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
        try:os.fsync(fd)
        finally:os.close(fd)
    except OSError:pass


def text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def live_evidence(cmdline,casper_marker,mounts,media_trees=()):
    """Conservative identity for newer stock ISOs which omit boot=casper.

    Alternative proof requires both an overlay root and a mounted read-only
    ISO filesystem at a canonical live-medium mountpoint and the actual
    casper/live kernel path or corresponding mounted kernel+initrd tree; an installed root
    with an inserted DVD or an arbitrary overlay alone is not enough.
    """
    tokens=cmdline.split()
    explicit=any(v in ("boot=live","boot=casper") for v in tokens)
    root_type="";media=[]
    for row in mounts.splitlines():
        v=row.split()
        if len(v)<4:continue
        device,target,fstype,opts=v[:4]
        if target=="/":root_type=fstype
        if (target in ("/cdrom","/run/live/medium","/run/casper/medium")
                and fstype in ("iso9660","udf") and "ro" in opts.split(",")):
            media.append({"device":device,"target":target,"fstype":fstype,"readonly":True})
    kernel_arg=next((t for t in tokens if t.startswith(("BOOT_IMAGE=/casper/vmlinuz","BOOT_IMAGE=/live/vmlinuz"))),"")
    trees=set(media_trees)
    tree_proven=any(all(m["target"]+"/"+part in trees for part in pair)
        for m in media for pair in (("casper/vmlinuz","casper/initrd"),
                                    ("live/vmlinuz","live/initrd"),("live/vmlinuz.efi","live/initrd")))
    overlay_medium=(root_type in ("overlay","overlayfs","aufs") and bool(media)
                    and bool(kernel_arg or tree_proven))
    return {"verified":bool(explicit or casper_marker or overlay_medium),
            "explicit_live_boot_arg":explicit,"casper_runtime_marker":bool(casper_marker),
            "root_fstype":root_type,"readonly_live_mediums":media,"live_kernel_argument":kernel_arg,
            "canonical_media_tree_verified":tree_proven,"overlay_with_readonly_live_medium":overlay_medium}


def preflight_failure(reason,fields):
    # This function is invoked only after the exact isolated DMI/nonce gate.
    if not GATE or not re.fullmatch(r"[A-HJ-NP-Z2-9]{16}",GATE):
        raise SystemExit(reason)
    result=dict(base,gate_nonce=GATE,complete=False,instrumentation_error=reason,**fields)
    event("instrumentation_error",reason=reason)
    write_result(result)
    os.sync()
    raise SystemExit(reason)


def record_probe_exception(error):
    if not GATE or not re.fullmatch(r"[A-HJ-NP-Z2-9]{16}",GATE):return
    result=dict(base,gate_nonce=GATE)
    try:
        prior=ROOT/"result.json"
        if prior.is_file() and prior.stat().st_size<=2*1024*1024:
            value=json.loads(prior.read_text(encoding="utf-8"))
            if (isinstance(value,dict) and value.get("phase")=="stock live"
                    and value.get("gate_nonce")==GATE):
                result=value
    except (OSError,ValueError):pass
    # Preserve already measured phases; a later task error is not a reason to
    # erase actual data or to claim that the failed task passed.
    result.update(complete=False,instrumentation_error=type(error).__name__)
    event("instrumentation_error",exception=type(error).__name__)
    write_result(result)
    os.sync()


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
    GATE=text(ROOT / "gate.txt").strip()
    if not re.fullmatch(r"[A-HJ-NP-Z2-9]{16}",GATE):
        raise SystemExit("unique lab evidence nonce absent")
    cmdline=text("/proc/cmdline").strip()
    trees=[target+"/"+name
           for target in ("/cdrom","/run/live/medium","/run/casper/medium")
           for name in ("casper/vmlinuz","casper/initrd","live/vmlinuz","live/vmlinuz.efi","live/initrd")
           if Path(target+"/"+name).is_file()]
    proof=live_evidence(cmdline,Path("/run/casper").exists(),text("/proc/mounts"),trees)
    if not proof["verified"]:
        preflight_failure("stock Live session not proven",{"proc_cmdline":cmdline,"live_proof":proof})
    if not base["display"] or not base["desktop"]:
        preflight_failure("not a graphical desktop session",{"proc_cmdline":cmdline,"live_proof":proof})
    # Correlate actual guest process start before possibly slow metadata
    # commands. This is not yet the beginning of the fixed quiet settle.
    event("probe_started",desktop=base["desktop"],session_type=base["session_type"])
    result = dict(base,gate_nonce=GATE)
    result.update(proc_cmdline=cmdline,live_proof=proof, os_release=text("/etc/os-release"),
                  version=command_output(["uname", "-a"]),
                  browser_default=command_output(["xdg-mime", "query", "default", "x-scheme-handler/http"]),
                  xrandr=command_output(["xrandr", "--current"]),
                  swaps=text("/proc/swaps"),
                  meminfo_start=mem())
    write_result(result)
    event("desktop_session_verified", desktop=base["desktop"], session_type=base["session_type"])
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
            record_probe_exception(error)
        finally:
            raise
