#!/usr/bin/env python3
"""Drive built-in desktop entries in the disconnected, disposable X11 QA guest."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time


def baseline():
    spec = importlib.util.spec_from_file_location(
        "installed_baseline", Path(__file__).with_name("run-installed-workload.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def window(base, title, path, timeout=36):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        matches = []
        for line in base.cmd("wmctrl", "-lp").splitlines():
            row = line.split(None, 4)
            if len(row) != 5 or not re.fullmatch(r"0x[0-9a-fA-F]+", row[0]) or not row[2].isdigit() or title not in row[4]:
                continue
            try:
                proc = Path("/proc") / row[2]
                if proc.stat().st_uid != os.getuid():
                    continue
                args = (proc / "cmdline").read_bytes().split(b"\0")
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            if path.encode() in args:
                matches.append(row[0])
        if len(matches) > 1:
            raise RuntimeError("ambiguous installed app window")
        if matches:
            return matches[0]
        time.sleep(.4)
    raise RuntimeError("installed app window not found")


def action(base, wid, *args):
    base.cmd("wmctrl", "-ia", wid)
    time.sleep(.35)
    raw = base.cmd("xprop", "-root", "_NET_ACTIVE_WINDOW")
    active = re.search(r"0x[0-9a-fA-F]+", raw)
    if active is None or int(active[0], 16) != int(wid, 16):
        raise RuntimeError("active window changed before synthetic input")
    base.cmd("xdotool", *args)


def main(out):
    base = baseline()
    build = base.installed_build()
    if os.getuid() == 0 or os.environ.get("XDG_SESSION_TYPE") != "x11" or os.environ.get("WAYLAND_DISPLAY"):
        raise RuntimeError("requires the unprivileged installed X11 QA session")
    out.mkdir(mode=0o700)
    inbox = out / "MING-QA-UTILITY"
    inbox.mkdir()
    fixtures = {"AlphaLedger.txt": b"fabricated document A\n", "BetaNotes.txt": b"fabricated document B\n"}
    for name, data in fixtures.items():
        (inbox / name).write_bytes(data)
    from gi.repository import Gio
    calc_entry = Gio.DesktopAppInfo.new("ming-calculator.desktop")
    files_entry = Gio.AppInfo.get_default_for_type("inode/directory", False)
    calc = "/usr/local/lib/ming-os/ming-calculator/main.py"
    files = "/usr/local/lib/ming-os/ming-files.py"
    if calc_entry is None or calc_entry.get_id() != "ming-calculator.desktop":
        raise RuntimeError("installed calculator desktop entry not registered")
    if calc not in (calc_entry.get_commandline() or "").split():
        raise RuntimeError("calculator entry does not name expected native executable")
    if files_entry is None or files_entry.get_id() != "ming-files.desktop":
        raise RuntimeError("default directory association does not point to Ming Files")
    cwin = fwin = None
    try:
        if not calc_entry.launch([], None):
            raise RuntimeError("calculator desktop entry launch was refused")
        cwin = window(base, "铭算计算器", calc)
        action(base, cwin, "key", "--clearmodifiers", "ctrl+l")
        action(base, cwin, "type", "--clearmodifiers", "--", "0.1+0.2")
        action(base, cwin, "key", "--clearmodifiers", "Return")
        # Observation windows only. The host requires actual rendered evidence
        # separately; advancing the script cannot by itself mark a step passed.
        time.sleep(22)
        action(base, cwin, "key", "--clearmodifiers", "ctrl+l")
        action(base, cwin, "type", "--clearmodifiers", "--", "1/0")
        action(base, cwin, "key", "--clearmodifiers", "Return")
        time.sleep(22)
        base.cmd("wmctrl", "-ic", cwin)
        cwin = None

        if not files_entry.launch([Gio.File.new_for_path(str(inbox))], None):
            raise RuntimeError("Ming Files did not accept the fabricated directory")
        fwin = window(base, "Ming 文件", files)
        time.sleep(22)
        action(base, fwin, "key", "--clearmodifiers", "ctrl+f")
        action(base, fwin, "type", "--clearmodifiers", "--", "AlphaLedger")
        action(base, fwin, "key", "--clearmodifiers", "Return")
        time.sleep(22)
        action(base, fwin, "key", "--clearmodifiers", "ctrl+f", "ctrl+a", "BackSpace")
        time.sleep(22)
        if sorted(p.name for p in inbox.iterdir()) != sorted(fixtures):
            raise RuntimeError("unexpected synthetic file names")
        for name, contents in fixtures.items():
            if hashlib.sha256((inbox / name).read_bytes()).digest() != hashlib.sha256(contents).digest():
                raise RuntimeError("synthetic input file changed")
        (out / "receipt.json").write_text(json.dumps({"build_id": build, "files_unchanged": True}) + "\n")
    finally:
        for wid in (cwin, fwin):
            if wid:
                base.cmd("wmctrl", "-ic", wid)
    print("MING QA UTILITY GUEST OK", flush=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("expected a new output directory")
        main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print(f"MING QA UTILITY GUEST FAILED {type(exc).__name__}: {str(exc)[:140]}", flush=True)
        sys.exit(1)
