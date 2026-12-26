"""Observe only the foreground window of one isolated X session. Decline only the optional OBS configuration wizard."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


# The fixture name is deliberately present in document/page titles.
APPS = {
    "libreoffice": (["libreoffice", "--writer", "--norestore", "--nologo"],
                    r"libreoffice|soffice", r".+LibreOffice Writer$"),
    "firefox-esr": (["firefox-esr", "--no-remote", "--new-instance"],
                    r"firefox", r"MingProbe.*Firefox"),
    "vlc": (["vlc", "--no-metadata-network-access", "--no-qt-privacy-ask"], r"vlc", r"^VLC media player$"),
    "obs-studio": (["obs"], r"obs", r"^OBS \d+.*Profile:.*Scenes:"),
    "gimp": (["gimp"], r"gimp", r"MingProbe.*GIMP"),
    "inkscape": (["inkscape"], r"inkscape", r"MingProbe.*Inkscape"),
}
FILES = {
    "firefox-esr": ("html", "<title>MingProbe</title><p>MingProbe</p>"),
    "gimp": ("ppm", "P3\n1 1\n255\n50 100 200\n"),
    "inkscape": ("svg", '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"/>'),
}


def inspect(*args):
    return subprocess.run(args, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=3, errors="replace").stdout


def foreground():
    active = re.search(r"0x[\da-f]+", inspect("xprop", "-root", "_NET_ACTIVE_WINDOW"))
    if not active or active[0] == "0x0":
        return None
    props = inspect("xprop", "-id", active[0], "_NET_WM_NAME", "WM_NAME", "WM_CLASS",
                    "_NET_WM_WINDOW_TYPE", "WM_TRANSIENT_FOR", "_NET_WM_STATE")
    info = inspect("xwininfo", "-id", active[0])
    if "Map State: IsViewable" not in info:
        return None
    title = re.search(r'^(?:_NET_WM_NAME|WM_NAME)\(.*?\) = "(.*)"', props, re.M)
    klass = re.search(r"^WM_CLASS\(.*?\) = (.*)", props, re.M)
    width = re.search(r"Width: (\d+)", info)
    height = re.search(r"Height: (\d+)", info)
    if not width or not height:
        return None
    return {"width": int(width[1]), "height": int(height[1]), "id": active[0], "title": title[1][:160] if title else "",
            "class": klass[1][:100] if klass else "",
            "types": re.findall(r"_NET_WM_WINDOW_TYPE_(\w+)", props),
            "transient": bool(re.search(r"WM_TRANSIENT_FOR.*# 0x|_NET_WM_STATE_MODAL", props))}


def classify(name, window):
    title = window["title"]
    if re.search(r"license agreement|terms of use|privacy|wizard|welcome|tip of the day", title, re.I):
        return "first_run_prompt"
    if "SPLASH" in window["types"]:
        return "splash"
    if window["transient"] or "DIALOG" in window["types"]:
        return "dialog"
    _, expected_class, expected_title = APPS[name]
    if (window["width"] >= 300 and window["height"] >= (80 if name == "vlc" else 200)
            and window["types"] in ([], ["NORMAL"]) and re.search(expected_class, window["class"], re.I)
            and re.search(expected_title, title, re.I)):
        return "main_window"
    return "unconfirmed_window"


def observe(name, app):
    last = None
    since = start = time.monotonic()
    seen = []
    skipped_wizard = False
    while time.monotonic() - start < 45:
        window = foreground()
        status = classify(name, window) if window else "no_window"
        if window and window != last and len(seen) < 12:
            seen.append(dict(window, status=status))
        if last != window:
            since = time.monotonic()
            last = window
        if (name == "obs-studio" and not skipped_wizard and status == "first_run_prompt"
                and window["class"] == '"obs", "obs"' and window["title"] == "Auto-Configuration Wizard"
                and window["transient"] and time.monotonic() - since >= 1.5 and foreground()==window):
            # ESC only. Do not choose streaming, licensing or account options.
            subprocess.run(["xdotool", "key", "Escape"], check=True, timeout=4)
            skipped_wizard = True
        if app.poll() is not None:
            status = "process_exited"
            break
        if status == "main_window" and time.monotonic() - since >= 5:
            break
        time.sleep(0.5)
    else:
        if status == "main_window":
            status = "unstable_window"
    return {"status": status, "declined_setup": skipped_wizard, "metadata_disabled": name == "vlc", "main_window": status == "main_window", "windows": seen,
            "stable_seconds": round(time.monotonic() - since, 1), "exit_code": app.poll()}


def main(name):
    if (not os.getuid() or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("MING_APT_DISPOSABLE") != "1" or not Path("/.dockerenv").is_file()
            or Path("/etc/debian_version").read_text().split(".")[0].strip() != "13"
            or Path.home() != Path("/home") / ("probe-" + name)):
        raise SystemExit(2)
    os.chdir(Path.home())
    args = list(APPS[name][0])
    if name in FILES:
        suffix, contents = FILES[name]
        fixture = Path.home() / ("MingProbe." + suffix)
        fixture.write_text(contents)
        args.append(fixture.as_uri() if name == "firefox-esr" else str(fixture))
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with subprocess.Popen(["openbox"], **quiet) as wm:
        try:
            for _ in range(50):
                if "0x" in inspect("xprop", "-root", "_NET_SUPPORTING_WM_CHECK"):
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("wm_start_failed")
            with subprocess.Popen(args, start_new_session=True, **quiet) as app:
                try:
                    result = observe(name, app)
                finally:
                    try:
                        os.killpg(app.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        finally:
            wm.kill()
    print("MING_WINDOW", json.dumps(result))


if __name__ == "__main__":
    main(sys.argv[1])
