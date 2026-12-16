#!/usr/bin/env python3
"""Generate an ephemeral test fixture. Private key material is never written."""
import datetime as dt
import hashlib, io, json, pathlib, subprocess, sys, tarfile
import pgpy
from pgpy.constants import CompressionAlgorithm, HashAlgorithm, KeyFlags, PubKeyAlgorithm, SymmetricKeyAlgorithm

OUT=pathlib.Path(sys.argv[1]).resolve()
OUT.mkdir(mode=0o700)
OBJECTS=OUT/"objects"
OBJECTS.mkdir()
ROOT="https://10.0.2.4:4444/objects/"
REL="ming-stock-system-ota-qa"
SOURCE="26.4.0.1"
TARGET="26.4.0.2-qa"
KEY=pgpy.PGPKey.new(PubKeyAlgorithm.RSAEncryptOrSign, 2048)
KEY.add_uid(pgpy.PGPUID.new("Ming ephemeral VM QA not for release"), usage={KeyFlags.Sign},
    hashes=[HashAlgorithm.SHA256], ciphers=[SymmetricKeyAlgorithm.AES256],
    compression=[CompressionAlgorithm.Uncompressed])
FPR=str(KEY.fingerprint).replace(" ","")
(OUT/"qa-keyring.gpg").write_bytes(bytes(KEY.pubkey))
def encode(x):
    return (json.dumps(x, sort_keys=True,separators=(",",":"))+"\n").encode()
def put(data):
    digest=hashlib.sha256(data).hexdigest()
    (OBJECTS/digest).write_bytes(data)
    return digest
def signed(data):
    key=put(data)
    sig=put(bytes(KEY.sign(data,hash=HashAlgorithm.SHA256)))
    subprocess.run(["gpgv","--keyring",str(OUT/"qa-keyring.gpg"),str(OBJECTS/sig),str(OBJECTS/key)],
                   check=True,capture_output=True)
    return dict(url=ROOT+key, size=len(data), sha256=key, signature_url=ROOT+sig)
(OUT/"key-policy.json").write_bytes(encode(dict(schema="ming.ota-key-policy.v1",channels=["stable"],
    minimum_bootstrap="1.0.0",allowed_primary_fingerprints=[FPR],allowed_signing_fingerprints=[FPR])))
data=b"Ming OTA QA updated marker\n"
digest=hashlib.sha256(data).hexdigest()
raw=io.BytesIO()
with tarfile.open(fileobj=raw,mode="w") as tar:
    e=tarfile.TarInfo("objects/"+digest)
    e.size=len(data)
    tar.addfile(e,io.BytesIO(data))
payload=signed(subprocess.run(["zstd","-qc"],input=raw.getvalue(),capture_output=True,check=True).stdout)
index=signed(encode(dict(schema="ming.content-index.v1",release_id=REL,
    entries=[dict(path="usr/share/ming-os/ota-qa-marker.txt",type="file",mode=0o644,
                  uid=0,gid=0,config_policy="replace",blob="sha256:"+digest)],
    deletions=[],packages=[])))
now=dt.datetime.now(dt.timezone.utc)
manifest=signed(encode(dict(schema="ming.transaction-manifest.v1",release_id=REL,version=TARGET,
    channel="stable",architecture="amd64",delivery="transactional-slot-v1",
    from_versions=[SOURCE],minimum_bootstrap="1.0.0",
    created_at=(now-dt.timedelta(minutes=5)).isoformat(),
    expires_at=(now+dt.timedelta(hours=4)).isoformat(),
    kernel_release="6.12.96+deb13-amd64",payload=payload,content_index=index,
    space=dict(minimum_free_bytes=1,reserve_bytes=0),
    slot_policy=dict(maximum_uncommitted_boots=1,retain_previous_committed_slots=1),
    preserve_paths=["/home"],health_profile="ming-core-v1")))
(OUT/"discovery.json").write_bytes(encode(dict(schema="ming.update.discovery.v1",
   available=True,current_version=SOURCE,architecture="amd64",capability="transactional-slot-v1",
   delivery="transactional-slot-v1",release_id=REL,version=TARGET,minimum_bootstrap="1.0.0",
   manifest_url=manifest["url"],manifest_signature_url=manifest["signature_url"],manifest_sha256=manifest["sha256"])))
(OUT/"fault-routes.json").write_bytes(encode(dict(payload=payload["url"].split("/")[-1],
    manifest_sig=manifest["signature_url"].split("/")[-1],marker_sha=digest)))
