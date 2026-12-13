#!/usr/bin/env python3
"""Build an optional, hash-pinned ARM64 userspace without executing guest code.

Requires Python 3.9+, Node/npm and lief (native ELF dependency renaming).
Outputs remain outside source control. No signing key is read by this builder.
"""

import argparse
import hashlib
import io
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import urllib.request
from uuid import uuid4
import zipfile


DEBIAN_SHA = "48fb00926fe468d83ca04ee6775f36350d17e0f328dfcb03aadb5de0c52ae3f6"
NODE_SHA = "0b2d9f564b6594222a62c82e1df2efe119dd4a4aff29644f4dd325bf360b6bcc"
TERMUX = {
    "proot": ("p/proot/proot_5.1.107.105_aarch64.deb", "da329490a50b9708d3be17357013cb3cd1c20b84c1849b51d437cb19ea2b1439"),
    "libtalloc": ("libt/libtalloc/libtalloc_2.5.0_aarch64.deb", "556591f43bb773ad8777e1a29522640866a55f95dab71914418b94a8c58ad5a7"),
    "libandroid-shmem": ("liba/libandroid-shmem/libandroid-shmem_0.7_aarch64.deb", "0da3a24d558b93c92bcf8d611e0826a99ff96e396b148e6cdf33b47c47c57ff6"),
}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while data := source.read(1024 * 1024):
            digest.update(data)
    return digest.hexdigest()


