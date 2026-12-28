"""Run only the four official installed desktop entries in the disposable Ming login."""
import configparser
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageDraw
from Xlib import X, Xatom, display, error

ROOT = Path("/usr/local/lib/ming-qa-catalog-vm")
HOME = Path("/home/mingtester")
OUT = HOME / ".cache/ming-qa-catalog-vm"
APP = ("deepin-movie", "deepin-calculator", "deepin-album", "deepin-screen-recorder")
CLASSES = {
    "deepin-movie": {"deepin-movie", "dmovie"},
    "deepin-calculator": {"deepin-calculator", "calculator"},
    "deepin-album": {"deepin-album", "album"},
    "deepin-screen-recorder": {"deepin-screen-recorder", "screenrecorder"},
}


def run(*args):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          universal_newlines=True, timeout=10)


def require(ok):
    if not ok:
        raise RuntimeError("catalog fixture rejected")


def own(pid, process, package):
    try:
        if pid < 2 or Path("/proc/%d" % pid).stat().st_uid != os.getuid():
            return False
        original = pid
        while pid > 1:
            if pid == process.pid:
                return True
            pid = int(Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[1])
        exe = Path(os.readlink("/proc/%d/exe" % original)).name
        return exe == package
    except (OSError, ValueError, IndexError):
        return False


def window_tree(conn):
    root = conn.screen().root
    managed = root.get_full_property(conn.intern_atom("_NET_CLIENT_LIST"), Xatom.WINDOW)
    managed_ids = set(managed.value) if managed else set()
    stack = list(root.query_tree().children)
    entries = {}
    while stack and len(entries) < 512:
        win = stack.pop()
        try:
            if win.get_attributes().map_state != X.IsViewable:
                continue
            stack.extend(win.query_tree().children)
            geo = win.get_geometry()
            if geo.width < 120 or geo.height < 80:
                continue
            cls = {value.lower() for value in win.get_wm_class() or ()}
            prop = win.get_full_property(conn.intern_atom("_NET_WM_PID"), Xatom.CARDINAL)
            pid = int(prop.value[0]) if prop and len(prop.value) else 0
            entries[win.id] = (pid, cls, win.id in managed_ids)
        except (error.XError, TypeError, ValueError):
            pass
    return entries


def command(package, fixture):
    desktop = Path("/usr/share/applications") / (package + ".desktop")
    require(run("dpkg-query", "-S", str(desktop)).stdout.startswith(package + ":"))
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(str(desktop), encoding="utf-8")
    entry = parser["Desktop Entry"]
    result, used = [], False
    for token in shlex.split(entry["Exec"]):
        if token in ("%f", "%F", "%u", "%U"):
            if fixture:
                result.append(str(fixture))
                used = True
        elif token == "%i":
            if entry.get("Icon"):
                result.extend(("--icon", entry["Icon"]))
        elif token == "%c":
            result.append(entry.get("Name", package))
        elif token == "%k":
            result.append(str(desktop))
        else:
            require("%" not in token.replace("%%", ""))
            result.append(token.replace("%%", "%"))
    if fixture and not used:
        result.append(str(fixture))
    return result


