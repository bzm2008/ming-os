#!/usr/bin/env python3
"""Verify and package a collected Ming OS Lite build for a caller's HTTPS host.

This prepares a local reviewable release directory. It performs no upload and
does not change application OTA channels. The existing Ed25519 signing key is
passed only to the signer through its documented environment variable.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from urllib.parse import urlsplit


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        while data := source.read(1024 * 1024):
            result.update(data)
    return result.hexdigest()


def verify_sources(build, report):
    directory = build / "sources"
    index = json.loads((directory / "sources.json").read_text())
    if index.get("schema") != 1 or index.get("version") != report["version"] or index.get("runtime") != report["platforms"]:
        raise ValueError("Sources belong to a different runtime build")
    if not index.get("debian") or not index.get("upstream"):
        raise ValueError("Missing corresponding sources")
    entries = [file for package in index["debian"] for file in package["files"]] + index["upstream"]
    root = directory.resolve()
    for entry in entries:
        path = directory / entry["path"]
        if not path.resolve().is_relative_to(root) or path.is_symlink() or not path.is_file():
            raise ValueError("Invalid corresponding source path")
        if path.stat().st_size != entry["size"] or digest(path) != entry["sha256"]:
            raise ValueError(f"Corresponding source checksum mismatch: {entry['path']}")
    for path in directory.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("Source distribution contains unsupported file types")
    return directory


def prepare(build, destination, base_url):
    url = urlsplit(base_url)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Distribution base must be credential-free HTTPS without query or fragment")
    if not os.environ.get("MING_TEA_RELEASE_SIGNING_KEY_FILE"):
        raise ValueError("MING_TEA_RELEASE_SIGNING_KEY_FILE is required")
    report = json.loads((build / "build-report.json").read_text())
    if report.get("schema") != 1 or report.get("id") != "ming-os-lite" or report.get("base") != "debian-13" or not re.fullmatch(
            r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", report.get("version", "")):
        raise ValueError("Invalid Ming OS Lite build report")
    source_directory = verify_sources(build, report)
    version = report["version"]
    archive = build / f"ming-os-lite-{version}-arm64-v8a.zip"
    platform = report["platforms"]["arm64-v8a"]
    if not archive.is_file() or archive.stat().st_size != platform["size"] or digest(archive) != platform["sha256"]:
        raise ValueError("Runtime archive checksum mismatch")
    # A new directory prevents overwriting a previously inspected release.
    destination.mkdir(parents=True, exist_ok=False)
    source_archive = destination / f"ming-os-lite-{version}-sources.tar.gz"
    with tarfile.open(source_archive, "w:gz") as bundle:
        bundle.add(source_directory, arcname="sources")
    shutil.copyfile(archive, destination / archive.name)
    shutil.copyfile(build / "build-report.json", destination / "build-report.json")
    source_spec = {"url": f"{base_url.rstrip('/')}/{source_archive.name}",
                   "size": source_archive.stat().st_size, "sha256": digest(source_archive)}
    spec_path = destination / "source-asset.json"
    spec_path.write_text(json.dumps(source_spec, indent=2) + "\n")
    signer = Path(__file__).resolve().parents[2] / "bin/create-lite-manifest.mjs"
    subprocess.run(["node", str(signer), str(build / "build-report.json"), str(archive),
                    f"{base_url.rstrip('/')}/{archive.name}", str(destination / "latest.json"), str(spec_path)], check=True)
    files = sorted(path for path in destination.iterdir() if path.is_file())
    (destination / "SHA256SUMS").write_text("".join(f"{digest(path)}  {path.name}\n" for path in files))
    print(f"Prepared {destination.name}: signed runtime, corresponding sources, checksums")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--base-url", required=True)
    arguments = parser.parse_args()
    prepare(arguments.build.resolve(), arguments.destination.resolve(), arguments.base_url)
