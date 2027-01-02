"""Review public upstream release metadata; never fetch application binaries.

Run locally with the existing GitHub CLI only for public metadata. Inputs are a
curated set of ordinary desktop scenarios, not a popularity or install metric.
"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
C04 = "840c035ac465630abb3e45ed395cd2292239c8bb"
SEEDS = HERE / "community-inputs.json"
MANIFEST = HERE / "community-candidates.json"
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
REPOSITORY_ID = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
TAG = re.compile(r"[A-Za-z0-9._@+/-]{1,128}\Z")
FORMAT = {"deb", "appimage"}
MAX_ASSET = 512 * 1024**2
MAX_PUBLIC_JSON = 3 * 1024**2
MAX_DOCUMENT = 256 * 1024
RELEASE_PAGES = 5
PAGE_SIZE = 20


class ReviewError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ReviewError(reason)


def gh_json(path):
    require(re.fullmatch(r"repos/[A-Za-z0-9_./?=&%+-]+", path) is not None
            and ".." not in path.split("/"), "unexpected-api-path")
    for attempt in range(3):
        try:
            result = subprocess.run(["gh", "api", path], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=25)
        except subprocess.TimeoutExpired:
            if attempt == 2:
                raise ReviewError("public-api-timeout")
            time.sleep(1)
            continue
        if result.returncode == 0:
            require(len(result.stdout) <= MAX_PUBLIC_JSON, "metadata-too-large")
            return json.loads(result.stdout)
        error = result.stderr.decode("utf-8", "replace")
        match = re.search(r"HTTP\s+(\d+)", error)
        status = match.group(1) if match else None
        if status in {"401", "403", "404", "429"}:
            raise ReviewError("public-api-http-" + status)
        if attempt < 2:
            time.sleep(1 + attempt)
    raise ReviewError("public-api-failed")


def safe_https(url):
    require(isinstance(url, str) and 0<len(url)<=2048 and url.startswith("https://"),
            "invalid-url")
    obj = urllib.parse.urlsplit(url)
    require(obj.hostname and not obj.username and not obj.password
            and obj.port in (None, 443) and not obj.fragment
            and "\\" not in url and all(ch.isprintable() for ch in url), "invalid-url")
    return obj


def release_tag(value):
    require(isinstance(value, str) and TAG.fullmatch(value)
            and ".." not in value.split("/") and not value.startswith("/"), "unsafe-tag")
    return value


def app_pattern(seed, tag):
    number = re.search(r"\d+(?:\.\d+){1,3}", tag)
    pattern = seed["asset_pattern"]
    if "{version}" in pattern:
        require(number is not None, "cannot-map-asset-version")
        pattern = pattern.replace("{version}", re.escape(number.group()))
    return re.compile(pattern, re.I)


def stable_desktop(release, seed):
    tag = release_tag(release["tag_name"])
    if release.get("draft") is not False or release.get("prerelease") is not False:
        return False
    if not re.fullmatch(seed["desktop_release_tag_pattern"], tag):
        return False
    # Some publishers mark beta tags as non-prerelease through the API.
    return re.search(r"(?:alpha|beta|canary|nightly|preview|rc[.\d])", tag, re.I) is None


def validate_asset(repo, tag, asset, seed):
    name = asset["name"]
    require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.+ -]{1,180}", name)
            and name.lower().endswith("." + seed["format"]) and
            app_pattern(seed, tag).fullmatch(name), "asset-name")
    require(asset.get("state") == "uploaded"
            and isinstance(asset["id"], int) and asset["id"] > 0
            and isinstance(asset["size"], int) and 0 < asset["size"] <= MAX_ASSET,
            "asset-id-or-size")
    require(isinstance(asset.get("digest"), str) and asset["digest"].startswith("sha256:")
            and SHA256.fullmatch(asset["digest"][7:]), "asset-digest-unavailable")
    uri = safe_https(asset["browser_download_url"])
    expected = f"/{repo}/releases/download/{tag}/{name}"
    require(uri.hostname == "github.com" and not uri.query
            and urllib.parse.unquote(uri.path) == expected, "asset-url")
    return {"asset_id": asset["id"], "name": name, "filename": name,
            "asset_state": asset["state"], "bytes": asset["size"], "digest": asset["digest"],
            "sha256": asset["digest"][7:], "url": asset["browser_download_url"],
            "format": seed["format"]}


def choose_release_pair(seed, read=gh_json):
    """Choose the two latest stable desktop releases, without skipping a
    missing asset in either stable release to create a misleading pair.
    """
    repo = seed["repository"]
    stable = []
    for page in range(1, RELEASE_PAGES+1):
        data = read(f"repos/{repo}/releases?per_page={PAGE_SIZE}&page={page}")
        require(type(data) is list, "release-metadata")
        stable.extend(release for release in data if stable_desktop(release, seed))
        if len(stable) >= 2 or len(data) < PAGE_SIZE:
            break
    if len(stable) < 2:
        return [], [{"reason": "second-stable-desktop-release-unavailable",
                     "stable_tags_seen": [r["tag_name"] for r in stable]}]
    rows, failures = [], []
    for release in stable[:2]:
        tag = release["tag_name"]
        assets = [a for a in release.get("assets", []) if app_pattern(seed, tag).fullmatch(a["name"])]
        try:
            require(len(assets) == 1, "missing-or-ambiguous-amd64-asset")
            checked = validate_asset(repo, tag, assets[0], seed)
            page = safe_https(release["html_url"])
            require(page.hostname == "github.com" and not page.query
                    and urllib.parse.unquote(page.path) == f"/{repo}/releases/tag/{tag}",
                    "release-page")
            require(type(release["id"]) is int and release["id"] > 0
                    and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", release["published_at"]),
                    "release-identity")
            row = {"tag": tag, "release_page": release["html_url"],
                   "release_id": release["id"], "published_at": release["published_at"],
                   "release_draft": release["draft"], "release_prerelease": release["prerelease"],
                   "release_author": (release.get("author") or {}).get("login"),
                   "release_api": f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(tag, safe='')}",
                   **checked}
            rows.append(row)
        except (KeyError, ValueError) as error:
            failures.append({"tag": tag, "reason": str(error) if isinstance(error, ReviewError)
                             else type(error).__name__})
    if len(rows) == 2:
        require(rows[0]["tag"] != rows[1]["tag"]
                and rows[0]["release_id"] != rows[1]["release_id"]
                and rows[0]["asset_id"] != rows[1]["asset_id"]
                and rows[0]["sha256"] != rows[1]["sha256"]
                and rows[0]["published_at"] >= rows[1]["published_at"], "duplicate-or-ambiguous-releases")
    return rows, failures


def license_at(repo, tag, read=gh_json):
    query = urllib.parse.quote(tag, safe="")
    try:
        meta = read(f"repos/{repo}/license?ref={query}")
    except ReviewError:
        # The License API may not identify customized license text. Inspect the
        # public release root listing for the actual named license file rather
        # than assume a default branch license applies to the archived version.
        listing = read(f"repos/{repo}/contents?ref={query}")
        found = [item for item in listing if item.get("type") == "file" and re.fullmatch(
            r"(?:LICENSE|LICENCE|COPYING)(?:[.](?:md|txt))?", item.get("name", ""), re.I)]
        require(len(found) == 1, "license-file-unavailable")
        filename = urllib.parse.quote(found[0]["name"], safe="")
        meta = read(f"repos/{repo}/contents/{filename}?ref={query}")
    require(meta.get("encoding") == "base64"
            and 0 < meta.get("size", 0) <= MAX_DOCUMENT, "license-file")
    data = base64.b64decode(meta["content"])
    require(len(data) == meta["size"], "license-size")
    uri = safe_https(meta["html_url"])
    path = meta.get("path") or meta.get("name")
    require(isinstance(path, str) and ".." not in path.split("/"), "license-source")
    require(uri.hostname == "github.com"
            and urllib.parse.unquote(uri.path) == f"/{repo}/blob/{tag}/{path}", "license-source")
    name = (meta.get("license") or {}).get("spdx_id") or "NOASSERTION"
    title = next((line.strip() for line in data.decode("utf-8", "replace").splitlines()
                  if line.strip()), "")[:140]
    # The title helps distinguish custom publisher terms. It is not a binary license audit.
    return {"tag": tag, "source_license_spdx": name, "source_license_sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data), "source_license_page": meta["html_url"],
            "document_title": title, "binary_and_third_party_license_reviewed": False}


def project_readback(seed, read=gh_json):
    repo = seed["repository"]
    require(REPOSITORY_ID.fullmatch(repo), "invalid-repository")
    meta = read(f"repos/{repo}")
    require(meta["full_name"] == repo and meta["archived"] is False
            and meta["disabled"] is False and meta["fork"] is False, "repository-identity")
    # No popularity rank, contributor identities or repository statistics used.
    result = {"repository_url": meta["html_url"], "homepage": meta.get("homepage") or None,
            "description": (meta.get("description") or "")[:250],
            "owner": (meta.get("owner") or {}).get("login"),
            "repo_spdx": (meta.get("license") or {}).get("spdx_id") or "NOASSERTION",
            "archived": False, "fork": False}
    try:
        doc = read(f"repos/{repo}/readme")
        require(doc["encoding"] == "base64" and 0 < doc["size"] <= MAX_DOCUMENT, "readme-size")
        data = base64.b64decode(doc["content"])
        require(len(data) == doc["size"], "readme-size")
        page = safe_https(doc["html_url"])
        require(page.hostname == "github.com" and urllib.parse.unquote(page.path).startswith(f"/{repo}/blob/"),
                "readme-source")
        result.update(repository_default_readme=doc["html_url"], readme_sha256=hashlib.sha256(data).hexdigest(),
                      readme_contains_chinese_language_reference=bool(re.search(
                          rb"Chinese|zh[-_]CN|zh[-_]Hans|README[._-]zh", data, re.I)
                          or any("\u4e00" <= ch <= "\u9fff" for ch in data.decode("utf-8", "replace"))))
    except (ReviewError, ValueError, KeyError):
        result["repository_default_readme_status"] = "metadata-unavailable"
    return result


def review(seed, read=gh_json):
    result = {"app_id": seed["app_id"], "name": seed["name"], "repository": seed["repository"],
              "scenario": seed["scenario"], "zh_search": seed["zh_search"], "pinyin_search": seed["pinyin_search"],
              "publisher_docs": seed["publisher_docs"], "locale_evidence_type": seed["locale_evidence_type"],
              "architecture_evidence": seed["architecture_evidence"], "priority": seed["priority"],
              "qa_scope": seed["qa_scope"], "format": seed["format"],
              "release_assets": [], "source_licenses": [], "issues": [],
              "complete_binary_license_clearance": False, "installation_verified": False,
              "application_runtime_verified": False, "new_application_count": 0}
    try:
        result["project"] = project_readback(seed, read)
        assets, failures = choose_release_pair(seed, read)
        result["release_assets"], result["issues"] = assets, failures
        for asset in assets:
            try:
                result["source_licenses"].append(license_at(seed["repository"], asset["tag"], read))
            except (ReviewError, ValueError, KeyError, subprocess.SubprocessError) as error:
                result["issues"].append({"tag": asset["tag"], "reason": "source-license-unavailable",
                                         "details": type(error).__name__})
    except (ReviewError, KeyError, ValueError, subprocess.SubprocessError) as error:
        result["issues"].append({"reason": str(error) if isinstance(error, ReviewError)
                                 else type(error).__name__})
    return result


def normalize(name):
    return "".join(ch.lower() for ch in str(name) if ch.isalnum())


def brand_match(seed, name, package="", website=""):
    alias = {normalize(item) for item in seed["aliases"] if item}
    # Generic words must not create an unrelated match (e.g. Folo vs Folio).
    candidate = (normalize(name), normalize(package))
    if alias.intersection(candidate):
        return True
    try:
        uri = urllib.parse.urlsplit(str(website))
        repo_path = "/".join(uri.path.strip("/").split("/")[:2])
        if uri.hostname and uri.hostname.lower() == "github.com" and repo_path.lower() == seed["repository"].lower():
            return True
    except ValueError:
        pass
    for value in alias:
        if len(value) < 5:
            continue
        for item in candidate:
            if value and (item.startswith(value+"spark") or item == "com"+value+"spark"
                          or item == "com"+value or item == "io"+value
                          or item.startswith(value+"desktop")):
                return True
    return False


def catalog_entries(doc, name):
    if name == "featured.json":
        return [entry for items in doc.get("categories", {}).values() for entry in items]
    return doc.get("applications", [])


def load_catalog(ref, repo_dir):
    records = []
    for f in ("vendor-official.json", "debian-apt.json", "ming-official.json",
              "featured.json", "wine-official.json"):
        proc = subprocess.run(["git", "-C", str(repo_dir), "show",
                               f"{ref}:assets/ming-store-catalog/{f}"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        require(proc.returncode == 0, "catalog-read")
        for item in catalog_entries(json.loads(proc.stdout), f):
            records.append((f, item.get("name", ""), item.get("package_name") or item.get("app_id", ""),
                            item.get("vendor_homepage", "")))
    return records


def spark_fetch(item):
    url = item["url"]
    require(safe_https(url).hostname == "cdn.d.store.deepinos.org.cn", "spark-url")
    request = urllib.request.Request(url, headers={"User-Agent":"Ming-OS-source-review/1"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                require(response.geturl() == url and response.status == 200, "spark-url")
                data = response.read(MAX_PUBLIC_JSON+1)
            require(len(data) <= MAX_PUBLIC_JSON, "spark-metadata-size")
            rows = json.loads(data)
            require(type(rows) is list, "spark-json")
            return (item, rows)
        except (OSError, ReviewError, ValueError):
            if attempt:
                return item, None


def deduplicate(seeds, results, live_repo, prior_json):
    c04 = load_catalog(C04, REPO_ROOT)
    head = subprocess.check_output(["git", "-C", str(live_repo), "rev-parse", "HEAD"],
                                   universal_newlines=True).strip()
    live = load_catalog(head, live_repo)
    prior_domestic = json.loads((REPO_ROOT/"tools/qa/domestic27/releases.json").read_text())["applications"]
    prior_daily = json.loads((HERE/"productivity.json").read_text())["applications"]
    prior_brands = json.loads((HERE/"brands.json").read_text())["applications"]
    selection = subprocess.run(["git", "-C", str(live_repo), "show",
                                head+":tools/qa/publisher27/selection.tsv"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               universal_newlines=True, timeout=10)
    reviewed_flatpak = [line.split("\t")[0] for line in selection.stdout.splitlines()] if selection.returncode==0 else []
    prior = json.loads(prior_json.read_text())["results"]
    spark = json.loads((REPO_ROOT/"tools/qa/catalog-release27/spark-listing-review.json").read_text())["listings"]
    inventories, spark_records = [], []
    with ThreadPoolExecutor(max_workers=3) as executor:
        for item, rows in executor.map(spark_fetch, spark):
            category = item["url"].split("/")[-2]
            if rows is None:
                inventories.append({"category": category, "source": item["url"], "status": "unavailable"})
                continue
            canonical = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",",":")).encode()
            inventories.append({"category": category, "source": item["url"], "entries": len(rows),
                                "canonical_sha256": hashlib.sha256(canonical).hexdigest()})
            for row in rows:
                spark_records.append((category,row.get("Name",""),row.get("Pkgname",""),
                                      row.get("Version",""),row.get("Website","")))
    complete = len(inventories)==len(spark) and all("entries" in item for item in inventories)
    for seed, result in zip(seeds, results):
        old = []
        for label, entries in (("C04-static",c04),("current-release-static",live)):
            for file,name,package,website in entries:
                if brand_match(seed,name,package,website):
                    record = {"kind":label,"catalog":file,"name":name,"package":package}
                    if record not in old:old.append(record)
        for category,name,package,version,website in spark_records:
            if brand_match(seed,name,package,website):
                old.append({"kind":"Spark-presentation","category":category,"name":name,
                            "package":package,"version":version})
        for previous in prior_domestic:
            if (previous.get("repository","").lower()==seed["repository"].lower()
                    or brand_match(seed,previous.get("display_name",""),previous.get("app_id",""))):
                old.append({"kind":"prior-domestic27","app_id":previous["app_id"]})
        for kind, records in (("prior-productivity",prior_daily),("prior-daily-brands",prior_brands)):
            for r in records:
                if brand_match(seed,r["name"],r["app_id"]):
                    old.append({"kind":kind,"app_id":r["app_id"]})
        for flatpak in reviewed_flatpak:
            if brand_match(seed,flatpak.split(".")[-1],flatpak):
                old.append({"kind":"prior-publisher-flatpak-review","id":flatpak})
        for row in prior:
            if brand_match(seed,row.get("package",""),row.get("package","")):
                old.append({"kind":"prior-catalog-review","package":row.get("package","")})
        result["existing_brand_matches"] = old
        result["deduplication_status"] = ("existing-brand-channel-review" if old else
                                          "no-match-in-reviewed-public-inventories" if complete else
                                          "inventory-incomplete")
        result["candidate_status"] = classify(seed,result)
    return {"c04_commit": C04, "current_release_commit":head,
            "prior_catalog_results_count":len(prior),"spark_lists":inventories,
            "spark_total_entries":len(spark_records),"spark_review_complete":complete}


def classify(seed, result):
    if seed["priority"] == "blocked":
        return "safety-review-hold"
    if len(result["release_assets"]) != 2:
        return "two-stable-assets-unverified"
    if len(result["source_licenses"]) != 2:
        return "source-license-evidence-incomplete"
    if seed["architecture_evidence"] != "filename-explicit":
        return "architecture-evidence-incomplete"
    manual_standard_license = seed.get("source_license_scope_review", {}).get("status") == "publisher-declared-standard-license-and-tagged-text"
    if (not manual_standard_license and
            any(row["source_license_spdx"] == "NOASSERTION" for row in result["source_licenses"])):
        return "custom-license-needs-review"
    security = seed.get("known_security_evidence", {}).get("review_status")
    if security == "version-history-review":
        return "version-history-review-hold"
    if security == "sandbox-runtime-review":
        return "appimage-sandbox-review-hold"
    if result.get("existing_brand_matches"):
        return "existing-brand-source-pair"
    if seed["locale_evidence_type"] in ("Chinese-README-only-current-UI-English-metadata",
                                         "current-intl-locale-directory-no-Chinese-evidence"):
        return "chinese-localization-review-hold"
    if seed["format"] == "appimage":
        return "appimage-static-pair-runtime-safety-pending"
    if (seed["priority"] in ("conditional","reserve")
            or seed["locale_evidence_type"].endswith(("source-check-pending", "not-UI-proof", "not-app-ui-proof"))):
        return "conditional-official-deb-pair"
    return "official-deb-pair-static-review-candidate"


def apply_seed_review(seed, result):
    for key in ("priority", "locale_evidence_type", "qa_scope", "publisher_docs", "architecture_evidence"):
        result[key] = seed[key]
    for key in ("known_security_evidence", "locale_source_evidence", "source_license_scope_review"):
        if seed.get(key):
            result[key] = seed[key]
    # Earlier resumable checkpoints already ran the same stable/uploaded
    # predicates. Add their verified flag values and explicit filename/digest
    # fields without making a fresh package or installation claim.
    for asset in result["release_assets"]:
        asset.setdefault("filename", asset["name"])
        asset.setdefault("digest", "sha256:"+asset["sha256"])
        asset.setdefault("asset_state", "uploaded")
        asset.setdefault("release_draft", False)
        asset.setdefault("release_prerelease", False)
    website = result.get("project", {}).get("homepage")
    if website:
        uri = urllib.parse.urlsplit(website)
        result["project"]["homepage"] = urllib.parse.urlunsplit((uri.scheme,uri.netloc,uri.path,"","")) \
            if uri.scheme in ("http","https") and uri.hostname and not uri.username and not uri.password else None
    return result


def summarize(results):
    existing = [row for row in results if row["existing_brand_matches"]]
    unmatched = [row for row in results if row["deduplication_status"] == "no-match-in-reviewed-public-inventories"]
    preferred = [row for row in unmatched if row["candidate_status"] == "official-deb-pair-static-review-candidate"]
    conditional = [row for row in unmatched if row["candidate_status"] == "conditional-official-deb-pair"]
    appimage = [row for row in unmatched if row["candidate_status"] == "appimage-static-pair-runtime-safety-pending"]
    return {"reviewed_projects": len(results),
            "two_official_release_tag_asset_records": sum(len(row["release_assets"]) == 2 for row in results),
            "two_tagged_source_license_documents": sum(len(row["source_licenses"]) == 2 for row in results),
            "existing_brand_matches": len(existing),
            "no_match_in_reviewed_public_inventories": len(unmatched),
            "unmatched_preferred_deb_static_review": len(preferred),
            "unmatched_conditional_deb_static_review": len(conditional),
            "unmatched_appimage_runtime_review_pending": len(appimage),
            "unmatched_explicit_holds": len(unmatched)-len(preferred)-len(conditional)-len(appimage),
            "installed_or_runtime_validated_this_review": 0,
            "new_software_identity_install_verified_count": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-repo", type=Path, required=True)
    parser.add_argument("--prior-catalog-review", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=MANIFEST)
    parser.add_argument("--retry-existing", action="store_true",
                        help="preserve completed records and retry incomplete source evidence")
    args = parser.parse_args()
    seeds = json.loads(SEEDS.read_text())["applications"]
    require(len(seeds) == len({app["app_id"] for app in seeds}), "duplicate-app")
    results = []
    old = {}
    if args.retry_existing:
        old = {row["app_id"]: row for row in json.loads(args.output.read_text())["applications"]}
    def review_incomplete(seed):
        row = old.get(seed["app_id"])
        if (row and len(row["release_assets"]) == 2 and len(row["source_licenses"]) == 2
                and row.get("project", {}).get("repository_default_readme")):
            return row
        fresh = review(seed)
        if row and len(row["release_assets"]) > len(fresh["release_assets"]):
            return row
        if row and row["release_assets"] == fresh["release_assets"]:
            licenses = {entry["tag"]: entry for entry in row["source_licenses"]}
            licenses.update({entry["tag"]: entry for entry in fresh["source_licenses"]})
            fresh["source_licenses"] = [licenses[asset["tag"]] for asset in fresh["release_assets"]
                                        if asset["tag"] in licenses]
            fresh["issues"] = [issue for issue in fresh["issues"]
                               if issue["reason"] != "source-license-unavailable"
                               or issue.get("tag") not in licenses]
        return fresh
    with ThreadPoolExecutor(max_workers=3) as executor:
        for result in executor.map(review_incomplete, seeds):
            print(result["app_id"], len(result["release_assets"]), len(result["source_licenses"]),
                  [row["reason"] for row in result["issues"]], flush=True)
            results.append(apply_seed_review(seeds[len(results)], result))
    dedup = deduplicate(seeds,results,args.live_repo,args.prior_catalog_review)
    doc = {"schema":"ming.catalog.community-release-review.v1","review_date":"2026-12-29",
           "review_status":"source-review-complete-with-explicit-holds",
           "scope":"Curated desktop scenarios; no package download, execution, service login, installation, popularity ranking or claim of domestic origin. Publisher Release API content identity only; no independent package signature or lifecycle result.",
           "deduplication":dedup,"applications":results,"summary":summarize(results),
           "new_application_count":0}
    args.output.write_text(json.dumps(doc,ensure_ascii=False,indent=2)+"\n")


if __name__ == "__main__":
    main()
