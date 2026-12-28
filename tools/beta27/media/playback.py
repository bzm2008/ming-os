"""Disposable Debian desktop only. Invoke via ./run, never with a personal profile."""
import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time


HERE = Path(__file__).resolve().parent
PROGRAM = os.environ.get("MING_LIVE_CHANNEL", "cctv13")
if PROGRAM not in ("cctv1", "cctv2", "cctv5", "cctv13"):
    raise ValueError("unknown channel")
CHANNEL = "https://tv.cctv.com/live/" + PROGRAM + "/index.shtml"
PROBE = (HERE / "sample.js").read_text().replace("cctv13", PROGRAM)
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
DURATION = 1800


class Failure(Exception):
    """Only constant status codes may cross the report boundary."""


@contextmanager
def process(*args):
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as child:
        try:
            yield child
        finally:
            child.terminate()
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()


def sink_running():
    sinks = subprocess.check_output(["pactl", "list", "short", "sinks"], timeout=3, universal_newlines=True)
    return any(line.split()[1] == "ming" and line.endswith("RUNNING") for line in sinks.splitlines())


class Marionette:
    """Firefox's local, length-prefixed WebDriver protocol, content context only."""
    def __init__(self, stream):
        self.stream = stream
        self.seq = 0
        if self.read().get("marionetteProtocol") != 3:
            raise Failure("protocol_mismatch")

    def read(self):
        length = b""
        while True:
            char = self.stream.read(1)
            if char == b":":
                break
            if not char.isdigit() or len(length) >= 7:
                raise Failure("bad_response")
            length += char
        if not length or int(length) > 1_000_000:
            raise Failure("bad_response")
        return json.loads(self.stream.read(int(length)))

    def command(self, name, **params):
        self.seq += 1
        raw = json.dumps([0, self.seq, "WebDriver:" + name, params]).encode()
        self.stream.write(str(len(raw)).encode() + b":" + raw)
        self.stream.flush()
        kind, seq, error, result = self.read()
        if kind != 1 or seq != self.seq:
            raise Failure("bad_response")
        if error is not None:
            # Never send raw driver diagnostics (which can contain page data) to CI.
            raise Failure("failed_" + name)
        return result

    def hover(self, element):
        self.command("PerformActions", actions=[{
            "type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"},
            "actions": [{"type": "pointerMove", "duration": 200, "origin": element, "x": 0, "y": 0}],
        }])

    def request_play(self, element):
        response = self.command("ExecuteScript", script=PROBE, args=[False, element],
                                sandbox="media", newSandbox=True)["value"]
        attempt = response.get("attempt")
        if attempt in ("resolved", "pending", "not_ready", "rejected", "NotAllowedError",
                       "NotSupportedError", "AbortError", "SecurityError", "InvalidStateError"):
            return attempt
        return "player_changed"

    def sample(self, local):
        result = self.command("ExecuteScript", script=PROBE, args=[local],
                              sandbox="media", newSandbox=True)["value"]
        if result["state"] not in {"missing", "paused", "playing", "waiting", "media_error",
                                   "ended", "background", "wrong_page", "fixture_error", "notice"}:
            raise Failure("unexpected_state")
        for key in ("at", "frames", "dropped", "edge", "width", "height", "error"):
            value = result.get(key, 0)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise Failure("bad_counter")
        return result


