#!/usr/bin/python3
"""Drive the installed program, never import or patch its implementation."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio
import pyatspi as atspi
from Xlib.display import Display

APP_PATH = "/usr/share/ming-checksum/app.py"
DESKTOP_ID = "ming-checksum.desktop"
APP_TITLE = "铭 · 文件校验"
SRC_TITLE = "Checksum QA synthetic drag source"
TARGET = "1. 待校验文件（可拖入）"
MANIFEST = "2. SHA-256 清单（可拖入）"


def exec_text(*args):
    return subprocess.check_output(args, text=True, timeout=20)


def peek(root):
    pending = [root]
    for _ in range(320):
        if not pending:
            return
        node = pending.pop()
        yield node
        pending.extend(reversed([child for child in node if child is not None]))
    raise AssertionError("accessibility tree larger than expected")


def norm(s):
    return "".join(s.split())


def label(node):
    return norm(node.name or "")


def current_text(node):
    try:
        text = node.queryText()
        return text.getText(0, text.characterCount) if text.characterCount else ""
    except NotImplementedError:
        return ""


def eventually(name, fn, timeout=11, interval=.06):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(interval)
    raise RuntimeError(f"Missing evidence for {name}")


def find_window(title):
    windows = [node for app in atspi.Registry.getDesktop(0) for node in app
               if node is not None and node.name == title and node.getRoleName() in ("frame", "window", "dialog")]
    if len(windows) > 1:
        raise RuntimeError(f"Multiple {title} windows")
    return windows[0] if windows else None


def find_exact(root, name, role=None):
    nodes = [n for n in peek(root) if label(n) == norm(name) and (role is None or n.getRoleName() in role)
             and n.getState().contains(atspi.STATE_SHOWING)]
    if len(nodes) > 1:
        raise RuntimeError(f"Ambiguous AT-SPI control {name}")
    return nodes[0] if nodes else None


def row_text(root, kind, expected):
    n = find_exact(root, kind)
    return n if n is not None and current_text(n) == expected else None


def visible_text(root, expected, exact=False):
    def match(s):
        return norm(s) == norm(expected) if exact else norm(expected) in norm(s)
    return any((match(node.name or "") or match(current_text(node))) and
               node.getState().contains(atspi.STATE_SHOWING) for node in peek(root))


def center(node):
    rect = node.queryComponent().getExtents(atspi.DESKTOP_COORDS)
    x, y, w, h = rect.x, rect.y, rect.width, rect.height
    if not (w > 6 and h > 6 and 0 <= x < x+w <= 1920 and 0 <= y < y+h <= 1080):
        raise RuntimeError("Control is not on the private framebuffer")
    return x+w//2, y+h//2


def button(root, name, click=True):
    node = eventually(name, lambda: find_exact(root, name, ("push button", "button")))
    if not node.getState().contains(atspi.STATE_SENSITIVE):
        raise RuntimeError(f"{name} insensitive")
    if click:
        x, y = center(node)
        exec_text("xdotool", "mousemove", str(x), str(y), "click", "1")
    return node


def pointer_path(display, x, y, expected_xid, max_depth=24):
    # XQueryPointer on each window distinguishes its hit-test child from
    # the parent decoration reported by generic window-manager helpers.
    node = display.screen().root
    path = [node.id]
    while len(path) <= max_depth:
        position = node.query_pointer()
        if not position.same_screen or (position.root_x, position.root_y) != (x, y):
            raise RuntimeError("X11 pointer did not land at the intended control")
        if node.id == expected_xid:
            return path
        node = position.child
        if not node or node.id in path:
            break
        path.append(node.id)
    raise RuntimeError("X11 hit-test did not resolve the intended application")


def assert_pointer_within(x, y, accepted_xid):
    exec_text("xdotool", "mousemove", str(x), str(y))
    display = Display()
    try:
        return pointer_path(display, x, y, int(accepted_xid, 0))
    finally:
        display.close()


def native_rect(xid):
    # xwininfo shows the root-screen position of the real client, not the
    # decoration rectangle. GTK4 accessibility may expose a different origin.
    raw = exec_text("xwininfo", "-id", xid, "-stats")
    import re
    def number(key):
        match = re.search(r"^\s*" + re.escape(key) + r":\s+(-?\d+)\s*$", raw, re.MULTILINE)
        if not match:
            raise RuntimeError("Missing X11 client rectangle")
        return int(match.group(1))
    return (number("Absolute upper-left X"), number("Absolute upper-left Y"),
            number("Width"), number("Height"))


def visible_file_center(xid, basename):
    import csv
    import io

    image = Path.home() / "qa-file-source.png"
    # OCR only the owned, synthetic file-manager window; never export pixels.
    before = native_rect(xid)
    exec_text("import", "-window", xid, str(image))
    output = exec_text("tesseract", str(image), "stdout", "-l", "eng", "--psm", "11", "tsv")
    rows = list(csv.DictReader(io.StringIO(output), delimiter="\t"))
    boxes = [tuple(int(row[k]) for k in ("left", "top", "width", "height"))
             for row in rows if row.get("text", "").casefold() == basename.casefold()]
    if len(boxes) != 1 or native_rect(xid) != before:
        return None
    ax, ay, ww, wh = before
    x, y, w, h = boxes[0]
    if not (w >= 12 and h >= 8 and 0 <= x < x+w <= ww and 32 <= y < y+h <= wh):
        return None
    return (ax+x+w//2, ay+y+h//2)


def gesture(source, target, src_xid, dst_xid, basename):
    assert source.name == basename
    x, y = eventually("unique rendered fixture filename",
                      lambda: visible_file_center(src_xid, basename))
    tx, ty = center(target)
    assert_pointer_within(tx, ty, dst_xid)
    assert_pointer_within(x, y, src_xid)
    print(f"MING_QA_CHECKSUM_GESTURE source={x},{y} target={tx},{ty}", flush=True)
    argv = ["xdotool", "mousemove", str(x), str(y), "mousedown", "1", "sleep", ".15"]
    for step in range(1, 13):
        argv.extend(("mousemove", str(x+(tx-x)*step//12), str(y+(ty-y)*step//12), "sleep", ".035"))
    argv.extend(("sleep", ".24", "mouseup", "1"))
    try:
        exec_text(*argv)
    finally:
        exec_text("xdotool", "mouseup", "1")


def place_window(title, target_rect, expected_cmd):
    def discover():
        matches = [line.split(None, 4) for line in exec_text("wmctrl", "-lp").splitlines()
                   if line.split(None, 4)[-1] == title]
        if len(matches) > 1:
            raise RuntimeError("Duplicate named window")
        return matches[0] if matches else None
    wid, _, pid, _, _ = eventually(title, discover)
    cmdline = Path(f"/proc/{int(pid)}/cmdline").read_bytes().split(b"\0")
    if expected_cmd.encode() not in cmdline or Path(f"/proc/{pid}").stat().st_uid != os.getuid():
        raise RuntimeError("Unexpected window owner")
    exec_text("wmctrl", "-ir", wid, "-e", target_rect)
    return wid

