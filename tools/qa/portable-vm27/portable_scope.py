"""Only the reviewed predecessor and a separate synthetic manual-only control enter the VM."""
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
LOCAL_STATIC = "52659584760"
LOCAL_DIGEST = "ec365a7a8adf5cacd3b617761a851805d982566b55c4ddcec87cc5890c58e894"
LOCAL_ABI = "52660096191"
ABI_DIGEST = "1f38057a55eb65c8847e86b2a91184f947b00f15b8f17a43a8b3b3c06c6b4005"
LOCAL_PROOFS = {LOCAL_STATIC: LOCAL_DIGEST, LOCAL_ABI: ABI_DIGEST}
CONTROL = "MingLocalFixture.AppImage"
MODES = ("fuse", "extract")
require = static.require


def request(data):
    require(type(data) is dict and set(data) - {"app"} == {"image", "attempt", "modes"}
            and ("app" not in data or data["app"] == "localsend")
            and type(data["attempt"]) is int and 1 <= data["attempt"] <= 99
            and type(data["modes"]) is list and 0 < len(data["modes"]) <= len(MODES)
            and all(mode in MODES for mode in data["modes"]) and len(set(data["modes"])) == len(data["modes"])
            and type(data["image"]) is str and re.fullmatch(
                "[1-9][0-9]{5,14} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}", data["image"])
            and int(data["image"].split()[0]) > 52567225170, "invalid-request")
    if data.get("app") == "localsend":
        require(int(data["image"].split()[0]) > int(LOCAL_ABI), "image-before-review")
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


def local_records():
    group = static.catalog()["localsend"]
    path = HERE.parent / "portable-abi27/localsend-audit.json"
    raw = path.read_bytes()
    require(path.resolve() == path and hashlib.sha256(raw).hexdigest() == LOCAL_DIGEST, "prior-proof")
    data = json.loads(raw)
    require(data["schema"] == static.SCHEMA and data["manifest_sha256"] == static.LOCALSEND_PINS
            and data["repository"] == group["repository"] == "localsend/localsend" and data["brand"] == "localsend"
            and data["pair_inspected"] and data["pair_anonymous_store_verified"] and not data["release_approved"],
            "static-proof")
    result = {}
    for stage, label in (("old", "previous"), ("new", "current")):
        row = data["versions"][label]
        analysis = row["analysis"]
        require(row["pin"] == group[label] and row["source_verified"] and row["download_verified"]
                and row["anonymous_store_verified"] and row["method"] == "anonymous-store"
                and analysis["app_run"] == "AppRun" and analysis["architecture"] == "amd64"
                and analysis["review_flags"] == ["external-link"], "unreviewed-payload")
        programs = {item["path"]: item for item in analysis["programs"]}
        require(len(analysis["programs"]) == 3 and set(programs) == {"AppRun", "localsend_app", "AppRun.env"}
                and all(not item["signals"] for item in programs.values())
                and programs["AppRun"]["kind"] == programs["localsend_app"]["kind"] == "amd64-elf"
                and programs["AppRun.env"]["kind"] == "hook", "entrypoint")
        result[stage] = dict(group[label], executable_sha256=programs["localsend_app"]["sha256"],
                             launcher_sha256=programs["AppRun"]["sha256"],
                             environment_sha256=programs["AppRun.env"]["sha256"])
    require(result["old"]["executable_sha256"] != result["new"]["executable_sha256"], "same-executable")
    return result


def check_abi(reference, records):
    # 08 proves only the contents of these exact objects, never compatibility
    # with a new carrier. Do not transfer the old loader digest to the new VM.
    require(reference["schema"] == "ming.portable-abi27.v1" and reference["app"] == "localsend"
            and reference["complete"] and reference["static_only"] and not reference["approved"]
            and not reference["execution_verified"] and reference["iso_run"] == 52569625288, "abi-proof")
    expected = [dict(absolute=True, path="runtime/default/lib64/ld-linux-x86-64.so.2",
                     target="/lib64/ld-linux-x86-64.so.2")]
    for key in ("old", "new"):
        row, known = reference["stages"][key], records[key]
        require(row["external_links"] == expected and row["main"] == "localsend_app"
                and row["pin"]["sha256"] == known["sha256"]
                and row["pin"]["executable_sha256"] == known["executable_sha256"]
                and row["pin"]["wrapper_sha256"] == known["launcher_sha256"]
                and row["pin"]["setup_sha256"] == known["environment_sha256"], "abi-object")
        require(len(row["gaps"]) == 6 and all(
            (gap["issue"] == "provider-choice" and gap["library"] == "libdbus-1.so.3"
             and gap["object"].startswith(("usr/bin/dbus-", "usr/lib/dbus-1.0/dbus-")))
            or (gap["issue"] == "no-provider-in-checked-paths" and gap["library"] == "libjvm.so"
                and gap["object"] == "lib/libdartjni.so") for gap in row["gaps"]), "abi-gap")
        require(not any("libdartjni.so" in obj["needed"] for obj in row["objects"]), "jni-required")


