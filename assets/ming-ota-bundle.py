#!/usr/bin/env python3
"""Bounded, single-image offline OTA reader. The installed CLI always requires Minisign."""

import argparse
import hashlib
import json
import pathlib
import re
import os
import pwd
import stat
import subprocess
from contextlib import contextmanager, nullcontext
import tarfile
import tempfile


VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}(?:[A-Za-z0-9._-]*)?$")
BUILD_ID_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,3}-rc[0-9]+-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z$")
FORWARD_BUILD_ID_RE = re.compile(
    r"[0-9]+-[A-Za-z0-9][A-Za-z0-9._-]*-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z"
)
FORWARD_VERSION_RE = re.compile(
    r"([0-9]{1,9}(?:\.[0-9]{1,9}){1,3})"
    r"(?:-?(alpha|preview|pre|beta|rc)(?:[.-]?([0-9]{1,9}))?)?"
)
FORWARD_MIN_VERSION = (26, 4, 5, 0, 1, 1)


def _version(value):
    # Preserve numeric-only ordering for bundles wholly on the legacy line.
    match = re.match(r"^([0-9]+(?:\.[0-9]+){0,3})", str(value or ""))
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


def _forward_version(value):
    match = FORWARD_VERSION_RE.fullmatch(str(value or ""))
    if not match:
        return None
    numbers = tuple(int(part) for part in match[1].split("."))
    numbers += (0,) * (4 - len(numbers))
    stage = {None: 9, "alpha": 0, "preview": 1, "pre": 1, "beta": 2, "rc": 3}[match[2]]
    return numbers + (stage, int(match[3] or 0))


def _safe_member(member):
    name = pathlib.PurePosixPath(member.name)
    return (
        not name.is_absolute()
        and ".." not in name.parts
        and member.isfile()
        and not member.issym()
        and not member.islnk()
        and not member.isdev()
    )


def _error(reason, error=None):
    result = {"ok": False, "reason": reason}
    if error:
        result["error"] = str(error)[:500]
    return result


def _metadata(manifest, current_version, member):
    if not isinstance(manifest, dict):
        return _error("invalid_manifest")
    required = ("schema", "version", "build_id", "update_type", "base_version",
                "payload", "payload_size", "payload_sha256")
    if manifest.get("schema") != "ming.update.bundle.v1" or any(key not in manifest for key in required):
        return _error("invalid_manifest")
    if not all(isinstance(manifest[key], str) for key in required if key != "payload_size"):
        return _error("invalid_manifest")
    if "minisign_signature" in manifest or manifest.get("architecture", "amd64") != "amd64":
        return _error("invalid_manifest")
    version = str(manifest.get("version"))
    build_id = str(manifest.get("build_id"))
    payload = str(manifest.get("payload"))
    # Either new-line endpoint requires strict parsing of both versions:
    # legacy sources must not enter the forward line via an offline bundle.
    forward_route = (
        _version(version) >= (26, 4, 5)
        or _version(current_version) >= (26, 4, 5)
    )
    build_pattern = FORWARD_BUILD_ID_RE if forward_route else BUILD_ID_RE
    if not VERSION_RE.fullmatch(version) or not build_pattern.fullmatch(build_id):
        return _error("invalid_manifest")
    version_prefix = re.match(r"^[0-9]+(?:\.[0-9]+){1,3}", version).group(0).replace(".", "")
    if build_id.split("-", 1)[0] != version_prefix:
        return _error("build_version_mismatch")
    if forward_route:
        source_parts = _forward_version(current_version)
        target_parts = _forward_version(version)
        if source_parts is None or target_parts is None:
            return _error("invalid_manifest")
        if source_parts < FORWARD_MIN_VERSION or target_parts <= source_parts:
            return _error("version_not_forward")
    elif current_version and _version(version) <= _version(current_version):
        return _error("version_not_forward")
    if manifest.get("update_type") != "major" or payload.lower().endswith(".iso") is False:
        return _error("unsupported_update_type")
    if pathlib.PurePosixPath(payload).name != payload or payload == "manifest.json":
        return _error("unsafe_archive")
    if str(manifest.get("base_version")) != str(current_version):
        return _error("incompatible_base_version")
    if payload != member.name:
        return _error("missing_payload")
    if type(manifest["payload_size"]) is not int or manifest["payload_size"] != member.size or member.size <= 0:
        return _error("payload_size_mismatch")
    if not re.fullmatch(r"[A-Fa-f0-9]{64}", manifest["payload_sha256"]):
        return _error("payload_sha256_mismatch")
    if not (isinstance(manifest.get("signature"), str) and manifest["signature"]
            and isinstance(manifest.get("trusted_comment"), str)
            and re.fullmatch(r"Ming OS OTA(?:[ :/_-][^\r\n\x00]{0,450})?", manifest["trusted_comment"])):
        return _error("signature_missing")
    return {"ok": True, **{name: manifest[name] for name in (*required[1:], "trusted_comment")}}


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate manifest key")
    return values


