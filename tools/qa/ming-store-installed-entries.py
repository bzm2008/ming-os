#!/usr/bin/env python3
"""Verify visible native desktop tile references belong to the installed packages."""

import json
from pathlib import Path, PurePosixPath
import sys


def verify(layout, ownership):
    if not isinstance(layout, dict) or not isinstance(layout.get("items"), list):
        raise ValueError("native desktop layout is absent or invalid")
    visible_sources = {
        row.get("path") for row in layout["items"]
        if isinstance(row, dict) and row.get("type") == "app"
        and isinstance(row.get("path"), str)
    }
    evidence = []
    for package, file_list in ownership.items():
        candidates = {
            entry for entry in file_list.splitlines()
            if (PurePosixPath(entry).parent == PurePosixPath("/usr/share/applications")
                and entry.endswith(".desktop") and ".." not in PurePosixPath(entry).parts)
        }
        matches = sorted(candidates.intersection(visible_sources))
        if not matches:
            raise ValueError(f"no native desktop tile points to a {package} launcher")
        evidence.extend((package, source) for source in matches)
    return evidence


if __name__ == "__main__":
    root = Path(sys.argv[1])
    sources = {}
    for package in ("wechat", "geany"):
        ownership_file = root / f"{package}.list"
        if not ownership_file.is_file():
            ownership_file = root / f"{package}-amd64.list"
        sources[package] = ownership_file.read_text(encoding="utf-8")
    layout = json.loads((root / "desktop-layout.json").read_text(encoding="utf-8"))
    for sample in verify(layout, sources):
        print("INSTALLED_STORE_NATIVE_DESKTOP_ENTRY", *sample)
