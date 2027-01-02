"""One-shot unprivileged CoCo diagnostic, only in a disconnected disposable login."""
import array
import configparser
import grp
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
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
JOURNAL = HOME / ".local/state/ming-os/store/transactions.jsonl"
BINARY = Path("/opt/CoCo Music/cocomusic")
MODES = {"smoke": (1, 0), "short": (20, 12), "hour": (20, 3600)}
STATUS = ("identity", "session", "package", "store", "install", "launcher", "profile",
          "launch", "window", "renderer", "metrics", "audio_route", "tone", "exit", "passed", "preflight",
          "audio_launch", "audio_window", "audio_forward", "audio_close")
STORE_STATES = ("not_observed", "unknown", "installed", "installed_with_refresh_warning",
                "installed_without_launcher", "file_changed", "validation_failed",
                "authorization_failed", "permission_denied", "administrator_not_ready",
                "package_busy", "install_failed", "verification_failed", "failed")
APT_REASONS = ("ok", "dependency", "no_candidate", "lock", "permission", "disk",
               "repository", "archive", "maintainer_script", "dpkg", "interrupted",
               "timeout", "unavailable", "other")
CHOICES = {"status": STATUS, "store_state": STORE_STATES, "apt_plan": APT_REASONS,
           "minimal_plan": APT_REASONS,
           "audio_role": ("main", "mini", "docked", "other", "absent")}
LIBRARIES = ("libappindicator3-1", "libayatana-appindicator3-1", "libnotify4", "libnss3",
             "libxss1", "libxtst6", "libgtk-3-0", "libgtk-3-0t64", "libatspi2.0-0",
             "libasound2", "libasound2t64", "libuuid1", "libsecret-1-0", "xdg-utils",
             "libgbm1", "libnspr4", "libappindicator1", "libayatana-appindicator1")
FLAGS = ("offline", "user", "package_verified", "store_started", "installed", "desktop",
         "helper_suid", "exec_error", "sandbox_error", "display_error", "library_error",
         "failed_dependency", "x11_diagnostic_window", "x11_diagnostic_exit",
         "binary_verified", "desktop_arguments_valid", "namespace_error", "exec_missing",
         "window_viewable", "wm_delete_supported",
         "audio_main_opened", "audio_window_viewable", "audio_renderer_restricted", "audio_closed",
         "audio_forwarded", "audio_track_title", "audio_space_sent", "audio_hda", "audio_delete_supported",
         "lyrics_visible", "mini_seen", "audio_main_pid_unchanged",
         "renderer_restricted", "partial_pss", "tone_verified",
         "admin_group", "password_configured", "helper_executable", "package_metadata",
         "store_installed", "store_returned",
         "dpkg_absent", "apt_plan_only_coco", "minimal_plan_only_coco", "store_named_coco")
NUMBERS = ("opens", "exits", "first_window_ms", "max_window_ms", "observations",
           "max_pss_kib", "first_pss_kib", "last_pss_kib", "max_processes", "pss_processes",
           "cpu_peak_pct", "elapsed_s", "signal_samples", "signal_hits", "left_peak",
           "right_peak", "last_launcher_exit", "renderer_count", "root_free_mib",
           "runtime_free_mib", "home_free_mib", "available_ram_mib", "deb_installed_kib",
           "apt_plan_count", "minimal_plan_count", "apt_plan_rc", "minimal_plan_rc",
           "store_wait_s", "desktop_count", "processes_at_timeout", "renderers_at_timeout",
           "audio_width", "audio_height", "audio_renderer_count", "audio_forward_rc", "audio_windows",
           "audio_initial_width", "audio_initial_height", "lyrics_width", "lyrics_height", "audio_checks",
           "audio_pcm_bytes", "audio_first_signal_ms", "audio_pcm_abs_peak", "audio_forward_wait_ms")


def check(ok):
    if not ok:
        raise RuntimeError("guest check failed")


def checked_output(*args):
    return subprocess.check_output(args, universal_newlines=True, stderr=subprocess.DEVNULL, timeout=6).strip()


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
                             "cocomusic"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=6)
    return result.returncode == 0 and result.stdout == b"install ok installed 0.1.8 amd64"