def _verify(raw, manifest, key):
    # jq must match the release signer's serialization byte for byte. Only the
    # canonical document and its detached signature ever touch temporary storage.
    lines = manifest["signature"].splitlines()
    if (len(lines) != 4 or lines[2] != "trusted comment: " + manifest["trusted_comment"]
            or not key.is_file() or key.is_symlink()):
        return False
    with tempfile.TemporaryDirectory(prefix="ming-signature-") as directory:
        document = pathlib.Path(directory) / "canonical.json"
        signature = pathlib.Path(directory) / "manifest.minisig"
        signature.write_bytes(manifest["signature"].encode("utf-8"))
        with document.open("wb") as output:
            subprocess.run(["jq", "del(.signature, .minisign_signature)"], input=raw,
                           stdout=output, check=True, timeout=10)
        return subprocess.run(["minisign", "-V", "-q", "-p", str(key), "-m", str(document),
                               "-x", str(signature)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=15).returncode == 0


RESERVE = 256 * 1024 * 1024
MAX_PAYLOAD = 8 * 1024 ** 3


def _capacity(directory, size):
    directory = pathlib.Path(directory)
    while True:
        try:
            info = os.statvfs(directory)
            break
        except (FileNotFoundError, PermissionError):
            if directory == directory.parent:
                raise
            directory = directory.parent
    available = info.f_bavail * info.f_frsize
    return {"staging_available_bytes": available, "staging_required_bytes": size + RESERVE,
            "staging_device": directory.stat().st_dev, "space_ok": available >= size + RESERVE}


@contextmanager
def _caller():
    # Privileged staging must not turn a selected pathname into a root-only
    # file reader. Direct root CLI invocations have no Polkit caller.
    uid = os.environ.get("PKEXEC_UID")
    if os.geteuid() or not uid or int(uid) == 0:
        yield
        return
    account = pwd.getpwuid(int(uid))
    groups, gid = os.getgroups(), os.getegid()
    try:
        os.initgroups(account.pw_name, account.pw_gid)
        os.setegid(account.pw_gid)
        os.seteuid(account.pw_uid)
        yield
    finally:
        os.seteuid(0)
        os.setegid(gid)
        os.setgroups(groups)


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _header(source, offset):
    # No decompressor, sparse/PAX expansion or unbounded archive member list.
    source.seek(offset)
    header = source.read(512)
    member = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
    if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or not _safe_member(member):
        raise ValueError("unsafe_archive")
    if not 0 <= member.size <= MAX_PAYLOAD:
        raise ValueError("unsafe_archive")
    return member, offset + 512, offset + 512 + (member.size + 511) // 512 * 512, header


def _block_size(device):
    if not hasattr(os, "major"):
        return None
    size = pathlib.Path("/sys/dev/block") / f"{os.major(device)}:{os.minor(device)}" / "size"
    return int(size.read_text()) if size.is_file() else None


def _read(source, path, current_version, key, staging, target, expected, inspection):
    before = os.fstat(source.fileno())
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_PAYLOAD + 3 * 1024 ** 2:
        return _error("not_bundle")
    capacity = _block_size(before.st_dev)
    if capacity == 0:
        return _error("media_removed")
    first, first_at, next_at, header1 = _header(source, 0)
    second, second_at, end, header2 = _header(source, next_at)
    if first.name == "manifest.json":
        meta, meta_at, member, offset = first, first_at, second, second_at
    else:
        meta, meta_at, member, offset = second, second_at, first, first_at
    if meta.name != "manifest.json" or meta.size > 1024 * 1024:
        return _error("missing_manifest")
    if member.name == meta.name or not 1024 <= before.st_size - end <= 1024 * 1024:
        return _error("unsafe_archive")
    source.seek(end)
    if any(source.read(before.st_size - end)):
        return _error("unsafe_archive")
    source.seek(meta_at)
    raw = source.read(meta.size)
    manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    result = _metadata(manifest, current_version, member)
    if not result["ok"]:
        return result
    if key is not None and not _verify(raw, manifest, pathlib.Path(key)):
        return _error("signature_invalid")
    if staging:
        result.update(_capacity(staging, member.size))
    if target:
        if not key or not staging or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            return _error("missing_confirmation")
        if not result["space_ok"]:
            return {**result, **_error("insufficient_space")}
    bundle_hash, iso_hash = hashlib.sha256(), hashlib.sha256()
    source.seek(0)
    envelope = ((0, header1), (next_at, header2), (meta_at, raw))
    position = 0
    # Read the envelope, exact payload and padding through the same open
    # descriptor. The destination is a fresh file in root-private staging.
    with (open(target, "r+b", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW))
          if target else nullcontext()) as output:
        if output:
            info = os.fstat(output.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                    or info.st_size or stat.S_IMODE(info.st_mode) != 0o600):
                return _error("unsafe_staging")
        for is_payload, remaining in [(False, offset), (True, member.size),
                                      (False, before.st_size - offset - member.size)]:
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    return _error("media_removed")
                bundle_hash.update(chunk)
                if is_payload:
                    iso_hash.update(chunk)
                    if output:
                        output.write(chunk)
                else:
                    # Bind the exact headers and signed document used above
                    # to the digest the user will confirm, even on mutable media.
                    for at, snapshot in envelope:
                        left = max(position, at)
                        right = min(position + len(chunk), at + len(snapshot))
                        if left < right and chunk[left-position:right-position] != snapshot[left-at:right-at]:
                            return _error("bundle_changed")
                    if position + len(chunk) > end and any(chunk[max(0, end-position):]):
                        return _error("unsafe_archive")
                position += len(chunk)
                remaining -= len(chunk)
        if iso_hash.hexdigest() != manifest["payload_sha256"].lower():
            return _error("payload_sha256_mismatch")
        if expected and bundle_hash.hexdigest() != expected.lower():
            return _error("bundle_changed")
        if output:
            output.flush()
            os.fsync(output.fileno())
            if _capacity(staging, 0)["space_ok"] is False:
                return _error("insufficient_space")
    if capacity is not None and _block_size(before.st_dev) != capacity:
        return _error("media_removed")
    with _caller():
        if (_identity(before) != _identity(os.fstat(source.fileno()))
                or _identity(before) != _identity(path.lstat())):
            return _error("bundle_changed")
    if inspection:
        # Legacy unprivileged inspection copies from this same descriptor,
        # never by resolving a previously validated pathname a second time.
        destination, want_manifest = inspection
        destination = pathlib.Path(destination)
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        final = destination / ("manifest.json" if want_manifest else member.name)
        with tempfile.NamedTemporaryFile(dir=destination) as out:
            if want_manifest:
                out.write(raw)
            else:
                source.seek(offset)
                remaining = member.size
                extracted = hashlib.sha256()
                while remaining:
                    chunk = source.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        return _error("media_removed")
                    out.write(chunk)
                    extracted.update(chunk)
                    remaining -= len(chunk)
                if extracted.digest() != iso_hash.digest():
                    return _error("bundle_changed")
            out.flush()
            os.link(out.name, final)
        result["manifest_path" if want_manifest else "payload_path"] = str(final)
    return {**result, "path": str(path), "bundle_sha256": bundle_hash.hexdigest(),
            "source_device": before.st_dev, "signature_verified": key is not None}


