"""Exercise package capture code against a real Wayland portal, not a stub."""
import json
import os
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
    run(os.environ["MING_QA_POINTER"], button)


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
    # The wlr backend may surface a closed chooser as explicit denial (2)
    # instead of the portal's cancelled (1). Both must stop before the encoder.
    wait(lambda: cancel.state in {"idle", "error"}, "chooser cancellation")
    cancel.thread.join(2)
    assert not cancel.thread.is_alive()
    assert ((cancel.state == "idle" and not errors)
            or (cancel.state == "error"
                and errors == ["The desktop portal did not approve capture."])), errors
    assert not list(out.glob("*.mp4"))
    portal_log = (out / "portal-wlr.log").read_text()
    # A click can accidentally select an output and still fail at Start (for
    # example when the headless renderer offers no usable screencopy format).
    # That must never be counted as a successful user cancellation.
    assert "output chooser selects " not in portal_log, "chooser selected an output"
    assert "unable to receive a valid format" not in portal_log, "capture failed after selection"
    print(f"WAYLAND_CHOOSER_CANCELLED_NO_OUTPUT state={cancel.state}", flush=True)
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
