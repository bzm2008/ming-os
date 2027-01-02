"""Independent byte-level release candidate inventory. No guest code is invoked."""
from dataclasses import dataclass
from pathlib import Path
import gzip
import hashlib
import io
import json
import os
import posixpath
import re
import socket
import stat
import struct
import subprocess
import sys
import tarfile

RELEASE = "27.0.0"
REPO = "bzm2008/ming-os"
BRANCH = "codex/ming-os-27-release"
KEY = "a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a"
LOCAL = frozenset("ming-backup ming-calculator ming-care ming-checksum ming-media-assist ming-music ming-papyrus-workbench ming-reader ming-recorder ming-search ming-share ming-tools ming-updates".split())
SHELL = "usr/lib/ming-os/ming_shell/"
TEA = "usr/lib/ming-tea/"
ELECTRON = TEA + "app-editor/node_modules/electron/dist/"
REPO_PATH = "usr/share/ming-os/packages/"
HASH = re.compile("[a-f0-9]{64}")
COMMIT = re.compile("[a-f0-9]{40}")
PACKAGE = re.compile("[a-z0-9][a-z0-9+.-]+")
VERSION = re.compile("[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,159}")
NPM_NAME = re.compile(r"(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+")
NPM_VERSION = re.compile(r"[0-9]+[.][0-9]+[.][0-9]+(?:[-+][A-Za-z0-9.+-]+)?")
MANIFEST = re.compile(r"(?:^|/)node_modules/(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+/package[.]json$")
PRIVATE_PEM = re.compile(br"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----")
LISTING = re.compile(r"([bcdlps-][rwxStTs-]{9})\s+(\d+)/(\d+)\s+(\d+(?:,\s*\d+)?)\s+"
                     r"\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?\s+(squashfs-root(?:/.*)?)$")
FORBIDDEN = frozenset(("usr/lib/ming-os/metrics27", "etc/xdg/autostart/ming-qa-metrics.desktop",
    "etc/lightdm/lightdm.conf.d/99-ming-live.conf", "etc/polkit-1/rules.d/47-ming-live.rules",
    "usr/bin/agent-focus-fixture", "usr/local/sbin/ming-qa", "home/minglive", "home/mingtester",
    "root/.ssh", "etc/xdg/autostart/ming-install.desktop",
    "var/lib/systemd/random-seed", "tmp/ming-build", "usr/sbin/policy-rc.d",
    "etc/ming-update/account-migration.json", "etc/ming-ota-slot", "home/.ming-ota",
    "usr/lib/ming-tea/app-chat/assets/connector-mapbox.png",
    "etc/xdg/autostart/ming-beta-qa.desktop"))
MATCH = {
    "usr/local/bin/ming-permissions": "assets/ming-permissions.py",
    "usr/local/lib/ming-os/ming_permissions27.py": "assets/ming_permissions27.py",
    "usr/local/lib/ming-os/ming_portal27.py": "assets/ming_portal27.py",
    "usr/local/bin/ming-storage-plan": "assets/ming-storage-plan.py",
    "usr/local/lib/ming-os/ming_storage_disks.py": "assets/ming_storage_disks.py",
    "usr/local/lib/ming-os/ming_storage_routes.py": "assets/ming_storage_routes.py",
    "usr/local/lib/ming-os/ming_wallpaper27.py": "assets/ming_wallpaper27.py",
    "usr/share/backgrounds/ming/white-jade.png": "assets/wallpaper-ming-2640-abstract.png",
    "usr/share/backgrounds/ming/jade-estuary.png": "desktop/design/wallpapers/jade-estuary.png",
    "usr/share/backgrounds/ming/evening-silk.png": "desktop/design/wallpapers/evening-silk.png",
    "usr/lib/ming-os/ming_sca.py": "system/ming-ai/ming_sca.py",
    "usr/local/lib/ming-os/ming_sca.py": "system/ming-ai/ming_sca.py",
    "usr/share/ming-music/assistant.cjs": "apps/ming-music/ming/assistant.cjs",
    SHELL + "catalog27.py": "desktop/shell/ming_shell/catalog27.py",
    SHELL + "desktop.py": "desktop/shell/ming_shell/desktop.py",
    "usr/lib/ming-os/lightdm27/software_display.py": "desktop/greeter/lightdm27/software_display.py",
    "usr/libexec/ming-lightdm-greeter": "desktop/greeter/lightdm27/ming-lightdm-greeter",
    "usr/local/sbin/ming-live-install": "tools/iso27/ming-live-install",
    "usr/local/lib/ming-os/ming-recorder/lib/encoder.py": "apps/ming-recorder/lib/encoder.py",
    "usr/local/lib/ming-os/ming-recorder/lib/timeline.py": "apps/ming-recorder/lib/timeline.py",
    "usr/local/lib/ming-os/ming-recorder/lib/capture.py": "apps/ming-recorder/lib/capture.py",
    SHELL + "desktop_grid.py": "desktop/shell/ming_shell/desktop_grid.py",
    SHELL + "dock_settings27.py": "desktop/shell/ming_shell/dock_settings27.py",
    SHELL + "taskbar27.py": "desktop/shell/ming_shell/taskbar27.py",
    SHELL + "layout27.py": "desktop/shell/ming_shell/layout27.py",
    "usr/local/sbin/ming-ota-ab": "assets/ming-ota-ab.py",
    "usr/local/sbin/ming-ota-ab-stage": "assets/ming-ota-ab-stage.sh",
    "usr/local/sbin/ming-slot-users": "assets/ming-slot-users.py",
    "usr/local/sbin/ming-state-compat": "assets/ming-state-compat.py",
    "usr/local/sbin/ming-ota-backup": "assets/ming-ota-backup.sh",
    "usr/lib/ming-os/ming-ota-bundle.py": "assets/ming-ota-bundle.py",
    "etc/ming-update/state-compat.json": "assets/ming-state-compat.json",
    "usr/libexec/ming-first-run": "assets/ming-first-run.py",
    "usr/lib/tmpfiles.d/ming-beta-scratch.conf": "tools/iso27/ming-beta-scratch.conf",
    "usr/local/sbin/ming-beta-stage": "system/ming-ai/ming-beta-stage",
    "usr/lib/ming-os/ming_beta.py": "system/ming-ai/ming_beta.py",
    "usr/lib/ming-os/ming_beta_manifest.py": "system/ming-ai/ming_beta_manifest.py",
    "usr/local/lib/ming-os/ming-updates/beta.py": "apps/ming-updates/beta.py",
    "usr/share/polkit-1/actions/org.mingos.beta-stage.policy": "system/ming-ai/org.mingos.beta-stage.policy",
    "usr/share/backgrounds/ming/terrace.png": "desktop/design/wallpapers/terrace.png",
    "usr/share/doc/ming-os/copyright": "LICENSE",
    "usr/share/ming-music/main.cjs": "apps/ming-music/ming/main.cjs",
    "usr/share/icons/hicolor/scalable/apps/ming-music.svg": "apps/ming-music/ming/ming-music.svg",
    TEA + "app-chat/assets/tea-hills.svg": "apps/ming-agent/app-chat/assets/tea-hills.svg",
}
EXECUTABLES = (
    "usr/bin/ming-wm", "usr/bin/ming-session", "usr/bin/ming-shell", "usr/bin/ming-term",
    "usr/bin/ming-lock", "usr/bin/ming-updated", "usr/bin/ming-powerd", "usr/bin/ming-oobe",
    "usr/bin/notify-send", "usr/bin/minisign", "usr/bin/ffmpeg", "usr/bin/mpv",
    "usr/local/bin/ming-install", "usr/local/bin/ming-update", "usr/local/bin/ming-updates",
    "usr/local/sbin/ming-ota-ab-health", "usr/local/sbin/ming-live-init",
    "usr/local/sbin/ming-package-installer", "usr/local/bin/ming-settings",
    "usr/local/bin/ming-store", "usr/bin/ming-music", "usr/bin/ming-tea", "usr/bin/papyrus-workbench")
