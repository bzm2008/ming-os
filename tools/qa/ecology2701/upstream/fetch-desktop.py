#!/usr/bin/env python3
"""Fetch small public release/catalog metadata only (never application assets)."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import quote, urlsplit
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
SPARK_CATEGORIES = ("chat", "development", "games", "image_graphics", "music", "network",
                    "office", "others", "reading", "themes", "tools", "video")
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")


def gh_api(endpoint, **fields):
    command = ["gh", "api", "--method", "GET", endpoint]
    for key, value in fields.items():
        command.extend(("-f", f"{key}={value}"))
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            check=True, timeout=40)
    return json.loads(result.stdout)


def git_revision(root):
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def read_catalog(root):
    entries = []
    metadata = []
    for path in sorted((root / "assets" / "ming-store-catalog").glob("*.json")):
        raw = path.read_bytes()
        metadata.append({"path": str(path.relative_to(root)), "sha256": hashlib.sha256(raw).hexdigest()})
        for item in json.loads(raw).get("applications", []):
            entries.append({"listing": path.name, "id": item.get("app_id"),
                            "package": item.get("package_name"), "name": item.get("name"),
                            "website": item.get("vendor_homepage")})
    if not entries:
        raise ValueError("Provide a complete baseline checkout with the existing static catalog")
    return entries, metadata


def spark_listing(category):
    url = f"https://cdn.d.store.deepinos.org.cn/store/{category}/applist.json"
    try:
        with urlopen(url, timeout=20) as response:
            final = urlsplit(response.geturl())
            if final.scheme != "https" or final.hostname != "cdn.d.store.deepinos.org.cn":
                raise ValueError("Unexpected Spark metadata origin")
            raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("Unexpectedly large public Spark metadata")
        entries = [{"listing": url, "package": row.get("Pkgname"), "name": row.get("Name"),
                    "website": row.get("Website"), "published_download_counter": row.get("DownloadTimes")}
                   for row in json.loads(raw)]
        return {"url": url, "count": len(entries), "sha256": hashlib.sha256(raw).hexdigest()}, entries
    except (OSError, ValueError) as error:
        return {"url": url, "error": type(error).__name__}, []


def normalized(value):
    return "".join(character for character in str(value or "").casefold() if character.isalnum())


def brand_matches(project, entries):
    exact_aliases = [normalized(alias) for alias in project["aliases"]]
    result = []
    for row in entries:
        identity_fields = [normalized(row.get(field)) for field in ("id", "package", "name", "website")]
        for alias in exact_aliases:
            if alias in identity_fields or (len(alias) >= 5 and any(alias in field for field in identity_fields)):
                result.append(row)
                break
    return result


def asset_metadata(asset):
    digest = asset.get("digest")
    url = asset["browser_download_url"]
    origin = urlsplit(url)
    if origin.scheme != "https" or origin.hostname != "github.com" or origin.port:
        raise ValueError("Unexpected GitHub asset origin")
    return {"id": asset["id"], "name": asset["name"], "bytes": asset["size"],
            "sha256": digest.removeprefix("sha256:") if digest and DIGEST_PATTERN.fullmatch(digest) else None,
            "url": url, "created_at": asset["created_at"], "updated_at": asset["updated_at"],
            "download_count": asset.get("download_count")}


def code_reference(repo, tag):
    commit = gh_api(f"repos/{repo}/commits/{quote(tag, safe='')}")["sha"]
    reference = {"source_commit": commit, "source_url": f"https://github.com/{repo}/tree/{commit}"}
    try:
        license_file = gh_api(f"repos/{repo}/license", ref=commit)
        raw = base64.b64decode(license_file["content"])
        reference["source_license"] = {"spdx_id": license_file["license"]["spdx_id"],
                                       "path": license_file["path"],
                                       "url": license_file["html_url"],
                                       "file_sha256": hashlib.sha256(raw).hexdigest()}
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        reference["source_license"] = None
    return reference


def fetch_project(project, static_entries, spark_entries, spark_complete):
    record = {key: value for key, value in project.items() if key not in ("asset_pattern", "release_limit", "tag_pattern")}
    record["static_identity_matches"] = brand_matches(project, static_entries)
    record["spark_identity_matches"] = brand_matches(project, spark_entries)
    if record["static_identity_matches"] or record["spark_identity_matches"]:
        record["identity_status"] = "existing-brand"
    elif spark_complete:
        record["identity_status"] = "no-match-in-reviewed-catalogs"
    else:
        record["identity_status"] = "unknown-incomplete-spark"
    record["versions"] = []
    try:
        repo = gh_api(f"repos/{project['repo']}")
        canonical = repo["full_name"]
        record["upstream"] = {"repository": repo["html_url"], "canonical_slug": canonical,
                              "official_homepage_as_reported": repo.get("homepage"),
                              "description": repo.get("description"), "archived": repo["archived"],
                              "repository_source_license": (repo.get("license") or {}).get("spdx_id"),
                              "stars_global": repo["stargazers_count"]}
        releases = gh_api(f"repos/{canonical}/releases", per_page=project.get("release_limit", 12))
        pattern = re.compile(project["asset_pattern"], re.IGNORECASE)
        tag_pattern = re.compile(project.get("tag_pattern", ".*"))
        for release in releases:
            tag = release["tag_name"]
            if release["draft"] or release["prerelease"] or not tag_pattern.search(tag):
                continue
            assets = [asset for asset in release["assets"] if pattern.fullmatch(asset["name"])]
            if len(assets) != 1:
                continue
            main_asset = assets[0]
            detached = [asset_metadata(asset) for asset in release["assets"]
                        if asset["name"] in (main_asset["name"] + ".sig", main_asset["name"] + ".asc")]
            version = {"tag": tag, "release_id": release["id"], "release_url": release["html_url"],
                       "published_at": release["published_at"], "immutable": release.get("immutable"),
                       "asset": asset_metadata(main_asset), "detached_signature_assets": detached}
            version.update(code_reference(canonical, tag))
            record["versions"].append(version)
            if len(record["versions"]) == 2:
                break
        # GitHub lists most recent releases first; preserve the publisher's order.
        versions = record["versions"]
        if len(versions) != 2:
            record["metadata_status"] = "hold-insufficient-stable-release-pair"
        elif not all(item["asset"]["sha256"] for item in versions):
            record["metadata_status"] = "hold-missing-publisher-sha256"
        elif len({item["source_commit"] for item in versions}) < 2:
            record["metadata_status"] = "hold-shared-source-commit"
        elif not project["arch_explicit"]:
            record["metadata_status"] = "hold-architecture-unconfirmed"
        elif not all(item.get("source_license") and item["source_license"]["spdx_id"] not in ("NOASSERTION", "OTHER")
                     for item in versions):
            record["metadata_status"] = "hold-source-license-unconfirmed"
        else:
            record["metadata_status"] = "two-version-metadata-complete"
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as error:
        record["metadata_status"] = "hold-metadata-request-failed"
        record["metadata_error_class"] = type(error).__name__
    record["lifecycle_status"] = "unverified-no-asset-downloaded-or-executed"
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-root", type=Path, required=True,
                        help="Read-only checkout containing assets/ming-store-catalog")
    parser.add_argument("--output", type=Path, default=HERE / "desktop-release-metadata.json")
    args = parser.parse_args()
    projects = json.loads((HERE / "desktop-projects.json").read_text())["projects"]
    static, static_metadata = read_catalog(args.catalog_root)
    spark_metadata, spark_entries = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for listing, entries in pool.map(spark_listing, SPARK_CATEGORIES):
            spark_metadata.append(listing)
            spark_entries.extend(entries)
        complete = all("error" not in listing for listing in spark_metadata)
        records = list(pool.map(lambda p: fetch_project(p, static, spark_entries, complete), projects))
    report = {"schema": "ming.ecology2701.publisher-desktop-release-metadata.v1",
              "queried_at_utc": datetime.now(timezone.utc).isoformat(),
              "baseline_catalog_commit": git_revision(args.catalog_root),
              "baseline_catalog_files": static_metadata, "spark_listings": spark_metadata,
              "spark_catalog_complete": complete,
              "notes": ["Only public first-party release metadata and existing presentation listings were fetched.",
                        "Publisher repository asset digests are not independent signatures; filenames are not binary-architecture evidence.",
                        "Source license discovery alone does not authorize every bundled dependency or distribution.",
                        "Global GitHub popularity and Spark counters are not verified China usage rankings.",
                        "No brand in this report is counted as a newly verified installation/update lifecycle."],
              "candidates": records}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    for record in records:
        print(f"{record['id']}: {record['identity_status']}, {record['metadata_status']}")


if __name__ == "__main__":
    main()
