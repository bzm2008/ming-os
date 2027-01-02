"""Consecutive, independently reviewed upstream DEBs. The guest media carries only the predecessor."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
MEDIA = runpy.run_path(str(HERE.parent / "domestic27/media.py"))
AUDIT = MEDIA["AUDIT"]
require = MEDIA["require"]
STATIC_RUN = 52522352495
REVIEWS = {"marktext": "161fc38cc9b00a5d6860c15e30c0b71a07c5260e493bad0de0059c5fbf441c71",
           "motrix": "29326dff9dba27339755596b851a8c7551807343864c20395929d51ff2d07a9b"}
HOSTS = ("github.com", "release-assets.githubusercontent.com")


def request(path):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < 1024, "request")
    obj = json.loads(path.read_bytes())
    require(type(obj) is dict and set(obj) == {"apps", "image", "attempt"}
            and type(obj["apps"]) is list and 1 <= len(obj["apps"]) <= 2
            and all(type(a) is str and a in REVIEWS for a in obj["apps"])
            and len(set(obj["apps"])) == len(obj["apps"]) and type(obj["attempt"]) is int
            and 1 <= obj["attempt"] <= 99 and type(obj["image"]) is str
            and re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}", obj["image"])
            and int(obj["image"].split()[0]) > 52546966744, "selection")
    return obj


def prior(app):
    require(app in REVIEWS, "brand")
    path = HERE / "reviews" / (app + ".json")
    require(path.resolve() == path and path.stat().st_size <= 65536
            and hashlib.sha256(path.read_bytes()).hexdigest() == REVIEWS[app], "prior digest")
    return MEDIA["prior_proof"](path, app)


def validate(audit, app):
    reviewed = prior(app)
    MEDIA["verify_report"](audit, app, False)
    for stage in ("old", "new"):
        require(audit[stage]["payload"] == reviewed[stage]["payload"]
                and audit[stage]["download"]["final_host"] == HOSTS[1], "payload drift")
    require(audit["static_run"] == STATIC_RUN and audit["static_sha256"] == REVIEWS[app]
            and audit["publisher_signature_verified"] is False and audit["media_entries"] == ["old.deb"],
            "preflight evidence")
    return audit


def plan(app):
    approved = prior(app)
    _, _, data = MEDIA["plan"](app)
    for stage in ("old", "new"):
        data[stage]["payload"] = approved[stage]["payload"]
    data["url"] = approved["new"]["url"]
    data["legacy"] = False
    return data


def verified_metadata(folder, stage, item, release):
    # Read fresh public release JSON from this job only. No paths, CLI tokens
    # or temporary metadata are embedded in the guest or the uploaded report.
    require(stage in ("old", "new") and folder.resolve() == folder and folder.is_dir()
            and folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077, "metadata root")
    path = folder / (stage + ".json")
    require(path.is_file() and path.resolve() == path and path.stat().st_uid == os.getuid()
            and path.stat().st_nlink == 1 and 0 < path.stat().st_size <= AUDIT["MAX_METADATA"], "metadata file")
    return AUDIT["verify_release_metadata"](item, release, json.loads(path.read_bytes()))


def prepare(app, out):
    require(sys.platform == "linux" and os.geteuid() != 0 and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("CI") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == MEDIA["BRANCH"] and out.resolve() == out
            and out.stat().st_uid == os.getuid() and not list(out.iterdir())
            and app in request(HERE / "request.json")["apps"], "CI only")
    approved = prior(app)
    item, releases, data = MEDIA["plan"](app)
    report = dict(plan=data, static_only=False, eligible=False, installed=False, runtime_tested=False,
                  host_executed_packages=False, publisher_signature_verified=False,
                  static_run=STATIC_RUN, static_sha256=REVIEWS[app], media_entries=[])
    try:
        with tempfile.TemporaryDirectory(dir=out) as temp:
            for stage, release in zip(("old", "new"), releases):
                row = report[stage] = dict(asset_id=release["asset_id"], url=release["url"],
                                           source_license=release["source_license"])
                operation = "release-metadata"
                try:
                    verified_metadata(out.parent / "daily-metadata", stage, item, release)
                    operation = "source-license"
                    AUDIT["check_license"](release)
                    operation = "download"
                    path = Path(temp) / (stage + ".deb")
                    row["download"] = AUDIT["download"](release, path)
                    operation = "identity"
                    MEDIA["validate_identity"](AUDIT["inspect_deb"](path), data, stage)
                    operation = "launcher"
                    row["payload"] = MEDIA["payload"](path, data)
                    row["rejections"] = MEDIA["payload_rejections"](row["payload"], data)
                    require(not row["rejections"] and row["payload"] == approved[stage]["payload"], "payload")
                except Exception as exc:
                    MEDIA["record_failure"](row, operation, exc)
                    raise
            subprocess.run(["dpkg", "--compare-versions", data["new"]["version"], "gt", data["old"]["version"]],
                           timeout=10, check=True)
            media = out / "prior.iso"
            # Deliberately do not attach the new DEB: the real Store has to
            # fetch it from the official release URL with its own TLS client.
            subprocess.run(["genisoimage", "-quiet", "-r", "-V", "MINGDOM27", "-o", str(media),
                            "-graft-points", "old.deb=" + str(Path(temp) / "old.deb")], timeout=90, check=True)
            with media.open("rb") as f:
                report["media_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
            report.update(metadata_verified=True, source_license_hashes_verified=True, eligible=True,
                          media_entries=["old.deb"])
            validate(report, app)
    finally:
        with (out / "audit.json").open("x") as stream:
            json.dump(report, stream, indent=2)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["select"]:
            obj = request(HERE / "request.json")
            for target in obj["apps"]:
                prior(target)
            print("image=" + obj["image"])
            print("apps=" + json.dumps(obj["apps"]))
        elif len(sys.argv) == 4 and sys.argv[1] == "prepare":
            prepare(sys.argv[2], Path(sys.argv[3]))
        else:
            raise ValueError()
    except Exception as exc:
        print("Preflight refused:", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