@contextmanager
def firefox(profile):
    profile.mkdir(mode=0o700)
    # Prevent automation defaults from overriding Firefox's ordinary security preferences.
    (profile / "user.js").write_text(
        'user_pref("marionette.port", 0);\n'
        'user_pref("remote.prefs.recommended", false);\n'
        'user_pref("browser.cache.disk.enable", false);\n')
    with process("firefox-esr", "--no-remote", "--new-instance", "--marionette",
                 "--profile", profile, "--width", "1360", "--height", "840", "about:blank") as child:
        marker = profile / "MarionetteActivePort"
        deadline = time.monotonic() + 45
        while not marker.exists() or not marker.stat().st_size:
            if child.poll() is not None or time.monotonic() > deadline:
                raise Failure("browser_start_failed")
            time.sleep(.2)
        with socket.create_connection(("127.0.0.1", int(marker.read_text())), timeout=45) as sock, \
                sock.makefile("rwb") as stream:
            driver = Marionette(stream)
            caps = driver.command("NewSession", pageLoadStrategy="eager",
                                  timeouts={"pageLoad": 30000, "script": 5000})["capabilities"]
            if caps.get("moz:headless") or caps.get("acceptInsecureCerts"):
                raise Failure("unexpected_session")
            # The packaged first-launch extension may have opened its own tab.
            time.sleep(3)
            tab = driver.command("NewWindow", type="tab")
            driver.command("SwitchToWindow", handle=tab["handle"])
            yield driver


@contextmanager
def test_page():
    fragment = subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000", "-t", "12",
        "-c:v", "libx264", "-threads", "2", "-profile:v", "baseline", "-level:v", "4.0",
        "-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p", "-g", "24",
        "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-f", "mp4", "pipe:1",
    ], timeout=45)
    page = (HERE / "fixture.html").read_bytes().replace(b"TEST_FRAGMENT", base64.b64encode(fragment))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()


def check_fixture(driver, report):
    with test_page() as url:
        driver.command("Navigate", url=url)
        deadline = time.monotonic() + 40
        clicked = False
        audio = 0
        while time.monotonic() < deadline:
            s = driver.sample(True)
            if s["state"] in ("media_error", "fixture_error", "background", "wrong_page"):
                report["media_error"] = s.get("error", 0)
                raise Failure(s["state"])
            if s.get("play") and not clicked:
                driver.command("ElementClick", id=s["play"][ELEMENT])
                clicked = True
            if s["state"] == "playing" and sink_running():
                audio += 1
            if s["state"] == "ended":
                report.update(seconds=round(s["at"], 2), width=s["width"], height=s["height"],
                              frames=s["frames"], dropped=s["dropped"], first_frame_ms=s["firstMs"],
                              tone_hits=s["toneHits"], output_samples=audio)
                if not (clicked and (s["width"], s["height"]) == (1280, 720) and s["at"] >= 11.8
                        and s["frames"] - s["dropped"] >= 144 and s["firstMs"] >= 0
                        and s["track"] and s["toneHits"] >= 8 and audio >= 4):
                    raise Failure("fixture_quality")
                return
            time.sleep(.5)
        raise Failure("fixture_timeout")


def advancing(a, b):
    return (a and b["state"] == "playing" and b.get("element") == a.get("element")
            and b["at"] > a["at"] + .1 and b["width"] > 0 and b["height"] > 0
            and b["frames"] - b["dropped"] > a["frames"] - a["dropped"])


def describe_player(s, report):
    report["state"] = s["state"]
    if report["state"] == "missing":
        for key in ("http_status", "declared_scripts", "loaded_scripts", "large_iframes",
                    "video_elements", "visible_video_area", "external_script_count",
                    "cover_images", "cover_canvases", "cover_controls"):
            value = s.get(key)
            if type(value) is int and 0 <= value <= 16777216:
                report[key] = value
        for key in ("document_complete", "document_loading", "document_interactive", "video_has_layout",
                    "video_onscreen", "covered_player", "visible_play_action", "media_element_error",
                    "cover_center_inside", "cover_dialog", "cover_visible_text", "cover_busy",
                    "cover_sensitive_notice"):
            if type(s.get(key)) is bool:
                report[key] = s[key]
    for key, choices in {
        "notice": ("region", "rights", "authorization", "browser", "unavailable", "prompt", "none"),
        "source": ("empty", "attached", "loading", "no_source"),
        "center": ("video", "overlay"),
        "trigger": ("label", "icon", "video"),
    }.items():
        if s.get(key) in choices:
            report[key] = s[key]
    if s["state"] == "notice":
        raise Failure("site_" + report.get("notice", "notice"))
    for key in ("activated", "controls", "muted", "track"):
        if key in s:
            report[key] = s[key] is True
    if s.get("ready") in range(5):
        report["ready"] = s["ready"]
    if s.get("element"):
        report.update(startup_frames=s["frames"], width=s["width"], height=s["height"])


