"""Run every text factor in a fresh private X server. Never inherit a user's display."""
from collections import Counter
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
HOME = Path("/home/mingscale")
PROOF = HOME / "proof"
SCREENS = ("1024x768", "1280x800", "1366x768", "1920x1080")
PERCENT = (100, 125, 150, 200)
LANES = ("system", "gtk-font")
MODES = ("compact", "normal")


def check_container():
    if not (sys.flags.isolated and Path("/.dockerenv").is_file()
            and os.getuid() == os.geteuid() != 0
            and pwd.getpwuid(os.getuid()).pw_name == "mingscale"
            and Path.home() == HOME and PROOF.is_dir() and not PROOF.is_symlink()
            and os.environ.get("MING_DISPOSABLE_SCALE") == "1"
            and os.environ.get("MING_SESSION_DISABLE_POWER_SYSCALL") == "1"
            and not any(os.getenv(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"))):
        raise SystemExit("Use the isolated Ming 27 scaling CI container only")


def launch(screen, percent, lane):
    tag = f"{screen}-{lane}-{percent}"
    folder = PROOF / tag
    folder.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=HOME, prefix="scale-") as sandbox:
        case = Path(sandbox)
        env = dict(os.environ, HOME=sandbox, XDG_RUNTIME_DIR=sandbox,
                   GSETTINGS_BACKEND="keyfile", GDK_BACKEND="x11", GTK_A11Y="none",
                   GSK_RENDERER="cairo", GDK_SCALE="1", MING_SCALE_CASE=tag)
        for key, name in (("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                          ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache")):
            (case / name).mkdir(mode=0o700)
            env[key] = str(case / name)
        try:
            command = ["xvfb-run", "-a", "-s", f"-screen 0 {screen}x24 -dpi 96 -nolisten tcp -noreset",
                       "dbus-run-session", "--", "/usr/bin/python3", "-IB", str(HERE / "probe.py"),
                       screen, str(percent), lane]
            result = subprocess.run(command, env=env, timeout=45, check=False)
            if result.returncode:
                raise RuntimeError(f"probe exit {result.returncode}")
            return json.loads((folder / "measurements.json").read_text())
        except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
            print(f"ERROR {tag} {exc}", flush=True)
            return {"case": tag, "error": str(exc)}


def compare(row, reference, percent):
    """Use rendered pixel metrics rather than configuration readback to score a factor."""
    names = reference["fonts"].keys()
    if row["fonts"].keys() != names or not names:
        raise ValueError("missing or changed font probes")
    ratios = {}
    for key in names:
        measured = row["fonts"][key]["sample_px"]
        original = reference["fonts"][key]["sample_px"]
        w, h = (new / old for old, new in zip(original, measured))
        want = percent / 100
        # Permit hinting/rounding. A fixed 1.0 cannot pass even the 1.25 case.
        matched = abs(h - want) <= .12 and abs(w - want) <= .12
        ratios[key] = {"width": round(w, 3), "height": round(h, 3), "tracks_target": matched}
    matched = [key for key in names if ratios[key]["tracks_target"]]
    if percent == 100:
        state = "baseline"
    elif len(matched) == len(ratios):
        state = "effective"
    elif matched:
        state = "partial"
    else:
        state = "unsupported"
    return {"state": state, "measured": ratios, "matched": matched,
            "unmatched": [key for key in names if key not in matched]}


def summarize(runs, dual, live):
    failures, rows = [], []
    for lane in LANES:
        for screen in SCREENS:
            base = runs[lane, screen, 100]
            for percent in PERCENT:
                item = runs[lane, screen, percent]
                if "error" in item or "error" in base:
                    failures.append(item["case"])
                    continue
                for mode in MODES:
                    entry = item["dock"][mode]
                    audit = compare(entry, base["dock"][mode], percent)
                    path = item["case"] + "/" + mode
                    if entry["violations"]:
                        failures.append(path)
                    rows.append(dict(case=path, screen=screen, mode=mode, percent=percent,
                                     lane=lane, layout="fail" if entry["violations"] else "pass",
                                     violations=entry["violations"], charts=entry["screenshots"], **audit))
                    print(path, rows[-1]["layout"], audit["state"], audit["matched"],
                          entry["violations"], flush=True)
    # A missing XSETTINGS bridge may leave a system preference unapplied. Never
    # count that as a pass. The separate GTK control must demonstrate actual change.
    for screen in SCREENS:
        for mode in MODES:
            for percent in PERCENT[1:]:
                if not any(case["screen"] == screen and case["mode"] == mode and
                           case["percent"] == percent and case["state"] in ("effective", "partial")
                           for case in rows):
                    failures.append(f"no measured font change {screen} {mode} {percent}")
    if len(rows) != len(SCREENS) * len(PERCENT) * len(LANES) * len(MODES):
        failures.append("incomplete matrix")
    if dual.get("error") or any(case["violations"] for case in dual.get("dock", {}).values()):
        failures.append("dual monitor probe failed")
    changes = live.get("live_changes", [])
    if live.get("error") or [row["percent"] for row in changes] != [100, 125, 150, 200, 100]:
        failures.append("missing live changes")
    for row in changes:
        if row["violations"]:
            failures.append("live switch at %d%%" % row["percent"])
        print("live switch", row["percent"], row.get("larger_labels"), row.get("reflow"),
              row["violations"], flush=True)
    summary = {
        "format": 1, "backend": "Debian 13 Xvfb / GTK 4 / X11 / Cairo",
        "scope": "Real Ming Shell widgets; synthetic app registry, network, battery and device readings.",
        "system": "org.gnome.desktop.interface text-scaling-factor; private keyfile; no settings daemon",
        "gtk-font": "Process-only GTK font DPI control. Does not demonstrate product settings propagation.",
        "units": "GDK_SCALE=1; fixed virtual X server DPI=96. No physical DPI or hardware claims.",
        "counts": {lane: dict(Counter(row["state"] for row in rows if row["lane"] == lane))
                   for lane in LANES},
        "layout_pass": sum(row["layout"] == "pass" for row in rows),
        "cases": rows, "dual_display": dual, "live": live, "failures": failures,
    }
    (PROOF / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print("Measured", summary["counts"], "layout", summary["layout_pass"], "of", len(rows),
          "dual", dual.get("dual_status"), "failures", failures, flush=True)
    return bool(failures)


def main():
    check_container()
    runs = {}
    for screen in SCREENS:
        for lane in LANES:
            for percent in PERCENT:
                runs[lane, screen, percent] = launch(screen, percent, lane)
    dual = launch("2304x800", 100, "dual")
    live = launch("1280x800", 100, "live")
    return int(summarize(runs, dual, live))


if __name__ == "__main__":
    sys.exit(main())