FILES = (
    "usr/share/applications/ming-store.desktop", "usr/share/applications/ming-recorder.desktop",
    "usr/share/applications/ming-browser.desktop", "usr/share/applications/ming-updates.desktop",
    "usr/lib/x86_64-linux-gnu/girepository-1.0/Vte-3.91.typelib",
    "usr/lib/x86_64-linux-gnu/libvte-2.91-gtk4.so.0", "usr/lib/x86_64-linux-gnu/libnotify.so.4",
    "etc/systemd/system/ming-slot-users.service", "etc/systemd/system/ming-ota-ab-health.service",
    "etc/systemd/system/ming-ota-ab-health.timer", "etc/systemd/system/lightdm.service.d/20-ming-migration.conf",
    "etc/calamares/modules/users.conf", "usr/share/doc/ming-music/NOTICE",
    "usr/share/doc/ming-tea/LICENSE.node", "usr/share/doc/ming-tea/LICENSE.monaco",
    "usr/share/doc/ming-tea/ThirdPartyNotices.monaco.txt", "usr/share/doc/ming-tea/LICENSE.esbuild",
    "usr/share/doc/ming-papyrus-workbench/copyright", "usr/share/doc/ming-checksum/copyright",
    "usr/share/doc/ming-recorder/copyright", "usr/share/ming-music/core/src/server/local/library.mjs",
    TEA + "app-editor/dist/editor-ui.js", TEA + "app-editor/dist/editor.worker.js")

class AuditError(RuntimeError):
    pass


def require(ok, code):
    if not ok:
        raise AuditError(code)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dump(path, value):
    with path.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=True, sort_keys=True, indent=2)
        stream.write("\n")


def command(args, *, target=None, limit=120, code="host-reader-failed"):
    kwargs = dict(stderr=subprocess.DEVNULL, timeout=limit, check=False)
    if target is not None:
        with target.open("xb") as stream:
            result = subprocess.run(args, stdout=stream, **kwargs)
        require(result.returncode == 0, code)
        return b""
    result = subprocess.run(args, stdout=subprocess.PIPE, **kwargs)
    require(result.returncode == 0, code)
    return result.stdout


def pin_receipt(receipt, run, commit, digest, size):
    require(re.fullmatch("[1-9][0-9]{5,16}", run) and COMMIT.fullmatch(commit)
            and HASH.fullmatch(digest) and re.fullmatch("[1-9][0-9]{8,9}", size), "invalid-pin")
    require(set(receipt) == {"build_id","version","source_commit","profile","release_eligible",
                            "architecture","xiahai_included","iso_sha256","iso_size"}
            and receipt["version"] == RELEASE and receipt["source_commit"] == commit
            and receipt["profile"] == "release-candidate" and receipt["release_eligible"] is True
            and receipt["architecture"] == "amd64" and receipt["xiahai_included"] is False
            and receipt["iso_sha256"] == digest and type(receipt["iso_size"]) is int
            and receipt["iso_size"] == int(size)
            and re.fullmatch("2700-release-" + commit[:12] + r"-[0-9]{8}T[0-9]{6}Z", receipt["build_id"]),
            "candidate-identity")


@dataclass(frozen=True)
class Entry:
    mode: str
    uid: int
    gid: int
    size: int
    link: str = ""


def clean_path(name):
    require(name and not name.startswith("/") and not any(part in ("", ".", "..") for part in name.split("/"))
            and not any(ord(c) < 32 for c in name), "unsafe-image-path")
    return name


def strip_prefix(value, prefix):
    return value[len(prefix):] if value.startswith(prefix) else value


def parse_listing(raw):
    entries = {}
    for line in raw.decode("utf-8", errors="strict").splitlines():
        match = LISTING.fullmatch(line)
        if match is None:
            require(not ("squashfs-root" in line or line.startswith(("d", "-", "l", "c", "b", "p", "s"))),
                    "unrecognized-squashfs-listing")
            continue
        mode, uid, gid, size, name = match.groups()
        if name == "squashfs-root":
            require(mode[0] == "d", "invalid-root")
            continue
        name = strip_prefix(name,"squashfs-root/")
        link = ""
        if mode[0] == "l":
            name, sep, link = name.partition(" -> ")
            require(sep and link, "invalid-symlink")
        name = clean_path(name)
        require(name not in entries, "duplicate-image-path")
        entries[name] = Entry(mode, int(uid), int(gid), int(size.split(",")[0]), link)
    require(entries, "empty-squashfs-listing")
    return entries


class Squash:
    def __init__(self, image, work):
        self.image, self.work = image, work
        raw = command(["unsquashfs","-lln","-no-progress",str(image)], limit=180, code="squashfs-list")
        self.entries = parse_listing(raw)

    def regular(self, path):
        for _ in range(20):
            clean_path(path)
            entry = self.entries.get(path)
            require(entry is not None, "missing-image-file")
            if entry.mode[0] == "-":
                return path, entry
            require(entry.mode[0] == "l", "not-regular-image-file")
            link = entry.link
            path = posixpath.normpath(link.lstrip("/") if link.startswith("/") else
                                      posixpath.join(posixpath.dirname(path), link))
        raise AuditError("image-link-cycle")

    def cat(self, path, maximum=16*1024**2):
        real, entry = self.regular(path)
        require(entry.size <= maximum, "oversized-image-file")
        raw = command(["unsquashfs","-no-wildcards","-cat",str(self.image),real], code="squashfs-file")
        require(len(raw) == entry.size, "squashfs-file-length")
        return raw

    def copy(self, path, target, maximum=512*1024**2):
        real, entry = self.regular(path)
        require(entry.size <= maximum, "oversized-image-file")
        command(["unsquashfs","-no-wildcards","-cat",str(self.image),real], target=target, code="squashfs-file")
        require(target.stat().st_size == entry.size, "squashfs-file-length")

    def digest(self, path):
        real, entry = self.regular(path)
        if entry.size <= 16*1024**2:
            return sha(self.cat(real))
        target = self.work / "large-readback"
        self.copy(real, target)
        result = file_sha(target)
        target.unlink()
        return result


def paragraphs(raw):
    rows = []
    for para in re.split(r"\n\s*\n", raw.decode("utf-8").strip()):
        row = {}
        for line in para.splitlines():
            if not line or line[0].isspace():
                continue
            key, sep, value = line.partition(":")
            require(sep and key not in row, "invalid-package-metadata")
            row[key] = value.strip()
        if row:
            rows.append(row)
    return rows


