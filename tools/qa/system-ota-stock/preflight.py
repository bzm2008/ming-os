#!/usr/bin/env python3
"""Before writing a VM disk, verify the signed test fixture with the stock client."""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

path, fixture = map(Path, sys.argv[1:])
assert hashlib.sha256(path.read_bytes()).hexdigest() == "3bf60a6d337e2b5f8482767adb7d9b83582d5129bef5f649a9ff52340c3d66b3"
spec=importlib.util.spec_from_file_location("stock_client",path)
cli=importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
disc=json.loads((fixture/"discovery.json").read_text())
cli.validate_discovery(disc,"amd64","26.4.0.1")
get=lambda url:fixture/"objects"/url.rsplit("/",1)[-1]
manifest=get(disc["manifest_url"])
m=json.loads(manifest.read_text())
p=cli.verify_module.verify_release(manifest_path=manifest,manifest_signature=get(disc["manifest_signature_url"]),
    index_path=get(m["content_index"]["url"]),index_signature=get(m["content_index"]["signature_url"]),
    payload_path=get(m["payload"]["url"]),payload_signature=get(m["payload"]["signature_url"]),
    keyring=fixture/"qa-keyring.gpg",key_policy=fixture/"key-policy.json",current_version="26.4.0.1",
    architecture="amd64",kernel_release="6.12.96+deb13-amd64",bootstrap_version="1.0.0")
assert p["version"] == "26.4.0.2-qa"
print("MING_OTA_QA_PREFLIGHT signed_discovery_manifest_index_payload=verified target=26.4.0.2-qa",flush=True)
