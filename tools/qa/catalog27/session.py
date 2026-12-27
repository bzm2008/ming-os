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
import tempfile

from PIL import Image, ImageDraw
from Xlib import X, Xatom, display, error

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
connection = None
app_log = tempfile.TemporaryFile()
known_classes = {
    "deepin-movie": {"deepin-movie", "dmovie"},
    "deepin-calculator": {"deepin-calculator", "calculator"},
    "deepin-album": {"deepin-album", "album"},
    "deepin-screen-recorder": {"deepin-screen-recorder", "screenrecorder", "deepin-screen-recorder-daemon"},
}[package]
seen = {
    "managed": False, "unmanaged": False,
    "matching_class": False, "matching_pid": False,
    "new_window_count_max": 0, "new_window_with_pid": False,
}


def log_flags():
    app_log.seek(0)
    message = app_log.read(256 * 1024).decode("utf-8", errors="replace").lower()
    patterns = {
        "qt_platform_plugin": r"qt platform plugin|could not load the qt.*xcb",
        "qt_library": r"cannot open shared object file|undefined symbol",
        "display_connection": r"could not connect to display|cannot connect to x server",
        "graphics_context": r"failed to create.*(?:opengl|context)|libgl error|failed to load driver|egl_bad",
        "d_bus": r"dbus.*(?:failed|error|not available)|d-bus.*(?:failed|error|not available)",
        "audio_backend": r"pulseaudio.*(?:failed|error)|alsa.*(?:error|failed)",
        "missing_file": r"no such file or directory|file not found",
        "unsupported_display": r"wayland.*(?:failed|not supported)|not support.*x11",
        "permission": r"permission denied|operation not permitted",
        "crash": r"segmentation fault|assertion.*failed|aborted",
    }
    return [key for key, pattern in patterns.items() if re.search(pattern, message)]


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


def window_tree():
    root = connection.screen().root
    managed = root.get_full_property(connection.intern_atom("_NET_CLIENT_LIST"), Xatom.WINDOW)
    managed_ids = set(managed.value) if managed else set()
    stack = list(root.query_tree().children)
    entries = {}
    while stack and len(entries) < 512:
        window = stack.pop()
        try:
            attrs = window.get_attributes()
            if attrs.map_state != X.IsViewable:
                continue
            stack.extend(window.query_tree().children)
            classes = {value.lower() for value in window.get_wm_class() or ()}
            prop = window.get_full_property(connection.intern_atom("_NET_WM_PID"), Xatom.CARDINAL)
            pid = int(prop.value[0]) if prop and len(prop.value) else 0
            geometry = window.get_geometry()
            if geometry.width < 120 or geometry.height < 80:
                continue
            entries[window.id] = (window, pid, classes, window.id in managed_ids)
        except (error.XError, TypeError, ValueError):
            continue
    return entries


def belongs_to_app(pid):
    if pid <= 1:
        return False
    original = pid
    try:
        if Path("/proc/{0}".format(pid)).stat().st_uid != os.getuid():
            return False
        while pid > 1:
            if pid == process.pid:
                return True
            stat = Path("/proc/{0}/stat".format(pid)).read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        cmdline = Path("/proc/{0}/cmdline".format(original)).read_bytes().split(b"\0")
        return bool(cmdline and Path(os.fsdecode(cmdline[0])).name == package)
    except (OSError, ValueError, IndexError):
        return False


def app_windows():
    found = []
    entries = window_tree()
    seen["new_window_count_max"] = max(seen["new_window_count_max"], len(set(entries) - baseline))
    for wid, (window, pid, classes, managed) in entries.items():
        if wid in baseline:
            continue
        if pid > 0:
            seen["new_window_with_pid"] = True
        class_match = bool(classes & known_classes)
        pid_match = belongs_to_app(pid)
        if class_match:
            seen["matching_class"] = True
        if pid_match:
            seen["matching_pid"] = True
        # Require an attributable process, or an exact known class in this otherwise
        # empty X server while its launched executable is still running.
        if pid_match or (class_match and pid == 0 and process.poll() is None):
            if managed:
                seen["managed"] = True
            else:
                seen["unmanaged"] = True
            found.append((wid, managed))
    # Prefer top-level EWMH windows, retaining non-EWMH overlays of the recorder.
    managed = [item for item in found if item[1]]
    return managed or found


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
    # scrot is also installed in the system image and avoids PIL XCB API differences.
    target = output / "capture.png"
    if target.exists():
        target.unlink()
    result = run("scrot", str(target))
    if result.returncode != 0 or not target.is_file():
        raise RuntimeError("screenshot-unavailable")
    with Image.open(target) as image:
        return image.convert("RGB")


