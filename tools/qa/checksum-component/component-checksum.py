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

APP_PATH = "/usr/share/ming-checksum/app.py"
DESKTOP_ID = "ming-checksum.desktop"
APP_TITLE = "铭 · 文件校验"
TARGET = "1. 待校验文件（可拖入）"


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
               if node is not None and node.name == title and node.getRoleName() == "frame"]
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
    if not (w > 6 and h > 6 and 0 <= x < x+w <= 1280 and 0 <= y < y+h <= 900):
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


def preset_digest(dst, expected):
    def editable():
        candidates = [n for n in peek(dst) if n.getRoleName() == "text"
                      and n.getState().contains(atspi.STATE_EDITABLE)
                      and n.getState().contains(atspi.STATE_SHOWING)]
        if len(candidates) > 1:
            raise RuntimeError("Multiple editable text controls instead of a unique digest")
        return candidates[0] if candidates else None
    entry = eventually("editable digest entry", editable)
    x, y = center(entry)
    exec_text("xdotool", "mousemove", str(x), str(y), "click", "1", "key", "ctrl+a",
              "type", "--clearmodifiers", "--", expected)
    eventually("typed digest", lambda: current_text(entry) == expected)


def manual_lifecycle(registration, dst, xid, small, large, digest):
    # Delivered via the installed desktop entry rather than injected into the app.
    def open_document(path):
        if not registration.launch([Gio.File.new_for_path(str(path))], None):
            raise RuntimeError("Installed desktop open-file action failed")
        eventually("opened file name", lambda: row_text(dst, TARGET, path.name))

    open_document(small)
    preset_digest(dst, digest)
    button(dst, "开始校验")
    eventually("visible manual digest match",
               lambda: visible_text(dst, "校验通过") and visible_text(dst, digest, exact=True))
    button(dst, "复制实际值", click=False)
    screenshot("manual-match", xid)

    preset_digest(dst, "0"*64)
    button(dst, "开始校验")
    eventually("visible manual mismatch with actual digest",
               lambda: visible_text(dst, "校验不通过") and visible_text(dst, "SHA-256 不一致")
               and visible_text(dst, digest, exact=True))
    screenshot("manual-mismatch", xid)

    open_document(large)
    preset_digest(dst, "0"*64)
    button(dst, "开始校验")
    def active():
        c = find_exact(dst, "取消", ("push button", "button"))
        return c if c is not None and c.getState().contains(atspi.STATE_SENSITIVE) and visible_text(dst, "正在读取并校验") else None
    c = eventually("visibly active real hashing (no mocked worker)", active, timeout=2, interval=.01)
    x, y = center(c)
    exec_text("xdotool", "mousemove", str(x), str(y), "click", "1")
    eventually("visible manual cancellation", lambda: visible_text(dst, "校验已取消"))
    assert not visible_text(dst, "校验通过")
    assert not visible_text(dst, "校验不通过")
    assert not find_exact(dst, "复制实际值", ("push button", "button")).getState().contains(atspi.STATE_SENSITIVE)
    screenshot("manual-cancelled", xid)

    open_document(small)
    preset_digest(dst, digest)
    button(dst, "开始校验")
    eventually("restart after real cancel",
               lambda: visible_text(dst, "校验通过") and visible_text(dst, digest, exact=True))
    screenshot("manual-restart", xid)
    print("MING_QA_CHECKSUM_MANUAL_PASS installed_gio=true checks=match,mismatch,cancel,restart", flush=True)


def screenshot(phase, xid):
    target = Path.home() / f"checksum-{phase}.png"
    exec_text("import", "-window", xid, str(target))
    print("MING_QA_CHECKSUM_GUI " + json.dumps({
        "phase": phase, "frame_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "scope": "Debian 13 component X11 installed checksum package, not installed Ming OS desktop",
    }), flush=True)


def main():
    assert os.getuid() == 65534 and os.environ.get("XDG_SESSION_TYPE") == "x11"
    if sys.argv[1:] == ["removed"]:
        if any(app.get_id() == DESKTOP_ID for app in Gio.AppInfo.get_all()):
            raise RuntimeError("Gio desktop registration remains after package removal")
        print("MING_QA_CHECKSUM_GIO_REMOVED", flush=True)
        return
    registration = Gio.DesktopAppInfo.new(DESKTOP_ID)
    assert registration is not None and registration.get_commandline() == "ming-checksum %f"
    root = Path.home() / "synthetic-files"
    root.mkdir(mode=0o700)
    small = root / "铭系统-示例.txt"
    small.write_bytes(b"Ming OS isolated checksum test fixture\n")
    digest = hashlib.sha256(small.read_bytes()).hexdigest()
    match, mismatch = (root / name for name in ("正确-SHA256SUMS.txt", "错误-SHA256SUMS.txt"))
    match.write_text(f"{digest} *{small.name}\n", encoding="utf-8")
    mismatch.write_text(f"{'0'*64} *{small.name}\n", encoding="utf-8")
    large = root / "取消用合成数据.img"
    with large.open("xb") as output:
        output.truncate(1536 * 1024 * 1024)
    inputs = {p.name: p.read_bytes() for p in (small, match, mismatch)}
    xid = None
    dst = None
    try:
        assert registration.launch([], None)
        xid = place_window(APP_TITLE, "0,560,45,660,530", APP_PATH)
        dst = eventually(APP_TITLE, lambda: find_window(APP_TITLE))
        try:
            manual_lifecycle(registration, dst, xid, small, large, digest)
        except (RuntimeError, AssertionError, subprocess.SubprocessError) as exc:
            print(f"MING_QA_CHECKSUM_MANUAL_PARTIAL {type(exc).__name__}: {exc}", flush=True)
            manual_ok = False
        else:
            manual_ok = True
        if {p.name: p.read_bytes() for p in (small, match, mismatch)} != inputs:
            raise RuntimeError("Inputs changed")
        if not manual_ok:
            raise RuntimeError("Manual lifecycle partially verified; see separate phase evidence")
    except RuntimeError:
        if dst is not None:
            try:
                snapshot = [(node.getRoleName(), node.name,
                             node.getState().contains(atspi.STATE_SHOWING),
                             current_text(node) if node.getRoleName() == "text" else "")
                            for node in peek(dst)]
                print("MING_QA_CHECKSUM_A11Y " + json.dumps(
                    {"window": "installed", "nodes": snapshot[:70]}, ensure_ascii=False), flush=True)
            except Exception as error:
                print(f"MING_QA_CHECKSUM_A11Y snapshot unavailable: {type(error).__name__}", flush=True)
        raise
    finally:
        if xid:
            subprocess.run(["wmctrl", "-ic", xid], check=False, timeout=8)


if __name__ == "__main__":
    main()