def download(url, destination, digest, headers=None):
    if destination.exists() and sha256(destination) == digest:
        return destination
    temporary = destination.with_name(f"{destination.name}.{uuid4()}.part")
    request = urllib.request.Request(url, headers={"User-Agent": "Ming-OS-Lite-builder/1", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, temporary.open("xb") as output:
            shutil.copyfileobj(response, output)
        if sha256(temporary) != digest:
            raise ValueError(f"SHA-256 mismatch for {destination.name}")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    if sha256(destination) != digest:
        raise ValueError(f"SHA-256 mismatch for {destination.name}")
    return destination


def debian(cache):
    destination = cache / "debian-trixie-arm64.tar.gz"
    if not destination.exists() or sha256(destination) != DEBIAN_SHA:
        token_url = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/debian:pull"
        with urllib.request.urlopen(token_url, timeout=30) as response:
            token = json.load(response)["token"]
        return download(f"https://registry-1.docker.io/v2/library/debian/blobs/sha256:{DEBIAN_SHA}",
                        destination, DEBIAN_SHA, {"Authorization": f"Bearer {token}"})
    return destination


def deb_files(path):
    raw = path.read_bytes()
    if raw[:8] != b"!<arch>\n":
        raise ValueError("Invalid Debian archive")
    position = 8
    while position < len(raw):
        header = raw[position:position + 60]
        size = int(header[48:58])
        name = header[:16].decode().strip().rstrip("/")
        payload = raw[position + 60:position + 60 + size]
        position += 60 + size + size % 2
        if name.startswith("data.tar"):
            return tarfile.open(fileobj=io.BytesIO(payload))
    raise ValueError("Missing Debian data archive")


def build_native(cache, output, rootfs):
    import lief
    output.mkdir(parents=True, exist_ok=True)
    paths = {
        "proot": {"bin/proot": "libming_proot.so", "libexec/proot/loader": "libming_loader.so"},
        "libtalloc": {"lib/libtalloc.so.2.5.0": "libming_talloc.so"},
        "libandroid-shmem": {"lib/libandroid-shmem.so": "libandroid-shmem.so"},
    }
    report = {}
    notices = output.parent.parent / "notices"
    notices.mkdir(exist_ok=True)
    for package, (url, digest) in TERMUX.items():
        archive = download(f"https://packages.termux.dev/apt/termux-main/pool/main/{url}", cache / Path(url).name, digest)
        with deb_files(archive) as tar:
            for member in tar:
                if (member.isfile() or member.issym()) and "/share/doc/" in member.name and member.name.endswith("/copyright"):
                    if member.issym():
                        license_name = {"GPL-2.0.txt": "GPL-2", "GPL-3.0.txt": "GPL-3"}.get(Path(member.linkname).name)
                        if not license_name:
                            raise ValueError(f"Unknown package license {package}")
                        with tarfile.open(rootfs) as debian_tree:
                            with debian_tree.extractfile(f"usr/share/common-licenses/{license_name}") as source:
                                (notices / f"{package}-copyright").write_bytes(source.read())
                    else:
                        with tar.extractfile(member) as source:
                            (notices / f"{package}-copyright").write_bytes(source.read())
            for suffix, filename in paths[package].items():
                member = tar.getmember(f"./data/data/com.termux/files/usr/{suffix}")
                target = output / filename
                with tar.extractfile(member) as source:
                    target.write_bytes(source.read())
                binary = lief.parse(str(target))
                if "libtalloc.so.2" in binary.libraries:
                    binary.remove_library("libtalloc.so.2")
                    binary.add_library("libming_talloc.so")
                    binary.write(str(target))
                target.chmod(0o755)
        report[package] = {"url": f"https://packages.termux.dev/apt/termux-main/pool/main/{url}", "sha256": digest}
    return report


class RootfsArchive:
    def __init__(self, zip_file):
        self.zip = zip_file
        self.symlinks = {}
        self.executables = []
        self.total = 0
        self.names = set()

    def add(self, path, contents, executable=False):
        if path in self.names:
            raise ValueError(f"Duplicate runtime file {path}")
        self.names.add(path)
        info = zipfile.ZipInfo(path, (2026, 12, 12, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        with self.zip.open(info, "w", force_zip64=True) as destination:
            while data := contents.read(1024 * 1024):
                destination.write(data)
                self.total += len(data)
        if executable:
            self.executables.append(path)

    def add_tar(self, source, prefix="", skip=(), destination="rootfs"):
        with tarfile.open(source) as tar:
            for member in tar:
                name = member.name.removeprefix("./").removeprefix(prefix)
                path = PurePosixPath(name)
                if not name or name == "." or name in skip:
                    continue
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError(f"Invalid guest path {name}")
                target = f"{destination}/{name}"
                if member.isfile():
                    with tar.extractfile(member) as contents:
                        self.add(target, contents, bool(member.mode & 0o111))
                elif member.issym():
                    self.symlinks[target] = member.linkname
                elif member.islnk():
                    with tar.extractfile(member) as contents:
                        self.add(target, contents, bool(member.mode & 0o111))
                elif not member.isdir():
                    raise ValueError(f"Unsupported guest file {name}")


def build(output, cache, agent, version):
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version):
        raise ValueError("Invalid Ming OS Lite version")
    output.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    rootfs = debian(cache)
    native = build_native(cache, output / "jniLibs" / "arm64-v8a", rootfs)
    node = download("https://nodejs.org/dist/v22.19.0/node-v22.19.0-linux-arm64.tar.xz",
                    cache / "node-v22.19.0-linux-arm64.tar.xz", NODE_SHA)
    dependencies = output / "agent"
    dependencies.mkdir(exist_ok=True)
    for name in ["package.json", "package-lock.json"]:
        shutil.copyfile(agent / name, dependencies / name)
    subprocess.run(["npm", "ci", "--omit=dev", "--ignore-scripts", "--os=linux", "--cpu=arm64"],
                   cwd=dependencies, check=True)
    archive = output / f"ming-os-lite-{version}-arm64-v8a.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as target:
        tree = RootfsArchive(target)
        tree.add_tar(rootfs, skip=("etc/os-release", "usr/lib/os-release"))
        # Keep Debian's complete copyright files and identify the derivative explicitly.
        identity = f'NAME="Ming OS Lite"\nID=ming-os-lite\nID_LIKE=debian\nVERSION_ID="{version}"\nPRETTY_NAME="Ming OS Lite (Debian 13)"\n'
        tree.symlinks.pop("rootfs/etc/os-release", None)
        tree.add("rootfs/etc/os-release", io.BytesIO(identity.encode()))
        tree.add_tar(node, prefix="node-v22.19.0-linux-arm64/", destination="rootfs/usr")
        for directory in ["bin", "lib", ".pi"]:
            for path in sorted((agent / directory).rglob("*")):
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as source:
                        tree.add(f"rootfs/opt/ming-agent/{path.relative_to(agent).as_posix()}", source, os.access(path, os.X_OK))
        for path in sorted((dependencies / "node_modules").rglob("*")):
            name = f"rootfs/opt/ming-agent/{path.relative_to(dependencies).as_posix()}"
            if path.is_symlink():
                tree.symlinks[name] = os.readlink(path)
            elif path.is_file():
                with path.open("rb") as source:
                    tree.add(name, source, os.access(path, os.X_OK))
        for path in sorted((output / "notices").iterdir()):
            with path.open("rb") as source:
                tree.add(f"rootfs/usr/share/doc/ming-os-lite/{path.name}", source)
        # /workspace and /ming-state are bind-mounted from persistent private Android storage.
        for name in ["workspace", "ming-state", "tmp", "dev", "proc", "sys"]:
            target.writestr(zipfile.ZipInfo(f"rootfs/{name}/", (2026, 12, 12, 0, 0, 0)), b"")
        index = {"executables": sorted(tree.executables), "symlinks": dict(sorted(tree.symlinks.items()))}
        target.writestr(zipfile.ZipInfo("ming-lite-files.json", (2026, 12, 12, 0, 0, 0)),
                        json.dumps(index, separators=(",", ":")))
    report = {"schema": 1, "id": "ming-os-lite", "base": "debian-13", "version": version,
              "platforms": {"arm64-v8a": {"size": archive.stat().st_size, "unpackedSize": tree.total,
                  "sha256": sha256(archive)}},
              "provenance": {"debianLayerSha256": DEBIAN_SHA, "nodeSha256": NODE_SHA, "native": native}}
    (output / "build-report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"archive": str(archive), "size": archive.stat().st_size, "unpackedSize": tree.total}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--version", default="0.1.0-preview")
    arguments = parser.parse_args()
    build(arguments.output.resolve(), arguments.cache.resolve(), Path(__file__).resolve().parents[2], arguments.version)
