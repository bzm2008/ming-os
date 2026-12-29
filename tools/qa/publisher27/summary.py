"""Read back exact guest events. Partial lifecycle and historic gaps stay separate."""
import base64
import hashlib
import json
from pathlib import Path
import re
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps/ming-compat"))
from groups import select, RUNTIMES
import publisher27 as channel

MEMORY = {"prepare": 4096, "old": 2048, "upgrade": 4096, "large": 4096, "small": 2048}
HASH = re.compile("[0-9a-f]{64}")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def one(rows, kind, **values):
    row, = [r for r in rows if r["event"] == kind and all(r.get(k) == v for k, v in values.items())]
    return row


def read(out, cohort):
    stages = {}
    for phase, ram in MEMORY.items():
        rows = [json.loads(row) for row in (out / (phase + ".jsonl")).read_text().splitlines()]
        head = one(rows, "phase", phase=phase, group=cohort, network=phase in ("prepare", "upgrade"))
        check(head == rows[0] and rows[-1] == one(rows, "phase_done", phase=phase), "incomplete guest")
        check(ram * 900 < head["ram_kib"] <= ram * 1024, "memory")
        stages[phase] = rows
    return stages


def approval(rows, app, action, runtime):
    plan = one(rows, "review", action=action, app_id=app, fingerprint=channel.FINGERPRINT,
               remote=channel.REMOTE, url=channel.URL, runtime_commit=runtime)
    target = plan["target"]
    check(target["ref"] == f"app/{app}/x86_64/stable" and HASH.fullmatch(target["commit"])
          and min(target["download"], target["size"]) > 0, "unexpected app target")
    fields = {(s, k): v for s, k, v in target["metadata"]}
    check(fields["Application", "name"] == app and fields["Application", "command"]
          and fields["Application", "runtime"] == channel._entry(app)["runtime"], "unexpected metadata")
    applied = one(rows, "applied", type="flatpak", ok=True, app_id=app, origin=channel.REMOTE,
                  ref=target["ref"], commit=target["commit"])
    return {k: v for k, v in applied.items() if k != "event"}


def summarize(out):
    source = json.loads((out / "source.json").read_bytes())
    group = source["group"]
    check(re.fullmatch("[a-f0-9]{40}", source["source"]), "exact checkout")
    stages = read(out, group)
    apps = stages["prepare"][0]["apps"]
    check(select(group, apps) == apps and all(rows[0]["apps"] == apps for rows in stages.values()), "wrong set")
    setup = stages["prepare"]
    one(setup, "review", action="source", fingerprint=channel.FINGERPRINT, remote=channel.REMOTE, url=channel.URL)
    one(setup, "applied", type="source", ok=True, remote=channel.REMOTE)
    dep = one([r for r in setup if r.get("app_id") in apps], "review", action="runtime", fingerprint=channel.FINGERPRINT, remote=channel.REMOTE,
              url=channel.URL)["target"]
    check(dep["ref"] == "runtime/" + RUNTIMES[group] and HASH.fullmatch(dep["commit"])
          and min(dep["download"], dep["size"]) > 0, "wrong runtime")
    one(setup, "applied", type="runtime", ok=True, ref=dep["ref"], commit=dep["commit"])
    output = dict(source, selected=apps, current=[], upgraded=[], runtime=dep["ref"], runtime_commit=dep["commit"],
                  history_unavailable=[], failures=[], manual_review_required=True, feature_acceptance=False)
    for rows in stages.values():
        output["failures"].extend(r for r in rows if r["event"] == "failure")
        output["history_unavailable"].extend(r for r in rows if r["event"] == "unavailable")
    for app in apps:
        try:
            now = approval(setup, app, "install", dep["commit"])
            one(setup, "cancel", app_id=app)
            one(setup, "no_update", app_id=app, current_commit=now["commit"])
            seed = one(setup, "seeded", app_id=app)
            old = seed["record"]
            digest = hashlib.sha256(("Synthetic persistent data for " + app).encode()).hexdigest()
            check(seed["digest"] == digest, "synthetic digest")
            readback = one(stages["upgrade"], "upgrade_readback", app_id=app, data=digest,
                           old=old, new=now, camera="no", notifications="no")

            def windows(phase, record):
                for attempt in range(1, 2 if phase == "old" else 3):
                    row = one(stages[phase], "window", app_id=app, phase=phase, ordinal=attempt, data=digest,
                              normal_exit=True, offline=True, version=record["version"], commit=record["commit"],
                              camera="no", notifications="no")
                    check(row["content_entropy"] >= 0.05 and HASH.fullmatch(row["image_sha256"]), "blank")
                    if attempt == 1:
                        data = base64.b64decode(row["preview"], validate=True)
                        check(data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) < 1024*1024, "preview")
                        (out / (app + "-" + phase + ".png")).write_bytes(data)

            for phase in ("large", "small"):
                windows(phase, now)
            one(stages["small"], "removed", app_id=app, preserved=digest)
            check(not any(r["app_id"] == app and r["phase"] != "old" for r in output["failures"]), "failed phase")
            output["current"].append(app)
            if old["commit"] == now["commit"] or old["version"] in ("stable", now["version"]) or now["version"] == "stable":
                continue
            windows("old", old)
            one(setup, "ancestor", app_id=app, commit=old["commit"], version=old["version"],
                current=now["commit"], current_version=now["version"])
            check(approval(stages["upgrade"], app, "update", dep["commit"]) == readback["new"], "update identity")
            check(one(stages["upgrade"], "review", action="update", app_id=app)["target"]["old"] == old["commit"],
                  "old commit")
            check(not any(r["app_id"] == app for r in output["failures"]), "history failure")
            output["upgraded"].append(app)
        except (ValueError, KeyError, TypeError) as exc:
            output["failures"].append(dict(app_id=app, phase="evidence", reason=str(exc)[:120]))
    output["diagnostics"] = [row for rows in stages.values() for row in rows
                             if row["event"] in ("launch_diagnostic", "display_diagnostic")]
    output["local_tasks"] = []
    for row in stages["large"]:
        if row["event"] == "blank_window" and row["app_id"] in apps:
            data = base64.b64decode(row["preview"], validate=True)
            check(data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) < 1024*1024, "diagnostic preview")
            (out / (row["app_id"] + "-blank.png")).write_bytes(data)
        if row["event"] == "task_result" and row["app_id"] in apps:
            data = base64.b64decode(row["preview"], validate=True)
            check(data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) < 1024*1024, "task preview")
            (out / (row["app_id"] + "-task.png")).write_bytes(data)
            output["local_tasks"].append({key: value for key, value in row.items() if key != "preview"})
        if row["event"] == "task_failed":
            if row.get("preview") and row["app_id"] in apps:
                data = base64.b64decode(row["preview"], validate=True)
                check(data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) < 1024*1024, "task failure preview")
                (out / (row["app_id"] + "-blocked.png")).write_bytes(data)
            output["failures"].append({k: v for k, v in row.items() if k != "preview"})
    return output


if __name__ == "__main__":
    root = Path(sys.argv[1])
    result = summarize(root)
    (root / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["upgraded"] == result["selected"] and not result["failures"] else 1)
