"""Dedicated patch-only request. Scope limits retries, never acceptance."""
from pathlib import Path
import json
import re

REQUEST = Path(__file__).with_name("request")
LANES = {"routes": ("uefi", "storage"), "bios": ("bios", "cow"), "uefi": ("uefi", "cow"),
         "files": ("bios", "files")}


def select(raw):
    if not re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9} (0[1-9]|[1-9][0-9])(?: (routes|bios|uefi|files|cow))?\n", raw):
        raise ValueError("expected four pins, retry and optional lane")
    run, commit, digest, size, attempt, *one = raw.split()
    if not 1024**3 <= int(size) <= 4*1024**3:
        raise ValueError("unexpected media length")
    lanes = ("bios", "uefi") if one == ["cow"] else one or LANES
    return dict(image_run=run, commit=commit, digest=digest, size=size, retry=attempt,
                matrix=json.dumps(dict(include=[dict(firmware=LANES[key][0], probe=LANES[key][1])
                                                for key in lanes]),separators=(",",":")))


if __name__ == "__main__":
    if REQUEST.is_symlink() or not REQUEST.is_file() or REQUEST.stat().st_size > 180:
        raise SystemExit(2)
    for key, value in select(REQUEST.read_bytes().decode("ascii")).items():
        print(key+"="+value)
