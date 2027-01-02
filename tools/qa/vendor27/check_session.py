#!/usr/bin/env python3
"""Read-only, per-step evidence for a fresh, disposable X11 VM.

Run as the VM's test user. This never installs, launches or kills anything,
never accepts agreements and never reads window titles, clipboard or profiles.
Redirect stdout to an evidence file, then pass it to the next step.
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import time


STAGES = ("before", "installed", "first", "closed", "reopened", "exited", "removed")
PREFIXES = {"wechat": "/opt/wechat/", "qq": "/opt/QQ/", "tencent-meeting": "/opt/wemeet/",
            "xmind": None, "utools": None}
OWNED_EXECUTABLE_PACKAGES = {"xmind": "xmind-vana", "utools": "utools", "workbuddy": "workbuddy"}
CATALOG = pathlib.Path("/usr/share/ming-os/store/catalog/vendor-official.json")
SCHEMA = "ming.store.vendor-session.v1"


def run(*command, allowed=(0,)):
    proc = subprocess.run(command, env=dict(os.environ, LC_ALL="C"), timeout=8, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, errors="replace")
    if proc.returncode not in allowed:
        raise RuntimeError("command_failed_" + command[0])
    return proc.stdout.strip()


def package_state(package):
    fields = run("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}",
                 package, allowed=(0, 1)).split("\t")
    if fields == [""] or fields[0].startswith("rc"):
        return {"installed": False}
    if len(fields) != 3 or fields[0].strip() not in ("ii", "hi"):
        raise RuntimeError("incomplete_package_state")
    return {"installed": True, "version": fields[1], "architecture": fields[2]}


def vendor_processes(app):
    # Read only the executable path of processes belonging to the VM fixture uid.
    pids = {}
    owned = set()
    if app in OWNED_EXECUTABLE_PACKAGES:
        owned = set(run("dpkg-query", "-L", OWNED_EXECUTABLE_PACKAGES[app], allowed=(0, 1)).splitlines())
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            path = os.readlink(entry / "exe")
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        if app in OWNED_EXECUTABLE_PACKAGES:
            if path in owned:
                pids[int(entry.name)] = path
        elif path.startswith(PREFIXES[app]) or (app == "wechat" and path == "/usr/bin/wechat"):
            pids[int(entry.name)] = path
    return pids


def visible_window(app, owned):
    processes = vendor_processes(app)
    clients = run("xprop", "-root", "_NET_CLIENT_LIST")
    for wid in re.findall(r"0x[0-9a-fA-F]+", clients):
        pid = run("xdotool", "getwindowpid", wid, allowed=(0, 1))
        if not pid.isdigit() or processes.get(int(pid)) not in owned:
            continue
        visible = run("xdotool", "search", "--onlyvisible", "--pid", pid,
                      allowed=(0, 1)).splitlines()
        if str(int(wid, 16)) not in visible:
            continue
        data = run("xdotool", "getwindowgeometry", "--shell", wid)
        size = dict(re.findall(r"^(WIDTH|HEIGHT)=(\d+)$", data, re.M))
        if int(size.get("WIDTH", "0")) >= 180 and int(size.get("HEIGHT", "0")) >= 100:
            return pid, wid, [int(size["WIDTH"]), int(size["HEIGHT"])]
    raise RuntimeError("no_visible_package_window")


def journal(app):
    path = pathlib.Path.home() / ".local/state/ming-os/store/transactions.jsonl"
    rows = []
    if path.is_file():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(row, dict) and row.get("provider") == "vendor-official"
                        and row.get("app_id") == app):
                    rows.append(row)
    return rows


def readback(app, stage, item, previous):
    package = item["package_name"]
    expected = stage not in ("before", "removed")
    state = package_state(package)
    if state["installed"] != expected:
        raise RuntimeError("unexpected_install_state")
    if expected and (state["version"] != item["version"] or state["architecture"] != "amd64"):
        raise RuntimeError("dpkg_identity_mismatch")
    desktop = pathlib.Path("/usr/share/applications") / item["desktop_ids"][0]
    if desktop.is_file() != expected:
        raise RuntimeError("unexpected_desktop_state")
    owned = set(run("dpkg-query", "-L", package).splitlines()) if expected else set()
    if expected and str(desktop) not in owned:
        raise RuntimeError("desktop_not_owned_by_package")
    rows = journal(app)
    result = dict(stage=stage, dpkg=state, desktop=desktop.is_file(), store_events=len(rows),
                  at=int(time.time()))
    if stage in ("installed", "removed"):
        action = "install" if expected else "remove"
        if len(rows) <= previous[-1]["store_events"]:
            raise RuntimeError("no_new_store_transaction")
        transaction = rows[-1]
        if (transaction.get("action") != action or transaction.get("state") != "succeeded"
                or transaction.get("ok") is not True
                or transaction.get("installed_state", {}).get("installed") is not expected):
            raise RuntimeError("store_transaction_not_confirmed")
        result["store_action"] = action
    if stage in ("first", "reopened"):
        sample = visible_window(app, owned)
        time.sleep(4)
        if sample[:2] != visible_window(app, owned)[:2]:
            raise RuntimeError("window_not_stable")
        result.update(stable_window_seconds=4, window_size=sample[2])
    elif stage != "installed" and vendor_processes(app):
        raise RuntimeError("application_still_running")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", choices=PREFIXES, required=True)
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--previous", type=pathlib.Path)
    args = parser.parse_args()
    report = dict(schema=SCHEMA, app=args.app, steps=[], ok=False)
    try:
        if os.geteuid() == 0 or not os.environ.get("DISPLAY") or not run("systemd-detect-virt", "--vm"):
            raise RuntimeError("use_disposable_vm_desktop_user")
        item = next(item for item in json.loads(CATALOG.read_text())["applications"] if item["app_id"] == args.app)
        report["sha256"] = item["identity"]["sha256"]
        if args.previous:
            previous = json.loads(args.previous.read_text())
            if (previous.get("ok") is not True or previous.get("schema") != SCHEMA
                    or previous.get("app") != args.app or previous.get("sha256") != report["sha256"]):
                raise RuntimeError("previous_evidence_mismatch")
            report["steps"] = previous["steps"]
        if tuple(s["stage"] for s in report["steps"]) != STAGES[:STAGES.index(args.stage)]:
            raise RuntimeError("stage_out_of_order")
        report["steps"].append(readback(args.app, args.stage, item, report["steps"]))
        report["ok"] = True
    except RuntimeError as exc:
        report["error"] = str(exc)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, StopIteration, subprocess.SubprocessError) as exc:
        report["error"] = type(exc).__name__
    print(json.dumps(report, sort_keys=True))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
