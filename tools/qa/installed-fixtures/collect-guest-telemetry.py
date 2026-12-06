#!/usr/bin/env python3
"""Memory, swap, PSI and OOM evidence for a bounded disposable QA session."""
import argparse
import json
import os
import re
import time
from pathlib import Path


MEM_FIELDS = {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree", "Shmem"}
VM_FIELDS = {"oom_kill", "pswpin", "pswpout", "pgmajfault", "pgfault"}
PSI_KEYS = {"avg10", "avg60", "avg300", "total"}


def words(path):
    try:
        return path.read_text(encoding="ascii", errors="replace").splitlines()
    except (OSError, PermissionError):
        return []


def counters(path, wanted):
    seen = {}
    for line in words(path):
        fields = line.replace(":", "", 1).split()
        if len(fields) >= 2 and fields[0] in wanted and fields[1].isdigit():
            seen[fields[0]] = int(fields[1])
    return seen


def sample(proc):
    pressure = {}
    for line in words(proc / "pressure/memory"):
        tag, *fields = line.split()
        if tag in ("some", "full"):
            values = {}
            for field in fields:
                key, _, value = field.partition("=")
                if key in PSI_KEYS:
                    values[key] = float(value) if key != "total" else int(value)
            pressure[tag] = values
    uptime = words(proc / "uptime")
    swaps = []
    for line in words(proc / "swaps")[1:]:
        fields = line.split()
        if len(fields) == 5:
            device, kind, size, used, priority = fields
            swaps.append({"kind": "zram" if "/zram" in device else kind,
                          "size_kib": int(size), "used_kib": int(used),
                          "priority": int(priority)})
    return {"guest_uptime_s": float(uptime[0].split()[0]) if uptime else None,
            "mem_kib": counters(proc / "meminfo", MEM_FIELDS),
            "vmstat": counters(proc / "vmstat", VM_FIELDS),
            "memory_pressure": pressure, "swap_devices": swaps}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fixture-proc", type=Path, help="Non-acceptance input for test fixtures")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", args.scenario):
        parser.error("invalid scenario label")
    if not (0 <= args.seconds <= 3600 and 0.25 <= args.interval <= 60):
        parser.error("invalid recording duration or interval")
    proc = args.fixture_proc or Path("/proc")
    start = time.monotonic()
    interval = args.interval
    previous = None
    mode = "fixture" if args.fixture_proc else "observed"
    with args.out.open("x", encoding="utf-8") as f:
        while True:
            now = time.monotonic()
            record = sample(proc)
            total = record["mem_kib"].get("MemTotal")
            if total is None or not 3 * 1024 * 1024 <= total <= 4096 * 1024:
                raise SystemExit("Guest MemTotal is outside the expected range for 4096 MiB")
            f.write(json.dumps({"scenario": args.scenario, "mode": mode,
                                "elapsed_s": round(now - start, 3),
                                "utc_epoch": time.time(), **record}) + "\n")
            f.flush()
            if previous is None or now - previous >= 30:
                os.fsync(f.fileno())
                previous = now
            remaining = args.seconds - (now - start)
            if remaining <= 0:
                os.fsync(f.fileno())
                break
            time.sleep(min(interval, remaining))


if __name__ == "__main__":
    main()
