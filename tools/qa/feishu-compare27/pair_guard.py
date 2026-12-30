"""Reject a changed package or maintenance tree. Not an approval for installation."""
import hashlib
import json
from pathlib import Path
import sys

STATIC = "056f8c70cb72c033b15391e19cb976af6b5fc5e43c20835df386b1a96c40bc8f"
PARSED = "dfccdfc702c2d53963c4afed0eb0ac6a22ba285c40750496380cff429a97cfd5"
SCRIPTS = {"postinst", "prerm", "postrm"}


def require(ok):
    if not ok:
        raise ValueError("changed static review")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def digest(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def verified(result):
    require(set(result["records"]) == {"old", "new"})
    require(result["static_only"] is True and result["archive_inspection_only"] is True
            and result["release_hold"] is True and result["project_pins_verified"] is True)
    for field in ("vm_admitted", "installed", "executed", "launched", "release_approved",
                  "authorized_for_redistribution", "store_direct_install", "update_verified",
                  "primary_signature_verified", "old_index_independently_trusted"):
        require(result[field] is False)
    require(type(result["new_application_count"]) is int and result["new_application_count"] == 0)
    require(digest(result["records"]) == result["pair_sha256"] == PARSED)
    records = json.loads(json.dumps(result["records"]))
    for label, version in (("old", "7.72.23-0"), ("new", "8.4.23-0")):
        row = records[label]
        require(row["version"] == version and row["architecture"] == "amd64"
                and row["package"] == "bytedance-feishu-stable")
        scripts = row["control"]["scripts"]
        require(set(scripts) == SCRIPTS)
        for key in SCRIPTS:
            context = scripts[key].pop("branch_context")
            require(context["parser"] == "shfmt" and context["static_only"] is True
                    and context["control_flow_proven"] is False and context["operations"])
    require(digest(records) == STATIC)
    return records


def load(path):
    require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1
            and 0 < path.stat().st_size < 2 * 1024 * 1024)
    return verified(json.loads(path.read_bytes(), object_pairs_hook=unique))


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2)
        load(Path(sys.argv[1]))
        print("Both archive identities and the six maintenance syntax observations match.")
    except Exception:
        raise SystemExit("Feishu static evidence did not match") from None
