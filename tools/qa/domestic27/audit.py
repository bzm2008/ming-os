"""Read publisher release metadata or download and inspect pinned Linux objects.

No package or bundled executable is run. Downloads are private scratch files
on a GitHub-hosted Linux runner and are removed after inspection.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.error
import urllib.request


MANIFEST = Path(__file__).with_name("releases.json")
DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com",
                  "objects.githubusercontent.com", "github-releases.githubusercontent.com"}
RAW_HOSTS = {"raw.githubusercontent.com"}
MAX_BYTES = 512 * 1024**2
MAX_METADATA = 2 * 1024**2
TIMEOUT = 300
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\Z")
REPO_ID = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def url_host(url, allowed):
    parts = urllib.parse.urlsplit(url)
    require(parts.scheme == "https" and parts.hostname in allowed
            and parts.username is None and parts.password is None
            and parts.port in (None, 443) and not parts.fragment, "Unapproved URL")
    return parts.hostname


class AllowlistRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url_host(newurl, self.allowed)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_https(url, allowed):
    url_host(url, allowed)
    opener = urllib.request.build_opener(AllowlistRedirect(allowed))
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json" if "api.github.com" in allowed else "*/*",
        "User-Agent": "Ming-OS-27-Catalog-QA/1",
    })
    response = opener.open(request, timeout=25)
    try:
        require(response.status == 200, "Unexpected HTTP status")
        url_host(response.geturl(), allowed)
    except Exception:
        response.close()
        raise
    return response


def fetch_small(url, allowed):
    with open_https(url, allowed) as response:
        data = response.read(MAX_METADATA + 1)
    require(len(data) <= MAX_METADATA, "Metadata too large")
    return data


def canonical_asset_url(repo, tag, name):
    return f"https://github.com/{repo}/releases/download/{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(name, safe='')}"


def validate_manifest(manifest):
    require(manifest["schema"] == "ming.catalog.domestic-release-review.v1", "Unknown manifest schema")
    seen = set()
    for app in manifest["applications"]:
        require(SAFE_ID.fullmatch(app["app_id"]) and app["app_id"] not in seen, "Duplicate or invalid app ID")
        seen.add(app["app_id"])
        require(REPO_ID.fullmatch(app["repository"]), "Invalid official repository ID")
        require(app["format"] in ("deb", "appimage"), "Unsupported format")
        require(len(app["releases"]) == 2, "Exactly two release objects required")
        require(app["releases"][0]["tag"] != app["releases"][1]["tag"], "Previous and latest releases must differ")
        require(app["releases"][0]["sha256"] != app["releases"][1]["sha256"], "Previous and latest assets must differ")
        for release in app["releases"]:
            require(release["url"] == canonical_asset_url(app["repository"], release["tag"], release["name"]),
                    "Artifact URL differs from pinned official URL")
            require(release["name"].lower().endswith("." + app["format"]), "Mismatched asset suffix")
            require(SHA256.fullmatch(release["sha256"]), "Invalid SHA256")
            require(0 < release["bytes"] <= MAX_BYTES, "Unsupported size")
            require(isinstance(release["asset_id"], int) and release["asset_id"] > 0, "Invalid release asset ID")
            license_file = release.get("source_license")
            if license_file:
                prefix = f"https://raw.githubusercontent.com/{app['repository']}/{release['tag']}/"
                require(license_file["url"].startswith(prefix)
                        and SHA256.fullmatch(license_file["sha256"]),
                        "Invalid release-scoped license evidence")


def check_release_metadata(app, release):
    repo = app["repository"]
    tag = urllib.parse.quote(release["tag"], safe="")
    api = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    return verify_release_metadata(app, release, json.loads(fetch_small(api, {"api.github.com"})))


def verify_release_metadata(app, release, value):
    repo = app["repository"]
    tag = urllib.parse.quote(release["tag"], safe="")
    api = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    require(value["tag_name"] == release["tag"] and value["draft"] is False and value["prerelease"] is False,
            "Release draft, prerelease or tag mismatch")
    assets = [item for item in value["assets"] if item["id"] == release["asset_id"]]
    require(len(assets) == 1, "Asset ID missing or ambiguous")
    item = assets[0]
    require(item["name"] == release["name"] and item["browser_download_url"] == release["url"]
            and item["size"] == release["bytes"] and item["digest"] == "sha256:" + release["sha256"],
            "Official release metadata changed")
    return {"api": api, "tag": value["tag_name"], "asset_id": item["id"],
            "published_at": value["published_at"], "size": item["size"], "sha256": release["sha256"]}


def check_license(release):
    evidence = release.get("source_license")
    if evidence is None:
        return None
    data = fetch_small(evidence["url"], RAW_HOSTS)
    require(hashlib.sha256(data).hexdigest() == evidence["sha256"], "Pinned source license changed")
    return evidence


def download(release, target):
    digest = hashlib.sha256()
    start = time.monotonic()
    total = 0
    with open_https(release["url"], DOWNLOAD_HOSTS) as response, target.open("xb") as file:
        length = response.headers.get("Content-Length")
        require(length is None or int(length) == release["bytes"], "Asset content-length mismatch")
        final_host = url_host(response.geturl(), DOWNLOAD_HOSTS)
        for data in iter(lambda: response.read(1024 * 1024), b""):
            total += len(data)
            require(total <= release["bytes"] and time.monotonic() - start < TIMEOUT, "Transfer limit exceeded")
            digest.update(data)
            file.write(data)
    require(total == release["bytes"] and digest.hexdigest() == release["sha256"], "Asset size or SHA256 mismatch")
    return {"bytes": total, "sha256": digest.hexdigest(), "final_host": final_host,
            "seconds": round(time.monotonic() - start, 2)}


def desktop_fields(data):
    require(len(data) <= 64 * 1024, "Oversize desktop file")
    fields = {}
    in_entry = False
    for line in data.decode("utf-8").splitlines():
        line = line.strip()
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
        elif in_entry and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if key in {"Type", "Name", "Exec", "NoDisplay", "Hidden"}:
                fields[key] = value
    return fields


def visible_application(fields):
    return (fields.get("Type") == "Application" and bool(fields.get("Exec")) and bool(fields.get("Name"))
            and fields.get("NoDisplay", "").lower() != "true" and fields.get("Hidden", "").lower() != "true")


def inspect_deb(path):
    with path.open("rb") as stream:
        require(stream.read(8) == b"!<arch>\n", "Invalid DEB archive header")
    fields = subprocess.check_output(
        ["dpkg-deb", "--showformat=${Package}\\t${Version}\\t${Architecture}", "--show", str(path)],
        universal_newlines=True, timeout=30).split("\t")
    require(len(fields) == 3 and fields[2] == "amd64" and SAFE_ID.fullmatch(fields[0]) and fields[1],
            "DEB package or architecture mismatch")
    identities = []
    footprint = 0
    # List and read the relevant small desktop files directly from the tar
    # stream, without unpacking the vendor payload or executing maintainer scripts.
    with subprocess.Popen(["timeout", "120s", "dpkg-deb", "--fsys-tarfile", str(path)], stdout=subprocess.PIPE) as process:
        try:
            with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                for entry in archive:
                    require(0 <= entry.size <= 8 * 1024**3, "Unexpected archive entry length")
                    footprint += max(1, (entry.size + 4095) // 4096)*4096
                    require(footprint < 8 * 1024**3, "Unpacked data exceeds bounds")
                    parts = PurePosixPath(entry.name).parts
                    if len(parts) != 4 or parts[:3] != ("usr", "share", "applications"):
                        continue
                    if not entry.isfile() or not entry.name.endswith(".desktop") or entry.size > 64*1024:
                        continue
                    data = archive.extractfile(entry).read()
                    desktop = desktop_fields(data)
                    if visible_application(desktop):
                        identities.append({"id": parts[-1], **desktop})
            # Tar readers can stop on the end-of-archive header before the
            # decompressor finishes emitting its padding. Drain to EOF so a
            # valid archive does not masquerade as a broken pipe.
            while process.stdout.read(64 * 1024):
                pass
        finally:
            process.stdout.close()
        require(process.wait(timeout=30) == 0, "dpkg-deb could not list payload")
    require(identities, "No visible desktop application in the DEB payload")
    size = subprocess.check_output(["dpkg-deb", "--field", str(path), "Installed-Size"],
                                   timeout=20, universal_newlines=True).strip()
    # For a missing field, estimate blocks from the exact, digest-verified
    # package stream. The UI must identify this as an estimate.
    require(not size or (size.isdigit() and 0 < int(size) < 8 * 1024**2), "Invalid Installed-Size")
    return {"package": fields[0], "version": fields[1], "architecture": fields[2], "desktop_entries": identities,
            "installed_bytes": int(size)*1024 if size else footprint,
            "size_source": "Installed-Size" if size else "estimated-4k-blocks"}


def appimage_offset(path):
    with path.open("rb") as stream:
        header = stream.read(64)
        require(len(header) == 64 and header[:4] == b"\x7fELF" and header[4:6] == b"\x02\x01"
                and header[8:11] == b"AI\x02", "Not a 64-bit little-endian type-2 AppImage")
        require(struct.unpack_from("<H", header, 18)[0] == 62, "Not x86-64 ELF")
        offset = struct.unpack_from("<Q", header, 40)[0]
        section_size, section_count = struct.unpack_from("<HH", header, 58)
        offset += section_size * section_count
        require(64 <= offset <= path.stat().st_size - 96, "Invalid AppImage section boundary")
        stream.seek(offset)
        require(stream.read(4) == b"hsqs", "AppImage has no expected SquashFS boundary")
    return offset


def inspect_appimage(path):
    offset = appimage_offset(path)
    command = ["unsquashfs", "-offset", str(offset)]
    listing = subprocess.check_output(command + ["-ls", str(path)], universal_newlines=True, timeout=60)
    paths = []
    for line in listing.splitlines():
        if line.startswith("squashfs-root/") and line.endswith(".desktop"):
            relative = line[len("squashfs-root/"):]
            parts = PurePosixPath(relative).parts
            if len(parts) == 4 and parts[:3] == ("usr", "share", "applications") and SAFE_ID.fullmatch(parts[-1]):
                paths.append(relative)
            if len(parts) == 1 and SAFE_ID.fullmatch(parts[-1]):
                paths.append(relative)
    identities = []
    for entry in paths:
        # Some AppImage root .desktop entries are symlinks; inspect the
        # corresponding usr/share/applications file when available.
        try:
            data = subprocess.check_output(command + ["-cat", str(path), entry], timeout=20)
            desktop = desktop_fields(data)
        except (subprocess.SubprocessError, UnicodeError, ValueError):
            continue
        if visible_application(desktop):
            identities.append({"id": PurePosixPath(entry).name, **desktop})
    require(identities, "No inspectable visible desktop application in AppImage")
    return {"architecture": "amd64", "squashfs_offset": offset, "desktop_entries": identities}


def inspect_baseline(app, identity, baseline):
    if baseline is None:
        return {"dep11_checked": False}
    matched = sorted(set(baseline.get("packages", [])) & ({identity.get("package")} | set(app["package_aliases"])))
    return {"dep11_checked": True, "existing_dep11_packages": matched}


def verify_app(app, do_download, baseline):
    output = {"app_id": app["app_id"], "format": app["format"], "existing_spark_listing": app["spark_matches"],
              "existing_c04_static": app["existing_c04_static"], "releases": [], "passed": False,
              "installed": False, "runtime_tested": False, "actual_update_tested": False,
              "publisher_signature_verified": False, "publisher_terms_confirmed": False,
              "publisher_terms_url": app.get("publisher_terms_url"),
              "requires_explicit_license_acceptance_for_runtime": app.get(
                  "requires_explicit_license_acceptance_for_runtime", False)}
    for release in reversed(app["releases"]):
        result = {"tag": release["tag"], "url": release["url"], "passed": False}
        try:
            result["official_metadata"] = check_release_metadata(app, release)
            result["source_license"] = check_license(release)
            if do_download:
                with tempfile.TemporaryDirectory(prefix="ming-domestic27-") as directory:
                    path = Path(directory) / ("publisher." + app["format"])
                    result["download"] = download(release, path)
                    identity = inspect_deb(path) if app["format"] == "deb" else inspect_appimage(path)
                    result["identity"] = identity
                    if app["format"] == "deb":
                        result["package_alias_matches"] = identity["package"] in app["package_aliases"]
                    result["baseline"] = inspect_baseline(app, identity, baseline)
            result["passed"] = True
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as error:
            # Exceptions from transports or archive tools can contain signed redirect queries.
            result["failure"] = type(error).__name__
            if type(error) is ValueError and re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", str(error)):
                result["detail"] = str(error)
            if isinstance(error, urllib.error.HTTPError):
                result["status"] = error.code
        output["releases"].append(result)
    output["passed"] = all(item["passed"] for item in output["releases"])
    if do_download and output["passed"]:
        old, new = [item["identity"] for item in output["releases"]]
        common = {item["id"] for item in old["desktop_entries"]} & {item["id"] for item in new["desktop_entries"]}
        output["common_desktop_ids"] = sorted(common)
        output["same_desktop_identity"] = bool(common)
        if app["format"] == "deb":
            output["strictly_newer_deb"] = (old["package"] == new["package"] and subprocess.run(
                ["dpkg", "--compare-versions", new["version"], "gt", old["version"]], check=False).returncode == 0)
        output["passed"] = output["passed"] and bool(common) and output.get("strictly_newer_deb", True)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apps", nargs="+", help="One or more app IDs, or all")
    parser.add_argument("--download", action="store_true", help="Download both versions and inspect without execution")
    parser.add_argument("--baseline", type=Path, help="Optional signed Debian DEP-11 inventory JSON from catalog-release27")
    parser.add_argument("--output", type=Path, help="Required result JSON for remote inspection")
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text())
    validate_manifest(manifest)
    apps = manifest["applications"]
    if not args.apps:
        print(json.dumps([{"app_id": item["app_id"], "spark_matches": item["spark_matches"],
                           "total_bytes": sum(x["bytes"] for x in item["releases"])} for item in apps],
                         ensure_ascii=False, indent=2))
        return 0
    require(args.output and not args.output.exists(), "Provide an unused output path")
    selected_ids = {item["app_id"] for item in apps} if args.apps == ["all"] else set(args.apps)
    selected = [item for item in apps if item["app_id"] in selected_ids]
    require(len(selected) == len(selected_ids), "Unknown app ID")
    if args.download:
        require(sys.platform.startswith("linux") and os.geteuid() != 0
                and os.environ.get("GITHUB_ACTIONS") == "true"
                and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os",
                "Binary download requires an unprivileged repository GitHub-hosted Linux worker")
        require(shutil.which("dpkg-deb") and shutil.which("unsquashfs"), "Install dpkg and squashfs-tools on the runner")
    baseline = json.loads(args.baseline.read_text()) if args.baseline else None
    results = []
    for app in selected:
        result = verify_app(app, args.download, baseline)
        results.append(result)
        print(json.dumps({"app_id": app["app_id"], "passed": result["passed"]}), flush=True)
    report = {"schema": "ming.catalog.domestic-release-audit.v1", "mode": "download-inspect" if args.download else "metadata",
              "results": results, "count": len(results), "passed": sum(result["passed"] for result in results)}
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    return 0 if report["passed"] == report["count"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
