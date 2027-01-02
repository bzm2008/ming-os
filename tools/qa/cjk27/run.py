"""Run Xvfb cases without network, host display, accounts or persistent preferences."""
import hashlib
import itertools
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
OUT = Path("/proof")
BASE = "840c035ac465630abb3e45ed395cd2292239c8bb"
SCREENS = ("1366x768", "1920x1080")
FACTORS = (100, 125, 150, 200)
PAGES = ("start", "settings")
SOURCES = ("c04", "current")


def run_case(screen, percent, page, source):
    tag = f"{screen}-{percent}-{page}-{source}"
    folder = OUT / tag
    folder.mkdir()
    with tempfile.TemporaryDirectory(prefix="cjk-", dir="/tmp") as home:
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, GTK_A11Y="none",
                   GSETTINGS_BACKEND="keyfile", GDK_BACKEND="x11", GSK_RENDERER="cairo",
                   GDK_SCALE="1", XDG_DATA_HOME=home + "/data", XDG_CACHE_HOME=home + "/cache",
                   XDG_CONFIG_HOME=home + "/config", XDG_STATE_HOME=home + "/state")
        for name in ("data", "cache", "config", "state"):
            (Path(home) / name).mkdir()
        with (folder / "process.log").open("w") as log:
            subprocess.run(["xvfb-run", "-a", "-s", f"-screen 0 {screen}x24 -dpi 96 -nolisten tcp",
                            "dbus-run-session", "--", "/usr/bin/python3", "-IB", str(HERE / "probe.py"),
                            screen, str(percent), page, source], env=env, check=True, timeout=18,
                           stdout=log, stderr=subprocess.STDOUT)
        return json.loads((folder / "evidence.json").read_text())


def main():
    if not (sys.flags.isolated and Path("/.dockerenv").is_file() and not os.getenv("DISPLAY")
            and os.getuid() != 0 and pwd.getpwuid(os.getuid()).pw_name == "mingcjk"
            and os.environ.get("MING_SESSION_DISABLE_POWER_SYSCALL") == "1"
            and len(sys.argv) == 3 and sys.argv[1] == BASE and re.fullmatch("[0-9a-f]{40}", sys.argv[2])):
        raise SystemExit("Disposable Debian CJK lab only")
    notes = {"source": dict(zip(SOURCES, sys.argv[1:])), "display": "Debian 13 Xvfb, GTK4 cairo, 96dpi",
             "scope": "synthetic labels, real GTK4 pages, no compositor, not an ISO or hardware test",
             "cases": {}, "problems": []}
    names = ("fonts-noto-cjk", "fontconfig", "libfreetype6", "libpango-1.0-0", "libgtk-4-1", "libadwaita-1-0")
    notes["packages"] = subprocess.check_output(["dpkg-query", "-W", *names], universal_newlines=True).splitlines()
    for screen, percent, page, source in itertools.product(SCREENS, FACTORS, PAGES, SOURCES):
        tag = f"{screen}-{percent}-{page}-{source}"
        try:
            result = run_case(screen, percent, page, source)
            sizes = [font["px"] for label in result["labels"] for font in label["runs"]]
            row = {"font_px": sizes, "errors": result["errors"], "screenshot": f"{tag}/page.png"}
            # C04 shipped 13 px launcher names. The release should match
            # the 15 px Settings labels without double-scaling fractional sizes.
            wanted = (13 if source == "c04" and page == "start" else 15) * percent / 100
            if not sizes or any(abs(px - wanted) > .1 for px in sizes):
                row["errors"].append(f"expected {wanted:g}px, measured {sizes}")
            if percent != 100:
                initial = notes["cases"][f"{screen}-100-{page}-{source}"]["font_px"]
                if not initial or not sizes or any(abs(px / initial[0] - percent / 100) > .085 for px in sizes):
                    row["errors"].append("effective Pango size did not track the requested scale")
            if row["errors"]:
                notes["problems"].append(tag)
        except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
            row = {"error": str(exc)}
            notes["problems"].append(tag)
            print((OUT / tag / "process.log").read_text()[-1800:], flush=True)
        print(tag, row, flush=True)
        notes["cases"][tag] = row
        (OUT / "summary.json").write_text(json.dumps(notes, ensure_ascii=False, indent=2) + "\n")
    with (OUT / "SHA256SUMS").open("w") as manifest:
        for path in sorted(OUT.rglob("*")):
            if path.is_file() and path.name != "SHA256SUMS":
                print(hashlib.sha256(path.read_bytes()).hexdigest(), " " + str(path.relative_to(OUT)), file=manifest)
    if notes["problems"]:
        raise SystemExit("See summary.json for failed cases")


if __name__ == "__main__":
    main()
