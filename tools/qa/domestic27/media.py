"""Create a non-bootable, read-only VM input on a GitHub-hosted worker only."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tarfile
import tempfile
from urllib.error import HTTPError


HERE = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(HERE / "audit.py"))
require = AUDIT["require"]
BRANCH = "refs/heads/codex/ming-os-27-release"
EXACT_BRANCH = "refs/heads/dot/2702-app-exact-validation-20270101"
EXACT_ISO = "52952548523 5669ed59e2f33d0004cc076e3dfb1892e824be9c 74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488"
# Only explicitly reviewed command lines and consecutive versions. No remote
# control, license gates, shell wrappers or sandbox-disabling launchers.
PILOT = {
    "switchhosts": ("oldj/SwitchHosts", "switch-hosts", "SwitchHosts.desktop", "switchhosts", ("5.0.3", "5.0.4")),
    "picgo": ("Molunerfinn/PicGo", "picgo", "PicGo.desktop", "/opt/PicGo/PicGo %U", ("3.0.5", "3.1.0")),
    "yank-note": ("purocean/yn", "yank.note", "yank-note.desktop", '"/opt/Yank Note/yank-note" %U',
                  ("3.93.0", "3.93.1")),
    "motrix": ("agalwood/Motrix", "motrix", "motrix.desktop", "/opt/Motrix/motrix %U", ("2.7.1", "2.7.2")),
    "marktext": ("marktext/marktext", "marktext", "marktext.desktop", "/opt/MarkText/marktext %U",
                 ("0.23.0", "0.24.0")),
    "drawio-desktop": ("jgraph/drawio-desktop", "draw.io", "drawio.desktop", "/opt/drawio/drawio %U",
                       ("33.0.6", "33.0.9")),
    "openlist-desktop": ("OpenListTeam/OpenList-Desktop", "open-list-desktop", "OpenList-Desktop.desktop",
                         "openlist-desktop %u", ("0.9.0", "0.9.1")),
}
# No dynamic binary selection from untrusted desktop files. Rubick disabled its
# sandbox, and neither Tiny RDM archive had root-owned application payloads.
EXECUTABLES = {"switchhosts": "usr/bin/switchhosts", "picgo": "opt/PicGo/PicGo",
               "yank-note": "opt/Yank Note/yank-note", "motrix": "opt/Motrix/motrix",
               "marktext": "opt/MarkText/marktext", "drawio-desktop": "opt/drawio/drawio",
               "openlist-desktop": "usr/bin/openlist-desktop"}
REVIEW = set(EXECUTABLES) - {"switchhosts"}
INVALID = b"not an installable archive\n"


def request(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 1024, "request")
    obj = json.loads(path.read_bytes())
    require(type(obj) is dict, "request contents")
    if obj.get("mode") == "static":
        require(set(obj) == {"apps", "attempt", "mode"} and type(obj["attempt"]) is int
                and 1 <= obj["attempt"] <= 9999 and type(obj["apps"]) is list
                and 1 <= len(obj["apps"]) <= len(REVIEW)
                and all(type(k) is str and k in REVIEW for k in obj["apps"])
                and len(set(obj["apps"])) == len(obj["apps"]), "static selection")
        return obj
    require(set(obj) in ({"image", "apps", "attempt"}, {"image", "apps", "attempt", "dependencies"},
                         {"image", "apps", "attempt", "static_run"})
            and type(obj["image"]) is str and re.fullmatch(
        r"[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}", obj["image"])
        and type(obj["attempt"]) is int and 1 <= obj["attempt"] <= 9999, "image pin")
    apps = obj["apps"]
    require(type(apps) is list and 1 <= len(apps) <= len(PILOT)
            and all(type(app) is str and app in EXECUTABLES for app in apps)
            and len(set(apps)) == len(apps), "application selection")
    if set(apps) & REVIEW:
        require(set(apps) <= REVIEW and type(obj.get("static_run")) is int
                and 100000 <= obj["static_run"] < 10**16, "approved static run required")
    else:
        require("static_run" not in obj, "unexpected static run")
    require("dependencies" not in obj or (obj["dependencies"] == "webkit41" and apps == ["switchhosts"]),
            "dependency selection")
    return obj


def plan(app_id):
    manifest = json.loads(AUDIT["MANIFEST"].read_bytes())
    AUDIT["validate_manifest"](manifest)
    require(app_id in PILOT, "app not approved")
    repo, package, desktop, command, versions = PILOT[app_id]
    app, = [row for row in manifest["applications"] if row["app_id"] == app_id]
    releases = list(reversed(app["releases"]))
    require(app["repository"] == repo and app["format"] == "deb" and app["architecture"] == "amd64"
            and not app.get("requires_explicit_license_acceptance_for_runtime")
            and not app.get("publisher_terms_url") and all(r.get("source_license") for r in releases)
            and [r["tag"] for r in releases] == ["v" + ver for ver in versions], "unreviewed release")
    data = dict(app=app_id, package=package, desktop=desktop, command=command,
                executable="/" + EXECUTABLES[app_id])
    for stage, release, version in zip(("old", "new"), releases, versions):
        data[stage] = dict(version=version, sha256=release["sha256"], size=release["bytes"])
    return app, releases, data


def validate_identity(identity, data, stage):
    require(identity["package"] == data["package"] and identity["architecture"] == "amd64"
            and identity["version"] == data[stage]["version"] and len(identity["desktop_entries"]) == 1,
            "package identity")
    entry, = identity["desktop_entries"]
    require(entry["id"] == data["desktop"] and entry["Exec"] == data["command"]
            and entry["Type"] == "Application", "unreviewed launcher")


def exact_desktop(raw, data):
    """Read the main entry and refuse ambiguous, hidden or alternative commands."""
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return False
    if "\x00" in text:
        return False
    sections = set()
    section = None
    fields = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            if line in sections:
                return False
            section = line
            sections.add(line)
            continue
        key, separator, value = line.partition("=")
        if not section or not separator or key != key.strip():
            return False
        if key == "Exec" and (section != "[Desktop Entry]" or value != data["command"]):
            return False
        if section == "[Desktop Entry]":
            if key in fields:
                return False
            fields[key] = value
    return (fields.get("Type") == "Application" and fields.get("Exec") == data["command"]
            and bool(fields.get("Name")) and not fields.get("Path")
            and fields.get("TryExec", data["executable"]) == data["executable"]
            and all(fields.get(key, "false").lower() == "false"
                    for key in ("Terminal", "Hidden", "NoDisplay", "DBusActivatable")))


def inspect_payload(archive, data):
    """Read the two fixed members and validate explicit parent directory entries."""
    targets = {"usr/share/applications/" + data["desktop"]: "desktop", EXECUTABLES[data["app"]]: "program"}
    parents = {str(p) for path in targets for p in Path(path).parents}
    fields = {"parents_safe": True}
    seen = set()
    total = 0
    for i, member in enumerate(archive):
        total += member.size
        require(0 <= member.size and total <= 8 * 1024**3 and i < 150000, "archive bounds")
        path = Path(member.name)
        require(not path.is_absolute() and ".." not in path.parts and "\x00" not in member.name, "archive path")
        relative = str(path)
        if relative not in targets and relative not in parents:
            continue
        require(relative not in seen, "ambiguous payload")
        seen.add(relative)
        if relative in parents:
            fields["parents_safe"] &= (member.isdir() and member.uid == member.gid == 0
                                       and not member.mode & 0o7022)
            continue
        kind = targets[relative]
        row = dict(path="/" + relative, regular=member.isfile(), mode=oct(member.mode & 0o7777),
                   uid_root=member.uid == 0, gid_root=member.gid == 0, symlink=member.issym())
        if member.isfile():
            require(0 < member.size <= (65536 if kind == "desktop" else 512 * 1024**2), "payload size")
            h = hashlib.sha256()
            with archive.extractfile(member) as source:
                header = source.read(min(65536, member.size))
                h.update(header)
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    h.update(chunk)
            row["sha256"] = h.hexdigest()
            if kind == "desktop":
                row["exact_entry"] = exact_desktop(header, data)
            else:
                row["amd64_elf"] = (len(header) >= 64 and header[:7] == b"\x7fELF\x02\x01\x01"
                                    and header[16:18] in (b"\x02\x00", b"\x03\x00")
                                    and header[18:20] == b"\x3e\x00")
        fields[kind] = row
    return fields


def payload_rejections(fields, data):
    issues = [] if fields.get("parents_safe") is True else ["unsafe-parent"]
    for kind, expected in (("desktop", "/usr/share/applications/" + data["desktop"]),
                           ("program", data["executable"])):
        item = fields.get(kind, {})
        if (item.get("regular") is not True or item.get("symlink") is not False
                or item.get("path") != expected or not AUDIT["SHA256"].fullmatch(item.get("sha256", ""))):
            issues.append(kind + "-identity")
            continue
        if item.get("uid_root") is not True or item.get("gid_root") is not True:
            issues.append(kind + "-owner")
        mode = int(item["mode"], 8)
        if mode & 0o7022 or not mode & 0o004 or (kind == "program" and mode & 0o111 != 0o111):
            issues.append(kind + "-mode")
        if item.get("exact_entry" if kind == "desktop" else "amd64_elf") is not True:
            issues.append(kind + "-format")
    return issues


def payload(path, data):
    with subprocess.Popen(["timeout", "100s", "dpkg-deb", "--fsys-tarfile", str(path)],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        try:
            with tarfile.open(fileobj=child.stdout, mode="r|") as stream:
                fields = inspect_payload(stream, data)
            while child.stdout.read(65536):
                pass
        finally:
            child.stdout.close()
        require(child.wait(timeout=10) == 0, "unreadable archive")
    return fields


def verify_report(audit, app_id, static):
    _, releases, data = plan(app_id)
    require(audit["static_only"] is static and audit["eligible"] is True
            and audit["metadata_verified"] is True and audit["source_license_hashes_verified"] is True
            and audit["host_executed_packages"] is False and audit["installed"] is False
            and audit["runtime_tested"] is False and audit["plan"] == data, "audit identity")
    for stage, release in zip(("old", "new"), releases):
        row = audit[stage]
        require("failure" not in row and row["rejections"] == [] and row["asset_id"] == release["asset_id"]
                and row["url"] == release["url"] and row["source_license"] == release["source_license"]
                and row["download"]["sha256"] == data[stage]["sha256"]
                and row["download"]["bytes"] == data[stage]["size"]
                and row["download"]["final_host"] in AUDIT["DOWNLOAD_HOSTS"]
                and not payload_rejections(row["payload"], data), "unverified publisher object")
    return audit


def prior_proof(path, app_id):
    require(app_id in REVIEW and path.is_file() and path.resolve() == path and 0 < path.stat().st_size <= 65536,
            "static proof missing")
    return verify_report(json.loads(path.read_bytes()), app_id, True)


def record_failure(row, stage, error):
    # Preserve only the reviewed operation and an HTTP status, never a raw
    # error string, redirect URL, response body or authorization detail.
    row.update(failure=type(error).__name__, failure_stage=stage, rejections=['verification-failed'])
    if isinstance(error, HTTPError) and type(error.code) is int and 100 <= error.code <= 599:
        row['http_status'] = error.code


def prepare(app_id, root, static=False):
    require(app_id in EXECUTABLES and __debug__ and sys.platform == "linux" and os.geteuid() != 0
            and os.environ.get("GITHUB_ACTIONS") == os.environ.get("CI") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and (os.environ.get("GITHUB_REF") == BRANCH or
                 (os.environ.get("GITHUB_REF") == EXACT_BRANCH and app_id == "motrix" and not static))
            and root.resolve() == root
            and root.is_dir() and root.stat().st_uid == os.getuid() and not list(root.iterdir()), "isolated runner")
    selection = request(HERE.parents[1] / "vm27/domestic-request")
    require((selection.get("mode") == "static") == static and app_id in selection["apps"], "scope")
    if os.environ.get("GITHUB_REF") == EXACT_BRANCH:
        require(selection.get("image") == EXACT_ISO and selection["static_run"] == 52522352495, "exact release scope")
    app, releases, data = plan(app_id)
    report = dict(plan=data, metadata_verified=False, publisher_signature_verified=False,
                  source_license_hashes_verified=False, host_executed_packages=False,
                  static_only=static, eligible=False, installed=False, runtime_tested=False)
    prior = None
    if not static and app_id in REVIEW:
        path = root.parent / "prior/audit.json"
        prior = prior_proof(path, app_id)
        report.update(static_run=selection["static_run"], static_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    try:
        with tempfile.TemporaryDirectory(dir=root) as directory:
            temp = Path(directory)
            for stage, release in zip(("old", "new"), releases):
                path = temp / (stage + ".deb")
                row = report[stage] = dict(asset_id=release["asset_id"], url=release["url"],
                                          source_license=release["source_license"])
                operation = "release-metadata"
                try:
                    AUDIT["check_release_metadata"](app, release)
                    operation = "source-license"
                    AUDIT["check_license"](release)
                    operation = "archive-download"
                    row["download"] = AUDIT["download"](release, path)
                    operation = "archive-identity"
                    validate_identity(AUDIT["inspect_deb"](path), data, stage)
                    operation = "archive-payload"
                    row["payload"] = payload(path, data)
                    row["rejections"] = payload_rejections(row["payload"], data)
                    if prior and row["payload"] != prior[stage]["payload"]:
                        row["rejections"].append("static-proof-mismatch")
                except Exception as exc:
                    record_failure(row, operation, exc)
            if any(report[k]["rejections"] for k in ("old", "new")):
                raise ValueError("static rejection")
            subprocess.run(["dpkg", "--compare-versions", data["new"]["version"], "gt", data["old"]["version"]],
                           check=True, timeout=10)
            report.update(metadata_verified=True, source_license_hashes_verified=True, eligible=True)
            verify_report(report, app_id, static)
            if static:
                return
            medium = root / "domestic.iso"
            (temp / "invalid.deb").write_bytes(INVALID)
            subprocess.run(["genisoimage", "-quiet", "-r", "-V", "MINGDOM27", "-o", str(medium), str(temp)],
                           check=True, timeout=90)
            with medium.open("rb") as stream:
                report["media_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    finally:
        with (root / "audit.json").open("x") as out:
            json.dump(report, out, indent=2)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["select"]:
            obj = request(HERE.parents[1] / "vm27/domestic-request")
            print("apps=" + json.dumps(obj["apps"], separators=(",", ":")))
            print("image=" + obj.get("image", ""))
            print("mode=" + obj.get("mode", "vm"))
            print("static_run=" + str(obj.get("static_run", "")))
            print("dependencies=" + obj.get("dependencies", "none"))
        elif len(sys.argv) == 4 and sys.argv[1] == "proof":
            prior_proof(Path(sys.argv[3]), sys.argv[2])
        else:
            require(sys.argv[3:] in ([], ["--static"]), "mode")
            prepare(sys.argv[1], Path(sys.argv[2]), static=bool(sys.argv[3:]))
    except Exception as exc:
        print("Domestic media refused:", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