def apt_reason(body):
    """Return a category, never a package-manager line, path, URL or parameter."""
    text = body.lower()
    for reason, patterns in (
            ("disk", ("no space left", "not enough free space", "don't have enough free space")),
            ("lock", ("could not get lock", "unable to acquire", "held by process")),
            ("interrupted", ("dpkg was interrupted", "not fully installed or removed")),
            ("maintainer_script", ("post-installation script", "pre-installation script", "postinst")),
            ("no_candidate", ("no installation candidate", "unable to locate package", "not installable")),
            ("dependency", ("depends:", "unmet dependencies", "held broken packages", "dependency problems")),
            ("repository", ("failed to fetch", "unable to fetch", "temporary failure resolving",
                            "could not resolve", "network is unreachable", "connection failed")),
            ("archive", ("unsupported file", "invalid archive", "not a debian", "unexpected end of file",
                         "hash sum mismatch", "unexpected end of stream")),
            ("permission", ("permission denied", "operation not permitted", "not authorized")),
            ("dpkg", ("dpkg:", "dpkg-deb:", "dpkg returned", "error processing archive")),
            ("timeout", ("timed out", "超时"))):
        if any(pattern in text for pattern in patterns):
            return reason
    return "other"


def journal_update(offset):
    # Only this test's new local-deb event in the verified disposable profile.
    if not JOURNAL.is_file() or JOURNAL.resolve() != JOURNAL or JOURNAL.stat().st_uid != os.getuid():
        return None
    with JOURNAL.open("rb") as handle:
        handle.seek(offset)
        for line in handle.read(32768).splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if (isinstance(item, dict) and item.get("provider") == "local-deb"
                    and item.get("action") == "install" and item.get("app_id") in ("", "cocomusic")):
                state = item.get("state")
                return state if state in STORE_STATES else "unknown", item.get("app_id") == "cocomusic"
    return None


def apt_args(minimal):
    return ["/usr/bin/apt-get", "--no-download", "--no-remove",
            *(["--no-install-recommends"] if minimal else []), "install", str(DEB)]


def plan_summary(result):
    text = result.stdout + "\n" + result.stderr
    installs = re.findall(r"^Inst (\S+)", text, re.M)
    actions = re.findall(r"^(?:Inst|Remv|Conf|Purg) (\S+)", text, re.M)
    only = (result.returncode == 0 and installs == ["cocomusic"]
            and actions == ["cocomusic", "cocomusic"]
            and re.search(r"^Inst cocomusic \(0\.1\.8\s", text, re.M) is not None
            and re.search(r"^Conf cocomusic \(0\.1\.8\s", text, re.M) is not None
            and not re.search(r"^(?:Remv|Purg) ", text, re.M))
    reason = "ok" if result.returncode == 0 else apt_reason(text)
    return reason, result.returncode, len(installs), only


