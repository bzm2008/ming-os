#!/usr/bin/env python3
"""Check installed-disk proof, separately from framebuffer recognition."""

import json
import re
import sys
from pathlib import Path


SAMPLES = (("spark-public", "spark-wechat", "wechat"),
           ("debian-apt", "geany", "geany"))


def verify(status_text, journal_text, samples=SAMPLES):
    installed = {}
    for paragraph in status_text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if line and not line[0].isspace() and ": " in line)
        if fields.get("Status") == "install ok installed":
            installed[fields.get("Package")] = fields.get("Version")
    rows = [json.loads(line) for line in journal_text.splitlines() if line.strip()]
    evidence = []
    for provider, app_id, package in samples:
        matches = [row for row in rows if row.get("action") == "install"
                   and row.get("provider") == provider and row.get("app_id") == app_id]
        if (len(matches) != 1 or matches[0].get("ok") is not True
                or matches[0].get("state") not in ("succeeded", "refresh_warning")):
            raise ValueError("missing single successful Store install for " + provider + "/" + app_id)
        version = installed.get(package) or ""
        if not re.fullmatch(r"[A-Za-z0-9.+:~\-]+", version):
            raise ValueError("package not installed in dpkg database: " + package)
        evidence.append((provider, package, version, matches[0]["state"]))
    return evidence


if __name__ == "__main__":
    status, journal = (Path(name).read_text(encoding="utf-8") for name in sys.argv[1:3])
    if sys.argv[3:] == ["--partial"]:
        # Diagnostics only: preserve one verified package if later GUI steps fail.
        for sample in SAMPLES:
            try:
                for row in verify(status, journal, samples=(sample,)):
                    print("INSTALLED_STORE_SOURCE_AND_DPKG_CONFIRMED", *row)
            except ValueError as exc:
                print("INSTALLED_STORE_SAMPLE_NOT_CONFIRMED", str(exc))
    else:
        if len(sys.argv) != 3:
            raise SystemExit("unexpected proof arguments")
        for row in verify(status, journal):
            print("INSTALLED_STORE_SOURCE_AND_DPKG_CONFIRMED", *row)
