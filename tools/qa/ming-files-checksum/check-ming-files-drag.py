#!/usr/bin/python3
"""Cross-process native X11 drag from actual Ming Files to actual checksum app."""
import hashlib
import json
import os
from pathlib import Path

from component_checksum_driver import (
    APP_PATH, APP_TITLE, DESKTOP_ID, MANIFEST, TARGET, Gio, atspi, button,
    center, current_text, eventually, exec_text, find_exact, find_window,
    gesture, place_window, row_text, visible_text,
)

FILES = "Ming 文件"
FILES_EXEC = "/usr/local/lib/ming-os/ming-files.py"


def route(src, dst, source_name, target_name, source_xid, target_xid):
    source = eventually("visible native source filename",
                        lambda: find_exact(src, source_name, ("label",)))
    target = eventually("visible checksum drop zone", lambda: find_exact(dst, target_name))
    # gesture takes two recognized native accessible elements so it preserves
    # the proven input trajectory and X11 root hit tests in both applications.
    gesture(source, target, source_xid, target_xid, source_name)
    eventually("exact basename transferred", lambda: row_text(dst, target_name, source_name))


def main():
    assert os.getuid() == 65534 and os.environ.get("XDG_SESSION_TYPE") == "x11"
    fs = Gio.DesktopAppInfo.new("ming-files.desktop")
    cs = Gio.DesktopAppInfo.new(DESKTOP_ID)
    assert fs and cs
    root = Path.home() / "isolated-test-files"
    root.mkdir(mode=0o700)
    document = root / "SampleLedger.txt"
    document.write_bytes(b"Ming Files to checksum isolated test fixture\n")
    digest = hashlib.sha256(document.read_bytes()).hexdigest()
    manifest = root / "DigestManifest.txt"
    manifest.write_text(f"{digest} *{document.name}\n", encoding="utf-8")
    originals = {p: p.read_bytes() for p in (document, manifest)}
    src_xid = dst_xid = None
    try:
        assert fs.launch([Gio.File.new_for_path(str(root))], None)
        src_xid = place_window(FILES, "0,30,65,920,575", FILES_EXEC)
        assert cs.launch([], None)
        dst_xid = place_window(APP_TITLE, "0,1050,65,670,580", APP_PATH)
        src = eventually("Ming Files native window", lambda: find_window(FILES))
        dst = eventually("checksum native window", lambda: find_window(APP_TITLE))
        route(src, dst, document.name, TARGET, src_xid, dst_xid)
        route(src, dst, manifest.name, MANIFEST, src_xid, dst_xid)
        button(dst, "开始校验")
        eventually("exact SHA-256 result visible", lambda: visible_text(dst, digest))
        eventually("matching manifest visible", lambda: visible_text(dst, "校验通过"))
        assert all(path.read_bytes() == raw for path, raw in originals.items())
        print("MING_QA_MING_FILES_CHECKSUM " + json.dumps({
            "source": "actual native Ming Files", "target": "actual native checksum",
            "local_file": True, "manifest": True, "file_contents_preserved": True,
            "scope": "isolated Debian 13 GTK4 to GTK3 X11 component",
        }), flush=True)
    finally:
        for key in (src_xid, dst_xid):
            if key:
                exec_text("wmctrl", "-ic", key)


if __name__ == "__main__":
    main()