def package_identity(row):
    name, version, arch = (row[k] for k in ("Package","Version","Architecture"))
    require(PACKAGE.fullmatch(name) and VERSION.fullmatch(version) and arch in ("amd64","all"), "invalid-package-identity")
    return name, version, arch


def installed_packages(fs, inventory, manifest):
    actual = sorted(package_identity(row) for row in paragraphs(fs.cat("var/lib/dpkg/status", 64*1024**2))
                    if row.get("Status") == "install ok installed")
    require(len(actual) == len({(name, arch) for name, _, arch in actual}) >= 500, "dpkg-inventory-count")
    declared = sorted((row["binary"].split(":")[0],row["version"],row["architecture"]) for row in manifest["installed"])
    reported = sorted((name.split(":")[0], version) for name, version in
                      (line.split("\t") for line in (inventory/"packages.txt").read_text().splitlines()))
    require(actual == declared and sorted((n,v) for n,v,_ in actual) == reported, "dpkg-inventory-differs")
    packages = {n:(v,a) for n,v,a in actual}
    require(LOCAL <= packages.keys() and "ming-tea" in packages
            and packages["ming-recorder"][0] == "27.0.0-1"
            and packages["ming-tea"][0].startswith("26.4.7~ming27release.")
            and not set(packages).intersection({"cocomusic","wechat","linuxqq","wemeet","weixin","onlyoffice-desktopeditors"}),
            "unexpected-package-set")
    return actual, packages


def release_sha256(raw):
    matches = {}
    active = False
    for line in raw.decode("utf-8").splitlines():
        if line == "SHA256:":
            active = True
            continue
        if active and not line.startswith(" "):
            break
        if active:
            digest, size, name = line.split()
            name = strip_prefix(name,"./")
            require(HASH.fullmatch(digest) and size.isdecimal() and name not in matches, "repository-release-index")
            clean_path(name)
            matches[name] = (digest, int(size))
    return matches


def clearsigned_payload(raw):
    lines = raw.replace(b"\r\n", b"\n").split(b"\n")
    require(lines[0] == b"-----BEGIN PGP SIGNED MESSAGE-----" and b"" in lines, "invalid-clearsign")
    begin = lines.index(b"") + 1
    end = lines.index(b"-----BEGIN PGP SIGNATURE-----")
    require(begin < end and b"-----END PGP SIGNATURE-----" in lines[end:], "invalid-clearsign")
    return b"\n".join(line[2:] if line.startswith(b"- ") else line for line in lines[begin:end]) + b"\n"


def inspect_repo(fs, work, packages):
    local = work/"local-repo"
    local.mkdir(mode=0o700)
    key = local/"local.gpg"
    key_path = "usr/share/keyrings/ming-image-local.gpg"
    _,key_entry = fs.regular(key_path)
    require(key_entry.uid==0 and key_entry.mode[5]!="w" and key_entry.mode[8]!="w","local-repo-key-permissions")
    fs.copy(key_path, key, 1024**2)
    route = fs.cat("etc/apt/sources.list.d/ming-image-local.list").decode().strip()
    require(route == "deb [signed-by=/usr/share/keyrings/ming-image-local.gpg] file:/usr/share/ming-os/packages ./",
            "local-apt-source-scope")
    for name in ("InRelease","Release","Packages","Packages.gz"):
        fs.copy(REPO_PATH+name, local/name, 16*1024**2)
    command(["gpgv","--keyring",str(key),str(local/"InRelease")],code="local-repo-signature")
    signed = clearsigned_payload((local/"InRelease").read_bytes())
    require(signed == (local/"Release").read_bytes(), "local-repo-signed-content")
    checks = release_sha256(signed)
    for name in ("Packages","Packages.gz"):
        require(checks.get(name) == (file_sha(local/name), (local/name).stat().st_size), "local-repo-index-hash")
    raw = (local/"Packages").read_bytes()
    require(gzip.decompress((local/"Packages.gz").read_bytes()) == raw, "local-repo-compressed-index")
    catalog = json.loads(fs.cat("usr/share/ming-os/store/catalog/debian-apt.json"))
    expected = {item["package_name"] for item in catalog["applications"] if item.get("origin") == "ming-local"}
    rows = paragraphs(raw)
    require(expected == LOCAL == {row["Package"] for row in rows} and len(rows) == 13, "local-repo-package-set")
    filenames = {strip_prefix(row["Filename"],"./") for row in rows}
    actual_files = {p[len(REPO_PATH):] for p,e in fs.entries.items()
                    if p.startswith(REPO_PATH) and p.endswith(".deb") and e.mode[0]=="-"}
    require(filenames==actual_files and len(filenames)==13,"local-repo-unindexed-deb")
    results = []
    for row in rows:
        name, version, arch = package_identity(row)
        filename = strip_prefix(row["Filename"],"./")
        require(filename == posixpath.basename(filename) and filename.endswith(".deb")
                and packages[name] == (version,arch) and HASH.fullmatch(row["SHA256"]) and row["Size"].isdecimal(),
                "local-repo-package-identity")
        deb = local/filename
        _,entry = fs.regular(REPO_PATH+filename)
        require(entry.uid==0 and entry.mode[5]!="w" and entry.mode[8]!="w","local-repo-deb-permissions")
        fs.copy(REPO_PATH+filename, deb)
        require(file_sha(deb) == row["SHA256"] and deb.stat().st_size == int(row["Size"]), "local-repo-deb-hash")
        control, = paragraphs(command(["dpkg-deb","-f",str(deb)], code="local-repo-deb-control"))
        require(package_identity(control) == (name,version,arch), "local-repo-deb-control")
        tar = local/"payload.tar"
        command(["dpkg-deb","--fsys-tarfile",str(deb)],target=tar,code="local-repo-deb-content")
        checked = mismatch = 0
        with tarfile.open(tar,"r:") as content:
            for item in content:
                if not item.isfile():
                    continue
                path = clean_path(strip_prefix(item.name,"./"))
                expected_file = content.extractfile(item)
                require(expected_file is not None, "local-repo-deb-content")
                digest = hashlib.file_digest(expected_file,"sha256").hexdigest()
                # All regular payload files are compared with the installed tree,
                # including app code, desktop entries, icons, and licences.
                checked += 1
                if path not in fs.entries or fs.digest(path) != digest:
                    mismatch += 1
        tar.unlink()
        deb.unlink()
        results.append(dict(name=name,version=version,architecture=arch,sha256=row["SHA256"],
                            bytes=int(row["Size"]),payload_regular_files=checked,installed_mismatches=mismatch))
    return sorted(results,key=lambda row: row["name"])


