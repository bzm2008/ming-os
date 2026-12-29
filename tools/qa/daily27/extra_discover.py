"""Screen new desktop product identities before reading official release metadata.

Use the previously reviewed community schema and public API client. A completed
Spark/C04/current/previous-group screen is mandatory before publisher research.
No binary acquisition or application execution is implemented.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SEEDS = HERE / "extra_inputs.json"
SCREEN = HERE / "extra_screen.json"
OUTPUT = HERE / "extra_candidates.json"
VENDOR_REVIEW = HERE / "extra_vendor_review.json"

SPEC = importlib.util.spec_from_file_location("community_discover", HERE / "community-discover.py")
COMMUNITY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COMMUNITY)


def names_signature(seeds):
    """Bind the screening scope; release regex refinements do not add brands."""
    fields = [{"app_id": r["app_id"], "name": r["name"], "repository": r["repository"],
               "aliases": r["aliases"]} for r in seeds]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def previous_community_matches(seed, old):
    matches = []
    for row in old:
        if (seed["repository"] and row["repository"].lower() == seed["repository"].lower()
                or COMMUNITY.brand_match(seed, row["name"], row["app_id"],
                                         "https://github.com/" + row["repository"])):
            matches.append({"kind": "prior-community-source-review", "app_id": row["app_id"]})
    return matches


def locked_previous_matches(seed, locks, tool):
    matches = []
    for app_id, row in locks.items():
        repo = row.get("repository", "")
        if ((seed["repository"] and repo and seed["repository"].lower() == repo.lower())
                or COMMUNITY.brand_match(seed, app_id, app_id,
                                         "https://github.com/" + repo if repo else "")):
            matches.append({"kind": tool, "app_id": app_id})
    return matches


def locked_manifest(repo, sha, path):
    result = subprocess.run(["git", "-C", str(repo), "show", sha+":"+path],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    COMMUNITY.require(result.returncode == 0, "prior-lock-inventory-unavailable")
    rows = json.loads(result.stdout)
    COMMUNITY.require(isinstance(rows, dict), "prior-lock-inventory-schema")
    return rows


def screen(seeds, live, prior):
    results = [{"app_id": s["app_id"], "release_assets": [], "source_licenses": []}
               for s in seeds]
    dedup = COMMUNITY.deduplicate(seeds, results, live, prior)
    old = json.loads((HERE/"community-candidates.json").read_text())["applications"]
    current = dedup["current_release_commit"]
    locks = locked_manifest(live, current, "tools/qa/desktop-pairs27/locks.json")
    portable = locked_manifest(live, current, "tools/qa/portable27/pins.json")
    dedup["prior_extra_review_inventories"] = {
        "community_source_review_commit": "2141dcd0",
        "community_source_review_count": len(old),
        "desktop_pair_lock_count": len(locks),
        "portable_pair_lock_count": len(portable),
    }
    rows = []
    for seed, result in zip(seeds, results):
        existing = result["existing_brand_matches"]
        existing.extend(previous_community_matches(seed, old))
        existing.extend(locked_previous_matches(seed, locks, "prior-desktop-pairs-review"))
        existing.extend(locked_previous_matches(seed, portable, "prior-portable-pair-review"))
        rows.append({"app_id": seed["app_id"], "name": seed["name"],
                     "repository": seed["repository"], "existing_brand_matches": existing,
                     "screening_status": ("excluded-existing-brand" if existing else
                                          "no-match-in-reviewed-inventories" if dedup["spark_review_complete"]
                                          else "screen-incomplete")})
    return {"schema": "ming.catalog.extra-dedup-screen.v1",
            "review_date": "2026-12-29", "name_scope_sha256": names_signature(seeds),
            "deduplication": dedup, "screened": rows,
            "new_application_count": 0}


def apply_screen(seeds, doc):
    COMMUNITY.require(doc["schema"] == "ming.catalog.extra-dedup-screen.v1"
                      and doc["name_scope_sha256"] == names_signature(seeds)
                      and doc["deduplication"]["spark_review_complete"], "screen-incomplete-or-changed")
    screened = {row["app_id"]: row for row in doc["screened"]}
    COMMUNITY.require(len(doc["screened"]) == len(screened) == len(seeds)
                      and set(screened) == {seed["app_id"] for seed in seeds}, "screen-scope")
    for seed in seeds:
        row = screened[seed["app_id"]]
        COMMUNITY.require(row["repository"] == seed["repository"] and row["name"] == seed["name"],
                          "screen-identity")
    return [seed for seed in seeds
            if screened[seed["app_id"]]["screening_status"] == "no-match-in-reviewed-inventories"
            and not screened[seed["app_id"]]["existing_brand_matches"]]


def vendor_pending(seed):
    row = {"app_id": seed["app_id"], "name": seed["name"], "repository": "",
            "scenario": seed["scenario"], "zh_search": seed["zh_search"],
            "pinyin_search": seed["pinyin_search"], "publisher_docs": seed["publisher_docs"],
            "locale_evidence_type": seed["locale_evidence_type"], "format": seed["format"],
            "priority": seed["priority"], "qa_scope": seed["qa_scope"],
            "release_assets": [], "source_licenses": [], "issues": [
                {"reason": "official-personal-desktop-channel-manual-review-pending"}],
            "candidate_status": "vendor-channel-review-pending",
            "complete_binary_license_clearance": False,
            "installation_verified": False, "application_runtime_verified": False,
            "new_application_count": 0, "existing_brand_matches": []}
    reviewed = json.loads(VENDOR_REVIEW.read_text())["applications"].get(seed["app_id"], {})
    permitted = {"candidate_status", "publisher_name", "publisher_objects",
                 "previous_version_status", "previous_version_note", "locale_evidence",
                 "license_terms", "locale_docs", "publisher_channel_evidence",
                 "publisher_channel_note", "issues"}
    COMMUNITY.require(set(reviewed).issubset(permitted), "vendor-review-scope")
    row.update(reviewed)
    return row


def locale_pair_matches(seed, result):
    if seed["locale_evidence_type"] != "two-tagged-mainland-chinese-ui-resource-files":
        return False
    evidence = seed.get("locale_source_evidence", {}).get("source_paths", [])
    if len(evidence) != 2 or len(result["release_assets"]) != 2:
        return False
    if {entry.get("tag") for entry in evidence} != {row["tag"] for row in result["release_assets"]}:
        return False
    try:
        for entry in evidence:
            source_repo = entry.get("source_repository", seed["repository"])
            source_tag = entry.get("source_tag", entry["tag"])
            uri = COMMUNITY.safe_https(entry["url"])
            prefix = "/{}/blob/{}/".format(source_repo, source_tag)
            if uri.hostname != "github.com" or uri.query or not urllib.parse.unquote(uri.path).startswith(prefix):
                return False
    except (KeyError, ValueError):
        return False
    return True


def classify(seed, result):
    status = COMMUNITY.classify(seed, result)
    if status == "appimage-sandbox-review-hold" and seed["format"] == "deb":
        return "sandbox-runtime-review-hold"
    ready_statuses = {"official-deb-pair-static-review-candidate",
                      "conditional-official-deb-pair",
                      "appimage-static-pair-runtime-safety-pending"}
    if status in ready_statuses and not locale_pair_matches(seed, result):
        return "chinese-localization-review-hold"
    return status


def discover(seeds, doc, old=None, chosen=None):
    allowed = apply_screen(seeds, doc)
    allowed_ids = {r["app_id"] for r in allowed}
    if chosen is not None:
        COMMUNITY.require(len(chosen) == len(set(chosen)) and set(chosen).issubset(allowed_ids),
                          "selection-not-screened")
    old = old or {}
    results = []
    def inspect(seed):
        previous = old.get(seed["app_id"])
        if previous and previous["repository"] != seed["repository"]:
            previous = None
        if not seed["repository"]:
            return vendor_pending(seed)
        if chosen is not None and seed["app_id"] not in chosen:
            return previous or None
        if previous and len(previous["release_assets"]) == 2 and len(previous["source_licenses"]) == 2:
            return previous
        fresh = COMMUNITY.review(seed)
        if previous and len(previous["release_assets"]) > len(fresh["release_assets"]):
            return previous
        if previous and previous["release_assets"] == fresh["release_assets"]:
            licenses = {entry["tag"]: entry for entry in previous["source_licenses"]}
            licenses.update({entry["tag"]: entry for entry in fresh["source_licenses"]})
            fresh["source_licenses"] = [licenses[asset["tag"]] for asset in fresh["release_assets"]
                                        if asset["tag"] in licenses]
            fresh["issues"] = [issue for issue in fresh["issues"]
                               if issue["reason"] != "source-license-unavailable"
                               or issue.get("tag") not in licenses]
        return fresh
    with ThreadPoolExecutor(max_workers=3) as executor:
        for seed, result in zip(allowed, executor.map(inspect, allowed)):
            if result is None:
                continue
            result["existing_brand_matches"] = []
            result["deduplication_status"] = "no-match-in-reviewed-public-inventories"
            COMMUNITY.apply_seed_review(seed, result)
            if result["repository"]:
                result["candidate_status"] = classify(seed, result)
            print(result["app_id"], len(result["release_assets"]), result["candidate_status"], flush=True)
            results.append(result)
    return {"schema": "ming.catalog.extra-release-review.v1",
            "review_date": "2026-12-29",
            "scope": "Distinct desktop scenarios, screened before official publisher metadata. No complete binary acquisition, application execution, account login, license acceptance, installation or runtime claims.",
            "screen_scope_sha256": doc["name_scope_sha256"],
            "deduplication": doc["deduplication"], "screened_count": len(seeds),
            "excluded_existing_count": len(seeds)-len(allowed),
            "applications": results, "summary": COMMUNITY.summarize(results),
            "new_application_count": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action")
    first = sub.add_parser("screen")
    first.add_argument("--live-repo", type=Path, required=True)
    first.add_argument("--prior-catalog-review", type=Path, required=True)
    second = sub.add_parser("discover")
    second.add_argument("--select", nargs="+")
    second.add_argument("--retry-existing", action="store_true")
    args = parser.parse_args()
    seeds = json.loads(SEEDS.read_text())["applications"]
    COMMUNITY.require(len(seeds) == len({s["app_id"] for s in seeds}), "duplicate-app")
    if args.action == "screen":
        doc = screen(seeds, args.live_repo, args.prior_catalog_review)
        SCREEN.write_text(json.dumps(doc, ensure_ascii=False, indent=2)+"\n")
        for row in doc["screened"]:
            print(row["app_id"], row["screening_status"], row["existing_brand_matches"])
        return
    if args.action == "discover":
        doc = json.loads(SCREEN.read_text())
        old = ({row["app_id"]: row for row in json.loads(OUTPUT.read_text())["applications"]}
               if args.retry_existing else {})
        result = discover(seeds, doc, old, args.select)
        OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
        return
    parser.error("select screen or discover")


if __name__ == "__main__":
    main()
