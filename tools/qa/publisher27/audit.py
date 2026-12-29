"""Lightweight publisher and existing-brand review. Never fetch installers."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BASE = "840c035ac465630abb3e45ed395cd2292239c8bb"
CATALOG = ROOT / "apps/ming-compat/publisher_catalog27.py"
APPSTREAM = "https://flathub.org/api/v2/appstream/"
ID = re.compile(r"[a-zA-Z_][\w-]*(?:\.[a-zA-Z_][\w-]*){2,}", re.ASCII)
# Exact alternate names for projects whose Debian/Spark identity could differ.
ALIASES = {"io.gitlab.adhami3310.Converter": ["switcheroo", "gnome-switcheroo"],
           "io.github.JakubMelka.Pdf4qt": ["pdf4qt-editor", "pdf4qt-viewer"],
           "org.triliumnotes.Trilium": ["trilium-desktop", "trilium-next"],
           "org.kde.qrca": ["kde-qrca"], "org.gnome.World.Citations": ["gnome-citations"],
           "com.github.flxzt.rnote": ["rnote-git"], "io.github.faridjaff.StickyNotesCanvas": ["sticky-notes-canvas"]}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("Unexpected redirect")


def read_url(url, cache, filename):
    if cache:
        return (cache / filename).read_bytes()
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(url, timeout=20) as response:
        value = response.read(2**21 + 1)
        require(response.status == 200 and response.url == url and 0 < len(value) <= 2**21, url)
        return value


def normalize(word):
    return re.sub("[^a-z0-9一-龥]", "", word.lower())


def baseline(args):
    review = {"c04": BASE, "files": {}, "spark_listings": 0}
    brands = set()

    def add(name, data):
        review["files"][name] = sha(data)
        return json.loads(data)

    def include(doc):
        for item in doc.get("applications", []):
            brands.update(item.get(k) or "" for k in ("app_id", "name", "package_name", "repository"))
        for category in doc.get("categories", {}).values():
            for item in category:
                brands.update([item["name"], *item.get("aliases", [])])

    path = "assets/ming-store-catalog/"
    for file in sorted((ROOT / path).glob("*.json")):
        rel = path + file.name
        include(add("c04/" + file.name, subprocess.check_output(["git", "show", BASE + ":" + rel], cwd=ROOT)))
        include(add("current/" + file.name, file.read_bytes()))
    include(add("domestic", (HERE.parent / "domestic27/releases.json").read_bytes()))
    dynamic = add("dynamic", args.dynamic.read_bytes())
    require(len(dynamic["packages"]) == 1843, "Unexpected DEP-11 baseline")
    brands.update(dynamic["packages"] + dynamic["source_packages"])
    installed = add("installed", args.installed.read_bytes())
    expected = json.loads((HERE.parent / "catalog-release27/c04-installed-review.json").read_bytes())
    require(review["files"]["installed"] == expected["readback_sha256"], "Unknown installed-package snapshot")
    brands.update(item["name"] for item in installed)
    listings = json.loads((HERE.parent / "catalog-release27/spark-listing-review.json").read_bytes())
    for row in listings["listings"]:
        name = row["url"].split("/")[-2] + ".spark"
        require(re.fullmatch(r"https://cdn\.d\.store\.deepinos\.org\.cn/store/[a-z_]+/applist.json", row["url"]), name)
        items = add(name, read_url(row["url"], args.cache, name))
        require(review["files"][name] == row["sha256"], "Spark listing changed: " + name)
        review["spark_listings"] += len(items)
        for item in items:
            brands.update([item["Name"], item["Pkgname"], item.get("Website", "") or ""])
    review["dynamic_packages"], review["installed_packages"] = len(dynamic["packages"]), len(installed)
    return {normalize(x) for x in brands if x}, review


def extract(app_id, category, summary, raw):
    d = json.loads(raw)
    metadata = d["metadata"]
    identity = {key.removeprefix("flathub::verification::"): val for key, val in metadata.items()
                if key.startswith("flathub::verification::")}
    require(d["id"] == app_id and d["type"] == "desktop-application" and d["is_eol"] is False
            and identity["verified"] is True and d["is_free_license"] is True, app_id)
    if identity["method"] == "website":
        account = identity["website"]
    else:
        require(identity["method"] == "login_provider", app_id)
        account = identity["login_provider"] + "/" + identity["login_name"]
    require(d["bundle"]["value"] == f"app/{app_id}/x86_64/stable" and d["bundle"]["type"] == "flatpak"
            and d["launchable"] == {"type": "desktop-id", "value": app_id + ".desktop"}
            and d["urls"]["homepage"].startswith("https://"), app_id)
    runtime = d["bundle"]["runtime"]
    require(re.fullmatch(r"org\.(gnome|kde|freedesktop)\.Platform/x86_64/[0-9.]+", runtime), runtime)
    record = {"app_id": app_id, "name": d["name"], "category": category, "summary": summary,
              "publisher": d["developer_name"], "license": d["project_license"],
              "homepage": d["urls"]["homepage"], "verification_url": "https://flathub.org/apps/" + app_id,
              "verified_by": account, "runtime": runtime}
    require(all(value and value.isprintable() for value in record.values()), app_id)
    return record, {"app_id": app_id, "api": APPSTREAM + app_id, "sha256": sha(raw),
                    "identity": identity, "latest_appstream_version": d["releases"][0]["version"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dynamic", type=Path, required=True)
    parser.add_argument("--installed", type=Path, required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    brands, review = baseline(args)
    entries = []
    review["evidence"] = []
    for line in (HERE / "selection.tsv").read_text().splitlines():
        app_id, category, summary = line.split("\t")
        require(ID.fullmatch(app_id), app_id)
        item, evidence = extract(app_id, category, summary, read_url(APPSTREAM + app_id, args.cache, app_id))
        names = [app_id, item["name"], item["homepage"], *ALIASES.get(app_id, [])]
        if app_id != "io.gitlab.adhami3310.Converter":
            names.append(app_id.split(".")[-1])
        aliases = {normalize(x) for x in names}
        require(not brands.intersection(aliases), "Brand overlap: " + app_id + str(brands.intersection(aliases)))
        brands.update(aliases)
        entries.append(item)
        review["evidence"].append(evidence)
    review.update({"count": len(entries), "scope": "Publisher metadata only. No installed, launched or upgraded count."})
    header = '"""Reviewed stable x86_64 Flathub identities. Generated by tools/qa/publisher27/audit.py."""\n\n'
    output = header + "APPLICATIONS = " + json.dumps(entries, ensure_ascii=False, indent=4) + "\n"
    if args.write:
        CATALOG.write_text(output)
        (HERE / "review.json").write_text(json.dumps(review, indent=2, ensure_ascii=False) + "\n")
    else:
        require(CATALOG.read_text() == output, "Identity, license, runtime or selection changed")
    print(review["count"], "metadata reviews only")


if __name__ == "__main__":
    main()
