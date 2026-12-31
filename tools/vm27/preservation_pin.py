"""Keep the immutable baseline media separate from an unsigned release candidate."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

import candidate_identity
from beta_stage_pin import provenance

HERE = Path(__file__).resolve().parent
C04 = ("52245909844 840c035ac465630abb3e45ed395cd2292239c8bb "
       "83c3a882c04bce82d7240f577bceb927eeb97e04679dba4ba6710244879ad3ad 1859053568")
C04_BUILD = "2700-rc3-840c035ac465-20261228T071309Z"
LEGACY = "26.4.5-preview.1"
LEGACY_FILE = "ming-os-26.4.5-preview.1-home-amd64-preview1.iso"
LEGACY_SHA = "b81e2ffc02336b297a2a470df57dfd4f315a985325ee6ebaf645c51ac78c629c"
LEGACY_COMMIT = "f2da76cb7785cb3399fea7404f0da50c59f7a5cd"
REQUEST = HERE / "preservation-request"
SOURCES = ("c04", "preview1")
PATCH_REQUEST = HERE.parent / "qa/preserve2701/request"
PATCH_SOURCES = ("release23", *SOURCES)
R23 = ("52780378400 aea70b2b6331f1e987dbbbea2c61446636e960e2 "
       "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4 1860247552")
R23_BUILD = "2700-release-aea70b2b6331-20261230T152419Z"


def patch_lab():
    return (os.getenv("GITHUB_REF") == candidate_identity.PATCH_REF
            and os.getenv("MING_PRESERVE_2701") == "1")


def selection(path=REQUEST, *, patch=False):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 180:
        raise ValueError("Missing preservation media pin")
    raw = path.read_bytes().decode("ascii")
    if raw.endswith("\n"):
        raw = raw[:-1]
    raw, separator, scope = raw.partition("\n")
    options = PATCH_SOURCES if patch else ("c04", "preview1", "tree", "slots")
    if separator and scope not in options:
        raise ValueError("Unsupported preservation scope")
    if not re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,10}", raw):
        raise ValueError("Expected a single CI run, commit, SHA256 and byte count")
    fields = raw.split()
    if (any(x == y for x, y in zip(C04.split()[:3], fields[:3]))
            or fields[1] == LEGACY_COMMIT or fields[2] == LEGACY_SHA
            or not 1024**3 <= int(fields[3]) <= 4 * 1024**3):
        raise ValueError("Expected a distinct release candidate")
    if patch and any(x == y for x, y in zip(R23.split()[:3], fields[:3])):
        raise ValueError("Candidate23 is a source only")
    return raw, scope or "all"


def request(path=REQUEST):
    return selection(path)[0]


def plan(baseline, scope):
    assert baseline in SOURCES and scope in ("all", "tree", "slots", *SOURCES)
    return (scope in ("all", "slots", baseline), baseline == "c04" and scope in ("all", "tree"))


def identity(receipt, pin, *, patch_target=False):
    run, commit, digest, size = pin.split()
    version = candidate_identity.BETA if pin == C04 else candidate_identity.RELEASE
    if patch_target:
        assert pin not in (C04, R23)
        version = candidate_identity.PATCH
    if pin == R23 and receipt.get("build_id") != R23_BUILD:
        raise ValueError("Unexpected exact23 build")
    if not (candidate_identity.match(receipt, commit) and receipt["version"] == version
            and type(receipt["iso_size"]) is int and receipt["iso_size"] == int(size)
            and receipt["iso_sha256"] == digest and (pin != C04 or receipt["build_id"] == C04_BUILD)):
        raise ValueError("Invalid media identity")
    return dict(receipt, run=run)


def media(folder, pin, *, patch_target=False):
    receipt = folder / "build.json"
    assert folder.resolve() == folder and receipt.is_file() and not receipt.is_symlink()
    info = identity(json.loads(receipt.read_bytes()), pin, patch_target=patch_target)
    provenance(folder, info)
    image, = folder.glob("*.iso")
    assert image.is_file() and image.resolve(strict=True) == image
    assert image.name == "ming-os-" + info["version"] + "-amd64.iso"
    assert image.stat().st_size == info["iso_size"]
    with image.open("rb") as handle:
        assert hashlib.file_digest(handle, "sha256").hexdigest() == info["iso_sha256"]
        handle.seek(0x8001)
        assert handle.read(5) == b"CD001"
    return image, info


def verify_installed(g, info, slot):
    from previous_transition import ENGINE, RC1_ENGINE

    assert slot in ("A", "B")
    assert g.read_file("/etc/ming-ota-slot").decode().strip() == slot
    assert g.read_file("/etc/ming-version").decode().strip() == info["version"]
    receipt = json.loads(g.read_file("/etc/ming-os-build.json"))
    assert receipt["version"] == info["version"] and receipt["source_commit"] == info["source_commit"]
    assert g.checksum("sha256", "/etc/ming-update/ota-release.minisign.pub") == candidate_identity.KEY
    if info["version"] == LEGACY:
        assert slot == "A" and info["source_commit"] == LEGACY_COMMIT and info["iso_sha256"] == LEGACY_SHA
        engine = ENGINE
    else:
        assert candidate_identity.match(receipt, info["source_commit"])
        assert receipt["build_id"] == info["build_id"]
        if slot == "B":
            assert info["version"] == (candidate_identity.PATCH if patch_lab() else candidate_identity.RELEASE)
            return
        if patch_lab() and info["version"] == candidate_identity.RELEASE:
            assert identity(info, R23) == info
            controller = "950dad9223ca06e313c50d1eed4a920b27fba9d71e8c13862615c4e7bb19435e"
        else:
            assert info["version"] == candidate_identity.BETA and info["build_id"] == C04_BUILD
            controller = "34376112fce29005a8ce7b1e7a726d83bb21cf6f251e64f7111ec006cff657e6"
        engine = {**RC1_ENGINE, "ming-ota-ab": controller,
                  "ming-ota-ab-stage": "e763efe312dce0c33326175f0b7282a66bb8d2c5dcc0420d90989aef573f9cef"}
    for name, digest in engine.items():
        assert g.checksum("sha256", "/usr/local/sbin/" + name) == digest


def windows_arguments(vm):
    import storage_media

    root = vm.preservation_media
    assert (root.parent == Path("/tmp") and re.fullmatch(r"ming27-[a-z0-9_]{8}", root.name)
            and root.resolve() == root and root.stat().st_uid == 0 and root.stat().st_mode & 0o777 == 0o700)
    assert storage_media.digests(root, windows_only=patch_lab()) == vm.original_windows
    args = storage_media.devices(root)
    assert args[:4] == ["-drive", f"file={root}/windows.raw,if=none,format=raw,readonly=on,id=windows",
                        "-device", "usb-storage,drive=windows,serial=WinTest,removable=on"]
    return args[:4]


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "patch":
        assert __debug__ and os.environ["GITHUB_REF"] == candidate_identity.PATCH_REF
        target, scope = selection(PATCH_REQUEST, patch=True)
        if sys.argv[2] == "matrix":
            print(json.dumps(PATCH_SOURCES if scope == "all" else [scope]))
        else:
            print({"candidate": target, "c04": C04, "release23": R23}[sys.argv[2]])
    elif len(sys.argv) == 3 and sys.argv[1] == "plan":
        vm, tree = plan(sys.argv[2], selection()[1])
        print("fetch=" + str(vm or tree).lower())
        print("vm=" + str(vm).lower())
        print("tree=" + str(tree).lower())
    else:
        assert sys.argv[1:] in (["candidate"], ["c04"])
        print(C04 if sys.argv[1] == "c04" else request())
