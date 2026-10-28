#!/usr/bin/env python3
"""Generate a signed Ming OS OTA update manifest.

The manifest shape is dictated by modules/06_ota_update.sh:

- ``validate_ota_manifest_schema``  requires ``has_update`` / ``version`` /
  ``checksum`` / ``download_url`` (https) / ``size`` etc.
- ``validate_ota_discovery_schema`` additionally requires
  ``schema == "ming.update.discovery.v1"`` plus ``available``, ``delivery``
  and ``capability``.
- ``verify_signed_ota_manifest`` requires a Minisign ``signature`` and a
  ``trusted_comment`` matching ``^Ming[[:space:]]OS[[:space:]]OTA([[:space:]:/_-].*)?$``.
  The signature covers the manifest JSON with the ``signature`` field removed
  (``jq 'del(.signature, .minisign_signature)'``), so we sign exactly that
  payload, canonicalised with real ``jq -S`` when available (byte-identical to
  the client's canonical.json).

Minisign format implemented here (jedisct1/minisign 0.11 compatible,
verified with the real ``minisign`` binary):

  signature blob = SIGALG("Ed") || keynum(8) || sig(64)      = 74 bytes
  keynum         = blake2b(pk, digest_size=8)
  file output    = "untrusted comment: ..."
                   + b64(signature blob)
                   + "trusted comment: <trusted_comment>"
                   + b64(global_sig)
  global_sig     = Ed25519 detached signature over
                   (sig || trusted_comment)      -- no trailing newline
  The signed message is the exact file bytes of the canonical manifest.

Requires: python3 with pynacl (``python3 -m pip install --user pynacl``)
and jq (optional but recommended, falls back to an equivalent canonicaliser).
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from base64 import b64decode, b64encode
from datetime import datetime, timezone

try:
    from nacl.signing import SigningKey
except ImportError:  # pragma: no cover
    sys.stderr.write(
        "error: pynacl is required (python3 -m pip install --user pynacl)\n"
    )
    sys.exit(2)

SIGALG = b"Ed"


def keynum_of(pk: bytes) -> bytes:
    return hashlib.blake2b(pk, digest_size=8).digest()


def load_secret_key(path: str) -> bytes:
    """Parse a minisign secret key file (unencrypted / KDFNONE only)."""
    with open(path, "r") as f:
        lines = [ln for ln in f.read().splitlines() if ln.strip()]
    if not lines[0].startswith("untrusted comment:"):
        raise ValueError("not a minisign secret key file")
    blob = b64decode(lines[1])
    # SeckeyStruct: sig[2] kdf[2] chkalg[2] salt[32] ops[8] mem[8] keynum[8]
    #               sk[64] chk[32]  = 158 bytes
    if len(blob) != 158:
        raise ValueError("bad secret key blob length: %d" % len(blob))
    if blob[0:2] != SIGALG:
        raise ValueError("unsupported signature algorithm: %r" % blob[0:2])
    if blob[2:4] != b"\x00\x00":
        raise ValueError(
            "password-protected keys are not supported by this tool; "
            "regenerate the test key with make_test_keys.py (unencrypted)"
        )
    sk64 = blob[62:126]
    if len(sk64) != 64:
        raise ValueError("bad secret key length")
    return sk64


def sign_data(sk64: bytes, keynum: bytes, data: bytes, trusted_comment: str,
              untrusted_comment: str = "signature from Ming OS OTA test key") -> str:
    """Produce a real-minisign-compatible signature file for ``data``."""
    keypair = SigningKey(sk64[:32])
    sig = keypair.sign(data).signature
    # global signature covers (sig || trusted comment) WITHOUT trailing newline
    gsig = keypair.sign(sig + trusted_comment.encode()).signature
    blob = SIGALG + keynum + sig  # 74 bytes
    return (
        "untrusted comment: %s\n" % untrusted_comment
        + b64encode(blob).decode() + "\n"
        + "trusted comment: " + trusted_comment + "\n"
        + b64encode(gsig).decode() + "\n"
    )


def _canonical_payload(manifest: dict) -> str:
    """Fallback canonicalisation matching ``jq -S 'del(.signature, ...)'``."""
    clean = {k: v for k, v in manifest.items()
             if k not in ("signature", "minisign_signature")}
    return json.dumps(clean, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False) + "\n"


def _canonical_via_jq(manifest: dict) -> str:
    """Canonicalise with real jq when available (matches client byte-for-byte)."""
    try:
        out = subprocess.run(
            ["jq", "-S", "del(.signature, .minisign_signature)"],
            input=json.dumps(manifest),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, check=True,
        )
        return out.stdout
    except (OSError, subprocess.CalledProcessError):
        return _canonical_payload(manifest)


def build_manifest(args) -> dict:
    now = int(time.time())
    return {
        "schema": "ming.update.discovery.v1",
        "available": True,
        "ready": True,
        "update_type": args.update_type,
        "delivery": args.delivery,
        "capability": args.capability,
        "has_update": True,
        "version": args.version,
        "build_id": args.build_id,
        "download_url": args.url,
        "url": args.url,
        "filename": args.filename,
        "sha256": args.sha256.lower(),
        "checksum": args.sha256.lower(),
        "size": args.size,
        "published_at": datetime.fromtimestamp(now, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "expires_at": datetime.fromtimestamp(now + 86400, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Generate and Minisign-sign a Ming OS OTA manifest (test only)"
    )
    ap.add_argument("--version", required=True,
                    help="new version, e.g. 26.4.1")
    ap.add_argument("--url", required=True,
                    help="https download URL for the update payload")
    ap.add_argument("--sha256", required=True,
                    help="sha256 hex digest of the payload")
    ap.add_argument("--size", required=True, type=int,
                    help="payload size in bytes")
    ap.add_argument("--out", required=True, help="output manifest JSON path")
    ap.add_argument("--key", required=True, help="minisign secret key path")
    ap.add_argument("--password", default="",
                    help="unused; test keys are unencrypted (kept for CLI parity)")
    ap.add_argument("--update-type", default="major",
                    choices=["patch", "minor", "major"])
    ap.add_argument("--delivery", default="full-iso")
    ap.add_argument("--capability", default="ota-2641")
    ap.add_argument("--build-id", default="2641-rc1-0000000-20250101T000000Z",
                    help="build id, required for the 26.4.1 target")
    ap.add_argument("--filename", default=None,
                    help="payload filename (defaults to ming-os-<version>.iso)")
    ap.add_argument("--trusted-comment", default="Ming OS OTA test manifest")
    args = ap.parse_args()

    if not args.url.startswith("https://"):
        ap.error("--url must start with https://")
    if len(args.sha256) != 64 or any(
        c not in "0123456789abcdefABCDEF" for c in args.sha256
    ):
        ap.error("--sha256 must be a 64-char hex digest")

    if args.filename is None:
        args.filename = "ming-os-%s.iso" % args.version

    manifest = build_manifest(args)

    trusted_comment = args.trusted_comment
    if trusted_comment and not trusted_comment.startswith("Ming OS OTA"):
        trusted_comment = "Ming OS OTA " + trusted_comment
    manifest["trusted_comment"] = trusted_comment

    # Sign exactly the payload the client verifies: manifest minus .signature.
    payload = _canonical_via_jq(manifest)
    sk64 = load_secret_key(args.key)
    # keynum is stored in the secret key blob at offset 54..62
    with open(args.key, "r") as kf:
        sk_blob = b64decode(kf.read().splitlines()[1])
    keynum = sk_blob[54:62]
    signature_block = sign_data(sk64, keynum, payload.encode(), trusted_comment)
    manifest["signature"] = signature_block

    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(manifest, f, indent=2, sort_keys=True,
                  ensure_ascii=False)
        f.write("\n")
    print("wrote %s (signed with %s)" % (args.out, args.key))
    return 0


if __name__ == "__main__":
    sys.exit(main())