def window_image(window):
    info = run("xwininfo", "-id", hex(window)).stdout
    fields = ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height")
    values = []
    for field in fields:
        match = re.search(r"(?m)^\s*{}:\s*(-?\d+)".format(field), info)
        if match is None:
            raise RuntimeError("window-geometry-unavailable")
        values.append(int(match.group(1)))
    x, y, width, height = values
    image = screenshot()
    box = (max(0, x), max(0, y), min(image.width, x + width), min(image.height, y + height))
    if box[0] >= box[2] or box[1] >= box[3]:
        raise RuntimeError("window-off-screen")
    return image.crop(box)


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
    report["desktop_environment"] = {
        "private_session_bus": bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")),
        "locale": os.environ.get("LANG") == "zh_CN.UTF-8",
        "qt_platform": "automatic-x11",
    }
    result = run("xdg-user-dirs-update")
    report["desktop_environment"]["user_dirs_initialized"] = result.returncode == 0
    wm = subprocess.Popen(["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not wait_until(lambda: run("wmctrl", "-m").returncode == 0, 8):
        raise RuntimeError("window manager unavailable")
    connection = display.Display()
    baseline = set(window_tree())
    fixture = sample_file()
    report["stage"] = "launch"
    process = subprocess.Popen(command_for_entry(fixture),
                               stdout=app_log, stderr=app_log)
    def launched_window():
        visible_windows = app_windows()
        if not visible_windows and process.poll() not in (None, 0):
            raise RuntimeError("application-exited-before-window")
        return visible_windows

    visible = wait_until(launched_window, 35)
    if not visible:
        raise RuntimeError("no visible package-owned application window")
    report["visible_window"] = True
    window, managed = visible[0]
    if managed:
        run("wmctrl", "-ia", hex(window))
    report["window_kind"] = "ewmh" if managed else "x11-overlay"
    report["stage"] = "sample"
    time.sleep(1)
    try:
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
    except Exception as exc:
        report["sample"]["status"] = "unconfirmed"
        report["sample"]["probe_error_type"] = type(exc).__name__
    try:
        screenshot().save(output / "review.png")
        report["review_capture"] = True
    except Exception as exc:
        report["review_capture"] = False
        report["review_capture_error_type"] = type(exc).__name__
    report["stage"] = "close"
    report["close_paths"] = []
    if package == "deepin-album":
        # The application's quit shortcut is distinct from hiding its main window.
        active = [wid for wid, managed in app_windows() if managed]
        if active and run("wmctrl", "-ia", hex(active[0])).returncode == 0:
            report["close_paths"].append("album-ctrl-q")
            run("xdotool", "key", "ctrl+q")
            wait_until(lambda: process.poll() is not None and not app_windows(), 5)
    for window, managed in app_windows():
        if managed:
            report["close_paths"].append("wm-close")
            run("wmctrl", "-ic", hex(window))
        elif package == "deepin-screen-recorder":
            report["close_paths"].append("recorder-escape")
            run("xdotool", "key", "Escape")
    report["normal_close"] = bool(wait_until(
        lambda: process.poll() == 0 and not app_windows(), 15))
    report["launch_passed"] = report["visible_window"] and report["normal_close"] and report["review_capture"]
    report["stage"] = "checked"
except Exception as exc:
    report["error_type"] = type(exc).__name__
    # These values refer to the fixed test stages, not arbitrary program output.
    if isinstance(exc, RuntimeError) and str(exc) in {
        "window manager unavailable",
        "no visible package-owned application window",
        "application-exited-before-window",
        "screenshot-unavailable",
        "window-geometry-unavailable",
        "window-off-screen",
    }:
        report["failure"] = str(exc)
finally:
    report["window_diagnostics"] = seen
    report["application_exit_code_before_cleanup"] = process.poll() if process is not None else None
    report["application_log_categories"] = log_flags()
    if connection is not None:
        connection.close()
    (output / "session.json").write_text(json.dumps(report, indent=2) + "\n")
    for child in (process, wm):
        if child is not None and child.poll() is None:
            child.terminate()
sys.exit(0 if report["launch_passed"] else 1)
