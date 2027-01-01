"""Launch real installed desktop entries as an unprivileged, offline user."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HOME = Path.home()
APPS = {
    "librecad": ("librecad.desktop", r"LibreCAD", "librecad", "drawing.dxf"),
    "thonny": ("org.thonny.Thonny.desktop", r"[Tt]honny", "thonny", "proof.py"),
}
PROOF = Path("/proof")


def call(*args, check=True):
    return subprocess.run(args, check=check, text=True, capture_output=True, timeout=8).stdout


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def wait(find, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = find()
        if value:
            return value
        time.sleep(.15)
    return None


def app_pid(pid, binary):
    cmdline = Path(f"/proc/{pid}/cmdline")
    try:
        return cmdline.stat().st_uid == 1100 and any(
            arg.rsplit(b"/", 1)[-1] == binary.encode()
            for arg in cmdline.read_bytes().split(b"\0")[:3])
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return False


def active(name_pattern, binary):
    for wid in call("xdotool", "search", "--onlyvisible", "--name", name_pattern, check=False).split():
        xprop = call("xprop", "-id", wid, "_NET_WM_PID", check=False)
        match = re.search(r"=\s*(\d+)", xprop)
        candidates = ([int(match[1])] if match else
                      [int(p.name) for p in Path("/proc").iterdir()
                       if p.name.isdecimal() and app_pid(p.name, binary)])
        if len(candidates) == 1 and app_pid(candidates[0], binary):
            geom = call("xdotool", "getwindowgeometry", "--shell", wid, check=False)
            w = re.search(r"^WIDTH=(\d+)", geom, re.M)
            h = re.search(r"^HEIGHT=(\d+)", geom, re.M)
            if w and h and int(w[1]) >= 500 and int(h[1]) >= 330:
                return wid, candidates[0]
    return None


def write_inputs():
    # Simple authored R12 DXF with one line; no media or user data.
    fields = ["0","SECTION","2","HEADER","9","$ACADVER","1","AC1009","0","ENDSEC","0","SECTION",
              "2","ENTITIES","0","LINE","8","0","10","0","20","0","30","0","11","40","21",
              "30","31","0","0","ENDSEC","0","EOF"]
    (HOME / "drawing.dxf").write_text("\n".join(fields) + "\n")
    (HOME / "proof.py").write_text("from pathlib import Path\n"
                                  "Path(__file__).with_name('fixture-ran').write_text(str(sum(range(10))))\n")


def app(name):
    desktop, title, binary, filename = APPS[name]
    path = Path("/usr/share/applications") / desktop
    require(path.is_file(), (name, "desktop missing"))
    # GIO starts an independent app which may inherit stdout/stderr. A
    # captured pipe waits for that app to exit even after gio has returned.
    with (PROOF / f"{name}-stderr.log").open("w") as log:
        subprocess.run(["gio", "launch", str(path), str(HOME / filename)],
                       check=True, timeout=8, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=log)
    found = wait(lambda: active(title, binary), 30)
    require(found, (name, "no stable visible app window"))
    wid, pid = found
    title_text = call("xdotool", "getwindowname", wid).strip()
    require(active(title, binary) == found, (name, "window identity changed"))
    if filename:
        wait(lambda: filename in call("xdotool", "getwindowname", wid, check=False), 5)
    receipt = dict(desktop=desktop, window=title_text, ordinary_user=True, launched=True,
                   file_title_matches=bool(filename and filename in call("xdotool", "getwindowname", wid, check=False)))
    if name == "thonny" and receipt["file_title_matches"]:
        call("xdotool", "windowactivate", "--sync", wid)
        call("xdotool", "key", "--clearmodifiers", "F5")
        spot = HOME / "fixture-ran"
        receipt["synthetic_python_ran"] = bool(wait(lambda: spot.is_file() and spot.read_text() == "45", 8))
    call("xdotool", "windowactivate", "--sync", wid)
    call("xdotool", "key", "--clearmodifiers", "Alt+F4")
    require(wait(lambda: not app_pid(pid, binary), 15), (name, "normal close not observed"))
    receipt["normal_close"] = True
    return receipt


def main():
    network = {p.name for p in Path("/sys/class/net").iterdir()}
    require(Path("/.dockerenv").is_file() and os.getuid() == 1100 and network == {"lo"},
            "requires the offline disposable normal-user Xvfb lab")
    write_inputs()
    # Use a fresh, isolated profile with basic application preferences already
    # chosen. No account or user agreement. Test ordinary workspace startup,
    # not either program's first-run language/unit wizard.
    thonny_profile = HOME / ".test-thonny"
    thonny_profile.mkdir(mode=0o700)
    (thonny_profile / "configuration.ini").write_text("[general]\nlanguage = en_US\nui_mode = regular\n")
    os.environ["THONNY_USER_DIR"] = str(thonny_profile)
    librecad_profile = HOME / ".config/LibreCAD"
    librecad_profile.mkdir(mode=0o700, parents=True)
    (librecad_profile / "LibreCAD.conf").write_text("[Startup]\nFirstLoad=false\n")
    openbox = subprocess.Popen(["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rows = {}
    result = PROOF / "desktop.json"
    try:
        require(wait(lambda: "_NET_SUPPORTING_WM_CHECK(WINDOW)" in
                     call("xprop", "-root", "_NET_SUPPORTING_WM_CHECK"), 8),
                "window manager unavailable")
        installed = json.loads((PROOF / "install.json").read_text())["apps"]
        for name in APPS:
            if not installed.get(name, {}).get("receipt", {}).get("ok"):
                continue
            try:
                rows[name] = app(name)
            except (RuntimeError, subprocess.SubprocessError) as error:
                rows[name] = {"launched_and_closed": False, "failure": str(error)}
            finally:
                result.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
        result.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
    finally:
        openbox.terminate()
        openbox.wait(timeout=8)


if __name__ == "__main__":
    main()
