"""Exercise only a new Xvfb desktop using locally generated content."""
import configparser
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

from PIL import Image, ImageDraw, ImageGrab

package, desktop, output = sys.argv[1:]
output = Path(output)
report = {
    "launch_passed": False,
    "visible_window": False,
    "normal_close": False,
    "sample": {"status": "not-tested"},
}
process = None
wm = None


def run(*args):
    return subprocess.run(args, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)


def wait_until(function, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        time.sleep(0.25)
    return None


def windows():
    result = run("wmctrl", "-lp")
    return {line.split()[0]: int(line.split()[2]) for line in result.stdout.splitlines()
            if len(line.split()) >= 3 and line.split()[2].isdigit()}


def belongs_to_app(window, pid):
    if run("xwininfo", "-id", window).stdout.find("Map State: IsViewable") < 0:
        return False
    if pid <= 0:
        return False
    original = pid
    try:
        while pid > 1:
            if pid == process.pid:
                return True
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        cmdline = Path(f"/proc/{original}/cmdline").read_bytes().split(b"\0")
        return bool(cmdline and Path(os.fsdecode(cmdline[0])).name == package
                    and Path(f"/proc/{original}").stat().st_uid == os.getuid())
    except (OSError, ValueError, IndexError):
        return False


def app_windows():
    return [window for window, pid in windows().items()
            if window not in baseline and belongs_to_app(window, pid)]


def sample_file():
    fixture = Path.home() / "fixture.png"
    image = Image.new("RGB", (480, 320))
    draw = ImageDraw.Draw(image)
    for idx, color in enumerate(("red", "lime", "blue")):
        draw.rectangle((idx * 160, 0, (idx + 1) * 160 - 1, 319), fill=color)
    image.save(fixture)
    if package == "deepin-movie":
        video = fixture.with_suffix(".mp4")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-loop", "1", "-i", str(fixture),
             "-t", "15", "-r", "15", "-an", "-threads", "2", "-c:v", "mpeg4", "-pix_fmt", "yuv420p", str(video)],
            check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return video
    if package == "deepin-album":
        return fixture
    return None


def command_for_entry(fixture):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(desktop, encoding="utf-8")
    entry = parser["Desktop Entry"]
    command = []
    passed = False
    for arg in shlex.split(entry["Exec"]):
        if arg in ("%f", "%F", "%u", "%U"):
            if fixture:
                command.append(str(fixture))
                passed = True
        elif arg == "%i":
            if entry.get("Icon"):
                command.extend(("--icon", entry["Icon"]))
        elif arg == "%c":
            command.append(entry.get("Name", package))
        elif arg == "%k":
            command.append(desktop)
        elif "%" in arg.replace("%%", ""):
            raise ValueError("unsupported desktop field code")
        else:
            command.append(arg.replace("%%", "%"))
    if fixture and not passed:
        command.append(str(fixture))
    return command


def screenshot():
    return ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).convert("RGB")


def window_image(window):
    info = run("xwininfo", "-id", window).stdout
    fields = ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height")
    values = [int(re.search(rf"(?m)^\s*{field}:\s*(\d+)", info)[1]) for field in fields]
    x, y, width, height = values
    return screenshot().crop((x, y, x + width, y + height))


def calculator_ocr(window):
    image = window_image(window)
    image.crop((0, 0, image.width, image.height // 4)).save(output / "calculator-display.png")
    result = run("tesseract", str(output / "calculator-display.png"), "stdout", "--psm", "11")
    return bool(re.search(r"(?m)^\s*5\s*$", result.stdout))


def colored_fixture_visible(image):
    counts = [0, 0, 0]
    for red, green, blue in image.getdata():
        for index, primary in enumerate((red, green, blue)):
            others = ((green, blue), (red, blue), (red, green))[index]
            if primary > 170 and max(others) < 90:
                counts[index] += 1
    return min(counts) >= 1000


try:
    assert os.getuid() == 10001
    report["stage"] = "desktop-start"
    wm = subprocess.Popen(["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not wait_until(lambda: run("wmctrl", "-m").returncode == 0, 8):
        raise RuntimeError("window manager unavailable")
    baseline = set(windows())
    fixture = sample_file()
    report["stage"] = "launch"
    process = subprocess.Popen(command_for_entry(fixture),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    visible = wait_until(app_windows, 25)
    if not visible:
        raise RuntimeError("no visible package-owned application window")
    report["visible_window"] = True
    window = visible[0]
    run("wmctrl", "-ia", window)
    time.sleep(1)
    if fixture:
        report["sample"] = {"kind": fixture.suffix.lstrip("."), "status": "unconfirmed"}
        if wait_until(lambda: colored_fixture_visible(window_image(window)), 8):
            report["sample"]["status"] = "synthetic-image-colors-visible"
    elif package == "deepin-calculator":
        before_result = calculator_ocr(window)
        run("xdotool", "key", "2", "plus", "3", "Return")
        time.sleep(1)
        after_result = calculator_ocr(window)
        # Expect an isolated displayed result, not an incidental digit in other text.
        report["sample"] = {
            "kind": "2+3",
            "status": "unconfirmed",
            "result_5_visible_by_ocr": not before_result and after_result,
        }
        if report["sample"]["result_5_visible_by_ocr"]:
            report["sample"]["status"] = "result-visible"
    elif package == "deepin-screen-recorder":
        report["sample"] = {"kind": "disposable-virtual-screen", "status": "window-only"}
    screenshot().save(output / "review.png")
    report["stage"] = "close"
    for window in app_windows():
        run("wmctrl", "-ic", window)
    report["normal_close"] = bool(wait_until(
        lambda: process.poll() == 0 and not app_windows(), 15))
    report["launch_passed"] = report["visible_window"] and report["normal_close"]
    report["stage"] = "checked"
except Exception as exc:
    report["error_type"] = type(exc).__name__
finally:
    (output / "session.json").write_text(json.dumps(report, indent=2) + "\n")
    for child in (process, wm):
        if child is not None and child.poll() is None:
            child.terminate()
sys.exit(0 if report["launch_passed"] else 1)