def npm_record(raw, has_notice):
    value = json.loads(raw)
    name, version = value["name"], value["version"]
    require(NPM_NAME.fullmatch(name) and NPM_VERSION.fullmatch(version), "npm-identity")
    license = value.get("license")
    if isinstance(license, dict):
        license = license.get("type")
    identifiers = {"MIT","ISC","Apache-2.0","BSD-2-Clause","BSD-3-Clause","BSD-4-Clause","0BSD",
                   "Unlicense","BlueOak-1.0.0","MPL-2.0","CC0-1.0","CC-BY-4.0","CC-BY-SA-4.0",
                   "GPL-2.0","GPL-2.0-only","GPL-2.0-or-later","GPL-3.0","GPL-3.0-only",
                   "GPL-3.0-or-later","LGPL-2.1","LGPL-2.1-or-later","LGPL-3.0","WTFPL",
                   "AND","OR","WITH","Zlib","Python-2.0","Artistic-2.0"}
    tokens = re.findall(r"[A-Za-z0-9.+-]+",license) if isinstance(license,str) else []
    safe_license = (bool(tokens) and len(license)<=128 and all(token in identifiers for token in tokens)
                    and re.fullmatch(r"[A-Za-z0-9.+() -]+",license))
    return dict(name=name,version=version,license=license if safe_license else "unrecognized-or-absent",
                license_declared=bool(value.get("license") or value.get("licenses")),notice_present=has_notice)


def npm_components(fs):
    lock = json.loads(fs.cat(TEA+"package-lock.json", 32*1024**2))["packages"]
    paths = [p for p,e in fs.entries.items() if p.startswith(TEA+"node_modules/") and e.mode[0]=="-"
             and MANIFEST.search(p)]
    names = {}
    for path in sorted(paths):
        directory = posixpath.dirname(path)
        children = [p[len(directory)+1:] for p in fs.entries if p.startswith(directory+"/")
                    and "/" not in p[len(directory)+1:]]
        notice = any(re.match(r"(?i)^(licen[cs]e|copying|notice|unlicense)([._-]|$)",c) for c in children)
        entry = npm_record(fs.cat(path, 1024**2), notice)
        rel = strip_prefix(directory,TEA)
        require(rel in lock and lock[rel]["version"] == entry["version"],"npm-lock-mismatch")
        names.setdefault((entry["name"],entry["version"],entry["license"],entry["license_declared"],entry["notice_present"]),entry)
    require(len(paths) >= 100 and all(any(row["name"] == name for row in names.values()) for name in
            ("@earendil-works/pi-coding-agent","@earendil-works/pi-mcp","@larksuiteoapi/node-sdk","qrcode","ws")),
            "npm-installed-count")
    return sorted(names.values(),key=lambda row:(row["name"],row["version"],row["license"])), len(paths)


def source_data(source, name):
    path = source/name
    require(path.is_file() and not path.is_symlink(),"source-file")
    try:
        path.resolve().relative_to(source)
    except ValueError:
        raise AuditError("source-file") from None
    return path.read_bytes()


def check_music(fs, source):
    raw = fs.cat("usr/share/doc/ming-music/source.tar.xz",32*1024**2)
    with tarfile.open(fileobj=io.BytesIO(raw),mode="r:xz") as archive:
        def data(name):
            item = archive.getmember("source/"+name)
            require(item.isfile() and item.size <= 4*1024**2,"music-source-entry")
            return archive.extractfile(item).read()
        upstream = json.loads(data("ming/upstream.json"))
        require(upstream["commit"] == "18f06f6e08b9864671a5958eaf37c19629e45caa" and upstream["version"]=="0.1.8"
                and len(upstream["sha256"]) == 18 and
                all(sha(data(clean_path(path))) == digest for path,digest in upstream["sha256"].items()),
                "music-upstream-source")
        require(data("LICENSE") == fs.cat("usr/share/doc/ming-music/copyright")
                and data("ming/NOTICE") == fs.cat("usr/share/doc/ming-music/NOTICE")
                and data("ming/main.cjs") == fs.cat("usr/share/ming-music/main.cjs")
                and data("build-music") == source_data(source,"tools/iso27-apps/build-music"),"music-corresponding-source")
        if (source / "apps/ming-music/ming/jellyfin.cjs").is_file():
            for child in ("sources.cjs", "jellyfin.cjs", "library.cjs", "player.mjs", "player.css",
                          "preload.cjs", "package.json", "index.html"):
                require(data("ming/"+child) == fs.cat("usr/share/ming-music/"+child)
                        == source_data(source,"apps/ming-music/ming/"+child),"music-personal-source")
    require(not any(p.startswith("usr/share/ming-music/test/") for p in fs.entries),"music-test-hook")
    return dict(upstream_commit=upstream["commit"],upstream_version=upstream["version"],
                original_files_verified=len(upstream["sha256"]),source_archive_sha256=sha(raw),license="GPL-3.0-only")

def inspect_boot(iso, work, media):
    raw = command(["xorriso","-indev",str(iso),"-report_el_torito","plain"],code="el-torito-report").decode()
    images = re.findall(r"El Torito boot img\s*:\s*(\d+)\s+(BIOS|UEFI)\s+y\s+none\s+",raw)
    paths = dict(re.findall(r"El Torito img path\s*:\s*(\d+)\s+(/\S+)",raw))
    require(images == [("1","BIOS"),("2","UEFI")] and
            paths == {"1":"/boot/grub/i386-pc/eltorito.img","2":"/efi.img"}, "dual-boot-catalog")
    files = {name: "/live/"+name for name in ("filesystem.squashfs","filesystem.size","vmlinuz","initrd.img")}
    files.update(bios="/boot/grub/i386-pc/eltorito.img",efi="/efi.img",grub="/boot/grub/grub.cfg")
    args = ["xorriso","-osirrox","on","-indev",str(iso)]
    for name, remote in files.items():
        args += ["-extract",remote,str(work/name)]
    command(args,limit=300,code="iso-readback")
    result = {}
    for name in files:
        path = work/name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size > 0, "iso-member")
        result[name] = dict(bytes=path.stat().st_size,sha256=file_sha(path))
    with (work/"filesystem.squashfs").open("rb") as stream:
        require(stream.read(4) == b"hsqs","squashfs-magic")
    for line in (media/"live.sha256").read_text().splitlines():
        digest,name = line.split()
        require(name in result and result[name]["sha256"] == digest,"live-member-digest")
    require((work/"bios").stat().st_size >= 2048 and (work/"vmlinuz").stat().st_size >= 1024**2,
            "boot-payload-size")
    grub = (work/"grub").read_text()
    require("boot=live" in grub and "linux /live/vmlinuz" in grub and "initrd /live/initrd.img" in grub
            and "ming.graphics=compat" in grub, "grub-default-and-compatibility")
    # Read the FAT image's actual default EFI executable, without executing it.
    command(["mcopy","-i",str(work/"efi"),"::/EFI/BOOT/BOOTX64.EFI",str(work/"efi-program")],code="uefi-fallback-file")
    program = (work/"efi-program").read_bytes()
    require(len(program)>=512 and program[:2]==b"MZ","uefi-pe-format")
    offset = struct.unpack_from("<I",program,0x3c)[0]
    require(offset+94 < len(program) and program[offset:offset+4]==b"PE\0\0"
            and struct.unpack_from("<H",program,offset+4)[0]==0x8664
            and struct.unpack_from("<H",program,offset+24)[0]==0x20b
            and struct.unpack_from("<H",program,offset+24+68)[0]==10,"uefi-amd64-application")
    # PE/COFF security directory, entry 4. Its presence alone does not
    # establish firmware trust, certificate validity or successful boot.
    certificate_offset, certificate_size = struct.unpack_from("<II", program, offset + 24 + 112 + 4 * 8)
    has_certificate = bool(certificate_offset and certificate_size >= 8
                           and certificate_offset + certificate_size <= len(program))
    return dict(bios=True,uefi=True,efi_amd64_application=True,efi_sha256=sha(program),
                efi_certificate_table_present=has_certificate, secure_boot_tested=False,
                default_and_compatibility_menu=True,members=result)


