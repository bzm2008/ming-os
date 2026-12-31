#!/usr/bin/python3
"""Project only exercised additions onto the existing Debian catalog for image builds."""
import hashlib
import json
from pathlib import Path
import re
import sys

BASE = "840c035ac465630abb3e45ed395cd2292239c8bb"
SHA = re.compile("[a-f0-9]{64}")
HARDWARE_SUPPORT_SHA = "63b5ef0ae657f5b8d7456cb1628f503215b39aca30f0d3c0c22245fc2d431999"


def digest(item):
    return hashlib.sha256(json.dumps(item, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def require(value):
    if not value:
        raise ValueError("release catalog evidence or binding mismatch")


def project(original, review):
    require(original["source"]["id"]=="debian-apt" and review["baseline"]==BASE
            and review["schema"]=="ming.release.software.v1")
    tested = review["channels"]
    keep = []
    deferred = []
    found = set()
    require(isinstance(tested,dict) and tested)
    hardware = [item for item in original["applications"] if item.get("catalog_round") == "27-hardware-support"]
    require(len(hardware) == 1 and digest(hardware[0]) == HARDWARE_SUPPORT_SHA)
    # A separately pinned on-demand driver helper is not a tested desktop
    # application, nor a change to the prior catalog's evidence.
    prior = [item for item in original["applications"] if item.get("catalog_round") not in
             {"27-release", "27-hardware-support"}]
    require(digest(prior)==review["legacy_sha256"])
    for item in original["applications"]:
        if item.get("catalog_round")!="27-release":
            keep.append(item)
            continue
        pkg = item["package_name"]
        require(item["origin"]=="debian-main" and item["architectures"]==["amd64"]
                and item["identity"]=={"type":"apt-repository-signature","required":True}
                and item["version"]=="candidate" and pkg not in found)
        found.add(pkg)
        if pkg not in tested:
            deferred.append(pkg)
            continue
        proof = tested[pkg]
        require(proof["item_sha256"]==digest(item) and proof["source"]==item["source_package"]
                and proof["id"]==item["app_id"] and proof["desktop"]==item["desktop_ids"]
                and SHA.fullmatch(proof["summary_sha256"]) and SHA.fullmatch(proof["deb_sha256"])
                and SHA.fullmatch(proof["zip_sha256"]) and type(proof["run"]) is int and proof["run"]>0
                and type(proof["new_identity"]) is bool and type(proof["priority"]) is bool
                and type(proof["historical_upgrade"]) is bool and proof["version"]
                and proof["version"]!="candidate" and item["enabled"] is True)
        if proof["historical_upgrade"]:
            require(proof["old_version"] and proof["old_version"]!=proof["version"])
        keep.append(item)
    require(set(tested) <= found and deferred==review["held"])
    ids = [row for row in tested.values() if row["new_identity"]]
    require(len({row["source"] for row in ids})==len(ids)==review["new_identities"]
            and sum(row["historical_upgrade"] for row in ids)==review["full_upgrades"]
            and sum(row["priority"] for row in ids)==review["priority_identities"])
    return dict(original,applications=keep)


def main():
    if len(sys.argv)!=1:
        raise SystemExit(2)
    base = Path("/tmp/ming-build")
    require(Path(__file__).resolve()==base/"iso27/reviewed-catalog.py" and
            (base/"iso27/.building").is_file())
    target = Path("/usr/share/ming-os/store/catalog/debian-apt.json")
    source = base/"assets/ming-store-catalog/debian-apt.json"
    require(target.resolve()==target and target.read_bytes()==source.read_bytes())
    evidence = json.loads((base/"iso27/tested-apps.json").read_bytes())
    result = project(json.loads(source.read_bytes()), evidence)
    out = target.with_suffix(".approved")
    with out.open("x",encoding="utf-8") as stream:
        json.dump(result, stream,ensure_ascii=False,indent=2)
        stream.write("\n")
    out.chmod(0o644)
    out.replace(target)
    print("Installed catalog",len(result["applications"]),"reviewed new identities",evidence["new_identities"])


if __name__=="__main__":
    main()
