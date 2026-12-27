#!/usr/bin/env python3
"""Unprivileged, offline-account fixture. Never send keystrokes to agreements."""
import json
import os
import pathlib
import pwd
import re
import runpy
import signal
import subprocess
import sys
import tempfile
import time


HERE = pathlib.Path(__file__).resolve().parent
CHECK = runpy.run_path(str(HERE / "check_session.py"))
RUN = CHECK["run"]


def wait_for(callback, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = callback()
        if value:
            return value
        time.sleep(0.4)
    return None


def window(app, owned):
    try:
        return CHECK["visible_window"](app, owned)
    except (RuntimeError, subprocess.TimeoutExpired):
        return None


def classify(log):
    # No raw program output leaves the isolated session, even on exceptions.
    size = os.fstat(log.fileno()).st_size
    data = os.pread(log.fileno(), min(size, 65536), max(0, size - 65536)).decode("utf-8", "ignore")
    patterns = {"sandbox": r"sandbox|namespace.*permitted", "display": r"cannot open display|xcb plugin",
                "sandbox_no_usable": r"no usable sandbox|sandbox is not supported",
                "sandbox_setuid": r"suid sandbox helper|setuid sandbox",
                "sandbox_namespace_denied": r"namespace.{0,180}(?:denied|not permitted)|failed to move to new namespace",
                "qt": r"qt.qpa|Qt platform plugin", "gpu": r"eglInitialize|GPU process",
                "crash": r"SIGSEGV|Segmentation fault|Illegal instruction|Trace/breakpoint trap",
                "audio": r"ALSA lib|PulseAudio", "dbus": r"Failed to connect to the bus"}
    missing = sorted(set(re.findall(r"([A-Za-z0-9_.+-]+\.so(?:\.\d+)*): cannot open shared", data)))
    return {"signals": sorted(k for k, p in patterns.items() if re.search(p, data, re.I)),
            "missing_libraries": missing[:12]}


def terminate_leftovers(app):
    # Only this new fixture user's exact application processes. Do not claim
    # normal app exit if a tray resident or agreement required this cleanup.
    for pid in CHECK["vendor_processes"](app):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    return wait_for(lambda: not CHECK["vendor_processes"](app), 8)


def renderer_status(processes):
    # Only inspect this fixture's package-owned child processes. No arguments
    # are recorded. Match the existing offline player renderer checks.
    restricted = []
    for pid in processes:
        root = pathlib.Path("/proc") / str(pid)
        try:
            args = (root / "cmdline").read_bytes().split(b"\0")
            if b"--type=renderer" not in args:
                continue
            status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines() if ":" in line)
            restricted.append(status.get("NoNewPrivs", "").strip() == "1"
                              and status.get("Seccomp", "").strip() == "2"
                              and b"--no-sandbox" not in args and b"--disable-seccomp-filter-sandbox" not in args)
        except (OSError, UnicodeError):
            continue
    return {"renderer_count": len(restricted), "renderer_restricted": bool(restricted) and all(restricted)}


def launch_once(app, desktop, owned, result, log, *, on_visible=None, cleanup=False):
    if CHECK["vendor_processes"](app):
        raise RuntimeError("already_running")
    started = time.monotonic()
    subprocess.run(["gio", "launch", str(desktop)], stdout=log, stderr=log,
                   stdin=subprocess.DEVNULL, check=True, timeout=12)
    first = wait_for(lambda: window(app, owned), 35)
    if not first:
        raise RuntimeError("no_visible_package_window")
    result["window_ms"] = int((time.monotonic() - started) * 1000)

    # An initial splash may be replaced by a login or agreement page.
    sample = first
    stable_start = time.monotonic()
    deadline = stable_start + 18
    while time.monotonic() < deadline:
        time.sleep(.5)
        current = window(app, owned)
        if not current or not sample or current[:2] != sample[:2]:
            stable_start = time.monotonic()
        sample = current
        if sample and time.monotonic() - stable_start >= 4:
            break
    else:
        raise RuntimeError("window_not_stable")
    pid, wid, dimensions = sample
    result.update(window_size=dimensions, stable_window_seconds=4,
                  process_count=len(CHECK["vendor_processes"](app)))
    if app == "qq":
        result.update(renderer_status(CHECK["vendor_processes"](app)))
    if on_visible:
        on_visible()
    if RUN("xdotool", "getwindowpid", wid) != pid:
        raise RuntimeError("window_changed_before_close")
    # WM_DELETE_WINDOW only. No key that could accept a first-run dialog.
    RUN("wmctrl", "-i", "-c", wid)
    exited = wait_for(lambda: not CHECK["vendor_processes"](app), 8)
    result["normal_exit"] = bool(exited)
    if not exited:
        result["still_visible_after_close"] = bool(window(app, owned))
        if cleanup:
            result["cleanup"] = "SIGTERM_fixture_only"
            exited = terminate_leftovers(app)
    result["processes_gone"] = bool(exited)
    if not exited:
        raise RuntimeError("application_still_running")


def exercise(app, item, result):
    package = item["package_name"]
    owned = set(RUN("dpkg-query", "-L", package).splitlines())
    desktop = pathlib.Path("/usr/share/applications") / item["desktop_ids"][0]
    if str(desktop) not in owned or not desktop.is_file():
        raise RuntimeError("desktop_missing")
    if re.search(r"(?m)^Exec=.*(?:--no-sandbox|--disable-setuid-sandbox)", desktop.read_text()):
        raise RuntimeError("unsafe_desktop_flags")
    result["desktop"] = desktop.name
    with tempfile.TemporaryFile() as log:
        wm = subprocess.Popen(["openbox"], stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        try:
            def ready():
                return "0x" in RUN("xprop", "-root", "_NET_SUPPORTING_WM_CHECK")
            if not wait_for(ready, 10):
                raise RuntimeError("wm_not_ready")
            for phase in ("first", "reopened"):
                result[phase] = {}
                launch_once(app, desktop, owned, result[phase], log, cleanup=True)
        finally:
            result["diagnostics"] = classify(log)
            if CHECK["vendor_processes"](app):
                result["cleanup_succeeded"] = bool(terminate_leftovers(app))
            wm.terminate()
            try:
                wm.wait(timeout=3)
            except subprocess.TimeoutExpired:
                wm.kill()
                wm.wait()


def main():
    app, mode = sys.argv[1:]
    if (os.geteuid() < 1000 or pwd.getpwuid(os.geteuid()).pw_name != "vendorfixture"
            or app not in CHECK["PREFIXES"] or mode not in ("install", "remove", "exercise")):
        raise SystemExit("isolated user fixture required")
    ui = runpy.run_path(str(HERE / "ming-store.py"))
    controller = ui["StoreController"]()
    if mode in ("install", "remove"):
        request = controller.create_transaction(mode, "vendor-official", app)
        print(request["request_id"])
        return
    result = {"ok": False}
    try:
        item = controller.catalog.registry.get("vendor-official").resolve(app)
        exercise(app, item, result)
        result["ok"] = True
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc) if type(exc) is RuntimeError else type(exc).__name__
    print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
