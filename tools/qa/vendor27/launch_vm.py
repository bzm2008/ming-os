#!/usr/bin/env python3
"""Exercise installed packages in the test desktop, between Store transactions.

Requires a disposable QEMU/KVM guest, a new verified Store install in this
user session and explicit launch permission. Does not authorize installation,
accept dialogs, send keys, kill processes, change application flags or log in.
"""
import argparse
import json
import os
import pathlib
import re
import runpy
import subprocess
import tempfile


HERE = pathlib.Path(__file__).resolve().parent
DRIVER = runpy.run_path(str(HERE / "fixture_user.py"))
CHECK = DRIVER["CHECK"]


def exercise(app, report):
    if (os.geteuid() < 1000 or not os.environ.get("DISPLAY")
            or CHECK["run"]("systemd-detect-virt", "--vm") not in ("kvm", "qemu")):
        raise RuntimeError("use_disposable_vm_desktop_user")
    catalog = json.loads(CHECK["CATALOG"].read_text())
    item = next(row for row in catalog["applications"] if row["app_id"] == app)
    if (report.get("ok") is not True or report.get("schema") != CHECK["SCHEMA"]
            or report.get("app") != app or report.get("sha256") != item["identity"]["sha256"]
            or [s["stage"] for s in report["steps"]] != ["before", "installed"]):
        raise RuntimeError("expected_current_store_install")
    report["ok"] = False
    # Recheck the real user-side receipt and package, not just an input file.
    installed = CHECK["readback"](app, "installed", item, report["steps"][:1])
    if installed["store_events"] != report["steps"][1]["store_events"]:
        raise RuntimeError("install_receipt_changed")
    owned = set(CHECK["run"]("dpkg-query", "-L", item["package_name"]).splitlines())
    desktop = pathlib.Path("/usr/share/applications") / item["desktop_ids"][0]
    if re.search(r"(?m)^Exec=.*(?:--no-sandbox|--disable-setuid-sandbox)", desktop.read_text()):
        raise RuntimeError("unsafe_desktop_flags")
    report["windows"] = {}
    with tempfile.TemporaryFile() as log:
        try:
            for opened, closed in (("first", "closed"), ("reopened", "exited")):
                report["windows"][opened] = {}

                def record_window():
                    report["steps"].append(CHECK["readback"](app, opened, item, report["steps"]))

                DRIVER["launch_once"](app, desktop, owned, report["windows"][opened], log,
                                      on_visible=record_window)
                report["steps"].append(CHECK["readback"](app, closed, item, report["steps"]))
                if app == "qq" and not report["windows"][opened].get("renderer_restricted"):
                    raise RuntimeError("renderer_restrictions_unverified")
        finally:
            report["diagnostics"] = DRIVER["classify"](log)
    report["ok"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, choices=CHECK["PREFIXES"])
    parser.add_argument("--previous", required=True, type=pathlib.Path)
    parser.add_argument("--allow-disposable-launch", action="store_true", required=True)
    args = parser.parse_args()
    report = json.loads(args.previous.read_text())
    try:
        exercise(args.app, report)
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError, StopIteration) as exc:
        report.update(ok=False, error=str(exc) if type(exc) is RuntimeError else type(exc).__name__)
    print(json.dumps(report, sort_keys=True))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
