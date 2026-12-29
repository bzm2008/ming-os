"""Fixed, independently inspected Saber releases. Only the older file enters the VM."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "portable27"))
import collect as static
sys.path.pop(0)

BRANCH = "refs/heads/codex/ming-os-27-release"
HOSTS = ("api.github.com", "release-assets.githubusercontent.com")
PROOFS = {
    "52565112972": "46d9aaca5f2c15cca4127c88bf1dfab7d1883b89f8e3cee82c1ab34e5cf23f3b",
    "52567225170": "f33e74034a6225801519434c80520c1533b7976422a2da7eaf12d92098b697d5",
}
MODES = ("fuse", "extract")
require = static.require


def request(data):
    require(type(data) is dict and set(data) == {"image", "attempt", "modes"}
            and type(data["attempt"]) is int and 1 <= data["attempt"] <= 99
            and type(data["modes"]) is list and 0 < len(data["modes"]) <= len(MODES)
            and all(mode in MODES for mode in data["modes"]) and len(set(data["modes"])) == len(data["modes"])
            and type(data["image"]) is str and re.fullmatch(
                "[1-9][0-9]{5,14} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}", data["image"])
            and int(data["image"].split()[0]) > 52567225170, "invalid-request")
    return data


def selection():
    path = HERE / "request.json"
    require(path.resolve(strict=True) == path and path.is_file() and 0 < path.stat().st_size < 1024, "input")
    return request(json.loads(path.read_bytes()))


def check_modes(label, details):
    count = {"previous": 73, "current": 48}[label]
    groups = details["paths_by_mode_and_role"]
    paths = groups.get("-rwxrwxrwx executable", [])
    require(len(groups) == 1 and details["root_mode"] == "drwxr-xr-x" and details["truncated"] is False
            and details["category_counts"] == {"executable": count}
            and len(paths) == len(set(paths)) == details["count"] == count
            and all(re.fullmatch(r"usr/share/doc/[A-Za-z0-9+_.-]+/copyright", path) for path in paths),
            "archive-mode-scope")


def plan(mode, commit):
    require(mode in MODES and re.fullmatch("[a-f0-9]{40}", commit), "identity")
    group = static.catalog()["saber"]
    result = dict(app="saber", package="saber", mode=mode, commit=commit, repository=group["repository"])
    for number, expected in PROOFS.items():
        path = HERE / "reviews" / (number + ".json")
        raw = path.read_bytes()
        require(path.resolve() == path and hashlib.sha256(raw).hexdigest() == expected, "prior-proof")
        data = json.loads(raw)
        require(data["schema"] == static.SCHEMA and data["manifest_sha256"] == static.PINS
                and data["repository"] == result["repository"] and data["brand"] == "saber"
                and data["pair_inspected"] and not data["release_approved"], "static-proof")
        for stage, label in (("old", "previous"), ("new", "current")):
            row = data["versions"][label]
            analysis = row["analysis"]
            program, = analysis["programs"]
            require(row["pin"] == group[label] and row["source_verified"] and row["download_verified"]
                    and analysis["app_run"] == program["path"] == "usr/bin/saber"
                    and program["kind"] == "amd64-elf" and not program["signals"]
                    and analysis["review_flags"] == ["world-writable"], "unreviewed-payload")
            if number == "52565112972":
                require(row["anonymous_store_verified"] and row["method"] == "anonymous-store", "anonymous")
                result[stage] = dict(group[label], executable_sha256=program["sha256"])
            else:
                check_modes(label, program["image_audit"]["world_writable"])
                require(result[stage]["executable_sha256"] == program["sha256"], "elf-drift")
    return result


def prior(folder, mode):
    require(sys.platform == "linux" and os.getuid() == os.geteuid() != 0 and sys.flags.isolated
            and os.environ.get("CI") == os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == BRANCH and folder.resolve(strict=True) == folder
            and folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077
            and not list(folder.iterdir()), "ci-only")
    selection_data = selection()
    require(mode in selection_data["modes"], "unselected")
    pair = plan(mode, selection_data["image"].split()[1])
    # Static proof already binds the browser URL, repository, release and exact SHA.
    # No API quota or token is consumed here. The Store must retrieve current itself.
    old = pair["old"]
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        file = Path(tmp) / "Saber.AppImage"
        with file.open("xb") as f:
            static.browser_copy(pair["repository"], old, f)
        with file.open("rb") as f:
            require(file.stat().st_size == old["size"] and hashlib.file_digest(f, "sha256").hexdigest()
                    == old["sha256"], "predecessor-digest")
        medium = folder / "prior.iso"
        subprocess.run(["genisoimage", "-quiet", "-r", "-V", "MINGDOM27", "-o", str(medium),
                        "-graft-points", "Saber.AppImage=" + str(file)], check=True, timeout=60)
        with medium.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        (folder / "prior.json").write_text(json.dumps(dict(media_sha256=digest, predecessor=old["sha256"],
            source=static.public_asset(pair["repository"], old), new_prefetched=False)))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["select"]:
            spec = selection()
            print("image=" + spec["image"])
            print("modes=" + json.dumps(spec["modes"]))
        elif len(sys.argv) == 4 and sys.argv[1] == "prior":
            prior(Path(sys.argv[2]), sys.argv[3])
        else:
            raise ValueError()
    except Exception:
        sys.exit("Saber VM request or read-only predecessor preparation failed.")
