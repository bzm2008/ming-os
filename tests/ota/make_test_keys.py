#!/usr/bin/env python3
"""Generate an isolated TEST minisign keypair for Ming OS OTA manifests.

NEVER reuse production keys.  Output (byte-exact minisign 0.11 file format):
  <out>/<name>.key   minisign secret key (Ed25519, unencrypted / KDFNONE)
  <out>/<name>.pub   minisign public key

Secret key blob layout (jedisct1/minisign SeckeyStruct, 158 bytes):
  sig_alg[2]="Ed"  kdf_alg[2]="\x00\x00" (KDFNONE)  chk_alg[2]="B2"
  kdf_salt[32]  kdf_opslimit_le[8]  kdf_memlimit_le[8]
  keynum_sk{ keynum[8]  sk[64]  chk[32] }
  chk = blake2b(digest_size=32, sig_alg || keynum || sk)
Public key blob (42 bytes): sig_alg[2]="Ed" || keynum[8] || pk[32]
Signature blob (74 bytes):  sig_alg[2]="Ed" || keynum[8] || sig[64]

Requires: pynacl (``python3 -m pip install --user pynacl``).
Verified against real minisign 0.11: ``minisign -S`` accepts the generated
secret key and ``minisign -V`` accepts signatures produced both by real
minisign and by tests/ota/make_manifest.py (see tests/ota/README.md).
"""

import argparse
import hashlib
import os
import sys
from base64 import b64encode

from nacl.signing import SigningKey

SIGALG = b"Ed"
KDFALG = b"Sc"          # scrypt (0.11); we use KDFNONE instead
KDFNONE = b"\x00\x00"
CHKALG = b"B2"          # blake2b
CHK_BYTES = 32          # crypto_generichash_BYTES


def keynum_of(pk: bytes) -> bytes:
    return hashlib.blake2b(pk, digest_size=8).digest()


def compute_chk(keynum: bytes, sk64: bytes) -> bytes:
    """seckey_compute_chk(): blake2b-32 over sig_alg || keynum || sk."""
    h = hashlib.blake2b(digest_size=CHK_BYTES)
    h.update(SIGALG)
    h.update(keynum)
    h.update(sk64)
    return h.digest()


def pack_public_key(keynum: bytes, pk: bytes, comment: str) -> str:
    blob = SIGALG + keynum + pk  # 42 bytes
    return ("untrusted comment: %s\n" % comment
            + b64encode(blob).decode() + "\n")


def pack_secret_key(keynum: bytes, sk64: bytes, comment: str) -> str:
    blob = (
        SIGALG                          # 2   sig_alg
        + KDFNONE                       # 2   kdf_alg (unencrypted)
        + CHKALG                        # 2   chk_alg
        + bytes(32)                     # 32  kdf_salt (unused)
        + (0).to_bytes(8, "little")     # 8   kdf_opslimit_le
        + (0).to_bytes(8, "little")     # 8   kdf_memlimit_le
        + keynum                        # 8   keynum_sk.keynum
        + sk64                          # 64  keynum_sk.sk (seed || pk)
        + compute_chk(keynum, sk64)     # 32  keynum_sk.chk
    )
    assert len(blob) == 158, len(blob)
    return ("untrusted comment: %s\n" % comment
            + b64encode(blob).decode() + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True, help="directory to write keys into")
    ap.add_argument("--name", default="ota_test", help="key file basename")
    ap.add_argument("--comment", default="Ming OS OTA TEST KEY - DO NOT USE IN PROD")
    args = ap.parse_args()

    sk = SigningKey.generate()
    sk64 = bytes(sk) + bytes(sk.verify_key)  # 64 bytes: seed || pk
    pk = bytes(sk.verify_key)
    keynum = keynum_of(pk)  # deterministic from pk, like the public key file

    os.makedirs(args.out_dir, exist_ok=True)
    sk_path = os.path.join(args.out_dir, args.name + ".key")
    pub_path = os.path.join(args.out_dir, args.name + ".pub")

    with open(sk_path, "w") as f:
        f.write(pack_secret_key(
            keynum, sk64, "minisign secret key (%s)" % args.comment))
    os.chmod(sk_path, 0o600)

    with open(pub_path, "w") as f:
        f.write(pack_public_key(
            keynum, pk, "minisign public key %s" % keynum[::-1].hex().upper()))

    print("secret key: %s" % sk_path)
    print("public key: %s" % pub_path)
    print("key id: %s" % keynum[::-1].hex().upper())
    return 0


if __name__ == "__main__":
    sys.exit(main())