def inspect_signed_live(fs, media, work, boot, commit):
    """Offline file correlation only. Never import scripts from the media or its pinned source."""
    profile = json.loads((media/"profile.json").read_bytes())
    receipt = media/"live-efi.json"
    require(receipt.is_file() and not receipt.is_symlink()
            and file_sha(receipt) == profile["live_efi_sha256"], "live-efi-inventory")
    data = json.loads(receipt.read_bytes())
    wrappers = json.loads((media/"sources/boot-payloads.json").read_bytes())
    links = {row["binary"]: row for row in wrappers["links"]}
    kernel, = [name for name in links if re.fullmatch("linux-image-[0-9][a-z0-9.+-]*-amd64", name)]
    expected = {
        "BOOTX64.EFI": ("shim-signed", "usr/lib/shim/shimx64.efi.signed"),
        "grubx64.efi": ("grub-efi-amd64-signed", "usr/lib/grub/x86_64-efi-signed/gcdx64.efi.signed"),
        "mmx64.efi": ("shim-helpers-amd64-signed", "usr/lib/shim/mmx64.efi.signed"),
        "kernel": (kernel, "boot/vmlinuz-" + kernel[len("linux-image-"):]),
    }
    require(data["schema"] == 1 and data["commit"] == wrappers["commit"] == commit
            and data["boot_payloads_sha256"] == profile["boot_payloads_sha256"]
            and data["fat_repeat_match"] is True and data["ship_authorized"] is False
            and data["secure_boot_tested"] is False and data["installed_system_tested"] is False
            and boot["efi_certificate_table_present"] and boot["members"]["efi"]["bytes"] == 8388608
            and data["efi_sha256"] == boot["members"]["efi"]["sha256"]
            and len(wrappers["links"]) == len(links) == len(expected)
            and data["files"].keys() == expected.keys()
            and data["packages"].keys() == set(links) | {"shim-unsigned"}, "live-efi-scope")
    versions = {k:v["version"] for k,v in links.items()}
    versions["shim-unsigned"] = links["shim-signed"]["source_version"]
    require(all(data["packages"][k]["version"] == version and HASH.fullmatch(data["packages"][k]["sha256"])
                for k,version in versions.items()), "live-efi-package-set")
    hashes = {}
    for name, (package, path) in expected.items():
        if name == "BOOTX64.EFI":
            actual = boot["efi_sha256"]
        elif name == "kernel":
            actual = boot["members"]["vmlinuz"]["sha256"]
        else:
            item = work/("read-" + name)
            command(["mcopy","-i",str(work/"efi"),"::/EFI/BOOT/"+name,str(item)], code="live-efi-member")
            actual = file_sha(item)
        require(data["files"][name] == dict(binary=package,path=path,sha256=actual)
                and actual == fs.digest(path), "live-efi-compressed-mismatch")
        hashes[name] = actual
    config = work/"read-efi-config"
    command(["mcopy","-i",str(work/"efi"),"::/boot/grub/grub.cfg",str(config)], code="live-efi-config")
    expected_config = ("search --set=root --file /.disk/ming-" + commit + "\n"
                       "set prefix=($root)/boot/grub\nconfigfile ($root)/boot/grub/grub.cfg\n")
    require(data["marker"] == "/.disk/ming-" + commit and config.read_bytes() == expected_config.encode()
            and file_sha(config) == data["config_sha256"], "live-efi-prefix")
    return dict(files=hashes, compressed_match=True, certificate_verification_in_this_audit=False,
                secure_boot_tested=False, installed_system_tested=False)


def inspect_security(fs, source):
    users = [line.split(":") for line in fs.cat("etc/passwd").decode().splitlines()]
    require(len(users)>5 and all(len(row)==7 for row in users),"passwd-format")
    root, = [row for row in users if row[0]=="root"]
    require(int(root[2])==0,"root-account-identity")
    ordinary = [row for row in users if 1000<=int(row[2])<60000 or row[0] in ("minglive","mingtester")]
    duplicate_root = any(row[0]!="root" and int(row[2])==0 for row in users)
    root_shadow, = [row.split(":")[1] for row in fs.cat("etc/shadow").decode().splitlines() if row.startswith("root:")]
    fixed_hooks = sorted(path for path in FORBIDDEN if path in fs.entries)
    hook_count = sum(bool(re.search(r"(?:^|/)ming-(?:qa|lab|acceptance|previous|beta-qa)(?:[-./]|$)",p))
                     for p in fs.entries if p.startswith(("etc/systemd/","etc/xdg/autostart/","usr/libexec/",
                                                            "usr/local/bin/","usr/local/sbin/","var/lib/")))
    abnormal = set()
    # Inspect names and bounded key headers only. Never export key material,
    # a private-key fingerprint, an untrusted path, or account records.
    for path, entry in fs.entries.items():
        if entry.mode[0]!="-" or not path.startswith(("etc/","home/","root/","var/lib/","usr/local/","usr/lib/ming-")):
            continue
        basename = posixpath.basename(path)
        if (path.startswith(("etc/ssl/private/","root/.ssh/","root/.gnupg/private-keys-v1.d/"))
                or re.fullmatch(r"ssh_host_.+_key",basename)
                or basename in ("id_rsa","id_ed25519","id_dsa","id_ecdsa","secring.gpg")
                or basename.endswith((".sec",".p12",".pfx"))):
            abnormal.add(path)
            continue
        if basename.lower().endswith((".pem",".key")) and 0<entry.size<=1024**2:
            if PRIVATE_PEM.search(fs.cat(path,1024**2)):
                abnormal.add(path)
    snakeoil_key = "etc/ssl/private/ssl-cert-snakeoil.key" in fs.entries
    if snakeoil_key:
        abnormal.add("etc/ssl/private/ssl-cert-snakeoil.key")
    snakeoil_cert = "etc/ssl/certs/ssl-cert-snakeoil.pem" in fs.entries
    snakeoil_aliases = sum(e.mode[0]=="l" and e.link.endswith("ssl-cert-snakeoil.pem")
                           for p,e in fs.entries.items() if p.startswith("etc/ssl/certs/"))
    certificate_source = "tools/iso27/ming-local-certificate.service"
    certificate_unit = "usr/lib/systemd/system/ming-local-certificate.service"
    certificate_link = "etc/systemd/system/multi-user.target.wants/ming-local-certificate.service"
    certificate_expected = (source/certificate_source).is_file()
    certificate_ok = False
    if certificate_expected and certificate_unit in fs.entries and certificate_link in fs.entries:
        certificate_ok = (fs.cat(certificate_unit)==source_data(source,certificate_source)
                          and fs.regular(certificate_link)[0]==certificate_unit)
    machine_id_empty = fs.cat("etc/machine-id")==b""
    ota = fs.digest("etc/ming-update/ota-release.minisign.pub")
    tea = fs.digest(TEA+"app-chat/release-public.pem")
    spark = fs.digest("etc/ming-os/store/spark-archive-keyring.gpg")
    trust = dict(ota_minisign_matches=ota==KEY==sha(source_data(source,"assets/trusted-keys/ota-release.minisign.pub")),
                 tea_update_key_matches=tea==sha(source_data(source,"assets/trusted-keys/ming-tea-update-public.pem")),
                 spark_keyring_matches=spark=="49dfc2d391822e0e50ac9d79b94ff2b5a4ebebff9939cea056733fef01b9baa4",
                 debian_archive_keyring_present=fs.regular("usr/share/keyrings/debian-archive-keyring.gpg")[1].size>0)
    unlocked = not root_shadow.startswith(("!","*"))
    result = dict(ordinary_or_test_accounts=len(ordinary),duplicate_root=duplicate_root,
                  root_locked=not unlocked,machine_id_empty=machine_id_empty,
                  known_qa_paths_found=len(fixed_hooks),additional_qa_hook_paths=hook_count,
                  unexpected_private_key_files=len(abnormal),
                  snakeoil_private_key_present=snakeoil_key, snakeoil_certificate_present=snakeoil_cert,
                  snakeoil_certificate_aliases=snakeoil_aliases, local_certificate_service_expected=certificate_expected,
                  local_certificate_service_matches=certificate_ok,
                  ssh_host_private_keys=sum(bool(re.fullmatch(r"ssh_host_.+_key",posixpath.basename(p))) for p in abnormal),
                  trust_roots=trust)
    errors = [code for code, bad in (
        ("preexisting-user",ordinary or duplicate_root),("root-not-locked",unlocked),
        ("nonempty-machine-id",not machine_id_empty),("qa-hook-present",fixed_hooks or hook_count),
        ("unexpected-private-key",abnormal),("trust-root-mismatch",not all(trust.values())),
        ("local-certificate-service-mismatch",certificate_expected and not certificate_ok),
        ("cached-certificate-remains",certificate_expected and (snakeoil_cert or snakeoil_aliases))) if bad]
    return result, errors


