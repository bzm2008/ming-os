"""Fresh-profile smoke test. Run only via ./run inside a disposable Debian container."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("media", HERE.parent / "media/playback.py")
media = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(media)  # reuse the loopback protocol client only
LANGPACK = "langpack-zh-CN@firefox-esr.mozilla.org"
EXTENSION = "ming-browser@ming-os"
START_PAGE = "若蘅浏览器 · 起始页"
LOCAL_PAGE = "MingLocalStartProbe"


def xdo(*args):
    return subprocess.check_output(["xdotool", *args], universal_newlines=True, timeout=5,
                                   stderr=subprocess.DEVNULL).strip()


def wait_for(probe, seconds=12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(.25)
    return None


def wm_identity(window):
    # Never log the title or contents of any window. The result we need is
    # the class bound to the real top-level window, not a launcher flag.
    observed = subprocess.check_output(
        ["xprop", "-id", window, "WM_CLASS"], universal_newlines=True, timeout=4, stderr=subprocess.DEVNULL)
    values = re.findall(r'"([^"]*)"', observed)
    return len(values) == 2 and values[1].casefold() == "ming-browser"


def window_for(pid):
    # Match the actual Firefox process on our own isolated X display only.
    try:
        windows = xdo("search", "--onlyvisible", "--pid", str(pid)).splitlines()
        return next((wid for wid in windows if "Firefox" in xdo("getwindowname", wid)), None)
    except subprocess.CalledProcessError:
        return None


@contextmanager
def launch(profile, *page):
    # No URL at all in the default test. Do not create, focus or navigate tabs
    # via WebDriver. Let Firefox choose its ordinary initial page on its own.
    profile.mkdir(mode=0o700)
    (profile / "user.js").write_text(
        'user_pref("marionette.port", 0);\n'
        'user_pref("remote.prefs.recommended", false);\n')
    launcher = Path("/usr/share/applications/ming-firefox.desktop").read_text().splitlines()
    if ("Exec=/usr/local/bin/ming-firefox --class ming-browser %U" not in launcher
            or "StartupWMClass=ming-browser" not in launcher):
        raise media.Failure("unexpected_packaged_launcher")
    with media.process("firefox-esr", "--class", "ming-browser", "--no-remote", "--new-instance", "--marionette",
                       "--profile", profile, *page) as child:
        marker = profile / "MarionetteActivePort"

        def ready():
            if child.poll() is not None:
                raise media.Failure("browser_exited")
            return marker.is_file() and marker.stat().st_size

        if not wait_for(ready, 45):
            raise media.Failure("browser_start_timeout")
        with socket.create_connection(("127.0.0.1", int(marker.read_text())), timeout=30) as sock, \
                sock.makefile("rwb") as stream:
            driver = media.Marionette(stream)
            caps = driver.command("NewSession")["capabilities"]
            if caps.get("moz:headless") or caps.get("acceptInsecureCerts"):
                raise media.Failure("unexpected_session")
            window = wait_for(lambda: window_for(caps["moz:processID"]))
            if not window:
                raise media.Failure("missing_firefox_window")
            xdo("windowfocus", "--sync", window)
            time.sleep(7)  # allow delayed add-on install handlers to finish
            yield driver, window


def addons(profile):
    try:
        entries = json.loads((profile / "extensions.json").read_text())["addons"]
    except (OSError, ValueError, KeyError):
        return {}
    return {item["id"]: item for item in entries if item.get("id") in (LANGPACK, EXTENSION)}


def tab_count(driver):
    handles = driver.command("GetWindowHandles")
    if not isinstance(handles, list):
        raise media.Failure("bad_window_handles")
    return len(handles)


def shortcut(window, keys, expected):
    xdo("windowfocus", "--sync", window)
    xdo("key", "--clearmodifiers", keys)
    time.sleep(.8)
    return bool(wait_for(lambda: expected in xdo("getwindowname", window)))


def default_start(home, info):
    profile = home / "first"
    with launch(profile) as (driver, window):
        items = addons(profile)
        lang = items.get(LANGPACK, {})
        info.update(window_identity=wm_identity(window),
                    language_pack_present=bool(lang), language_pack_active=lang.get("active") is True,
                    language_pack_user_disabled=lang.get("userDisabled") is True,
                    ruoheng_active=items.get(EXTENSION, {}).get("active") is True,
                    initial_tabs=tab_count(driver), start_title=START_PAGE in xdo("getwindowname", window))
        # The extension's own title is always Chinese. A built-in Firefox page
        # independently demonstrates which UI language actually loaded.
        info["chinese_ui"] = shortcut(window, "ctrl+shift+a", "附加组件管理器")
        info["tabs_before_ctrl_t"] = tab_count(driver)
        info["ctrl_t_title"] = shortcut(window, "ctrl+t", START_PAGE)
        info["tabs_after_ctrl_t"] = tab_count(driver)
        return (info["window_identity"] and info["language_pack_active"] and info["ruoheng_active"] and info["chinese_ui"]
                and info["initial_tabs"] == 1 and info["start_title"] and info["ctrl_t_title"]
                and info["tabs_after_ctrl_t"] == info["tabs_before_ctrl_t"] + 1)


def explicit_start(home, info):
    page = home / "probe.html"
    page.write_text(f'<!doctype html><meta charset="utf-8"><title>{LOCAL_PAGE}</title>')
    with launch(home / "explicit", page.as_uri()) as (driver, window):
        info.update(window_identity=wm_identity(window),
                    initial_tabs=tab_count(driver), explicit_title=LOCAL_PAGE in xdo("getwindowname", window),
                    explicit_url_preserved=driver.command("GetCurrentURL")["value"] == page.as_uri())
        info["alt_home_title"] = shortcut(window, "alt+Home", START_PAGE)
        info["tabs_after_alt_home"] = tab_count(driver)
        return (info["window_identity"] and info["initial_tabs"] == 1 and info["explicit_title"] and info["explicit_url_preserved"]
                and info["alt_home_title"] and info["tabs_after_alt_home"] == 1)


def evaluate(test, home):
    info = {"passed": False}
    try:
        info["passed"] = test(home, info)
        info["status"] = "passed" if info["passed"] else "failed"
    except media.Failure as exc:
        info["status"] = str(exc)
    except (TimeoutError, subprocess.TimeoutExpired):
        info["status"] = "timeout"
    except subprocess.CalledProcessError:
        info["status"] = "x11_failed"
    except Exception:
        info["status"] = "measurement_failed"
    return info


def main():
    home = Path.home()
    if (sys.platform != "linux" or os.getuid() == 0 or not Path("/.dockerenv").exists()
            or not home.match("/tmp/ming-start.????????") or home != Path(os.environ.get("TMPDIR", ""))
            or not os.environ.get("DISPLAY")):
        return {"passed": False, "status": "use_disposable_runner"}
    if not Path("/etc/firefox-esr/policies/policies.json").is_file():
        return {"passed": False, "status": "missing_image_policy"}
    first = evaluate(default_start, home)
    explicit = evaluate(explicit_start, home)
    passed = first["passed"] and explicit["passed"]
    return {"passed": passed, "status": "passed" if passed else "failed",
            "first": first, "explicit": explicit}


if __name__ == "__main__":
    result = main()
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["passed"] else 1)
