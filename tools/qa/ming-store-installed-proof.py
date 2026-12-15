#!/usr/bin/env python3
"""Check installed-disk proof, separately from framebuffer recognition."""

import json
import re
import sys
from pathlib import Path


SAMPLES = (("spark-public", "spark-wechat", "wechat"),
           ("debian-apt", "geany", "geany"))


def read_installed(status_text):
    installed = {}
    for paragraph in status_text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if line and not line[0].isspace() and ": " in line)
        if fields.get("Status") == "install ok installed":
            installed[fields.get("Package")] = fields.get("Version")
    return installed


def verify(status_text, journal_text, samples=SAMPLES):
    installed = read_installed(status_text)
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


def verify_root(status_text, journal_text, samples=SAMPLES, require_download=False):
    """Verify the independent guest disk and the privileged transaction log."""
    installed = read_installed(status_text)
    events = [json.loads(line) for line in journal_text.splitlines() if line.strip()]
    evidence = []
    for provider, app_id, package in samples:
        matching = [row for row in events if row.get("uid") == 1000
                    and row.get("action") == "install" and row.get("provider") == provider
                    and row.get("app_id") == app_id]
        requests = {row.get("request_id") for row in matching}
        if (len(requests) != 1
                or not re.fullmatch(r"[0-9a-f]{32}", str(next(iter(requests))))
                or any(row.get("schema") != "ming.store.transaction.event.v1"
                       for row in matching)):
            raise ValueError("missing unique privileged Store request for " + provider + "/" + app_id)
        expected = ["resolving"]
        if provider == "spark-public":
            expected += ["downloading", "verifying"]
        expected += ["awaiting_authorization", "installing", "readback", "refreshing"]
        states = [row.get("state") for row in matching]
        if states[:-1] != expected or states[-1] not in ("succeeded", "refresh_warning"):
            raise ValueError("incomplete privileged Store request for " + provider + "/" + app_id)
        version = installed.get(package) or ""
        if not re.fullmatch(r"[A-Za-z0-9.+:~\-]+", version):
            raise ValueError("package not installed in dpkg database: " + package)
        if require_download and provider == "debian-apt" and not any(
                row.get("state") == "readback" and
                row.get("detail") == f"apt-fetched:{package}={version}"
                for row in matching):
            raise ValueError("no direct APT download recorded for " + package)
        evidence.append((provider, package, version, states[-1]))
    return evidence


if __name__ == "__main__":
    status, journal = (Path(name).read_text(encoding="utf-8") for name in sys.argv[1:3])
    options = sys.argv[3:]
    if any(opt not in {"--partial", "--root-journal", "--require-download"} for opt in options):
        raise SystemExit("unexpected proof arguments")
    check = verify_root if "--root-journal" in options else verify
    if "--require-download" in options:
        if "--root-journal" not in options:
            raise SystemExit("--require-download requires --root-journal")
        from functools import partial
        check = partial(verify_root, require_download=True)
    if "--partial" in options:
        # Diagnostics only: preserve one verified package if later GUI steps fail.
        for sample in SAMPLES:
            try:
                for row in check(status, journal, samples=(sample,)):
                    print("INSTALLED_STORE_SOURCE_AND_DPKG_CONFIRMED", *row)
            except ValueError as exc:
                print("INSTALLED_STORE_SAMPLE_NOT_CONFIRMED", str(exc))
    else:
        for row in check(status, journal):
            print("INSTALLED_STORE_SOURCE_AND_DPKG_CONFIRMED", *row)
