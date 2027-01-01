"""Exact identities for the disconnected native two-release laboratory."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

BASE = ("52780378400", "aea70b2b6331f1e987dbbbea2c61446636e960e2",
        "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4", 1860247552)
VERSIONS = {"old": "27.0.0", "new": "27.0.1"}
PRIVATE_REF = "refs/heads/codex/ming-os-27-0-2"
PRIVATE = os.environ.get("CI_REF") == PRIVATE_REF
if PRIVATE:
    # Independent same-build experiment. No old pair-request, production
    # metadata, user-selected origins or download credentials are inputs.
    BASE = ("52952548523", "5669ed59e2f33d0004cc076e3dfb1892e824be9c",
            "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488)
    VERSIONS = {"old": "27.0.1", "new": "27.0.2"}
REFS = {name: "ming/amd64/qa/" + version for name, version in VERSIONS.items()}
HEX = r"[a-f0-9]{64}"
REQUEST = Path(__file__).resolve().parents[1] / "pair-request"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def request(raw):
    match = re.fullmatch(r"([1-9][0-9]{5,15}) ([a-f0-9]{40}) ([a-f0-9]{64}) ([1-9][0-9]{8,9})\n?", raw)
    require(match, "one exact run, source, ISO hash and byte count required")
    number, commit, digest, size = match.groups()
    require(number != BASE[0] and commit != BASE[1] and digest != BASE[2]
            and 1024**3 <= int(size) <= 4 * 1024**3, "not a distinct " + VERSIONS["new"] + " candidate")
    return {"old": BASE, "new": (number, commit, digest, int(size))}


def read_pins():
    if PRIVATE:
        require(os.environ.get("CI_REPOSITORY") == "bzm2008/ming-os" and
                os.environ.get("CI_REF") == PRIVATE_REF, "not the private candidate workflow")
        return request(" ".join(os.environ.get(k, "") for k in
                                ("CI_RUN", "CI_SHA", "SEALED_MEDIA_HASH", "SEALED_MEDIA_BYTES")))
    require(REQUEST.resolve() == REQUEST and REQUEST.is_file() and REQUEST.stat().st_size < 150,
            "missing or unsafe pair request")
    return request(REQUEST.read_bytes().decode("ascii"))


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            digest.update(block)
    return digest.hexdigest()


def verify(folder, side, pin):
    # Run after integration with the patch-specific profile verifier, never
    # permit the former verifier to silently skip 27.0.1.
    import candidate_identity
    from beta_stage_pin import provenance
    number, commit, digest, size = pin
    version = VERSIONS[side]
    require(getattr(candidate_identity, "PATCH", None) == "27.0.1", "need 27.0.1 receipt support")
    if PRIVATE:
        require(side in ("old", "new") and pin == read_pins()[side] and
                candidate_identity.PATCH_REFS.get("27.0.2") == PRIVATE_REF,
                "unexpected source, workflow or media")
    path = folder / "build.json"
    require(path.is_file() and path.resolve() == path, "unsafe receipt")
    receipt = json.loads(path.read_bytes())
    require(candidate_identity.match(receipt, commit) and receipt["version"] == version
            and receipt["profile"] == "release-candidate" and receipt["release_eligible"] is True
            and receipt["iso_size"] == size and receipt["iso_sha256"] == digest
            and receipt["xiahai_included"] is False and receipt["architecture"] == "amd64", "wrong image")
    provenance(folder, dict(receipt, run=number))
    image, = folder.glob("*.iso")
    require(image.name == "ming-os-" + version + "-amd64.iso" and image.resolve() == image and image.is_file()
            and image.stat().st_size == size and sha256(image) == digest, "unpinned ISO")
    return image, dict(receipt, run=number)


if __name__ == "__main__":
    require(len(sys.argv) == 2 and sys.argv[1] in VERSIONS, "unknown side")
    print(*read_pins()[sys.argv[1]])
