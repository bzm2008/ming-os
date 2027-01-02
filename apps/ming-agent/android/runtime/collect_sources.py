#!/usr/bin/env python3
"""Collect exact Debian/Termux/Node sources beside a Ming OS Lite build.

Run after build_runtime.py. Downloads stay outside the checkout. Debian source
files are resolved by installed source version, checked against the .dsc SHA-256
table, and recorded in a local distribution index. Incomplete runs never write
the final index and can reuse previously verified downloads.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import tarfile
import urllib.parse
import urllib.request
from uuid import uuid4


SPEC = importlib.util.spec_from_file_location("lite_builder", Path(__file__).with_name("build_runtime.py"))
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
TERMUX_COMMIT = "a24abd65ff9ce4f8dfd9963fe064083f8ed206dc"
UPSTREAM = {
    "termux-packages": (
        f"https://codeload.github.com/termux/termux-packages/tar.gz/{TERMUX_COMMIT}",
        "termux-packages.tar.gz", "087d52bc56282ab8b24169ea7e0777236a31a85d761be37c6736779f0ae76e18"),
    "proot": (
        "https://codeload.github.com/termux/proot/zip/refs/tags/v5.1.107.105",
        "proot-v5.1.107.105.zip", "d41ccba799f2998b19f13b89cf1bcc756cdd1f264f8d74f41fbf6bcf77990971"),
    "libtalloc": (
        "https://www.samba.org/ftp/talloc/talloc-2.5.0.tar.gz",
        "talloc-2.5.0.tar.gz", "912afa237510ae542a7733998eb18a12bcda35ab6729c8e2ddb43e8d0ebab007"),
    "libandroid-shmem": (
        "https://codeload.github.com/termux/libandroid-shmem/tar.gz/refs/tags/v0.7",
        "libandroid-shmem-v0.7.tar.gz", "1e5ff8459bc0a8c229dd8a94b27d119987e09ef3414331c2b5ebfff20b98e867"),
    "node": (
        "https://nodejs.org/dist/v22.19.0/node-v22.19.0.tar.xz",
        "node-v22.19.0.tar.xz", "0272acfce50ce9ad060288321b1092719a7f19966f81419835410c59c09daa46"),
}


def fields(text):
    values = {}
    current = None
    for line in text.splitlines():
        if line.startswith((" ", "\t")) and current:
            values[current] += "\n" + line.strip()
        elif ": " in line:
            current, value = line.split(": ", 1)
            values[current] = value
        elif line.endswith(":"):
            current = line[:-1]
            values[current] = ""
        else:
            current = None
    return values


def installed_sources(layer):
    with tarfile.open(layer) as tree:
        status = tree.extractfile("var/lib/dpkg/status").read().decode()
    packages = {}
    for block in status.split("\n\n"):
        package = fields(block)
        if "Package" not in package:
            continue
        source = package.get("Source", package["Package"])
        match = re.fullmatch(r"([a-z0-9][a-z0-9+.-]*)(?: \(([^)]+)\))?", source)
        if not match:
            raise ValueError("Invalid Debian source package")
        identity = (match[1], match[2] or package["Version"])
        packages.setdefault(identity, []).append(package["Package"])
    return packages


def api(path):
    with urllib.request.urlopen(f"https://snapshot.debian.org/mr/{path}", timeout=60) as response:
        return json.load(response)


def snapshot_file(digest, target):
    """Snapshot's locator uses SHA-1. The .dsc adds SHA-256 verification below."""
    if target.is_file() and hashlib.sha1(target.read_bytes()).hexdigest() == digest:
        return
    temporary = target.with_name(f"{target.name}.{uuid4()}.part")
    try:
        with urllib.request.urlopen(f"https://snapshot.debian.org/file/{digest}", timeout=120) as response:
            with temporary.open("xb") as output:
                shutil.copyfileobj(response, output)
        if hashlib.sha1(temporary.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Snapshot hash mismatch: {target.name}")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def collect_debian(identity, binaries, destination):
    name, version = identity
    directory = destination / "debian" / f"{name}_{version.replace(':', '_')}"
    directory.mkdir(parents=True, exist_ok=True)
    response = api(f"package/{name}/{urllib.parse.quote(version, safe='')}/srcfiles")
    files = []
    for item in response["result"]:
        digest = item["hash"]
        records = api(f"file/{digest}/info")["result"]
        filenames = {record["name"] for record in records}
        if len(filenames) != 1:
            raise ValueError(f"Ambiguous source filename: {name}")
        filename = filenames.pop()
        if Path(filename).name != filename or filename.startswith("."):
            raise ValueError("Unsafe source filename")
        target = directory / filename
        snapshot_file(digest, target)
        files.append(target)
    descriptors = [path for path in files if path.suffix == ".dsc"]
    if len(descriptors) != 1:
        raise ValueError(f"Missing source descriptor for {name}")
    checksums = fields(descriptors[0].read_text())["Checksums-Sha256"].splitlines()
    checked = set()
    for row in checksums:
        if not row.strip():
            continue
        digest, size, filename = row.split()
        target = directory / filename
        if target not in files or target.stat().st_size != int(size) or builder.sha256(target) != digest:
            raise ValueError(f"Debian .dsc SHA-256 mismatch: {name}/{filename}")
        checked.add(target)
    if checked != {path for path in files if path not in descriptors and not path.name.endswith(".git.tar.xz")}:
        raise ValueError(f"Unlisted Debian source archive for {name}")
    return {"name": name, "version": version, "binaries": sorted(binaries),
            "files": [{"path": str(path.relative_to(destination)), "size": path.stat().st_size,
                       "sha256": builder.sha256(path)} for path in sorted(files)]}


def collect(output, cache):
    report_path = output / "build-report.json"
    report = json.loads(report_path.read_text())
    if report.get("provenance", {}).get("debianLayerSha256") != builder.DEBIAN_SHA:
        raise ValueError("Build report and source collector use different Debian layers")
    destination = output / "sources"
    destination.mkdir(exist_ok=True)
    # Remove only the completion marker if rebuilding an existing source set.
    (destination / "sources.json").unlink(missing_ok=True)
    layer = builder.debian(cache)
    packages = installed_sources(layer)
    def one(item):
        result = collect_debian(item[0], item[1], destination)
        print(f"Collected Debian {result['name']} {result['version']}", flush=True)
        return result
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(one, sorted(packages.items())))
        debian = results
    upstream = []
    for name, (url, filename, digest) in UPSTREAM.items():
        path = builder.download(url, cache / filename, digest)
        target = destination / filename
        shutil.copyfile(path, target)
        upstream.append({"name": name, "url": url, "path": filename,
                         "size": target.stat().st_size, "sha256": digest})
        print(f"Collected upstream {name}", flush=True)
    # The runtime ZIP includes the exact JS and npm source used by this build.
    shutil.copyfile(Path(__file__).with_name("build_runtime.py"), destination / "build_runtime.py")
    shutil.copyfile(Path(__file__), destination / "collect_sources.py")
    instructions = (
        "Ming OS Lite corresponding source materials\n\n"
        "debian/: exact source versions from the distributed dpkg status. Each .dsc\n"
        "and its orig/debian archives are supplied together. Use dpkg-source -x and\n"
        "Debian's documented package build environment to rebuild each package.\n\n"
        f"termux-packages.tar.gz: build recipes and patches at {TERMUX_COMMIT}.\n"
        "The three upstream archives use the versions in those package recipes.\n"
        "Use Termux's build-package.sh -a aarch64 for proot, libtalloc and libandroid-shmem.\n"
        "build_runtime.py records the sole post-build ELF change: PRoot's talloc\n"
        "dependency is renamed to libming_talloc.so before APK packaging.\n\n"
        "node-v22.19.0.tar.xz: upstream Node source and bundled dependency licenses.\n"
        "The runtime ZIP contains /opt/ming-agent JS and npm sources plus licenses.\n"
        "Debian and native copyright/license texts remain in the runtime and notices/.\n"
        "sources.json records sizes and SHA-256. Distribute this entire directory\n"
        "alongside the exact binary release.\n")
    (destination / "README.txt").write_text(instructions)
    index = {"schema": 1, "version": report["version"], "runtime": report["platforms"],
             "termuxBuildCommit": TERMUX_COMMIT, "debian": debian, "upstream": upstream}
    temporary = destination / f"sources-{uuid4()}.part"
    temporary.write_text(json.dumps(index, indent=2) + "\n")
    temporary.replace(destination / "sources.json")
    print(f"Collected {len(debian)} Debian source packages and {len(upstream)} upstream archives")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    arguments = parser.parse_args()
    collect(arguments.output.resolve(), arguments.cache.resolve())
