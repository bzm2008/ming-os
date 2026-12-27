"""One-shot unprivileged CoCo diagnostic, only in a disconnected disposable login."""
import array
import configparser
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import re
import shlex
import struct
import subprocess
import sys
import tempfile
import time
import wave

HOME = Path("/home/mingtester")
ROOT = Path("/usr/lib/ming-os/coco-qa")
DEB = ROOT / "cocomusic.deb"
SIZE = 106603516
DIGEST = "8028cc4c80a2ffd8c16dce6b57c3f0e2332b92223106906fd097e24e71a857da"
RESULT = HOME / ".cache/ming-coco-result.json"
BINARY = Path("/opt/CoCo Music/cocomusic")
MODES = {"smoke": (1, 0), "short": (20, 12), "hour": (20, 3600)}
STATUS = ("identity", "session", "package", "store", "install", "launcher", "profile",
          "launch", "window", "renderer", "metrics", "audio_route", "tone", "exit", "passed")
FLAGS = ("offline", "user", "package_verified", "store_started", "installed", "desktop",
         "helper_suid", "exec_error", "sandbox_error", "display_error", "library_error",
         "failed_dependency", "x11_diagnostic_window", "x11_diagnostic_exit",
         "renderer_restricted", "partial_pss", "tone_verified")
NUMBERS = ("opens", "exits", "first_window_ms", "max_window_ms", "observations",
           "max_pss_kib", "first_pss_kib", "last_pss_kib", "max_processes", "pss_processes",
           "cpu_peak_pct", "elapsed_s", "signal_samples", "signal_hits", "left_peak",
           "right_peak", "last_launcher_exit", "renderer_count")


def check(ok):
    if not ok:
        raise RuntimeError("guest check failed")


def checked_output(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=6).strip()


def verify_deb(path):
    check(not path.is_symlink() and path.is_file() and path.stat().st_size == SIZE)
    with path.open("rb") as source:
        check(hashlib.file_digest(source, "sha256").hexdigest() == DIGEST)


def guarded(mode, source):
    uid = os.getuid()
    dmi = Path("/sys/class/dmi/id")
    check(sys.platform == "linux" and sys.flags.isolated and mode in MODES
          and uid == os.geteuid() and uid >= 1000 and pwd.getpwuid(uid).pw_name == "mingtester"
          and Path.home() == HOME == HOME.resolve(strict=True) and HOME.stat().st_uid == uid
          and (dmi / "sys_vendor").read_text().strip() == "QEMU"
          and (dmi / "product_name").read_text().strip() == "MingQACoCo"
          and not Path("/run/live/medium").exists()
          and "boot=live" not in Path("/proc/cmdline").read_text().split()
          and Path("/etc/ming-ota-slot").read_text().strip() == "A"
          and set(os.listdir("/sys/class/net")) == {"lo"})
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    check(receipt["profile"] == "vm-test" and receipt["release_eligible"] is False
          and receipt["architecture"] == "amd64" and receipt["source_commit"] == source
          and re.fullmatch("[a-f0-9]{40}", source))
    check(RESULT.parent.resolve(strict=True) == RESULT.parent and RESULT.parent.stat().st_uid == uid
          and not os.path.lexists(RESULT))


def installed():
    result = subprocess.run(["dpkg-query", "-W", "--showformat=${Status} ${Version} ${Architecture}",
                             "cocomusic"], capture_output=True, timeout=6)
    return result.returncode == 0 and result.stdout == b"install ok installed 0.1.8 amd64"


def launcher():
    paths = checked_output("dpkg-query", "-L", "cocomusic").splitlines()
    check(str(BINARY) in paths and BINARY.is_file() and BINARY.stat().st_uid == 0
          and not BINARY.stat().st_mode & 0o6022 and os.access(BINARY, os.X_OK))
    desktop, = [p for p in paths if p.startswith("/usr/share/applications/") and p.endswith(".desktop")]
    config = configparser.ConfigParser(interpolation=None, strict=True)
    config.read(desktop)
    argv = shlex.split(config["Desktop Entry"]["Exec"])
    # Whitelist the normal file-association entry. No arbitrary packaged switches or shells.
    check(argv[0] in (str(BINARY), "/usr/bin/cocomusic", "cocomusic")
          and argv[1:] in ([], ["%U"], ["%u"], ["%F"], ["%f"]))
    program = Path("/usr/bin/cocomusic") if argv[0] == "cocomusic" else Path(argv[0])
    check(program.resolve(strict=True) == BINARY)
    return str(program)


def test_wave(path, seconds):
    """Two diagnostic sine waves. Stream one repeated second at a time."""
    block = b"".join(struct.pack("<hh", *(round(5000 * math.sin(2 * math.pi * freq * n / 8000))
                                              for freq in (800, 1200))) for n in range(8000))
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 8000, 0, "NONE", "NONE"))
        for _ in range(seconds):
            output.writeframesraw(block)


