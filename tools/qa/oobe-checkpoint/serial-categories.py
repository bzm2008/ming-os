import json
from pathlib import Path
import sys

KNOWN = frozenset(("form_accepted", "retry", "bootstrap_failed", "bootstrap_returned_zero",
                   "status_not_ready", "fullname_update_failed", "retry_exhausted"))


def summary(lines):
    ready = False
    events = []
    for raw in lines:
        line = raw.strip()
        if line == "MING_QA_OOBE_CATEGORICAL_MONITOR_READY":
            ready = True
        if not ready or not line.startswith("MING_QA_OOBE_CATEGORICAL_EVENTS "):
            continue
        try:
            payload = json.loads(line.split(" ", 1)[1])
        except ValueError:
            continue
        if (isinstance(payload, list) and len(payload) <= 128
                and all(isinstance(item, str) and item in KNOWN for item in payload)):
            events = payload
    return {"monitor_ready": ready, "events": events}


if __name__ == "__main__":
    source = Path(sys.argv[1])
    if source.is_file():
        with source.open("r", errors="replace") as stream:
            result = summary(stream)
    else:
        result = {"monitor_ready": False, "events": []}
    print("MING_QA_OOBE_SERIAL_CHECKPOINT " + json.dumps(result))