def scan_bundle(path, current_version="", *, key=None, staging=None, target=None, expected="", inspection=None):
    path = pathlib.Path(path)
    try:
        with _caller():
            if path.suffix != ".ming-ota" or path.is_symlink() or not path.is_file():
                return _error("not_bundle")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            return _read(source, path, current_version, key, staging, target, expected, inspection)
    except (OSError, tarfile.TarError, ValueError, TypeError, KeyError, OverflowError,
            subprocess.SubprocessError, RecursionError) as exc:
        return _error("unsafe_archive" if str(exc) == "unsafe_archive" else "scan_failed", exc)


def extract_payload(path, destination, current_version=""):
    return scan_bundle(path, current_version, inspection=(destination, False))


def extract_manifest(path, destination, current_version=""):
    return scan_bundle(path, current_version, inspection=(destination, True))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ming-ota-bundle")
    parser.add_argument("bundle")
    parser.add_argument("--current-version", default="")
    parser.add_argument("--verify-key")
    parser.add_argument("--staging")
    parser.add_argument("--target")
    parser.add_argument("--expected", default="")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--manifest-out")
    mode.add_argument("--extract")
    args = parser.parse_args(argv)
    inspection = None
    if args.manifest_out or args.extract:
        if args.verify_key or args.target:
            parser.error("inspection is separate from verified staging")
        inspection = (args.manifest_out or args.extract, bool(args.manifest_out))
    result = scan_bundle(args.bundle, args.current_version, key=args.verify_key,
                         staging=args.staging, target=args.target, expected=args.expected, inspection=inspection)
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
