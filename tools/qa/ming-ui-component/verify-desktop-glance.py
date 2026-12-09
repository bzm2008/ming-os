"""Real GTK3, X11 allocation, visible widget and keyboard/mouse route exercise."""
import datetime
import hashlib
import json
from pathlib import Path
import os
import re
import subprocess
import sys
import time

import pyatspi as atspi

assets, resolution, output = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
width, height = map(int, resolution.split("x"))
labels = {"系统设置": "ming-settings", "文件管理": "ming-files", "铭录截图与录屏": "ming-recorder"}
home = Path.home()


def wait(fn, label):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(.06)
    raise AssertionError(label)


def find(name):
    windows = [window for app in atspi.Registry.getDesktop(0) for window in app
               if window is not None and window.name == name and window.getRoleName() in ("frame", "dialog")]
    return windows[0] if len(windows) == 1 else None


def dock_geometry(process):
    if process.poll() is not None:
        path = Path.home() / ".cache" / "ming-os" / "ming-taskbar.log"
        tail = path.read_text(errors="replace")[-500:] if path.is_file() else "(no taskbar log)"
        raise AssertionError(f"actual Dock exited with {process.returncode}: {tail}")
    readiness = Path(os.environ["XDG_RUNTIME_DIR"]) / "ming-taskbar.ready"
    if not readiness.is_file() or readiness.read_text().strip() != str(process.pid):
        return None
    listing = subprocess.check_output(["xwininfo", "-root", "-tree"], text=True)
    for candidate in re.findall(r'^\s*(0x[0-9a-f]+)\s+"Ming Taskbar":', listing, flags=re.M):
        identity = subprocess.check_output(
            ["xprop", "-id", candidate, "_NET_WM_PID", "_NET_WM_WINDOW_TYPE"], text=True)
        if not (re.search(r"_NET_WM_PID[^\n]* = " + str(process.pid) + r"\s*$", identity, re.M)
                and "_NET_WM_WINDOW_TYPE_DOCK" in identity):
            continue
        window = subprocess.check_output(["xwininfo", "-id", candidate, "-stats"], text=True)
        if "Map State: IsViewable" not in window:
            continue
        sw = re.search(r"^\s*Width:\s*(\d+)\s*$", window, re.M)
        sx = re.search(r"^\s*Absolute upper-left X:\s*(-?\d+)\s*$", window, re.M)
        if sw and sx and int(sw[1]) > 0:
            return int(sx[1]), int(sw[1])
    return None


def descend(node):
    yield node
    for child in node:
        if child is not None:
            yield from descend(child)


def showing(n):
    return n.getState().contains(atspi.STATE_SHOWING)


def assert_button(root, label, prefix=False):
    def actual():
        result = [n for n in descend(root) if showing(n) and n.getRoleName() in ("button", "push button")
                  and ((n.name or "").startswith(label) if prefix else n.name == label)]
        if len(result) > 1:
            raise AssertionError("ambiguous named control: " + label)
        return result[0] if result else None

    try:
        return wait(actual, label)
    except AssertionError:
        allowed = ("天气", "系统设置", "文件管理", "铭录截图与录屏", "选择本地天气快照")
        print("MING_QA_DESKTOP_LABELS " + json.dumps(
            [(n.getRoleName(), n.name) for n in descend(root) if n.name and any(t in n.name for t in allowed)],
            ensure_ascii=False), flush=True)
        raise

def click_target(node):
    rect = node.queryComponent().getExtents(atspi.DESKTOP_COORDS)
    assert 0 <= rect.x < rect.x + rect.width <= width
    assert 0 <= rect.y < rect.y + rect.height <= height
    point = (str(rect.x + rect.width//2), str(rect.y + rect.height//2))
    subprocess.run(["xdotool", "mousemove", *point, "click", "1"], check=True)


config = home / ".config/ming-os/weather-snapshot.json"
assert not config.exists()
if width == 320:
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"version": 1, "city": "测试地点", "temperature_c": 17.4,
                                  "conditions": "晴", "source": "合成夹具", "observed_at": int(time.time())-12600}),
                      encoding="utf-8")
for fixture in labels.values():
    (home / f"{fixture}-launched").unlink(missing_ok=True)
children = [subprocess.Popen(["/usr/bin/python3", "-u", str(assets / name)])
            for name in ("ming-phone-desktop.py", "ming-taskbar.py")]
try:
    desktop = wait(lambda: find("Ming 桌面"), "actual product Desktop window")
    x_dock, width_dock = wait(lambda: dock_geometry(children[1]), "actual mapped product Dock window")
    clock_label = datetime.datetime.now().strftime("%H:%M")
    wait(lambda: any(showing(n) and n.name == clock_label for n in descend(desktop)), "live clock visible")
    weather = assert_button(desktop, "天气设置与更新", True)
    assert ("已过时" in weather.name and "17°C" in weather.name) if width == 320 else "不联网" in weather.name
    assert config.exists() == (width == 320)
    for label, file in labels.items():
        target = assert_button(desktop, label)
        click_target(target)
        wait((home / f"{file}-launched").is_file, label + " routed through desktop entry")
    click_target(weather)
    settings = wait(lambda: find("桌面天气"), "actual weather configuration dialog")
    exposed = [n.name for n in descend(settings) if showing(n)]
    assert all(name in exposed for name in ("选择本地天气快照", "导入天气", "清除快照"))
    # Discard without authorizing a network call.
    subprocess.run(["xdotool", "key", "Escape"], check=True)
    if find("桌面天气"):
        click_target(assert_button(settings, "取消"))
    wait(lambda: not find("桌面天气"), "weather dialog dismissed")
    assert config.exists() == (width == 320)
    assert width_dock == (1120 if width == 1280 else 304), width_dock
    assert 0 <= x_dock < x_dock + width_dock <= width
    frame = output / (resolution + ".png")
    subprocess.run(["import", "-window", "root", str(frame)], check=True)
    print("MING_QA_DESKTOP_GLANCE " + json.dumps({
        "resolution": resolution, "dock_width": width_dock, "weather_requests": 0,
        "clock": True, "weather_state": "stale fixture" if width == 320 else "unconfigured", "launchers": list(labels), "frame_sha256": hashlib.sha256(frame.read_bytes()).hexdigest(),
    }, ensure_ascii=False), flush=True)
finally:
    for child in children:
        child.terminate()
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=4)
