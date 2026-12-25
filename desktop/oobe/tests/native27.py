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


def check(method):
    with tempfile.TemporaryDirectory(prefix="ming-welcome-") as directory:
        home = Path(directory)
        config = home / "config/ming/settings.json"
        config.parent.mkdir(parents=True)
        original = {"appearance": {"theme": "dark", "user_wallpaper": "unchanged"},
                    "dock": {"visible": True}, "care": {"enabled": True}}
        config.write_text(json.dumps(original), encoding="utf-8")
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / "config"),
                   XDG_STATE_HOME=str(home / "state"), XDG_CACHE_HOME=str(home / "cache"),
                   GTK_A11Y="none", GDK_BACKEND="x11", PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.Popen([OOBE], env=env)
        try:
            window = xdo("search", "--sync", "--onlyvisible", "--name", "^欢迎使用 Ming OS$").splitlines()[-1]
            xdo("windowfocus", "--sync", window)
            time.sleep(.55)
            width, height = map(int, xdo("getdisplaygeometry").split())
            compact = width < 1200 or height < 800
            w = min(1120, width - (64 if compact else 80))
            h = min(670, height - 54)
            right = (width - w) // 2 + (round(.48 * w) if width >= 900 else 0)
            x = right + (34 if compact else 57) + 42
            y = (height + h) // 2 - (98 if compact else 122)
            if method == "click":
                capture("welcome")
                xdo("mousemove", x, y, "click", 1)
            elif method == "full":
                # Start -> time zone -> appearance -> care -> storage -> done -> desktop.
                for i in range(6):
                    xdo("key", "Return")
                    time.sleep(.40)
                    if i == 1:
                        capture("welcome-theme")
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
