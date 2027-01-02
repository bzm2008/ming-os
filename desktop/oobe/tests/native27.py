#!/usr/bin/env python3
"""Independent, offline X11 test for Ming 27 first login (fresh private HOME).

MING_UI_EVIDENCE_DIR=/tmp/welcome GSK_RENDERER=cairo xvfb-run -a \
    -s '-screen 0 1024x768x24' dbus-run-session -- python3 desktop/oobe/tests/native27.py
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


OOBE = os.environ.get("MING_OOBE_BIN") or str(Path(__file__).resolve().parents[1] / "ming-oobe")


def xdo(*args):
    return subprocess.check_output(["xdotool", *map(str, args)], universal_newlines=True, timeout=8).strip()


def capture(name):
    target = os.environ.get("MING_UI_EVIDENCE_DIR")
    if target:
        folder = Path(target)
        folder.mkdir(parents=True, exist_ok=True)
        subprocess.run(["import", "-window", "root", str(folder / (name + ".png"))],
                       check=True, timeout=12)


def focus_welcome():
    window = xdo("search", "--sync", "--onlyvisible", "--name", "^欢迎使用 Ming OS$").splitlines()[-1]
    xdo("windowfocus", "--sync", window)
    time.sleep(.55)


def wait_for_page(progress, expected):
    stop = time.monotonic() + 4
    while time.monotonic() < stop:
        if progress.is_file() and json.loads(progress.read_text()).get("page") == expected:
            time.sleep(.12)
            return
        time.sleep(.05)
    raise AssertionError("Welcome did not reach " + expected)


def check(method):
    with tempfile.TemporaryDirectory(prefix="ming-welcome-") as directory:
        home = Path(directory)
        config = home / "config/ming/settings.json"
        config.parent.mkdir(parents=True)
        original = {"appearance": {"theme": "dark", "user_wallpaper": "unchanged"},
                    "dock": {"visible": True}, "care": {"enabled": True}}
        config.write_text(json.dumps(original), encoding="utf-8")
        progress = home / "state/ming/oobe-progress.json"
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / "config"),
                   XDG_STATE_HOME=str(home / "state"), XDG_CACHE_HOME=str(home / "cache"),
                   XDG_DATA_HOME=str(home / "data"),
                   GTK_A11Y="none", GDK_BACKEND="x11", PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.Popen([OOBE], env=env)
        try:
            focus_welcome()
            width, height = map(int, xdo("getdisplaygeometry").split())
            compact = width < 1200 or height < 800
            w = min(996, width - (64 if compact else 80))
            h = min(596, height - 54)
            right = (width - w) // 2 + (round(.48 * w) if width >= 900 else 0)
            x = right + (34 if compact else 50) + 42
            y = (height + h) // 2 - (93 if compact else 107)
            if method == "click":
                capture("welcome")
                xdo("mousemove", x, y, "click", 1)
            elif method == "full":
                # No network, browser or account access. "account" is the legacy storage page ID.
                for page in ("language", "timezone", "theme", "care", "account", "scallion", "quickstart"):
                    xdo("key", "Return")
                    wait_for_page(progress, page)
                    if page == "timezone":
                        xdo("key", "alt+Left")
                        wait_for_page(progress, "language")
                        xdo("key", "Return")
                        wait_for_page(progress, "timezone")
                    elif page == "theme":
                        capture("welcome-theme")
                    elif page == "scallion":
                        capture("welcome-scallion")
                        xdo("key", "alt+Left")
                        wait_for_page(progress, "account")
                        proc.terminate()
                        proc.wait(timeout=5)
                        assert not json.loads(config.read_text())["oobe"].get("completed")
                        proc = subprocess.Popen([OOBE], env=env)
                        focus_welcome()
                        wait_for_page(progress, "account")
                        xdo("key", "Return")
                        wait_for_page(progress, "scallion")
                    elif page == "quickstart":
                        capture("welcome-quickstart")
                xdo("key", "Return")
                wait_for_page(progress, "done")
                assert json.loads(config.read_text())["oobe"]["completed"] is True
                xdo("key", "Return")
            else:
                xdo("key", method)
            assert proc.wait(timeout=5) == 0
            data = json.loads(config.read_text())
            assert data["oobe"]["completed"] is True and data["oobe"]["completed_version"]
            assert data["oobe"]["language"] == "zh-CN"
            if method == "full":
                assert data["oobe"]["timezone"] == "Asia/Shanghai"
                assert data["oobe"]["care_choice"] is True
                assert data["oobe"]["theme_choice"] == "dark"
            else:
                assert data["appearance"] == original["appearance"]
            assert data["dock"] == original["dock"]
            assert data["care"] == original["care"]
            assert "account_created" not in data["oobe"]
            assert subprocess.check_output([OOBE, "--print-next-step"], env=env, universal_newlines=True).strip() == "done"
            print("welcome27 OK", method, width, height, "skip", x, y)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


if __name__ == "__main__":
    for mode in ("click", "Escape", "alt+s", "full"):
        check(mode)
