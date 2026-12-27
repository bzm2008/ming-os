"""Verify GTK-created window identities, with one private Xvfb display and no user files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"desktop/shell"))
from ming_shell import dock, dock_model as model

APPS = ROOT / "apps"
PYTHON = "/usr/bin/python3"
TOOLS = [PYTHON, "-IB", str(APPS/"ming-tools/main.py"), "--page"]
PAGES = ["photos", "notes", "calendar", "video", "archive", "print", "photos"]


def viewable(pid):
    raw = subprocess.run(["xdotool", "search", "--onlyvisible", "--pid", str(pid)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4)
    return [int(xid) for xid in raw.stdout.splitlines() if xid.isdigit()]


def inspect(display, lib, entries, proc, stem, history, first=None):
    expected = dock.derive_app_id(stem)
    until = time.monotonic()+14
    seen = set()
    while time.monotonic()<until:
        if proc.poll() is not None:
            raise RuntimeError("application exited: " + stem)
        for xid in viewable(proc.pid):
            instance, klass = dock.read_wm_class(display, lib, xid)
            if not instance or not klass:
                continue
            seen.add((instance[:40], klass[:40]))
            title = dock._read_tool_title(display, lib, xid, set()) if model.is_ming_tools(instance, klass) else ""
            window = model.WindowInfo(xid, wm_instance=instance, wm_class=klass, title=title)
            key = model.resolve_window_app(window, entries)
            if key != expected:
                continue
            assert first is None or first == xid, "tools must share one window"
            pins = [(expected, stem+".desktop")]
            items = model.build_dock_items(pins, [window], entries, active_xid=xid)
            matches = [item for item in items if item.running]
            assert len(matches)==1 and matches[0].key == expected and matches[0].pinned
            history.append(dict(target=stem, resolved=key, exact=True, same_window=first==xid if first else None))
            return xid
        time.sleep(.20)
    # This display is dedicated to the four test applications. Never print titles.
    print("Unmatched isolated window classes", stem, sorted(seen), flush=True)
    raise RuntimeError("missing native app match: " + stem)


def main():
    assert (__debug__ and Path("/.dockerenv").exists() and os.geteuid()!=0
            and os.environ.get("MING_SETTINGS_GTK_SMOKE")=="1" and os.environ["GDK_BACKEND"]=="x11"
            and os.environ.get("DISPLAY","").startswith(":") and Path.home()==Path("/home/mingci"))
    history = []
    lib = dock._xlib()
    display = lib.XOpenDisplay(None)
    assert display
    entries = dock.read_desktop_entries([str(APPS/name) for name in ("ming-recorder", "ming-tools", "papyrus")])
    entries.append(model.parse_desktop("[Desktop Entry]\nType=Application\nName=终端\nExec=ming-term\nStartupWMClass=ming-terminal\n",
                                       app_id=dock.derive_app_id("ming-terminal"), desktop_file="ming-terminal.desktop"))
    samples = [
        ("ming-recorder", [PYTHON, "-B", str(APPS/"ming-recorder/main.py")], ROOT),
        ("papyrus-workbench", [PYTHON, "-B", "-m", "workbench"], APPS/"papyrus"),
        ("ming-terminal", [PYTHON, "-B", str(ROOT/"desktop/terminal/ming-term")], ROOT),
        ("ming-photos", TOOLS+[PAGES[0]], ROOT),
    ]
    for name, args, base in samples:
        print("Checking", name, flush=True)
        with subprocess.Popen(args, cwd=base, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL) as proc:
            try:
                xid = inspect(display, lib, entries, proc, name, history)
                if name=="ming-photos":
                    for page in PAGES[1:]:
                        subprocess.run(TOOLS+[page], check=True, timeout=8, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                        inspect(display, lib, entries, proc, "ming-"+page, history, xid)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
    assert len(history)==10
    dest = Path(os.environ["MING_UI_EVIDENCE_DIR"])/"dock-identities.json"
    dest.write_text(json.dumps(dict(passed=True, observations=history), indent=2)+"\n")
    print("Native GTK window class and page routing passed", flush=True)


if __name__=="__main__":
    main()
