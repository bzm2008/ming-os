#!/usr/bin/env python3
"""Real GTK component smoke on Debian 13; not a stock installed VM."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
from gi.repository import Gio
from installed_utility_gates import both_files, filtered, decimal_result, division_error
from native_utilities import window, action


def cmd(*args):
    return subprocess.check_output(args, text=True, timeout=15)

def observe(phase, predicate, xid, out):
    raw = ""
    deadline = time.monotonic() + 38
    picture = out / f"{phase}.png"
    while time.monotonic() < deadline:
        cmd("import", "-window", xid, str(picture))
        # Keep the evidence hash on the raw frame. Downstream OCR also
        # reads an upscaled contrast-normalized copy of the same pixels.
        enhanced = out / f"{phase}-ocr.png"
        cmd("convert", str(picture), "-alpha", "remove", "-colorspace", "Gray",
            "-resize", "185%", "-contrast-stretch", "0.7%x0.7%", str(enhanced))
        for sample, mode in ((enhanced, 11), (picture, 11), (enhanced, 6)):
            raw = cmd("tesseract", str(sample), "stdout", "-l", "chi_sim+eng", "--psm", str(mode), "--dpi", "150")
            if predicate(raw):
                print("MING_QA_COMPONENT_OBSERVATION " + json.dumps({
                    "phase": phase, "frame_sha256": hashlib.sha256(picture.read_bytes()).hexdigest(),
                    "observed_text": " ".join(raw.split())[:400],
                }, ensure_ascii=False), flush=True)
                return
        time.sleep(.45)
    raise RuntimeError(f"{phase}: observed: {raw[:650]}")


def main():
    if os.getuid() != 65534 or os.environ.get("XDG_SESSION_TYPE") != "x11":
        raise RuntimeError("isolated graphical session required")
    os.environ["OMP_THREAD_LIMIT"] = "1"
    calc_path = "/usr/local/lib/ming-os/ming-calculator/main.py"
    files_path = "/usr/local/lib/ming-os/ming-files.py"
    calc = Gio.DesktopAppInfo.new("ming-calculator.desktop")
    files = Gio.AppInfo.get_default_for_type("inode/directory", False)
    if not calc or calc.get_id() != "ming-calculator.desktop" or not files or files.get_id() != "ming-files.desktop":
        raise RuntimeError("Gio associations not confirmed")
    if calc_path not in calc.get_commandline().split() or "/usr/local/bin/ming-files" not in files.get_commandline().split():
        raise RuntimeError("unexpected registered app executables")
    base = SimpleNamespace(cmd=cmd)
    out = Path.home()
    folder = out / "Synthetic inbox"
    folder.mkdir()
    fixture = {"AlphaLedger.txt": b"fabricated input A\n", "BetaNotes.txt": b"fabricated input B\n"}
    for name, contents in fixture.items():
        (folder / name).write_bytes(contents)
    c, f = None, None
    try:
        if not calc.launch([], None):
            raise RuntimeError("calculator launch failed")
        c = window(base, "铭算计算器", calc_path)
        for phase, expression, gate in (("decimal", "0.1+0.2", decimal_result),
                                        ("division-by-zero", "1/0", division_error)):
            action(base, c, "key", "--clearmodifiers", "ctrl+l")
            action(base, c, "type", "--clearmodifiers", "--", expression)
            action(base, c, "key", "--clearmodifiers", "Return")
            observe(phase, gate, c, out)
        cmd("wmctrl", "-ic", c)
        c = None
        if not files.launch([Gio.File.new_for_path(str(folder))], None):
            raise RuntimeError("directory open failed")
        f = window(base, "Ming 文件", files_path)
        observe("directory", both_files, f, out)
        action(base, f, "key", "--clearmodifiers", "ctrl+f")
        action(base, f, "type", "--clearmodifiers", "--", "AlphaLedger")
        action(base, f, "key", "--clearmodifiers", "Return")
        observe("directory-filtered", filtered, f, out)
        action(base, f, "key", "--clearmodifiers", "ctrl+f", "ctrl+a", "BackSpace")
        observe("directory-cleared", both_files, f, out)
        if {p.name: p.read_bytes() for p in folder.iterdir()} != fixture:
            raise RuntimeError("synthetic files changed")
        print("MING_QA_COMPONENT_UTILITIES_PASS scope=debian13-4GiB-container-not-installed-vm", flush=True)
    finally:
        for wid in (c, f):
            if wid:
                subprocess.run(["wmctrl", "-ic", wid], check=False, timeout=8)


if __name__ == "__main__":
    main()
