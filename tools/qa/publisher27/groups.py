"""Resolve a bounded request using reviewed IDs only. No untrusted command text."""
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps/ming-compat"))
from publisher_catalog27 import APPLICATIONS

RUNTIMES = {"gnome51": "org.gnome.Platform/x86_64/51", "gnome50": "org.gnome.Platform/x86_64/50",
            "kde611": "org.kde.Platform/x86_64/6.11", "fd25": "org.freedesktop.Platform/x86_64/25.08",
            "fd26": "org.freedesktop.Platform/x86_64/26.08"}


def select(group, ids):
    target = [app["app_id"] for app in APPLICATIONS if app["runtime"] == RUNTIMES[group]]
    if not isinstance(ids, list) or len(ids) != len(set(ids)) or not set(ids).issubset(target):
        raise ValueError("Unknown, duplicate or mixed-runtime target")
    return [key for key in target if not ids or key in ids]


def request(data):
    if (set(data) - {"cohorts", "attempt", "preceding_runtime", "tasks"}
            or type(data.get("attempt")) is not int or not 1 <= data["attempt"] <= 99
            or type(data.get("preceding_runtime", False)) is not bool or type(data.get("tasks", False)) is not bool):
        raise ValueError("Expected a numeric attempt and a cohort dictionary")
    cohorts = data.get("cohorts")
    if not isinstance(cohorts, dict) or not 1 <= len(cohorts) <= 5:
        raise ValueError("Unknown cohort count")
    for group, ids in cohorts.items():
        if not select(group, ids):
            raise ValueError("Empty selection")
    return cohorts


if __name__ == "__main__":
    print(json.dumps(list(request(json.loads(Path(__file__).with_name("batch-request.json").read_text())))))