def diagnose_install(report):
    env = dict(os.environ, LC_ALL="C")
    status = subprocess.run(["dpkg-query", "-s", "cocomusic"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
    report["dpkg_absent"] = (status.returncode == 1 and not status.stdout
                             and b"is not installed" in status.stderr and not BINARY.exists())
    for label in ("apt_plan", "minimal_plan"):
        args = apt_args(label == "minimal_plan")
        try:
            sim = subprocess.run([args[0], "-s", *args[1:]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env=env, universal_newlines=True, errors="replace", timeout=25)
            reason, code, count, only = plan_summary(sim)
            report.update({label: reason, label + "_rc": code, label + "_count": count,
                           label + "_only_coco": only})
            mentioned = set(re.findall(r"[\w.+-]+", sim.stdout + "\n" + sim.stderr))
            report[label + "_libraries"] = [lib for lib in LIBRARIES if lib in mentioned]
        except (OSError, subprocess.TimeoutExpired) as error:
            report[label] = "timeout" if isinstance(error, subprocess.TimeoutExpired) else "unavailable"
    report["failed_dependency"] = report["apt_plan"] in ("no_candidate", "dependency")


def launcher(report):
    paths = checked_output("dpkg-query", "-L", "cocomusic").splitlines()
    check(str(BINARY) in paths and BINARY.is_file() and BINARY.stat().st_uid == 0
          and not BINARY.stat().st_mode & 0o6022 and os.access(BINARY, os.X_OK))
    report["binary_verified"] = True
    desktops = [p for p in paths if p.startswith("/usr/share/applications/") and p.endswith(".desktop")]
    report["desktop_count"] = len(desktops)
    desktop, = desktops
    config = configparser.ConfigParser(interpolation=None, strict=True)
    config.read(desktop)
    argv = shlex.split(config["Desktop Entry"]["Exec"])
    # Whitelist the normal file-association entry. No arbitrary packaged switches or shells.
    report["desktop_arguments_valid"] = bool(argv and argv[0] in (str(BINARY), "/usr/bin/cocomusic", "cocomusic")
                                             and argv[1:] in ([], ["%U"], ["%u"], ["%F"], ["%f"]))
    check(report["desktop_arguments_valid"])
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


def sink_peaks(sink, report=None):
    check(re.fullmatch(r"alsa_output\.[a-zA-Z0-9_.:-]+", sink))
    with subprocess.Popen(["parec", "--raw", "--device=" + sink + ".monitor", "--rate=8000",
                           "--channels=2", "--format=s16le", "--latency-msec=50"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as monitor:
        try:
            monitor.communicate(timeout=.85)
            return 0, 0
        except subprocess.TimeoutExpired:
            monitor.terminate()
            pcm = monitor.communicate(timeout=3)[0]
            if report is not None:
                report["audio_pcm_bytes"] = len(pcm)
                signal = array.array("h", pcm[:len(pcm)//4*4])
                report["audio_pcm_abs_peak"] = max(report.get("audio_pcm_abs_peak", 0),
                                                   max(map(abs, signal), default=0))
            return peaks(pcm)


def electron_args(raw):
    # Chromium's zygote can rewrite argv as one process title with space-delimited switches.
    args = raw.rstrip(b"\0").split(b"\0")
    for program in (os.fsencode(BINARY), b"/usr/bin/cocomusic", b"cocomusic"):
        if args[0] == program:
            return args[1:]
        if args[0].startswith(program + b" --"):
            return args[0][len(program):].split() + args[1:]
    return None


def processes():
    """Include relaunched Electron and renderer children even after launcher exit."""
    result = {}
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip().casefold() not in (
                    "cocomusic", "coco music", "electron", "crrenderermain", "crgpumain", "crutilitymain"):
                continue
            root = comm.parent
            status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines()
                          if ":" in line)
            if status["State"].strip().startswith("Z"):
                continue
            args = electron_args((root / "cmdline").read_bytes())
            if args is None:
                continue
            check(set(status["Uid"].split()) == {str(os.getuid())})
            fields = (root / "stat").read_text().rsplit(")", 1)[1].split()
            restricted = status.get("NoNewPrivs", "").strip() == "1" and status.get("Seccomp", "").strip() == "2"
            result[int(root.name)] = (int(fields[11]) + int(fields[12]), b"--type=renderer" in args, restricted)
        except (OSError, IndexError, KeyError, UnicodeError):
            continue
    return result


def player_windows(pids):
    """Identity, sizes and fixed flags only. Never retain arbitrary X11 titles."""
    for row in checked_output("wmctrl", "-lpGx").splitlines():
        fields = row.split(None, 9)
        if (len(fields) >= 9 and fields[2].isdigit() and int(fields[2]) in pids
                and fields[5].isdigit() and fields[6].isdigit() and re.fullmatch("0x[0-9a-f]+", fields[0])):
            yield dict(xid=fields[0], pid=int(fields[2]), width=int(fields[5]), height=int(fields[6]),
                       coco="coco" in row.lower(), lyrics="桌面歌词" in row,
                       fixture="stereo-test" in row.lower())


def main_window():
    for item in player_windows(processes()):
        if item["width"] >= 500 and item["height"] >= 320 and item["coco"] and not item["lyrics"]:
            return item["xid"]
    return None


def window_role(width, height):
    # v0.1.8 electron/main/window.ts shrinks the same BrowserWindow for mini and edge docking.
    if width >= 500 and height >= 320:
        return "main"
    return {(440, 96): "mini", (76, 88): "docked"}.get((width, height), "other")


def observe_player(report, window, owner):
    running = processes()
    renderers = [v for v in running.values() if v[1]]
    windows = list(player_windows(running))
    report.update(audio_renderer_count=len(renderers), audio_windows=len(windows),
                  audio_renderer_restricted=bool(renderers) and all(v[2] for v in renderers),
                  audio_role="absent", audio_window_viewable=False, audio_main_pid_unchanged=False)
    for item in windows:
        if item["lyrics"] and item["xid"] != window:
            report.update(lyrics_width=item["width"], lyrics_height=item["height"],
                          lyrics_visible="IsViewable" in checked_output("xwininfo", "-id", item["xid"]))
        if item["xid"] != window or item["pid"] != owner or item["lyrics"]:
            continue
        role = window_role(item["width"], item["height"])
        report.update(audio_main_pid_unchanged=True, audio_width=item["width"], audio_height=item["height"],
                      audio_track_title=item["fixture"], audio_role=role,
                      audio_window_viewable="IsViewable" in checked_output("xwininfo", "-id", window))
        if role in ("mini", "docked"):
            report["mini_seen"] = True
    check(report["audio_window_viewable"] and report["audio_main_pid_unchanged"]
          and report["audio_renderer_restricted"] and report["audio_role"] in ("main", "mini", "docked"))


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


def playback(report, duration, window, owner):
    report["status"] = "audio_route"
    sink = checked_output("pactl", "get-default-sink")
    report["audio_hda"] = sink.startswith("alsa_output.")
    check(report["audio_hda"])
    report["status"] = "tone"
    start = None
    waiting = time.monotonic()
    deadline = waiting + 40
    while True:
        observe_player(report, window, owner)
        left, right = sink_peaks(sink, report)
        report["audio_checks"] = report.get("audio_checks", 0) + 1
        now = time.monotonic()
        if not left or not right:
            check(start is None and now < deadline)
            # open-local-files.ts requests playback by default. Only toggle once if the
            # active player identifies our exact fixture and the output has stayed silent.
            if (now - waiting >= 10 and report["audio_track_title"] and not report["audio_space_sent"]
                    and report.get("audio_pcm_abs_peak") == 0 and report["audio_role"] == "main"
                    and int(checked_output("xdotool", "getactivewindow")) == int(window, 16)):
                checked_output("xdotool", "key", "--window", window, "space")
                report["audio_space_sent"] = True
            time.sleep(.5)
            continue
        if start is None:
            start = now
            report["audio_first_signal_ms"] = round(1000 * (start - waiting))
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
                  namespace_error=b"namespace" in body, exec_missing=b"no such file" in body,
                  library_error=b"shared librar" in body or b"shared object" in body,
                  display_error=b"missing x server" in body)


def audio_session(report, mode, profile, program, env):
    """Start a separate normal session, then use the upstream Linux second-instance path."""
    duration = MODES[mode][1]
    report.update(status="audio_launch", audio_space_sent=False, audio_closed=False,
                  lyrics_visible=False, mini_seen=False, audio_forwarded=False)
    check(duration and not processes())
    tone = profile / "stereo-test.wav"
    test_wave(tone, duration + 125)
    with tempfile.TemporaryFile(dir=profile) as log:
        process = subprocess.Popen([program], env=env, stdout=log, stderr=log)
        window = await_window(42)
        if not window:
            diagnose(log, report)
            raise RuntimeError("no player window before local open")
        report["status"] = "audio_window"
        time.sleep(3)
        check(main_window() == window)
        owner, = [item["pid"] for item in player_windows(processes()) if item["xid"] == window]
        observe_player(report, window, owner)
        report.update(audio_initial_width=report["audio_width"], audio_initial_height=report["audio_height"],
                      audio_delete_supported="WM_DELETE_WINDOW" in checked_output(
                          "xprop", "-id", window, "WM_PROTOCOLS"))
        check(report["audio_role"] == "main" and report["audio_delete_supported"])
        report["audio_main_opened"] = True
        try:
            report["status"] = "audio_forward"
            started = time.monotonic()
            forward = subprocess.Popen([program, str(tone)], env=env, stdout=log, stderr=log)
            report["audio_forward_rc"] = forward.wait(timeout=20)
            report["audio_forward_wait_ms"] = round(1000 * (time.monotonic() - started))
            check(not report["audio_forward_rc"])
            report["audio_forwarded"] = True
            playback(report, duration, window, owner)
            report["status"] = "audio_close"
        finally:
            if any(w["xid"] == window and w["pid"] == owner for w in player_windows(processes())):
                report["audio_closed"] = close(window, process)
        check(report["audio_closed"])


def cycles(report, mode, profile):
    report["status"] = "launcher"
    program = launcher(report)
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
        with tempfile.TemporaryFile(dir=profile) as log:
            started = time.monotonic()
            process = subprocess.Popen([program], env=env, stdout=log, stderr=log)
            report["status"] = "window"
            window = await_window(42)
            if not window:
                diagnose(log, report)
                running = processes()
                report.update(processes_at_timeout=len(running), renderers_at_timeout=sum(v[1] for v in running.values()))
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
            # Check the stable renderers after the sandbox initialization interval.
            renderers = [v for v in processes().values() if v[1]]
            report["renderer_count"] = len(renderers)
            report["renderer_restricted"] = bool(renderers) and all(v[2] for v in renderers)
            report["window_viewable"] = "IsViewable" in checked_output("xwininfo", "-id", window)
            report["wm_delete_supported"] = "WM_DELETE_WINDOW" in checked_output(
                "xprop", "-id", window, "WM_PROTOCOLS")
            check(report["renderer_restricted"] and report["window_viewable"]
                  and report["wm_delete_supported"] and main_window() == window)
            report["status"] = "metrics"
            metrics(report)
            report["status"] = "exit"
            check(close(window, process))
            report["exits"] = i + 1
    if duration:
        audio_session(report, mode, profile, program, env)


def measure(report, mode):
    report["status"] = "session"
    check(os.environ.get("XDG_CURRENT_DESKTOP") == "Ming" and not os.environ.get("WAYLAND_DISPLAY")
          and re.fullmatch(r":[0-9]+(?:[.][0-9]+)?", os.environ.get("DISPLAY", "")))
    time.sleep(18)  # Let the host verify the empty desktop before opening the review.
    report["status"] = "package"
    verify_deb(DEB)
    check(not installed())
    report["package_verified"] = True
    report["status"] = "preflight"
    runtime = Path(f"/run/user/{os.getuid()}")
    for label, path in (("root", "/"), ("runtime", runtime), ("home", HOME)):
        report[label + "_free_mib"] = shutil.disk_usage(path).free // (1024 ** 2)
    report["available_ram_mib"] = int(re.search(
        r"^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) // 1024
    report["admin_group"] = grp.getgrnam("sudo").gr_gid in os.getgroups()
    password = subprocess.run(["passwd", "-S"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=6)
    report["password_configured"] = password.returncode == 0 and password.stdout.split()[1:2] == [b"P"]
    report["helper_executable"] = os.access("/usr/local/sbin/ming-package-installer", os.X_OK)
    report["package_metadata"] = all(checked_output("dpkg-deb", "-f", str(DEB), key) == value
                                     for key, value in (("Package", "cocomusic"), ("Version", "0.1.8"),
                                                        ("Architecture", "amd64")))
    check(report["package_metadata"])
    size = checked_output("dpkg-deb", "-f", str(DEB), "Installed-Size")
    if size.isdecimal():
        report["deb_installed_kib"] = int(size)
    offset = JOURNAL.stat().st_size if JOURNAL.is_file() else 0
    report["status"] = "store"
    store = subprocess.Popen(["ming-store", "--local-deb", str(DEB)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    report["store_started"] = True
    report["status"] = "install"
    start = time.monotonic()
    report["store_state"] = "not_observed"
    while time.monotonic() - start < 220:
        event = journal_update(offset)
        if event:
            report["store_state"], report["store_named_coco"] = event
            break
        time.sleep(1)
    report.update(store_wait_s=int(time.monotonic() - start), store_returned=store.poll() is not None,
                  store_installed=installed())
    if not report["store_installed"]:
        diagnose_install(report)
        return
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
