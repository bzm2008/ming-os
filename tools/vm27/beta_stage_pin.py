"""Exact offline RC2-04 → RC3 pair. Never accept a request from a workflow input."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from candidate_identity import match, verify_profile

QA = Path(__file__).resolve().parents[1] / "qa/beta-stage27"
REQUEST = QA / "request"
OLD = "27.0.0-rc.2"
NEW = "27.0.0-rc.3"
OLD_BUILD = "2700-rc2-a7f9e8b49d0b-20261227T163042Z"
BASELINE = ("52137395155 a7f9e8b49d0be2a2066ae8d1f707f8657c6efc17 "
            "596f7840321e04a463871c62c1b099bab5bf4feff35291be9152a9e26f1cebe2 1859129344")
ORIGIN = "https://sca-hub.cn"
KEY = "/etc/ming-update/ota-release.minisign.pub"
KEY_SHA = "a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a"


def pins(path=REQUEST):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 180:
        raise ValueError("no single requested beta candidate")
    candidate = path.read_bytes().decode("ascii")
    if not re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,10}\n?", candidate):
        raise ValueError("expected run source sha256 bytes")
    fields = candidate.split()
    if (any(before == after for before, after in zip(BASELINE.split()[:3], fields[:3]))
            or not 1024**3 <= int(fields[3]) <= 4 * 1024**3):
        raise ValueError("not a distinct RC3 image")
    return BASELINE, candidate.strip()


def identity(receipt, pin):
    number, commit, digest, size = pin.split()
    old = pin == BASELINE
    if not (match(receipt, commit) and receipt["version"] == (OLD if old else NEW)
            and receipt["xiahai_included"] is False and receipt["iso_sha256"] == digest
            and type(receipt["iso_size"]) is int and receipt["iso_size"] == int(size)
            and (not old or receipt["build_id"] == OLD_BUILD)):
        raise ValueError("wrong build receipt")
    return {k: receipt[k] for k in ("version", "architecture", "profile", "release_eligible",
            "source_commit", "iso_size", "iso_sha256", "xiahai_included", "build_id")} | {"run": number}


def provenance(folder, info):
    for name in ("profile.json", "sources/manifest.json", "sources/notices.tar.gz", "index-check.json"):
        path = folder / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("missing or unsafe audit")
    profile = json.loads((folder / "profile.json").read_bytes())
    if not (type(profile.get("run")) is int and profile["run"] == int(info["run"])
            and profile["embedded"]["release_eligible"] is True
            and profile["embedded"]["xiahai_included"] is False):
        raise ValueError("unbound candidate profile")
    verify_profile(folder, {k: v for k, v in info.items() if k != "run"})


def media(folder, pin):
    receipt = folder / "build.json"
    assert folder.resolve() == folder and receipt.is_file() and not receipt.is_symlink()
    info = identity(json.loads(receipt.read_bytes()), pin)
    if pin != BASELINE:
        provenance(folder, info)
    path, = folder.glob("*.iso")
    assert path.name == f"ming-os-{info['version']}-amd64.iso" and path.resolve() == path
    assert path.is_file() and path.stat().st_size == info["iso_size"]
    with path.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == info["iso_sha256"]
        stream.seek(0x8001)
        assert stream.read(5) == b"CD001"
    return path, info


def manifest(target):
    return dict(schema="ming.update.discovery.v1", channel="beta", capability="ming-os-beta-iso-v1",
                architecture="amd64", prerelease=True, update_type="major", delivery="iso",
                ready=True, available=True, has_update=True, version=NEW, min_version=OLD,
                build_id=target["build_id"], checksum=target["iso_sha256"], size=target["iso_size"],
                filename=f"ming-os-{NEW}-amd64.iso",
                download_url=ORIGIN + "/api/onion-update/beta/objects/" + target["iso_sha256"],
                trusted_comment="Ming OS OTA DISPOSABLE OFFLINE TEST ONLY " + target["build_id"])


def sign(work, target):
    """Keep only the public half and test manifest in private VM scratch."""
    assert __debug__ and target == identity(target, pins()[1])
    public = work / "test.pub"
    doc = manifest(target)
    with tempfile.TemporaryDirectory(dir=work) as directory:
        secret = Path(directory) / "test.key"
        message = Path(directory) / "manifest"
        message.write_bytes(subprocess.check_output(["jq", "del(.signature, .minisign_signature)"],
                                                    input=json.dumps(doc).encode(), timeout=6))
        for args in (["-G", "-W", "-p", public, "-s", secret],
                     ["-S", "-s", secret, "-m", message, "-t", doc["trusted_comment"]],
                     ["-V", "-p", public, "-m", message]):
            subprocess.run(["minisign", *args], check=True, timeout=10,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        doc["signature"] = message.with_suffix(".minisig").read_text()
    assert not secret.exists()
    assert hashlib.sha256(public.read_bytes()).hexdigest() != KEY_SHA
    return public.read_bytes(), json.dumps(doc).encode()


if __name__ == "__main__":
    print(*pins(), sep="\n")