def startup_failure(report):
    if "first_progress_s" in report:
        return "live_timeline_unconfirmed"
    if report["state"] == "missing":
        return "no_visible_player"
    if report.get("play_result") in ("NotAllowedError", "SecurityError"):
        return "browser_play_denied"
    if report.get("play_result") == "NotSupportedError":
        return "unsupported_media"
    if report.get("notice") == "prompt" and not report.get("clicked_play"):
        return "awaiting_user_play"
    if report.get("source") in ("empty", "no_source"):
        return "no_media_source"
    if report.get("ready") == 0:
        return "no_media_metadata"
    if report["state"] == "paused" and report.get("activated") is False:
        return "awaiting_user_play" if report.get("trigger") else "paused_without_activation"
    if report["state"] == "paused" and report.get("activated"):
        return "paused_after_activation"
    return "no_playback"


def start_channel(driver, report):
    started = time.monotonic()
    driver.command("Navigate", url=CHANNEL)
    loaded = time.monotonic()
    deadline = loaded + 60
    previous = anchor = None
    clicked_at = loaded
    while time.monotonic() < deadline:
        s = driver.sample(False)
        describe_player(s, report)
        if s["state"] in ("wrong_page", "background", "media_error"):
            report["media_error"] = s.get("error", 0)
            raise Failure(s["state"])
        now = time.monotonic()
        if (s.get("element") and (s["state"] == "paused" or s.get("muted"))
                and now - loaded >= 1 and "hovered" not in report):
            try:
                driver.hover(s["element"])
                report["hovered"] = True
            except Failure:
                report["hovered"] = False
        elif s.get("play") and "clicked_play" not in report and now - loaded >= 2:
            clicked_at = now
            try:
                driver.command("ElementClick", id=s["play"][ELEMENT])
                report["clicked_play"] = True
            except Failure:
                report["clicked_play"] = False
        elif (s["state"] == "paused" and s.get("ready", 0) >= 1
              and now - clicked_at >= 5 and "play_result" not in report):
            report["play_result"] = driver.request_play(s["element"])
        if s["state"] == "playing" and s.get("unmute") and "clicked_unmute" not in report:
            driver.command("ElementClick", id=s["unmute"][ELEMENT])
            report["clicked_unmute"] = True
        if (not previous or previous["element"] != s.get("element")
                or s["at"] < previous["at"] or s["frames"] < previous["frames"]):
            anchor = s if s.get("element") else None
        if advancing(previous, s):
            report.setdefault("first_progress_s", round(time.monotonic() - started, 2))
            # Let any finite pre-roll run normally. Begin counting only on a live
            # timeline or when the seekable right edge visibly moves forward.
            if s["infinite"] or s["edge"] > anchor["edge"] + 3:
                report["live_start_s"] = round(time.monotonic() - started, 2)
                return s
        previous = s if s.get("element") else None
        time.sleep(1)
    raise Failure(startup_failure(report))


