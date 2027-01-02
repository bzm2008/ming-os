"""Passive guest-side reader for the actual Store artifact. No writes or callbacks to Store."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

ROOT = Path("/usr/local/lib/ming-qa-domestic")
JOURNAL = Path("/var/log/ming-store-transactions.jsonl")
CACHE = Path("/var/cache/ming-os/store")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from meeting_scope import APP, BUILD, PRODUCT, URL, require, validated


def regular(path, limit):
    meta = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(meta.st_mode) and meta.st_uid == meta.st_gid == 0
            and not meta.st_mode & 0o022 and meta.st_nlink == 1 and 0 < meta.st_size <= limit)
    return meta


def states():
    if not JOURNAL.exists():
        return (), None
    regular(JOURNAL, 1024**2)
    entries = [json.loads(line) for line in JOURNAL.read_bytes().split(b"\n")[:-1]]
    key = None
    for row in entries:
        require(row["provider"] == "vendor-official" and row["action"] == "update" and row["app_id"] == APP
                and re.fullmatch("[0-9a-f]{32}", row["request_id"]) and key in (None, row["request_id"]))
        key = row["request_id"]
    return tuple(e["state"] for e in entries), key


def observe():
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and os.getuid() == os.geteuid() == 0
            and Path(__file__).resolve() == ROOT / "meeting_receipt.py"
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == PRODUCT
            and Path("/etc/ming-ota-slot").read_text().strip() == "A" and not Path("/run/live").exists())
    if (dmi / "product_version").read_text().strip() != "new":
        return
    regular(ROOT / "plan.json", 65536)
    plan = validated(ROOT / "plan.json")
    rec = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(rec["source_commit"] == plan["commit"] and rec["build_id"] == BUILD)
    end = time.monotonic() + 520
    while time.monotonic() < end:
        sequence, key = states()
        require("installing" not in sequence)
        if sequence == ("resolving", "downloading", "verifying"):
            break
        time.sleep(.025)
    else:
        raise TimeoutError()
    path = CACHE / key / URL.rsplit("/", 1)[-1]
    before = regular(path, plan["new"]["size"])
    require(before.st_size == plan["new"]["size"])
    print("MING_MEETING:received;", flush=True)
    adapter, = [p for p in Path("/sys/class/net").iterdir() if p.name != "lo"]
    carrier = adapter / "carrier"
    with path.open("rb") as f:
        require(os.path.samestat(before, os.fstat(f.fileno())))
        while time.monotonic() < end:
            down = carrier.read_text().strip() == "0"
            sequence, current = states()
            require(current == key and "installing" not in sequence)
            if down:
                print("MING_MEETING:offline;", flush=True)
                break
            time.sleep(.015)
        else:
            raise TimeoutError()
        require(hashlib.file_digest(f, "sha256").hexdigest() == plan["new"]["sha256"]
                and os.fstat(f.fileno()).st_mtime_ns == before.st_mtime_ns)
        print("MING_MEETING:verified;", flush=True)
    while time.monotonic() < end:
        sequence, current = states()
        require(current == key and carrier.read_text().strip() == "0")
        if "installing" in sequence:
            print("MING_MEETING:installing;", flush=True)
            return
        time.sleep(.05)
    raise TimeoutError()


if __name__ == "__main__":
    try:
        observe()
    except Exception:
        print("MING_MEETING:failed;", flush=True)
        raise SystemExit(1) from None
