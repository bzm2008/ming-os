"""Fail if a partial publisher pilot is accidentally counted as a complete run."""
import argparse
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps/ming-compat"))
import publisher27 as channel

APPS = ("com.github.huluti.Curtail", "se.sjoerd.Graphs")
COMMIT = re.compile("[0-9a-f]{64}")


def verify(rows, source):
    events = iter(rows)

    def expect(event, **fields):
        row = next(events, {})
        if row.get("event") != event or not all(row.get(k) == value for k, value in fields.items()):
            raise ValueError("Missing, inconsistent or out-of-order event " + event)
        return row

    if not re.fullmatch("[0-9a-f]{40}", source):
        raise ValueError("Exact source commit required")
    expect("prepare", commit=source, hosted=True, physical=False, upgrade=False)
    expect("begin", stage="online")
    installed, runtime = {}, None
    for i, app in enumerate(APPS):
        item = channel._entry(app)
        expect("cancel", app_id=app)
        for stage in (["source", "runtime", "install"] if i == 0 else ["install"]):
            plan = expect("review", action=stage, app_id=app, url=channel.URL,
                          remote=channel.REMOTE, fingerprint=channel.FINGERPRINT)
            if stage == "source":
                expect("applied", type="source", ok=True, remote=channel.REMOTE)
                continue
            target = plan["target"]
            if not COMMIT.fullmatch(target["commit"]) or min(target["size"], target["download"]) <= 0:
                raise ValueError("Unconfirmed commit or size")
            fields = {(s, k): v for s, k, v in target["metadata"]}
            if stage == "runtime":
                if (target["ref"] != "runtime/" + item["runtime"]
                        or fields["Runtime", "name"] != item["runtime"].split("/")[0]):
                    raise ValueError("Runtime identity mismatch")
                runtime = target["commit"]
                expect("applied", type="runtime", ok=True, ref=target["ref"], commit=runtime)
            else:
                if (target["ref"] != f"app/{app}/x86_64/stable" or plan["runtime_commit"] != runtime
                        or fields["Application", "runtime"] != item["runtime"]
                        or fields["Application", "name"] != app or not fields["Application", "command"]):
                    raise ValueError("App delivery mismatch")
                expect("applied", type="flatpak", ok=True, origin=channel.REMOTE,
                       app_id=app, ref=target["ref"], commit=target["commit"])
                installed[app] = target["commit"]
        expect("no_update", app_id=app, current_commit=installed[app], actual_update=False)

    expect("begin", stage="offline")
    todo = set(APPS)
    while todo:
        window = expect("visible", iteration=1, offline=True)
        app = window["app_id"]
        todo.remove(app)
        for row in (window, expect("visible", iteration=2, app_id=app, offline=True)):
            if row["width"] <= 150 or row["height"] <= 80:
                raise ValueError("No actionable window")
        if not COMMIT.fullmatch(expect("uninstalled", app_id=app)["data_preserved"]):
            raise ValueError("No test-document digest")
    if next(events, None) is not None:
        raise ValueError("Unexpected extra evidence")
    return {"source": source, "pilot_current": installed, "actual_update": [],
            "store_search_verified": False, "installed_ming_system_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    with args.path.open() as stream:
        print(json.dumps(verify((json.loads(line) for line in stream), args.commit), indent=2))
