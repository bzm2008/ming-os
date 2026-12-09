#!/usr/bin/env python3
"""Summarize only known OOBE phases from the QA VM. Never print raw details."""
from collections import Counter
import json
import sys

ALLOWED = frozenset(("form_accepted", "retry", "bootstrap_failed",
                     "bootstrap_returned_zero", "status_not_ready",
                     "fullname_update_failed", "retry_exhausted"))


def classify(lines):
    counts = Counter()
    if isinstance(lines, bytes):
        lines = lines.decode("utf-8", "replace")
    for line in lines.splitlines()[:128]:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        event = item.get("event") if isinstance(item, dict) else None
        if isinstance(event, str) and event in ALLOWED:
            counts[event] += 1
    return dict(sorted(counts.items()))


if __name__ == "__main__":
    sample = sys.stdin.buffer.read(65537)
    assert len(sample) <= 65536, "Unexpectedly large disposable OOBE log"
    print("MING_QA_OOBE_READONLY_CHECKPOINT " + json.dumps(classify(sample), sort_keys=True))
