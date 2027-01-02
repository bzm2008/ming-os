"""Read-only disposable guest observer. The only output is a fixed serial vocabulary."""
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
ORDER = ("received", "verified", "offline", "installing")


def require(ok):
    if not ok:
        raise RuntimeError()


def regular(path, maximum):
    meta = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(meta.st_mode) and meta.st_uid == 0
            and not meta.st_mode & 0o022 and meta.st_nlink == 1 and meta.st_size <= maximum)


def stages(plan):
    if not JOURNAL.exists():
        return ()
    regular(JOURNAL, 1024**2)
    rows = JOURNAL.read_bytes().split(b"\n")[:-1]
    states = []
    for line in rows:
        item = json.loads(line)
        require(item["provider"] == "vendor-official" and item["action"] == "install"
                and item["app_id"] == plan["app"] and re.fullmatch("[a-f0-9]{32}", item["request_id"]))
        states.append(item["state"])
    return tuple(states)


def observe():
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and os.getuid() == os.geteuid() == 0
            and Path(__file__).resolve() == ROOT / "receipt.py"
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and Path("/etc/ming-ota-slot").read_text().strip() == "A" and not Path("/run/live").exists())
    if (dmi / "product_version").read_text().strip() != "new":
        return
    regular(ROOT / "plan.json", 65536)
    plan = json.loads((ROOT / "plan.json").read_bytes())
    from sys import path as search
    search.insert(0, str(ROOT))
    import lark_scope as cases
    import ding_observe as observer
    machine = (dmi / "product_name").read_text().strip()
    if cases.OBSERVE in plan:
        require(machine == cases.OBSERVATION_DMI and observer.helper(plan))
    else:
        require(machine == cases.PRODUCT)
    require(json.loads(Path("/etc/ming-os-build.json").read_bytes())["source_commit"] == plan["commit"])
    filename = plan["url"].rsplit("/", 1)[-1]
    require(re.fullmatch(r"[a-zA-Z0-9_.-]+\.deb", filename))
    limit = time.monotonic() + 520
    while time.monotonic() < limit:
        states = stages(plan)
        require("installing" not in states)
        if states == ("resolving", "downloading", "verifying"):
            path, = CACHE.glob("*/" + filename)
            regular(path, plan["new"]["size"])
            require(path.stat().st_size == plan["new"]["size"] and re.fullmatch("[a-f0-9]{32}", path.parent.name))
            print("MING_LARK:received;", flush=True)
            with path.open("rb") as f:
                require(hashlib.file_digest(f, "sha256").hexdigest() == plan["new"]["sha256"])
            print("MING_LARK:verified;", flush=True)
            break
        time.sleep(.04)
    else:
        raise TimeoutError()
    adapter, = (p for p in Path("/sys/class/net").iterdir() if p.name != "lo")
    offline = False
    while time.monotonic() < limit:
        states = stages(plan)
        down = (adapter / "carrier").read_text().strip() == "0"
        if not offline:
            require("installing" not in states)
            if down:
                print("MING_LARK:offline;", flush=True)
                offline = True
        else:
            require(down)
            if "installing" in states:
                print("MING_LARK:installing;", flush=True)
                return
        time.sleep(.05)
    raise TimeoutError()


if __name__ == "__main__":
    try:
        observe()
    except Exception:
        print("MING_LARK:failed;", flush=True)
        raise SystemExit(1) from None
