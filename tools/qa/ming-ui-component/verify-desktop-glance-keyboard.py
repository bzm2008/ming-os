"""Real GTK3, X11 allocation, visible widget and keyboard/mouse route exercise."""
import datetime
import collections
import csv
import hashlib
import io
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
    subprocess.run(["xdotool", "mousemove", *point, "mousedown", "1", "sleep", ".12", "mouseup", "1"], check=True)


def read_keyboard_menu_pixels(button):
    """Fallback for a transient GTK Menu absent from the AT-SPI tree."""
    rect = button.queryComponent().getExtents(atspi.DESKTOP_COORDS)
    x, top = max(0, rect.x - 55), max(0, rect.y - 285)
    w, h = min(440, width - x), min(height - top, rect.y + 30 - top)
    assert 140 <= w <= 440 and 100 <= h <= 315, "unexpected actual Dock button position"
    frame = output / "owned-dock-menu-crop.png"
    subprocess.run(["import", "-window", "root", "-crop", f"{w}x{h}+{x}+{top}",
                    "+repage", "-resize", "300%", str(frame)], check=True, timeout=8)
    tsv = subprocess.check_output(["tesseract", str(frame), "stdout", "-l", "chi_sim",
                                   "--psm", "6", "tsv"], text=True, timeout=8,
                                  env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    rows = collections.defaultdict(list)
    for token in csv.DictReader(io.StringIO(tsv), delimiter="\t"):
        if token["level"] == "5" and token["text"].strip():
            rows[tuple(token[k] for k in ("block_num", "par_num", "line_num"))].append(token)
    controls = []
    for tokens in rows.values():
        label = re.sub(r"\s+", "", "".join(t["text"] for t in tokens))
        l = min(int(t["left"]) for t in tokens)
        r = max(int(t["left"]) + int(t["width"]) for t in tokens)
        t = min(int(t["top"]) for t in tokens)
        b = max(int(row["top"]) + int(row["height"]) for row in tokens)
        controls.append((label, x + (l + r) // 6, top + (t + b) // 6))
    wanted = [v for v in controls if v[0] == "用键盘操作任务栏"]
    other = [v for v in controls if v[0] in ("应用库", "设置", "文件", "更新", "电源")]
    if len(wanted) != 1 or len({v[0] for v in other}) < 3:
        return None
    _, px, py = wanted[0]
    if not (0 <= px < width and 0 <= py < height
            and sum(0 < py - qy < 200 and abs(px - qx) < 130 for _, qx, qy in other) >= 3):
        return None
    return px, py


def check_dock_keyboard(dock_process):
    """Observe real accessibility focus, and never activate a launcher."""
    def dock_app():
        candidates = [app for app in atspi.Registry.getDesktop(0)
                      if app is not None and app.get_process_id() == dock_process.pid]
        assert len(candidates) <= 1, "ambiguous Dock application"
        return candidates[0] if candidates else None

    app = wait(dock_app, "actual Dock accessibility application")

    def getactive():
        result = subprocess.run(["xdotool", "getactivewindow"], text=True, capture_output=True)
        return result.stdout.strip() if result.returncode == 0 else ""

    def active_witness(pid):
        window_id = getactive()
        if not window_id.isdecimal():
            return None
        identity = subprocess.run(["xprop", "-id", window_id, "_NET_WM_PID"],
                                  text=True, capture_output=True)
        return window_id if (identity.returncode == 0 and
                             re.search(r"_NET_WM_PID[^\n]* = " + str(pid) + r"\s*$", identity.stdout, re.M)) else None
    witness = subprocess.Popen(["/usr/bin/python3", "-c", """
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
window = Gtk.Window(title="Ming QA Dock Focus Witness")
window.set_default_size(320, 150)
window.add(Gtk.Entry())
window.show_all()
window.present()
Gtk.main()
"""])
    try:
        window = wait(lambda: find("Ming QA Dock Focus Witness"), "visible focus witness")
        assert showing(window)
        previous = wait(lambda: active_witness(witness.pid), "witness started as the active X11 window")
        button = assert_button(app, "Ming 菜单")
        click_target(button)

        def mode_entry():
            application = dock_app()
            if application is None:
                return None
            entries = [n for n in descend(application) if showing(n)
                       and n.getRoleName() in ("menu item", "check menu item", "radio menu item")
                       and n.name == "用键盘操作任务栏"]
            assert len(entries) <= 1, "ambiguous keyboard mode menu entry"
            return entries[0] if entries else None

        time.sleep(.5)
        entry = mode_entry()
        if entry is not None:
            click_target(entry)
            menu_path = "a11y"
        else:
            point = read_keyboard_menu_pixels(button)
            fresh = read_keyboard_menu_pixels(button)
            assert point and fresh and max(abs(a - b) for a, b in zip(point, fresh)) <= 4, (
                "keyboard mode menu entry not exposed by AT-SPI or confirmed visually")
            subprocess.run(["xdotool", "mousemove", *map(str, fresh), "mousedown", "1",
                            "sleep", ".12", "mouseup", "1"], check=True)
            menu_path = "verified_visible_popup"

        def focused(label):
            def candidate():
                application = dock_app()
                return application is not None and any(
                    showing(n) and n.name == label and n.getState().contains(atspi.STATE_FOCUSED)
                    for n in descend(application))
            return wait(candidate, label + " has actual focus")

        focused("Ming 菜单")
        for key, label in (("Right", "搜索应用"), ("End", "快速设置"),
                           ("Right", "Ming 菜单"), ("Left", "快速设置"),
                           ("Home", "Ming 菜单")):
            subprocess.run(["xdotool", "key", key], check=True)
            focused(label)
        subprocess.run(["xdotool", "key", "Escape"], check=True)
        wait(lambda: getactive() == previous, "Escape restores the previous application")
        print("MING_QA_DOCK_KEYBOARD " + json.dumps(
            {"actual_accessibility_focus": True, "arrow_wrap": True, "home_end": True,
             "escape_restores_previous_window": True, "resolution": resolution,
             "menu_path": menu_path}), flush=True)
    finally:
        witness.terminate()
        witness.wait(timeout=4)


config = home / ".config/ming-os/weather-snapshot.json"
preferences = config.with_name("weather.json")
requests = home / "weather-requests"
requests.unlink(missing_ok=True)
preferences.unlink(missing_ok=True)
config.unlink(missing_ok=True)
assert not config.exists()
if width == 320:
    config.parent.mkdir(parents=True, exist_ok=True)
    preferences.write_text('{"mode":"city","city":"北京"}', encoding="utf-8")
    config.write_text(json.dumps({"version": 1, "city": "测试地点", "temperature_c": 17.4,
                                  "conditions": "晴", "source": "合成夹具", "observed_at": int(time.time())-12600}),
                      encoding="utf-8")
for fixture in labels.values():
    (home / f"{fixture}-launched").unlink(missing_ok=True)
fixture = Path(__file__).with_name("weather-fixture.py")
ready = home / "weather-portal-ready"
ready.unlink(missing_ok=True)
portal = subprocess.Popen(["/usr/bin/python3", str(fixture), "portal"])
wait(ready.is_file, "private weather portal registered")
children = [subprocess.Popen(["/usr/bin/python3", "-u", str(fixture), "desktop",
                              "offline" if width == 320 else "online",
                              str(assets / "ming-phone-desktop.py")]),
            subprocess.Popen(["/usr/bin/python3", "-u", str(assets / "ming-taskbar.py")]), portal]
try:
    desktop = wait(lambda: find("Ming 桌面"), "actual product Desktop window")
    x_dock, width_dock = wait(lambda: dock_geometry(children[1]), "actual mapped product Dock window")
    clock_label = datetime.datetime.now().strftime("%H:%M")
    wait(lambda: any(showing(n) and n.name == clock_label for n in descend(desktop)), "live clock visible")
    weather = assert_button(desktop, "天气设置与更新", True)
    assert ("已过时" in weather.name and "17°C" in weather.name) if width == 320 else "启用联网天气" in weather.name
    assert config.exists() == (width == 320)
    for label, file in labels.items():
        target = assert_button(desktop, label)
        click_target(target)
        wait((home / f"{file}-launched").is_file, label + " routed through desktop entry")
    click_target(weather)
    settings = wait(lambda: find("联网天气"), "actual weather configuration dialog")
    select = wait(lambda: next((n for n in descend(settings) if showing(n) and n.name == "天气定位方式"), None),
                  "actual location mode control")
    assert_button(settings, "保存并更新")
    if width == 1280:
        assert not requests.exists(), "opening settings must not send a request"
        click_target(select)
        subprocess.run(["xdotool", "key", "Home", "Down", "Return"], check=True)
        click_target(assert_button(settings, "保存并更新"))
        wait(lambda: "18°C" in assert_button(desktop, "天气设置与更新", True).name,
             "fresh station weather appears after system location authorization")
        assert json.loads(preferences.read_text())["mode"] == "auto"
        assert json.loads(config.read_text())["temperature_c"] == 18.1
        assert config.stat().st_mode & 0o077 == 0
        assert "39.924239" not in config.read_text()
    else:
        click_target(assert_button(settings, "取消"))
        assert "已过时" in assert_button(desktop, "天气设置与更新", True).name
        assert json.loads(config.read_text())["temperature_c"] == 17.4
    wait(lambda: not find("联网天气"), "weather dialog dismissed")
    wait(requests.is_file, "weather fixture query observed")
    assert requests.read_text().splitlines() == ["coarse_station_query"]
    assert width_dock == (1120 if width == 1280 else 304), width_dock
    assert 0 <= x_dock < x_dock + width_dock <= width
    frame = output / (resolution + ".png")
    subprocess.run(["import", "-window", "root", str(frame)], check=True)
    print("MING_QA_DESKTOP_GLANCE " + json.dumps({
        "resolution": resolution, "dock_width": width_dock, "fixture_weather_requests": 1,
        "clock": True, "weather_state": "stale after offline request" if width == 320 else "fresh after authorized system-location fixture", "launchers": list(labels), "frame_sha256": hashlib.sha256(frame.read_bytes()).hexdigest(),
    }, ensure_ascii=False), flush=True)
    if width == 1280:
        check_dock_keyboard(children[1])
finally:
    for child in children:
        child.terminate()
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=4)
