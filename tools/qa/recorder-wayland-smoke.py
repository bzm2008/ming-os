"""Exercise package capture code against a real Wayland portal, not a stub."""
import json
from pathlib import Path
import subprocess
import sys
import time

from lib.capture import Capture
from lib.portal import explicit_x11


def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=12, **kwargs)


def wait(predicate, what, capture=None, errors=None):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if predicate():
            return
        if capture is not None and capture.state == "error":
            raise AssertionError(f"{what}: capture error: {errors}")
        time.sleep(0.1)
    raise AssertionError(f"{what} timed out; capture={getattr(capture, 'state', None)} errors={errors}")


def chooser(button, label):
    wait(lambda: subprocess.run(["pgrep", "-u", "ming-qa", "-x", "slurp"],
                               capture_output=True, timeout=2).returncode == 0, "Wayland chooser")
    # Wait for the chooser to receive the compositor's first configure.
    time.sleep(0.6)
    run("grim", str(out / f"chooser-{label}.png"))
    run("wlrctl", "pointer", "move", "20", "20")
    run("wlrctl", "pointer", "click", button)


def begin(name):
    errors = []
    capture = Capture(out / (name + ".mp4"), errors.append)
    capture.start()
    return capture, errors


out = Path(sys.argv[1])
assert not explicit_x11()
assert Capture.source_description().startswith("pipewiresrc")
cancel, errors = begin("cancelled")
try:
    chooser("right", "cancel")
    wait(lambda: cancel.state == "idle", "chooser cancellation", cancel, errors)
    cancel.thread.join(2)
    assert not errors and not cancel.thread.is_alive()
    assert not list(out.glob("*.mp4"))
    print("WAYLAND_CHOOSER_CANCELLED_NO_OUTPUT", flush=True)
finally:
    cancel.stop()

capture, errors = begin("approved")
try:
    chooser("left", "approve")
    wait(lambda: capture.state == "recording", "Wayland recording", capture, errors)
    wait(lambda: capture.preview_frame() is not None, "first PipeWire frame", capture, errors)
    time.sleep(0.7)
    reply = run("swaymsg", "-r", "output", "HEADLESS-1", "bg",
                "#22a922", "solid_color", capture_output=True, text=True)
    assert all(item["success"] for item in json.loads(reply.stdout)), reply.stdout
    time.sleep(1.5)
    capture.stop()
    wait(lambda: capture.state == "finished", "recording finalize", capture, errors)
    capture.thread.join(2)
    assert not capture.thread.is_alive() and not errors and not capture.warning, (errors, capture.warning)
    clip = out / "approved.mp4"
    data = run("ffmpeg", "-v", "error", "-i", str(clip), "-vf", "scale=1:1",
               "-pix_fmt", "rgb24", "-f", "rawvideo", "-", capture_output=True).stdout
    colors = list(zip(data[0::3], data[1::3], data[2::3]))
    red = sum(r > 2 * g and r > 2 * b for r, g, b in colors)
    green = sum(g > 2 * r and g > 2 * b for r, g, b in colors)
    assert red >= 2 and green >= 2, (red, green, len(colors))
    print(f"WAYLAND_PIPEWIRE_DECODED frames={len(colors)} red={red} green={green}", flush=True)
finally:
    capture.stop()