def admission(spec):
    request(spec)
    if spec.get("app") == "localsend":
        path = HERE / "reviews" / (LOCAL_ABI + ".json")
        raw = path.read_bytes()
        require(path.resolve() == path and hashlib.sha256(raw).hexdigest() == ABI_DIGEST, "abi-digest")
        check_abi(json.loads(raw), local_records())


def plan(mode, commit, app="saber"):
    require(mode in MODES and re.fullmatch("[a-f0-9]{40}", commit) and app in ("localsend", "saber"), "identity")
    if app == "localsend":
        return dict(app=app, package=app, name="LocalSend", mode=mode, commit=commit,
                    repository="localsend/localsend", **local_records())
    group = static.catalog()["saber"]
    result = dict(app="saber", package="saber", name="Saber", mode=mode, commit=commit, repository=group["repository"])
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


def check_carrier(source, pair):
    if pair["app"] != "localsend":
        return
    marker = source / "tools/iso27/release-request"
    backend = source / "apps/ming-compat/portable_store27.py"
    center = source / "apps/ming-compat/center.py"
    shop = source / "assets/ming-store.py"
    require(all(path.resolve(strict=True) == path and path.is_file() for path in (marker, backend, center, shop))
            and re.match(r"27[.]0[.]0 / release-candidate [1-9][0-9] / ", marker.read_text()),
            "carrier-before-integration")
    raw = backend.read_text()
    require("source_for_install" in center.read_text() and "localsend" in shop.read_text()
            and pair["repository"] in raw and all(str(pair[stage][field]) in raw
                for stage in ("old", "new") for field in ("asset_id", "release_id", "sha256", "filename", "size")),
            "carrier-missing-channel")


def _manual_medium(folder):
    # Build only the existing, repository-owned structural fixture. No call to
    # its runtime or AppRun, and no publisher object on this second ISO.
    source = HERE.parent / "appimage27"
    helper = runpy.run_path(str(source / "guest.py"))
    output = folder / "manual.iso"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp)
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}
        runtime = path / "runtime"
        helper["execute"](["cc", "-O2", source / "runtime.c", "-o", runtime], env)
        sample = helper["build_fixture"](path, runtime, "manual", env)
        size = sample.stat().st_size
        require(4096 <= size < 1024**2 and sample.read_bytes()[8:11] == b"AI\x02", "manual-fixture")
        # A simple basename avoids genisoimage graft path quoting rules.
        fixture = path / CONTROL
        sample.rename(fixture)
        helper["execute"](["genisoimage", "-quiet", "-r", "-V", "MINGDOM27", "-o", output, fixture], env)
        return dict(sha256=helper["sha256"](fixture), size=size, media_sha256=helper["sha256"](output))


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
    admission(selection_data)
    pair = plan(mode, selection_data["image"].split()[1], selection_data.get("app", "saber"))
    check_carrier(ROOT / "pinned-portable-source", pair)
    # Static proof already binds the browser URL, repository, release and exact SHA.
    # No API quota or token is consumed here. The Store must retrieve current itself.
    old = pair["old"]
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        file = Path(tmp) / (pair["name"] + ".AppImage")
        with file.open("xb") as f:
            static.browser_copy(pair["repository"], old, f)
        with file.open("rb") as f:
            require(file.stat().st_size == old["size"] and hashlib.file_digest(f, "sha256").hexdigest()
                    == old["sha256"], "predecessor-digest")
        medium = folder / "prior.iso"
        subprocess.run(["genisoimage", "-quiet", "-r", "-V", "MINGDOM27", "-o", str(medium),
                        "-graft-points", file.name + "=" + str(file)], check=True, timeout=60)
        with medium.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        receipt = dict(media_sha256=digest, predecessor=old["sha256"],
                       source=static.public_asset(pair["repository"], old), new_prefetched=False)
        if pair["app"] == "localsend":
            receipt["manual"] = _manual_medium(folder)
        (folder / "prior.json").write_text(json.dumps(receipt))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["select"]:
            spec = selection()
            admission(spec)
            print("app=" + spec.get("app", "saber"))
            print("image=" + spec["image"])
            print("modes=" + json.dumps(spec["modes"]))
        elif len(sys.argv) == 4 and sys.argv[1] == "prior":
            prior(Path(sys.argv[2]), sys.argv[3])
        else:
            raise ValueError()
    except Exception:
        sys.exit("Portable VM request or read-only predecessor preparation failed.")