def reviewed_catalog(fs, source):
    recorded = source_data(source, "tools/iso27/tested-apps.json")
    require(recorded == fs.cat("usr/share/doc/ming-os/software-validation.json"), "software-receipts")
    tested = json.loads(recorded)
    catalog_file = "ming-store-catalog/debian-apt.json"
    catalog = json.loads(source_data(source, "assets/"+catalog_file))
    original = catalog["applications"]
    installed = json.loads(fs.cat("usr/share/ming-os/store/catalog/debian-apt.json"))
    require(set(tested["channels"]).isdisjoint(tested["held"]), "overlapping-catalog")
    eligible = []
    prior = []
    hardware_support = []
    feedback_seen = set()
    feedback_path = "tools/iso27/feedback-apps2702.json"
    feedback = source_data(source, feedback_path) if (source/feedback_path).exists() else None
    display_only = {}
    if feedback is not None:
        require(feedback == fs.cat("usr/share/doc/ming-os/software-feedback-validation.json"), "feedback-hold-receipts")
        holds = json.loads(feedback)
        require(sha(json.dumps(holds,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()) ==
                "0bf78c8ab34d12a9a83ef64625d6e80171df02e060aeb997cfb101203699bef4", "feedback-hold-identity")
        display_only = holds["display_only"]
        require(set(display_only).isdisjoint(set(tested["channels"]) | set(tested["held"])), "overlapping-feedback-catalog")
    for item in original:
        name = item["package_name"]
        if item.get("catalog_round") == "27-hardware-support":
            hardware_digest = sha(json.dumps(item,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode())
            require(hardware_digest == "63b5ef0ae657f5b8d7456cb1628f503215b39aca30f0d3c0c22245fc2d431999",
                    "hardware-support-catalog-identity")
            hardware_support.append(item)
        elif item.get("catalog_round")!="27-release":
            prior.append(item)
        elif name in display_only:
            hold = display_only[name]
            require(name not in feedback_seen and
                    sha(json.dumps(item,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()) == hold["item_sha256"]
                    and item["enabled"] is False and bool(item["disabled_reason"])
                    and item["app_id"] == hold["id"] and item["desktop_ids"] == hold["desktop"]
                    and item["source_package"] == hold["source"] and item["origin"] == "debian-main"
                    and item["identity"] == {"type":"apt-repository-signature","required":True}
                    and hold["target_iso_lifecycle"] is False, "feedback-not-display-only")
            feedback_seen.add(name)
        elif name in tested["held"]:
            continue
        else:
            proof = tested["channels"][name]
            digest = sha(json.dumps(item,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode())
            require(proof["item_sha256"]==digest and item["source_package"]==proof["source"]
                    and item["app_id"]==proof["id"] and item["desktop_ids"]==proof["desktop"]
                    and item["origin"]=="debian-main" and item["identity"]=={
                        "type":"apt-repository-signature","required":True}, "untested-catalog-record")
        eligible.append(item)
    require(len(hardware_support) == 1 and installed==dict(catalog,applications=eligible) and
            sha(json.dumps(prior,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode())==tested["legacy_sha256"]
            and feedback_seen == set(display_only)
            and len(eligible)==len(prior)+len(tested["channels"])+len(hardware_support)+len(feedback_seen), "installed-catalog-projection")
    return dict(original=len(prior),additional=len(tested["channels"]),deferred=len(tested["held"]),
                hardware_support=len(hardware_support),
                feedback_display_only=len(feedback_seen),
                feedback_evidence_sha256=sha(feedback) if feedback is not None else None,
                evidence_sha256=sha(recorded),raw_gui_artifacts_replayed=False)


def guided_module(fs, media, source):
    prefix = "usr/local/lib/ming-os/calamares/partition/"
    stock = "usr/lib/x86_64-linux-gnu/calamares/modules/partition/"
    binary = "libcalamares_viewmodule_partition.so"
    module = fs.cat(prefix + binary)
    deployed_sha = sha(module)
    expected = media / "partition" / binary
    require(expected.is_file() and not expected.is_symlink() and deployed_sha == file_sha(expected)
            and all(marker in module for marker in (b"mingDiskSeq", b"mingSelected", b"mingWriteDevices",
                                                    b"mingChoice", b"mingPlannedLoader"))
            and fs.cat(prefix+"module.desc") == fs.cat(stock+"module.desc"),"incomplete-partition-overlay")
    for item in ("build-partition-module","partition-policy.py"):
        require(fs.cat("usr/share/doc/ming-guided-partition/"+item)==source_data(source,"tools/iso27/"+item),
                "unbound-partition-module-source")
    require(fs.cat("usr/lib/ming-os/drive-policy.py") == source_data(source,"tools/iso27/drive-policy.py")
            and fs.cat("usr/lib/x86_64-linux-gnu/calamares/modules/ming-login-preflight/main.py")
               == source_data(source,"tools/iso27/login-preflight.py"),"missing-disk-policy")
    config = fs.cat("etc/calamares/settings.conf")
    require(b"modules-search: [ /usr/local/lib/ming-os/calamares, local," in config and
            b"- exec:\n  - ming-login-preflight@ming-login\n  - partition\n" in config and
            b"  - ming-boot-preflight@ming-boot-check\n  - bootloader\n" in config and
            b'drive-policy.py "$disk"' in fs.cat("usr/local/sbin/ming-fix-partition-types"),"inactive-disk-guard")
    return dict(module_sha256=deployed_sha, matched_builder_artifact=True, boot_target_policy_bound=True,
                active_in_settings=True, runtime_tested=False)


def check_components(fs, source):
    compared, failed = {}, []
    for dest, before in MATCH.items():
        try:
            digest = fs.digest(dest)
            ok = digest == sha(source_data(source,before))
            compared[dest] = dict(sha256=digest,exact_source=ok)
            if not ok:
                failed.append(dest)
        except (AuditError,OSError):
            failed.append(dest)
    for name in EXECUTABLES+FILES:
        try:
            _, entry = fs.regular(name)
            good = entry.size>0 and (name not in EXECUTABLES or "x" in entry.mode or "s" in entry.mode)
            if not good:
                failed.append(name)
        except AuditError:
            failed.append(name)
    # Verify the actual installed rollback unit orders migration before the
    # greeter and the timer is attached to the pending shared transaction.
    migration = fs.cat("etc/systemd/system/lightdm.service.d/20-ming-migration.conf")
    timer = fs.cat("etc/systemd/system/ming-ota-ab-health.timer")
    require(b"Requires=ming-slot-users.service" in migration and b"After=ming-slot-users.service" in migration
            and b"ConditionPathExists=/home/.ming-ota/ab-transaction.json" in timer,"rollback-unit-order")
    users = fs.cat("etc/calamares/modules/users.conf")
    require(b"doAutologin: false" in users,"installer-autologin-default")
    return dict(source_comparisons=compared,required_programs=len(EXECUTABLES),required_resources=len(FILES),
                missing_or_mismatched=sorted(set(failed)),migration_gate=True,installer_autologin_disabled=True,
                legacy_update_wrapper_present="usr/local/bin/ming-ota-run" in fs.entries)


def notice_readback(fs, source):
    relative = "tools/iso27-apps/third-party/"
    raw = source_data(source, relative+"manifest.json")
    require(fs.cat("usr/share/doc/ming-tea/supplemental-notices.json")==raw,"notice-index")
    require(fs.cat("usr/share/doc/ming-tea/supplemental-notices.md")==source_data(source,relative+"README.md"),
            "notice-instructions")
    manifest = json.loads(raw)
    review, count = [], 0
    for package in manifest["packages"]:
        rel = package["lock_path"]
        require(rel.startswith("node_modules/") and ".." not in rel, "notice-path")
        root = TEA+rel+"/"
        installed = json.loads(fs.cat(root+"package.json"))
        require(installed["name"]==package["name"] and installed["version"]==package["version"],
                "notice-package")
        if package["requires_review"]:
            review.append(package["name"]+"@"+package["version"])
        for record in package["files"]:
            doc = source_data(source,relative+record["file"])
            require(len(doc)==record["bytes"] and sha(doc)==record["sha256"] and
                    fs.cat(root+record["destination"])==doc,"notice-payload")
            count+=1
    require(len(review)==manifest["counts"]["requires_review"] and count==21,"notice-coverage")
    return dict(files=count,full_text=manifest["counts"]["full_license_text_provided"],
                review=sorted(review),authorized=False)


def inspect_electron(fs, source):
    package = json.loads(fs.cat(TEA+"app-editor/node_modules/electron/package.json"))
    source_lock = json.loads(source_data(source,"apps/ming-agent/app-editor/package-lock.json"))["packages"]
    version = source_lock["node_modules/electron"]["version"]
    require(package["name"]=="electron" and package["version"]==version=="45.4.1","electron-version")
    _,sandbox = fs.regular(ELECTRON+"chrome-sandbox")
    require(sandbox.uid==0 and sandbox.mode[3]=="s" and sandbox.size>0,"electron-sandbox-mode")
    notices = {}
    for path in (ELECTRON+"LICENSE", ELECTRON+"LICENSES.chromium.html",
                 "usr/share/doc/ming-tea/LICENSE.node","usr/share/doc/ming-tea/LICENSE.monaco",
                 "usr/share/doc/ming-tea/ThirdPartyNotices.monaco.txt","usr/share/doc/ming-tea/LICENSE.esbuild"):
        _,entry = fs.regular(path)
        require(entry.size>0,"runtime-notice-missing")
        notices[path] = fs.digest(path)
    return dict(version=version,electron_binary_sha256=fs.digest(ELECTRON+"electron"),
                node_binary_sha256=fs.digest(TEA+"bin/node"),sandbox_root_setuid=True,notice_sha256=notices,
                monaco_source_lock_version=source_lock["node_modules/monaco-editor"]["version"],
                esbuild_source_lock_version=source_lock["node_modules/esbuild"]["version"])


def boundary(work, out):
    require(sys.platform=="linux" and os.getuid()==os.geteuid()!=0 and os.getenv("GITHUB_ACTIONS")=="true"
            and os.getenv("GITHUB_REPOSITORY")==REPO and os.getenv("GITHUB_REF")=="refs/heads/"+BRANCH
            and socket.if_nameindex()==[(1,"lo")]
            and re.fullmatch(r"[1-9][0-9]{1,19}",os.getenv("MING_ORIGINAL_NETNS",""))
            and os.stat("/proc/self/ns/net").st_ino!=int(os.environ["MING_ORIGINAL_NETNS"]),
            "nonroot-isolation-required")
    for path in (work,out):
        require(path.is_dir() and path.resolve()==path and path.stat().st_uid==os.getuid()
                and stat.S_IMODE(path.stat().st_mode)==0o700 and not list(path.iterdir()),"private-empty-directory")


def proven_media(media, run_info, job_info, run, commit, digest, size, *, boot_required=False):
    pin_receipt(json.loads((media/"build.json").read_bytes()),run,commit,digest,size)
    receipt=json.loads((media/"build.json").read_bytes())
    proof=json.loads(run_info.read_bytes())
    job=json.loads(job_info.read_bytes())
    require(proof==dict(id=int(run),head_sha=commit,head_branch=BRANCH,path=".github/workflows/ming-27-iso.yml",repository=REPO)
            and type(job["id"]) is int and job["name"]=="image" and job["conclusion"]=="success","ci-image-provenance")
    profile=json.loads((media/"profile.json").read_bytes())
    manifest=(media/"sources/manifest.json").read_bytes()
    require(profile["embedded"]=={k:v for k,v in receipt.items() if k not in ("iso_size","iso_sha256")}
            and profile["run"]==int(run) and profile["compressed_readback"] is True
            and profile["qa_hooks_installed"] is False and profile["ship_authorized"] is False
            and profile["production_signed"] is False and profile["ota_public_key_sha256"]==KEY
            and profile["source_inventory_sha256"]==sha(manifest)
            and profile["notice_archive_sha256"]==file_sha(media/"sources/notices.tar.gz")
            and json.loads(manifest)["commit"]==commit
            and json.loads((media/"index-check.json").read_bytes())["security_candidates"]==0
            and json.loads((media/"audit.json").read_bytes())["rootfs"]["errors"]==[],"candidate-profile-provenance")
    # Historical media predates this supplement. New inputs must carry both
    # the record and its profile binding, or neither can be treated as valid.
    boot_sources=media/"sources/boot-payloads.json"
    if boot_required or "boot_payloads_sha256" in profile or boot_sources.exists():
        require(boot_sources.is_file() and not boot_sources.is_symlink()
                and profile.get("boot_payloads_sha256")==file_sha(boot_sources)
                and json.loads(boot_sources.read_bytes())["commit"]==commit,"boot-source-inventory")
    iso=media/("ming-os-"+RELEASE+"-amd64.iso")
    require(iso.is_file() and not iso.is_symlink() and iso.stat().st_size==int(size) and file_sha(iso)==digest,
            "candidate-iso-bytes")
    return iso,receipt,json.loads(manifest)


def main(media, source, work, out, runproof, jobproof, run, commit, digest, size):
    media,source,work,out,runproof,jobproof=map(Path,(media,source,work,out,runproof,jobproof))
    os.umask(0o077)
    boundary(work,out)
    report=dict(schema=1,scope="independent non-root static ISO inventory; no guest execution",
                candidate=dict(run=run,source_commit=commit,iso_sha256=digest,iso_size=int(size)),
                checks={},findings=[],passed=False,ship_authorized=False,legal_review_complete=False)
    def record(name,value):
        report["checks"][name]=value
        dump(out/"audit.json",report)
    def finding(code):
        report["findings"].append(code)
        dump(out/"audit.json",report)
    def section(name, reader):
        try:
            result=reader()
            record(name,dict(status="checked"))
            return result
        except AuditError as error:
            record(name,dict(status="failed",code=str(error)))
            finding(name+"-failed")
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError,tarfile.TarError):
            record(name,dict(status="failed",code="reader-rejected"))
            finding(name+"-failed")
        return None
    expected = {"identity","boot","compressed-root","security","components","installed","local-repo",
                "npm","electron","music","supplement"}
    try:
        boot_required=b"boot_payloads_sha256" in (source/"tools/iso27/beta_profile.py").read_bytes()
        iso,receipt,manifest=proven_media(media,runproof,jobproof,run,commit,digest,size,
                                          boot_required=boot_required)
        if boot_required:
            expected.add("boot-source-inventory")
            record("boot-source-inventory",dict(status="checked",source_archive_verified=False,
                   sha256=file_sha(media/"sources/boot-payloads.json")))
        record("identity",dict(build_id=receipt["build_id"],version=RELEASE,profile=receipt["profile"],
                               source_commit=commit,iso_sha256=digest,iso_size=int(size)))
        boot=section("boot",lambda:inspect_boot(iso,work,media))
        if boot is None:
            return 1
        record("boot",dict(status="checked",result=boot))
        fs=Squash(work/"filesystem.squashfs",work)
        require(json.loads(fs.cat("etc/ming-os-build.json"))==
                {k:v for k,v in receipt.items() if k not in ("iso_size","iso_sha256")},"embedded-receipt")
        record("compressed-root",dict(entries=len(fs.entries),build_identity=True))
        # Historical unsigned controls have neither the builder nor a receipt.
        if (source/"tools/iso27/signed_live.py").is_file() or (media/"live-efi.json").exists():
            expected.add("signed-live-files")
            efi = section("signed-live-files", lambda: inspect_signed_live(fs,media,work,boot,commit))
            if efi:
                record("signed-live-files",dict(status="checked",result=efi))
        security=section("security",lambda:inspect_security(fs,source))
        if security is not None:
            # Split filtered evidence from review findings.
            result,errors=security
            record("security",dict(status="checked",result=result))
            for error in errors:
                finding(error)
        if (source/"tools/iso27/tested-apps.json").is_file():
            expected.add("catalog-scope")
            approved = section("catalog-scope", lambda: reviewed_catalog(fs,source))
            if approved:
                record("catalog-scope",dict(status="checked",result=approved))
        if (source/"tools/iso27/drive-policy.py").is_file():
            expected.add("guided-boot-target")
            binding = section("guided-boot-target", lambda: guided_module(fs,media,source))
            if binding:
                record("guided-boot-target", dict(status="checked",result=binding))
        components=section("components",lambda:check_components(fs,source))
        if components is not None:
            record("components",dict(status="checked",result=components))
            if components["missing_or_mismatched"]:
                finding("component-file-mismatch")
        installed=section("installed",lambda:installed_packages(fs,media,manifest))
        if installed is not None:
            actual,packages=installed
            dump(out/"installed-packages.json",[dict(name=n,version=v,architecture=a) for n,v,a in actual])
            record("installed",dict(status="checked",result=dict(count=len(actual),inventory_exact=True,
                   local_packages=len(LOCAL),ming_tea_present=True,firmware_packages=sum(n.startswith("firmware-") for n in packages),
                   font_packages=sum(n.startswith("fonts-") for n in packages))))
            local=section("local-repo",lambda:inspect_repo(fs,work,packages))
            if local is not None:
                dump(out/"local-packages.json",local)
                record("local-repo",dict(status="checked",result=dict(signature_verified=True,index_hashes_verified=True,
                       package_count=len(local),payload_files=sum(r["payload_regular_files"] for r in local),
                       payload_mismatches=sum(r["installed_mismatches"] for r in local))))
                if any(row["installed_mismatches"] for row in local):
                    finding("local-repo-payload-mismatch")
        npm=section("npm",lambda:npm_components(fs))
        if npm is not None:
            records,count=npm
            dump(out/"npm-components.json",records)
            if any(not entry['notice_present'] or not entry['license_declared'] for entry in records):
                finding('npm-notices-incomplete')
            record("npm",dict(status="checked",result=dict(installed_instances=count,unique_metadata_records=len(records),
                   all_versions_match_lock=True,without_notice=sum(not r["notice_present"] for r in records))))
        supplement=section("supplement",lambda:notice_readback(fs,source))
        if supplement is not None:
            record("supplement",dict(status="checked",result=supplement))
        electron=section("electron",lambda:inspect_electron(fs,source))
        if electron is not None:
            record("electron",dict(status="checked",result=electron))
        music=section("music",lambda:check_music(fs,source))
        if music is not None:
            record("music",dict(status="checked",result=music))
    except (AuditError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        finding(str(error) if isinstance(error,AuditError) else "identity-or-root-readback-failed")
    report["passed"]=set(report["checks"])==expected and not report["findings"]
    dump(out/"audit.json",report)
    return 0 if report["passed"] else 1


if __name__=="__main__":
    if len(sys.argv)!=11:
        raise SystemExit("invalid audit arguments")
    try:
        raise SystemExit(main(*sys.argv[1:]))
    except (AuditError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        trace = exc.__traceback__
        while trace.tb_next:
            trace = trace.tb_next
        # Do not expose untrusted filenames, command output or key material.
        raise SystemExit("audit refused: %s, line %d" % (type(exc).__name__, trace.tb_lineno)) from None
