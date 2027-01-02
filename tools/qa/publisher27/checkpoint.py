"""Combine selected intact jobs without counting a partial lifecycle as an update."""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path

# One reviewed source per identity. Earlier results stay available as independent history.
SELECT = {
    "52520843739-gnome51": ["com.github.huluti.Curtail"],
    "52522076894-gnome51": ["se.sjoerd.Graphs"],
    "52522076894-fd26": ["io.github.mihnea_radulescu.quickpdfjoin"],
    "52522076894-gnome50": ["dev.geopjr.Collision", "io.gitlab.adhami3310.Converter", "net.ffkkinos.Wildcard",
                            "org.gnome.design.Contrast", "org.scratchmark.Scratchmark"],
    "52522076894-kde611": ["io.github.gimletlove.imagecompare"],
    "52519588193-fd25": ["io.github.faridjaff.StickyNotesCanvas"],
}


def single(rows, event, app):
    item, = [r for r in rows if r["event"] == event and r.get("app_id") == app]
    return item


def checkpoint(base):
    result = {"scope": "Selected public package tests in synthetic Debian 13 VMs. No Store search, installed Ming "
                       "system, production, domestic network or physical acceptance. See source run failures.",
              "window_metric": "Observed milliseconds to matching X11 window, includes polling. First and second "
                               "launch per boot. Not a time-to-interactive or a cold disk benchmark.",
              "evidence": {}, "apps": {}}
    for job, apps in SELECT.items():
        number, group = job.split("-")
        folder = base / job
        if not folder.exists():
            folder = base / number / ("ming27-publisher-" + group)
        files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in folder.iterdir() if p.suffix in {".json", ".jsonl", ".png"}}
        # The release archive extracts just JSON to conserve disk space.
        # Hash remaining PNG evidence directly in its original ZIP without
        # extracting any paths, and reject a stale local copy.
        archive = folder.with_suffix(".zip")
        if archive.is_file():
            with zipfile.ZipFile(archive) as z:
                seen = set()
                for member in z.infolist():
                    key = member.filename
                    if (Path(key).name != key or key in seen or member.file_size > 8*1024**2
                            or Path(key).suffix not in (".json", ".jsonl", ".png")):
                        raise ValueError("Unexpected artifact member")
                    seen.add(key)
                    digest = hashlib.sha256(z.read(member)).hexdigest()
                    if key in files and files[key] != digest:
                        raise ValueError("Extracted file differs from ZIP")
                    files[key] = digest
        files = dict(sorted(files.items()))
        source = json.loads((folder / "source.json").read_bytes())
        report = json.loads((folder / "summary.json").read_bytes())
        if source["group"] != group or report["source"] != source["source"]:
            raise ValueError(job)
        result["evidence"][job] = {"run": f"https://github.com/bzm2008/ming-os/actions/runs/{number}",
                                   "source": source["source"], "sha256": files}
        stages = {name: [json.loads(l) for l in (folder/(name+".jsonl")).read_text().splitlines()]
                  for name in ("prepare", "old", "upgrade", "large", "small")}
        for app in apps:
            if app in result["apps"] or app not in report["selected"]:
                raise ValueError(app)
            update = single(stages["upgrade"], "upgrade_readback", app)
            original, current = update["old"], update["new"]
            lifecycle = app in report["current"]
            changed = app in report["upgraded"]
            measurements = {}
            for phase, size in [("small", "2GiB"), ("large", "4GiB")]:
                windows = [ev for ev in stages[phase] if ev["event"] == "window" and ev["app_id"] == app]
                if lifecycle and ([v["ordinal"] for v in windows] != [1, 2] or any(
                        v["commit"] != current["commit"] or not v["normal_exit"] or not v["offline"]
                        or v["camera"] != "no" or v["notifications"] != "no" or v["data"] != update["data"]
                        for v in windows)):
                    raise ValueError("Current window mismatch " + app)
                measurements[size] = [v["ms_to_window"] for v in windows]
            if lifecycle and single(stages["small"], "removed", app)["preserved"] != update["data"]:
                raise ValueError("Removal readback " + app)
            if changed and (not lifecycle or original["version"] == current["version"]
                            or original["commit"] == current["commit"]
                            or single(stages["old"], "window", app)["commit"] != original["commit"]):
                raise ValueError("Version readback " + app)
            result["apps"][app] = {
                "job": job, "current_version": current["version"], "current_commit": current["commit"],
                "seed_version": original["version"], "seed_commit": original["commit"],
                "current_lifecycle": lifecycle, "distinct_version_and_window": changed,
                "observed_ms": measurements,
                "local_tasks": [{k: v for k, v in event.items() if k != "preview"}
                                for event in stages["large"] if event.get("app_id") == app
                                and event["event"] in ("task_result", "task_step", "task_failed")],
                "gaps": [r["reason"] for r in report["history_unavailable"] + report["failures"]
                         if r["app_id"] == app], "publication_authorized": False}
    result["current_count"] = sum(r["current_lifecycle"] for r in result["apps"].values())
    result["upgrade_count"] = sum(r["distinct_version_and_window"] for r in result["apps"].values())
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    opts = parser.parse_args()
    print(json.dumps(checkpoint(opts.base), indent=2, ensure_ascii=False))
