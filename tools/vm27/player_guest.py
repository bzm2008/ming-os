"""One-shot XDG autostart probe for the installed, disposable QEMU player VM."""
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
import time


HOME = Path("/home/mingtester")
CACHE = HOME / ".cache"
RESULT = CACHE / "ming-player-check.json"
DMI = Path("/sys/class/dmi/id")


def installed_guest():
    uid = os.getuid()
    if (sys.platform != "linux" or not sys.flags.isolated or uid < 1000
            or uid != os.geteuid() or os.environ.get("HOME") != str(HOME)):
        return False
    user = pwd.getpwuid(uid)
    if (user.pw_name != "mingtester" or user.pw_dir != str(HOME)
            or HOME.resolve(strict=True) != HOME or HOME.stat().st_uid != uid
            or (DMI / "sys_vendor").read_text().strip() != "QEMU"
            or (DMI / "product_name").read_text().strip() != "MingQAPlayer"
            or Path("/run/live/medium").exists()
            or "boot=live" in Path("/proc/cmdline").read_text().split()
            or Path("/etc/ming-ota-slot").read_text().strip() != "A"):
        return False
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    return (receipt.get("profile") == "beta-candidate" and receipt.get("release_eligible") is True
            and receipt.get("version") == "27.0.0-rc.3" and receipt.get("architecture") == "amd64"
            and re.fullmatch("[0-9a-f]{40}",receipt.get("source_commit",""))
            and re.fullmatch("2700-rc3-"+receipt["source_commit"][:12]+r"-[0-9]{8}T[0-9]{6}Z",
                             receipt.get("build_id","")) is not None)


def ming_x11(runtime):
    env = os.environ
    return (env.get("XDG_CURRENT_DESKTOP") == "Ming" and env.get("DESKTOP_SESSION") == "ming"
            and env.get("XDG_SESSION_TYPE", "") in ("", "x11") and not env.get("WAYLAND_DISPLAY")
            and re.fullmatch(r":[0-9]+(?:[.][0-9]+)?", env.get("DISPLAY", "")) is not None
            and env.get("XDG_RUNTIME_DIR") == str(runtime)
            and (runtime / "ming/session.sock").is_socket()
            and subprocess.run(["xset", "q"], timeout=5, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL).returncode == 0)


def sink_running(failure):
    # Only the VM's emulated HDA device. In particular, auto_null is not evidence.
    try:
        listing = subprocess.check_output(
            ["pactl", "list", "short", "sinks"], timeout=3, stderr=subprocess.DEVNULL,
            env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        raise failure("audio_query_failed") from None
    devices = [row[-1] for row in map(bytes.split, listing.splitlines())
               if len(row) >= 5 and row[1].startswith(b"alsa_output.")]
    if not devices:
        raise failure("audio_sink_missing")
    return b"RUNNING" in devices


def measure(channel, runtime, result):
    os.environ["MING_LIVE_CHANNEL"] = channel
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import playback

    if playback.PROGRAM != channel or playback.DURATION != 1800:
        return "invalid_probe"
    playback.sink_running = lambda: sink_running(playback.Failure)
    # Keep browser state in the login's private tmpfs, including files outside
    # the profile. Retain the actual X11 authority, session bus and audio socket.
    with tempfile.TemporaryDirectory(dir=runtime) as tmp:
        os.environ.setdefault("XAUTHORITY", str(HOME / ".Xauthority"))
        os.environ.update(HOME=tmp, TMPDIR=tmp, XDG_CACHE_HOME=tmp + "/.cache",
                          XDG_CONFIG_HOME=tmp + "/.config", XDG_DATA_HOME=tmp + "/.local/share",
                          XDG_STATE_HOME=tmp + "/.local/state")
        profile = Path(tmp) / "profile"
        try:
            with playback.firefox(profile) as driver:
                result["fixture"] = playback.evaluate(playback.check_fixture, driver)
                result.update(playback.component_status(profile))
                result[channel] = playback.evaluate(playback.check_channel, driver)
        except playback.Failure as exc:
            return str(exc)  # playback.Failure contains only internal status codes.
    # firefox() has terminated and waited for its child before we publish.
    return "passed" if all(result[k]["status"] == "passed" for k in ("fixture", channel)) else "failed"


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("cctv1", "cctv13") or not installed_guest():
        return 2
    channel = sys.argv[1]
    os.umask(0o077)
    os.environ["PATH"] = "/usr/bin:/bin"
    CACHE.mkdir(mode=0o700, exist_ok=True)
    if CACHE.is_symlink() or CACHE.stat().st_uid != os.getuid() or os.path.lexists(RESULT):
        return 2
    with (CACHE / "ming-player-ready").open("xb"):
        pass
    result = dict(passed=False, status="invalid_session", fixture={"status": "not_run"},
                  ruoheng_active=None, ublock_active=None,
                  policy_present=Path("/etc/firefox-esr/policies/policies.json").is_file())
    result[channel] = {"status": "not_run"}
    runtime = Path(f"/run/user/{os.getuid()}")
    time.sleep(35)
    try:
        if ming_x11(runtime):
            result["status"] = measure(channel, runtime, result)
            result["passed"] = result["status"] == "passed"
    except (TimeoutError, subprocess.TimeoutExpired):
        result["status"] = "session_timeout"
    except Exception:
        result["status"] = "session_failed"
    with tempfile.NamedTemporaryFile(mode="w", dir=CACHE, delete=False) as output:
        json.dump(result, output, allow_nan=False, separators=(",", ":"))
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, RESULT)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    # Silence library, loopback server and subprocess diagnostics, even on failure.
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    raise SystemExit(main())
