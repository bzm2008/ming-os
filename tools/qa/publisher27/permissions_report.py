"""Review public HTTPS summary metadata separately from signed transaction evidence."""
import argparse
import json
from pathlib import Path
from collections import Counter

from audit import HERE, ID, read_url, require, sha


def inspect(cache=None):
    data = {"date": "2026-12-29", "scope": "Public summary snapshot, not an installation permission grant. "
            "Signed transaction metadata and actual overrides prevail. No published or approved count.",
            "categories": {"priority": "Local workflows, lower static exposure relative to this group",
                           "review": "Extra host or privacy review", "online": "Core feature needs a network",
                           "hold": "Do not advance without separate permission and integration review"},
            "common_boundary": "All entries allow X11 or fallback X11. Portal choices cannot fully isolate X11.",
            "applications": []}
    entries = json.loads((HERE / "review.json").read_bytes())["evidence"]
    for line in (HERE / "priority.tsv").read_text().splitlines():
        app, tier, audience, gap = line.split("\t")
        require(ID.fullmatch(app) and tier in data["categories"], app)
        url = "https://flathub.org/api/v2/summary/" + app
        raw = read_url(url, cache, app + ".summary")
        info = json.loads(raw)
        meta = info["metadata"]
        require(info["branch"] == "stable" and "x86_64" in info["arches"] and meta["name"] == app
                and meta["runtimeIsEol"] is False, app)
        perms = meta["permissions"]
        if tier == "priority":
            require("network" not in perms["shared"] and set(perms["devices"]) <= {"dri"}
                    and "pulseaudio" not in perms["sockets"] and
                    all(f.endswith(":ro") for f in perms.get("filesystems", [])), app)
        if "all" in perms["devices"] or "host" in perms.get("filesystems", []):
            require(tier == "hold", app)
        data["applications"].append({"app_id": app, "tier": tier, "task": audience, "limitations": gap,
                                     "summary_url": url, "summary_sha256": sha(raw), "runtime": meta["runtime"],
                                     "declared_permissions": perms, "download_bytes": info["download_size"],
                                     "installed_bytes": info["installed_size"]})
    require([x["app_id"] for x in entries] == [x["app_id"] for x in data["applications"]], "Identity mismatch")
    data["counts"] = dict(Counter(x["tier"] for x in data["applications"]))
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    report = inspect(args.cache)
    path = HERE / "privacy-review.json"
    if args.write:
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    else:
        require(report["applications"] == json.loads(path.read_bytes())["applications"], "Source changed")
    print(report["counts"])
