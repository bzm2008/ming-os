"""Reduce transfer of two already-built CI archives to the private test lab.

This is not an updater. No system or user disk is opened. The normal four-VM
review is independent. Only explicitly paired, immutable test ZIPs qualify.
"""
from pathlib import Path
import hashlib
import json
import os
import re
import subprocess
import tempfile
import zipfile


REPO = "bzm2008/ming-os"
BRANCH = "codex/ming-os-27-dev"
BLOCK = 32 * 1024 * 1024
DIR = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check_media(meta, pin):
    require(meta["id"] == pin["id"] and not meta["expired"] and
            meta["digest"] == "sha256:" + pin["zip"] and
            meta["size_in_bytes"] == pin["size"] and
            meta["name"] == "ming27-test-" + pin["commit"] and
            meta["workflow_run"]["id"] == pin["run"] and
            meta["workflow_run"]["head_sha"] == pin["commit"] and
            meta["workflow_run"]["head_branch"] == BRANCH and
            meta["workflow_run"]["repository_id"] == meta["workflow_run"]["head_repository_id"],
            "foreign or stale media")


def check_pair(source, target, request):
    require(source["id"] != target["id"] and source["iso"] != target["iso"], "same media")
    for pin in (source, target):
        require(all(type(pin[k]) is int and pin[k] > 0 for k in ("id", "size", "run")) and
                10**9 < pin["size"] < 3 * 1024**3 and
                all(re.fullmatch("[0-9a-f]{64}", pin[k]) for k in ("zip", "iso")) and
                re.fullmatch("[0-9a-f]{40}", pin["commit"]), "bad reference")
    require(len(request) == 4 and request[:3] == [
            str(target["run"]), target["commit"], target["iso"]], "unrelated review")


def fetch(pin, path):
    api = ["gh", "api",
           "repos/" + REPO + "/actions/artifacts/" + str(pin["id"])]
    meta = json.loads(subprocess.check_output(api, timeout=35))
    check_media(meta, pin)
    with path.open("xb") as out:
        subprocess.run([*api[:-1], api[-1] + "/zip"], stdout=out, stderr=subprocess.DEVNULL,
                       timeout=270, check=True)
    require(path.stat().st_size == pin["size"], "archive length")
    with path.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == pin["zip"], "archive digest")
    with zipfile.ZipFile(path) as archive:
        record = json.loads(archive.read("build.json"))
        require(record["source_commit"] == pin["commit"] and record["iso_sha256"] == pin["iso"]
                and record["profile"] == "vm-test" and record["architecture"] == "amd64"
                and record["release_eligible"] is False and record["version"] == "27.0.0-rc.1",
                "not test media")
        name = "ming-os-" + record["version"] + "-amd64.iso"
        require(archive.namelist().count(name) == 1 and archive.getinfo(name).file_size == record["iso_size"]
                and record["iso_size"] < pin["size"], "wrong ISO")
        with archive.open(name) as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == pin["iso"], "ISO digest")


def encode(source, target, proof, out):
    n = proof["target"]["size"]
    parts = []
    with source.open("rb") as left, target.open("rb") as right:
        for offset in range(0, n, BLOCK):
            base = left.read(BLOCK)
            data = right.read(BLOCK)
            require(len(data) == min(BLOCK, n - offset), "truncated archive")
            reference = source.parent / "reference-block"
            reference.write_bytes(base)
            codec = ["zstd", "-q", "--single-thread", "--patch-from=" + str(reference)]
            part = subprocess.check_output([*codec, "-3", "--long=26", "--stream-size=" + str(len(data)), "-c"],
                                           input=data, timeout=45)
            check = subprocess.check_output([*codec, "-d", "--memory=128MB", "-c"],
                                            input=part, timeout=45)
            require(data == check, "failed independent block decode")
            path = out / ("%04d.zst" % len(parts))
            with path.open("xb") as file:
                file.write(part)
            parts.append(dict(offset=offset, reference=sha(base), size=len(data),
                              sha256=sha(data), encoded_bytes=len(part), encoded_sha256=sha(part)))
    (out / "manifest.json").write_text(json.dumps(dict(schema=1, block_size=BLOCK,
                                                       pair=proof, parts=parts), indent=2)+"\n")
    print(len(parts), "verified archive blocks,", sum(x["encoded_bytes"] for x in parts), "bytes")


def main():
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_REPOSITORY") == REPO
            and os.environ.get("GITHUB_REF") == "refs/heads/" + BRANCH, "CI only")
    pair = json.loads((DIR / "archive-pair.json").read_bytes())
    request = (DIR / "review-candidate").read_text().split()
    check_pair(pair["source"], pair["target"], request)
    scratch = Path(os.environ["RUNNER_TEMP"])
    dest = scratch / "transfer"
    dest.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        old, new = Path(tmp) / "source.zip", Path(tmp) / "target.zip"
        fetch(pair["source"], old)
        fetch(pair["target"], new)
        encode(old, new, pair, dest)


if __name__ == "__main__":
    main()