def check_channel(driver, report):
    first = previous = start_channel(driver, report)
    start = last = last_progress = time.monotonic()
    audio = samples = stalls = progressing = 0
    progress = longest = 0
    stalled = False
    while True:
        time.sleep(2)
        s = driver.sample(False)
        now = time.monotonic()
        elapsed = now - start
        report.update(state=s["state"], elapsed_s=round(elapsed, 2))
        if s["state"] == "notice":
            describe_player(s, report)
        if s["state"] in ("media_error", "ended", "wrong_page", "background", "missing"):
            report["media_error"] = s.get("error", 0)
            raise Failure(s["state"])
        if (s["element"] != first["element"] or s["frames"] < previous["frames"]
                or s["dropped"] < previous["dropped"] or s["at"] < previous["at"] - 1):
            raise Failure("player_reset")
        if now - last > 10:
            raise Failure("sampling_gap")
        samples += 1
        if advancing(previous, s):
            progressing += 1
            # A large seek or jump toward the live edge cannot count as watch time.
            progress += min(now - last, s["at"] - previous["at"])
            last_progress = now
            stalled = False
            if s["track"] and not s["muted"] and sink_running():
                audio += 1
        else:
            if not stalled:
                stalls += 1
            stalled = True
            longest = max(longest, now - last_progress)
        frames = s["frames"] - first["frames"]
        dropped = s["dropped"] - first["dropped"]
        live = (first["infinite"] and s["infinite"]) or s["edge"] - first["edge"] >= elapsed * .5
        report.update(samples=samples, progressing_samples=progressing, progress_s=round(progress, 2),
                      width=s["width"], height=s["height"], frames=frames, dropped=dropped,
                      drop_pct=round(100 * dropped / frames, 3) if frames else None,
                      stalls=stalls, longest_stall_s=round(longest, 2), live_timeline=live,
                      audio_track=s["track"] is True, muted=s["muted"] is True, output_samples=audio)
        if longest >= 30:
            raise Failure("stalled")
        if elapsed >= DURATION and progress >= DURATION:
            if not live:
                raise Failure("live_timeline_unconfirmed")
            if not (frames - dropped >= DURATION * 10 and 0 <= dropped < .1 * frames
                    and progressing >= .95 * samples and s["state"] == "playing"):
                raise Failure("video_quality")
            if audio < .95 * samples:
                raise Failure("audio_output_unconfirmed")
            return
        if elapsed >= DURATION + 120:
            raise Failure("insufficient_progress")
        last, previous = now, s


def component_status(profile):
    try:
        data = json.loads((profile / "extensions.json").read_text())
        active = {addon["id"] for addon in data["addons"] if addon.get("active") is True}
    except (OSError, ValueError, KeyError):
        return {"ruoheng_active": None, "ublock_active": None}
    return {"ruoheng_active": "ming-browser@ming-os" in active,
            "ublock_active": "uBlock0@raymondhill.net" in active}


def evaluate(check, driver):
    report = {}
    try:
        check(driver, report)
    except Failure as exc:
        report["status"] = str(exc)
    except (TimeoutError, subprocess.TimeoutExpired):
        report["status"] = "timeout"
    except Exception:
        report["status"] = "measurement_failed"
    else:
        report["status"] = "passed"
    return report


def main():
    result = {"passed": False, "fixture": {"status": "not_run"}, PROGRAM: {"status": "not_run"}}
    home = Path.home()
    if (sys.platform != "linux" or os.getuid() == 0 or not os.environ.get("DISPLAY")
            or not home.match("/tmp/ming-media.????????") or home != Path(os.environ.get("TMPDIR", ""))):
        return dict(result, status="use_disposable_runner")
    profile = home / "profile"
    result["policy_present"] = Path("/etc/firefox-esr/policies/policies.json").is_file()
    try:
        with process("pulseaudio", "-n", "--daemonize=no", "--exit-idle-time=-1",
                     "-L", "module-native-protocol-unix", "-L", "module-null-sink sink_name=ming"), \
                firefox(profile) as driver:
            result["fixture"] = evaluate(check_fixture, driver)
            result.update(component_status(profile))
            result[PROGRAM] = evaluate(check_channel, driver)
            result["passed"] = all(result[key]["status"] == "passed" for key in ("fixture", PROGRAM))
            result["status"] = "passed" if result["passed"] else "failed"
    except Failure as exc:
        result["status"] = str(exc)
    except (TimeoutError, subprocess.TimeoutExpired):
        result["status"] = "session_timeout"
    except Exception:
        result["status"] = "session_failed"
    return result


if __name__ == "__main__":
    summary = main()
    print(json.dumps(summary, indent=2, allow_nan=False))
    sys.exit(0 if summary["passed"] else 1)