def check(package, conn, fixture):
    report = {"passed": False, "visible": False, "normal_exit": False, "stage": "launch"}
    proc = None
    baseline = set(window_tree(conn))
    with tempfile.TemporaryFile() as log:
        try:
            proc = subprocess.Popen(command(package, fixture), stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=log)
            def windows():
                found = []
                for wid, (pid, classes, managed) in window_tree(conn).items():
                    if wid not in baseline and (own(pid, proc, package) or
                        (pid == 0 and bool(classes & CLASSES[package]) and proc.poll() is None)):
                        found.append((wid, managed))
                return [w for w in found if w[1]] or found
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline and not windows():
                if proc.poll() not in (None, 0):
                    break
                time.sleep(.25)
            found = windows()
            if not found:
                return report
            report["visible"] = True
            report["stage"] = "sample"
            wid, managed = found[0]
            if managed:
                run("wmctrl", "-ia", hex(wid))
            time.sleep(1)
            if package == "deepin-calculator":
                run("xdotool", "key", "2", "plus", "3", "Return")
                report["sample"] = "calculator-keys-sent"
            elif package == "deepin-screen-recorder":
                report["sample"] = "recorder-tool-only"
                time.sleep(1)
            frame = OUT / (package + ".png")
            require(run("scrot", str(frame)).returncode == 0)
            with Image.open(frame) as image:
                report["review"] = image.format == "PNG" and image.size == (1280, 800)
                if fixture:
                    report["sample"] = "fixture-unconfirmed"
                    info = run("xwininfo", "-id", hex(wid)).stdout
                    fields = ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height")
                    matches = [re.search(r"(?m)^\s*{}:\s*(-?\d+)".format(field), info) for field in fields]
                    if all(matches):
                        x, y, width, height = [int(match.group(1)) for match in matches]
                        box = (max(0, x), max(0, y), min(image.width, x+width), min(image.height, y+height))
                        if box[0] < box[2] and box[1] < box[3]:
                            colors = [0, 0, 0]
                            for pixel in image.convert("RGB").crop(box).getdata():
                                for i in range(3):
                                    if pixel[i] > 170 and max(pixel[(i+1)%3], pixel[(i+2)%3]) < 90:
                                        colors[i] += 1
                            if min(colors) >= 1000:
                                report["sample"] = "fixture-colours-visible"
            report["stage"] = "close"
            if package == "deepin-album":
                run("xdotool", "key", "ctrl+q")
                time.sleep(4)
            for wid, managed in windows():
                if managed:
                    run("wmctrl", "-ic", hex(wid))
                elif package == "deepin-screen-recorder":
                    run("xdotool", "key", "Escape")
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and (proc.poll() is None or windows()):
                time.sleep(.25)
            report["normal_exit"] = proc.poll() == 0 and not windows()
            report["passed"] = report["normal_exit"] and report["review"]
            report["stage"] = "checked"
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            report["error_type"] = type(exc).__name__
        finally:
            if proc is not None:
                report["exit_code"] = proc.poll()
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
    return report


def main():
    sha = sys.argv[1]
    build = json.loads(Path("/etc/ming-os-build.json").read_text())
    require(os.getuid() == os.geteuid() >= 1000 and pwd.getpwuid(os.getuid()).pw_name == "mingtester"
            and Path.home() == HOME and Path(__file__).resolve() == ROOT / "guest.py"
            and build["source_commit"] == sha and build["profile"] == "vm-test"
            and build["release_eligible"] is False and set(os.listdir("/sys/class/net")) == {"lo"}
            and os.environ.get("XDG_CURRENT_DESKTOP") == "Ming"
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAWorkspace")
    OUT.mkdir(mode=0o700)
    result = {"offline": True, "ordinary_user": True, "source_commit": sha, "apps": {}}
    try:
        setup = json.loads((ROOT / "install-result.json").read_text())
        if not setup["passed"]:
            return
        photo = OUT / "fixture.png"
        image = Image.new("RGB", (480, 320))
        draw = ImageDraw.Draw(image)
        for i, color in enumerate(("red", "lime", "blue")):
            draw.rectangle((i*160, 0, (i+1)*160-1, 319), fill=color)
        image.save(photo)
        video = OUT / "fixture.mp4"
        require(subprocess.run(["ffmpeg", "-v", "error", "-loop", "1", "-i", str(photo), "-t", "15",
                                "-r", "15", "-an", "-threads", "2", "-c:v", "mpeg4", "-pix_fmt",
                                "yuv420p", str(video)], timeout=25, stderr=subprocess.DEVNULL).returncode == 0)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            session = run("loginctl", "show-session", "self", "-p", "Type", "-p", "Active", "-p", "LockedHint").stdout
            if {"Type=x11", "Active=yes", "LockedHint=no"} <= set(session.splitlines()):
                break
            time.sleep(.5)
        else:
            raise RuntimeError("session not ready")
        conn = display.Display()
        try:
            for name in APP:
                result["apps"][name] = check(name, conn, {"deepin-movie": video, "deepin-album": photo}.get(name))
        finally:
            conn.close()
    finally:
        temporary = OUT / "report.tmp"
        temporary.write_text(json.dumps(result) + "\n")
        temporary.replace(OUT / "report.json")


if __name__ == "__main__":
    main()