def peaks(pcm):
    """Reject silence, identical channels and unrelated desktop sounds."""
    if len(pcm) < 6400:
        return 0, 0
    samples = array.array("h", pcm[-6400:])

    def channel(data, frequency):
        angle = 2 * math.pi * frequency / 8000
        a = sum(v * math.cos(i * angle) for i, v in enumerate(data))
        b = sum(v * math.sin(i * angle) for i, v in enumerate(data))
        return round(2 * math.hypot(a, b) / len(data))

    left, right = samples[::2], samples[1::2]
    a, b = channel(left, 800), channel(right, 1200)
    if a <= max(30, 4 * channel(left, 1200)) or b <= max(30, 4 * channel(right, 800)):
        return 0, 0
    return a, b


def sink_peaks(sink):
    check(re.fullmatch(r"alsa_output\.[a-zA-Z0-9_.:-]+", sink))
    with subprocess.Popen(["parec", "--raw", "--device=" + sink + ".monitor", "--rate=8000",
                           "--channels=2", "--format=s16le", "--latency-msec=50"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as monitor:
        try:
            monitor.communicate(timeout=.85)
            return 0, 0
        except subprocess.TimeoutExpired:
            monitor.terminate()
            return peaks(monitor.communicate(timeout=3)[0])


def processes():
    """Include relaunched Electron and renderer children even after launcher exit."""
    result = {}
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip().casefold() not in ("cocomusic", "coco music", "electron"):
                continue
            root = comm.parent
            status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines()
                          if ":" in line)
            if status["State"].strip().startswith("Z"):
                continue
            check(set(status["Uid"].split()) == {str(os.getuid())})
            args = (root / "cmdline").read_bytes().split(b"\0")
            if not args or not args[0].endswith(b"cocomusic"):
                continue
            fields = (root / "stat").read_text().rsplit(")", 1)[1].split()
            if b"--type=renderer" in args:
                check(status["NoNewPrivs"].strip() == "1" and status["Seccomp"].strip() == "2")
            result[int(root.name)] = (int(fields[11]) + int(fields[12]), b"--type=renderer" in args)
        except (OSError, IndexError, KeyError, UnicodeError):
            continue
    return result


def main_window():
    pids = processes()
    for row in checked_output("wmctrl", "-lpGx").splitlines():
        fields = row.split(None, 9)
        if (len(fields) >= 9 and fields[2].isdigit() and int(fields[2]) in pids
                and int(fields[5]) >= 500 and int(fields[6]) >= 320
                and "coco" in row.lower() and re.fullmatch("0x[0-9a-f]+", fields[0])):
            return fields[0]
    return None


def metrics(report):
    start = time.monotonic()
    before = processes()
    time.sleep(1)
    after = processes()
    elapsed = time.monotonic() - start
    ticks = sum(max(0, after[p][0] - before[p][0]) for p in after.keys() & before.keys())
    pss = []
    for pid in after:
        try:
            text = Path(f"/proc/{pid}/smaps_rollup").read_text()
            pss.append(int(re.search(r"^Pss:\s+(\d+)", text, re.M)[1]))
        except (OSError, TypeError):
            continue  # Report actual coverage; never elevate to read protected renderer pages.
    check(pss and after.keys() & before.keys())
    total = sum(pss)
    report.setdefault("first_pss_kib", total)
    report.update(max_pss_kib=max(total, report.get("max_pss_kib", 0)), last_pss_kib=total,
                  observations=report.get("observations", 0) + 1, pss_processes=len(pss),
                  partial_pss=report.get("partial_pss", False) or len(pss) != len(after),
                  max_processes=max(len(after), report.get("max_processes", 0)),
                  cpu_peak_pct=max(report.get("cpu_peak_pct", 0),
                                   round(100 * ticks / (os.sysconf("SC_CLK_TCK") * elapsed), 1)))


def playback(report, duration, window):
    report["status"] = "audio_route"
    sink = checked_output("pactl", "get-default-sink")
    report["status"] = "tone"
    start = None
    deadline = time.monotonic() + 35
    while True:
        check(main_window() == window)
        left, right = sink_peaks(sink)
        now = time.monotonic()
        if not left or not right:
            check(start is None and now < deadline)
            time.sleep(.5)
            continue
        start = now if start is None else start
        report.update(left_peak=left, right_peak=right, elapsed_s=int(now - start),
                      signal_samples=report.get("signal_samples", 0) + 1,
                      signal_hits=report.get("signal_hits", 0) + 1)
        metrics(report)
        if now - start >= duration:
            report["tone_verified"] = True
            return
        time.sleep(8 if duration > 30 else .4)


def await_window(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        window = main_window()
        if window:
            return window
        time.sleep(.45)
    return None


def close(window, process):
    checked_output("wmctrl", "-i", "-c", window)
    deadline = time.monotonic() + 17
    while time.monotonic() < deadline:
        process.poll()
        if not processes():
            return process.wait(timeout=3) == 0 and not main_window()
        time.sleep(.4)
    return False


def diagnose(log, report):
    log.seek(max(0, log.tell() - 65536))
    body = log.read().lower()
    report.update(exec_error=b"failed to exec" in body, sandbox_error=b"sandbox" in body,
                  library_error=b"shared librar" in body or b"shared object" in body,
                  display_error=b"missing x server" in body)


def cycles(report, mode, profile):
    report["status"] = "launcher"
    program = launcher()
    helper = BINARY.with_name("chrome-sandbox")
    report.update(desktop=True, helper_suid=helper.is_file() and helper.stat().st_uid == 0
                  and bool(helper.stat().st_mode & 0o4000))
    report["status"] = "profile"
    # The upstream default hides the window. Only set its normal quit-on-close preference
    # in a fresh disposable XDG profile. Do not touch the package or the system's policy.
    config = profile / "config"
    for name in ("CoCo Music", "cocomusic"):
        folder = config / name
        folder.mkdir(parents=True)
        (folder / "app-settings.json").write_text('{"closeBehavior":"quit"}')
    env = dict(os.environ, XDG_CONFIG_HOME=str(config), XDG_CACHE_HOME=str(profile / "cache"),
               XDG_DATA_HOME=str(profile / "data"), XDG_STATE_HOME=str(profile / "state"))
    count, duration = MODES[mode]
    for i in range(count):
        report["status"] = "launch"
        check(not processes())
        args = [program]
        if duration and i == count - 1:
            tone = profile / "stereo-test.wav"
            test_wave(tone, duration + 125)
            args.append(str(tone))
        with tempfile.TemporaryFile(dir=profile) as log:
            started = time.monotonic()
            process = subprocess.Popen(args, env=env, stdout=log, stderr=log)
            report["status"] = "window"
            window = await_window(42)
            if not window:
                diagnose(log, report)
                if process.poll() is not None:
                    report["last_launcher_exit"] = process.returncode
                    if not i and not processes():
                        # Distinct diagnostic only. This never counts toward a native pass.
                        diagnostic = subprocess.Popen([program, "--ozone-platform=x11"], env=env,
                                                      stdout=log, stderr=log)
                        candidate = await_window(35)
                        report["x11_diagnostic_window"] = bool(candidate)
                        if candidate:
                            report["x11_diagnostic_exit"] = close(candidate, diagnostic)
                raise RuntimeError("no normal window")
            ms = round(1000 * (time.monotonic() - started))
            report.setdefault("first_window_ms", ms)
            report.update(opens=i + 1, max_window_ms=max(ms, report.get("max_window_ms", 0)))
            time.sleep(2)
            report["status"] = "renderer"
            report["renderer_count"] = sum(v[1] for v in processes().values())
            check(report["renderer_count"] and main_window() == window)
            report["renderer_restricted"] = True
            report["status"] = "metrics"
            metrics(report)
            if len(args) == 2:
                playback(report, duration, window)
            report["status"] = "exit"
            check(close(window, process))
            report["exits"] = i + 1


def measure(report, mode):
    report["status"] = "session"
    check(os.environ.get("XDG_CURRENT_DESKTOP") == "Ming" and not os.environ.get("WAYLAND_DISPLAY")
          and re.fullmatch(r":[0-9]+(?:[.][0-9]+)?", os.environ.get("DISPLAY", "")))
    time.sleep(18)  # Let the host verify the empty desktop before opening the review.
    report["status"] = "package"
    verify_deb(DEB)
    check(not installed())
    report["package_verified"] = True
    report["status"] = "store"
    store = subprocess.Popen(["ming-store", "--local-deb", str(DEB)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    report["store_started"] = True
    report["status"] = "install"
    deadline = time.monotonic() + 160
    while not installed():
        if time.monotonic() >= deadline:
            # Resolution only. Never install through an alternate route after Store failure.
            sim = subprocess.run(["apt-get", "-s", "--no-download", "--no-remove", "install", str(DEB)],
                                 capture_output=True, env=dict(os.environ, LC_ALL="C"), timeout=15)
            report["failed_dependency"] = b"Depends:" in sim.stdout + sim.stderr
            return
        time.sleep(1.5)
    report["installed"] = True
    time.sleep(4)
    with tempfile.TemporaryDirectory(prefix="coco-lab-", dir=RESULT.parent) as folder:
        cycles(report, mode, Path(folder))
    store.poll()
    report["status"] = "passed"


def main():
    if len(sys.argv) != 3:
        return 2
    mode, source = sys.argv[1:]
    os.umask(0o077)
    os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    guarded(mode, source)
    report = {"status": "identity", "user": True, "offline": True, "opens": 0, "exits": 0}
    try:
        measure(report, mode)
    except Exception:
        pass  # Only the fixed stage / measurement fields can cross the guest boundary.
    with tempfile.NamedTemporaryFile(mode="w", dir=RESULT.parent, delete=False) as out:
        json.dump(report, out, allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, RESULT)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    raise SystemExit(main())
