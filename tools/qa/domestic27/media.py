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


HERE = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(HERE / "audit.py"))
require = AUDIT["require"]
BRANCH = "refs/heads/codex/ming-os-27-release"
# Only explicitly reviewed command lines and consecutive versions. No remote
# control, license gates, shell wrappers or sandbox-disabling launchers.
PILOT = {
    "switchhosts": ("oldj/SwitchHosts", "switch-hosts", "SwitchHosts.desktop", "switchhosts", ("5.0.3", "5.0.4")),
    "tiny-rdm": ("tiny-craft/tiny-rdm", "tinyrdm", "tiny-rdm.desktop", "/usr/local/bin/tiny-rdm %U",
                 ("1.2.6", "1.2.7")),
    "rubick": ("rubickCenter/rubick", "rubick", "rubick.desktop", "/opt/rubick/rubick %U", ("4.3.7", "4.3.8")),
}
# Rubick's signed-off static identity is historical evidence only. Its
# runtime disabled sandboxing in 52516277224, so never select or stage it.
EXECUTABLES = {"tiny-rdm": ("usr/local/bin/tiny-rdm",),
               "switchhosts": ("usr/bin/switchhosts", "usr/local/bin/switchhosts")}
INVALID = b"not an installable archive\n"


def request(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 1024, "request")
    obj = json.loads(path.read_bytes())
    require(set(obj) in ({"image", "apps", "attempt"}, {"image", "apps", "attempt", "dependencies"})
            and type(obj["image"]) is str and re.fullmatch(
        r"[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}", obj["image"])
        and type(obj["attempt"]) is int and 1 <= obj["attempt"] <= 9999, "image pin")
    apps = obj["apps"]
    require(type(apps) is list and 1 <= len(apps) <= len(PILOT)
            and all(type(app) is str and app in EXECUTABLES for app in apps)
            and len(set(apps)) == len(apps), "application selection")
    require("dependencies" not in obj or (obj["dependencies"] == "webkit41" and set(apps) <= {"tiny-rdm", "switchhosts"}),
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
    data = dict(app=app_id, package=package, desktop=desktop, command=command)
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


def inspect_payload(archive, data):
    """Record mode and file digests for both versions, never extract or execute."""
    desktop = "usr/share/applications/" + data["desktop"]
    fields = {}
    for member in archive:
        relative = str(Path(member.name))
        if relative != desktop and relative not in EXECUTABLES[data["app"]]:
            continue
        kind = "desktop" if relative == desktop else "program"
        require(kind not in fields, "ambiguous payload")
        row = dict(path="/" + relative, regular=member.isfile(), mode=oct(member.mode & 0o7777),
                   uid_root=member.uid == 0, gid_root=member.gid == 0, symlink=member.issym())
        if member.isfile():
            require(0 < member.size <= (65536 if kind == "desktop" else 128 * 1024**2), "payload size")
            h = hashlib.sha256()
            with archive.extractfile(member) as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    h.update(chunk)
            row["sha256"] = h.hexdigest()
        fields[kind] = row
    return fields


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


def prepare(app_id, root):
    require(app_id in EXECUTABLES and __debug__ and sys.platform == "linux" and os.geteuid() != 0
            and os.environ.get("GITHUB_ACTIONS") == os.environ.get("CI") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == BRANCH and root.resolve() == root
            and root.is_dir() and root.stat().st_uid == os.getuid() and not list(root.iterdir()), "isolated runner")
    app, releases, data = plan(app_id)
    medium = root / "domestic.iso"
    report = dict(plan=data, metadata_verified=False, publisher_signature_verified=False,
                  source_license_hashes_verified=False, host_executed_packages=False)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        temp = Path(directory)
        for stage, release in zip(("old", "new"), releases):
            path = temp / (stage + ".deb")
            AUDIT["check_release_metadata"](app, release)
            AUDIT["check_license"](release)
            transfer = AUDIT["download"](release, path)
            validate_identity(AUDIT["inspect_deb"](path), data, stage)
            report[stage] = dict(asset_id=release["asset_id"], url=release["url"], source_license=release["source_license"],
                                 download=transfer, payload=payload(path, data))
        subprocess.run(["dpkg", "--compare-versions", data["new"]["version"], "gt", data["old"]["version"]],
                       check=True, timeout=10)
        # A separate deliberately invalid object tests refusal without changing
        # either reviewed artifact or adding any executable content.
        (temp / "invalid.deb").write_bytes(INVALID)
        subprocess.run(["genisoimage", "-quiet", "-r", "-V", "MINGDOM27", "-o", str(medium), str(temp)],
                       check=True, timeout=90)
    with medium.open("rb") as stream:
        report.update(media_sha256=hashlib.file_digest(stream, "sha256").hexdigest(), metadata_verified=True,
                      source_license_hashes_verified=True)
    with (root / "audit.json").open("x") as out:
        json.dump(report, out, indent=2)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["select"]:
            obj = request(HERE.parents[1] / "vm27/domestic-request")
            print("apps=" + json.dumps(obj["apps"], separators=(",", ":")))
            print("image=" + obj["image"])
            print("dependencies=" + obj.get("dependencies", "none"))
        else:
            prepare(sys.argv[1], Path(sys.argv[2]))
    except Exception as exc:
        print("Domestic media refused:", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
