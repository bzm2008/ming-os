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


def gesture(src, dst, number, kind, src_xid, dst_xid):
    source = eventually("identified drag fixture", lambda: find_exact(src, f"QA fixture {number}"))
    target = eventually("identified drop target", lambda: find_exact(dst, kind))
    x, y = center(source)
    tx, ty = center(target)
    assert_pointer_within(tx, ty, dst_xid)
    assert_pointer_within(x, y, src_xid)
    print(f"MING_QA_CHECKSUM_GESTURE sample={number} source={x},{y} target={tx},{ty}", flush=True)
    argv = ["xdotool", "mousemove", str(x), str(y), "mousedown", "1", "sleep", ".15"]
    for step in range(1, 13):
        argv.extend(("mousemove", str(x+(tx-x)*step//12), str(y+(ty-y)*step//12), "sleep", ".035"))
    argv.extend(("sleep", ".24", "mouseup", "1"))
    try:
        exec_text(*argv)
    finally:
        exec_text("xdotool", "mouseup", "1")

def drag(src, dst, number, kind, expected, src_xid, dst_xid):
    gesture(src, dst, number, kind, src_xid, dst_xid)
    eventually("drop updated the expected entry", lambda: row_text(dst, kind, expected))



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


def screenshot(phase, xid):
    target = Path.home() / f"checksum-{phase}.png"
    exec_text("import", "-window", xid, str(target))
    print("MING_QA_CHECKSUM_GUI " + json.dumps({
        "phase": phase, "frame_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "scope": "Debian 13 component X11 synthetic drag, not installed Ming OS desktop",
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
        output.truncate(896 * 1024 * 1024)
    inputs = {p.name: p.read_bytes() for p in (small, match, mismatch)}
    src_path = "/qa/drag-fixture.py"
    src_proc = subprocess.Popen(["/usr/bin/python3", "-B", src_path, *map(str, (small, match, mismatch, large))])
    ref = None
    xid = None
    src = dst = None
    try:
        src_xid = place_window(SRC_TITLE, "0,10,45,360,300", src_path)
        src = eventually(SRC_TITLE, lambda: find_window(SRC_TITLE))
        ref_title, ref_path = "Checksum QA independent URI receiver", "/qa/drop-reference.py"
        ref = subprocess.Popen(["/usr/bin/python3", "-B", ref_path, str(small)])
        ref_xid = place_window(ref_title, "0,560,45,660,530", ref_path)
        control = eventually(ref_title, lambda: find_window(ref_title))
        gesture(src, control, 1, "QA reference URI target", src_xid, ref_xid)
        eventually("independent GTK receiver reports the exact URI",
                   lambda: visible_text(control, "QA reference received exact URI", exact=True))
        screenshot("independent-receiver", ref_xid)
        exec_text("wmctrl", "-ic", ref_xid)
        ref.wait(timeout=5)
        ref = None
        assert registration.launch([], None)
        xid = place_window(APP_TITLE, "0,560,45,660,530", APP_PATH)
        dst = eventually(APP_TITLE, lambda: find_window(APP_TITLE))
        drag(src, dst, 1, TARGET, small.name, src_xid, xid)
        drag(src, dst, 2, MANIFEST, match.name, src_xid, xid)
        button(dst, "开始校验")
        eventually("match and independent file digest",
                   lambda: visible_text(dst, "校验通过") and visible_text(dst, digest, exact=True))
        button(dst, "复制实际值", click=False)
        screenshot("match", xid)

        drag(src, dst, 3, MANIFEST, mismatch.name, src_xid, xid)
        button(dst, "开始校验")
        eventually("mismatch with actual digest",
                   lambda: visible_text(dst, "校验不通过") and visible_text(dst, "SHA-256 不一致") and
                   visible_text(dst, digest, exact=True))
        screenshot("mismatch", xid)

        drag(src, dst, 4, TARGET, large.name, src_xid, xid)
        # Click in the accessible input to replace the manifest. Do not use a
        # synchronous driver import, mocked worker, or instrumentation hook.
        entry = eventually("pasted digest entry", lambda: next(
            (n for n in peek(dst) if n.getRoleName() == "text" and
             n.getState().contains(atspi.STATE_EDITABLE) and n.getState().contains(atspi.STATE_SHOWING)), None))
        x, y = center(entry)
        exec_text("xdotool", "mousemove", str(x), str(y), "click", "1", "key", "ctrl+a", "type", "0"*64)
        eventually("pasted digest", lambda: current_text(entry) == "0"*64)
        button(dst, "开始校验")
        def can_cancel():
            n = find_exact(dst, "取消", ("push button", "button"))
            return n if n is not None and n.getState().contains(atspi.STATE_SENSITIVE) else None
        eventually("active progress and cancellable control",
                   lambda: can_cancel() and visible_text(dst, "正在读取并校验"), timeout=2, interval=.01)
        button(dst, "取消")
        eventually("complete cancellation", lambda: visible_text(dst, "校验已取消"))
        if visible_text(dst, "校验不通过") or visible_text(dst, "校验通过"):
            raise RuntimeError("Cancellation incorrectly reported a verification result")
        screenshot("cancelled", xid)
        drag(src, dst, 1, TARGET, small.name, src_xid, xid)
        drag(src, dst, 2, MANIFEST, match.name, src_xid, xid)
        button(dst, "开始校验")
        eventually("restart", lambda: visible_text(dst, "校验通过") and visible_text(dst, digest, exact=True))
        if {p.name: p.read_bytes() for p in (small, match, mismatch)} != inputs:
            raise RuntimeError("Inputs changed")
        print("MING_QA_CHECKSUM_APP_PASS actual_pkg_app=true synthetic_drag=true checks=match,mismatch,cancel,restart", flush=True)
    except RuntimeError:
        for kind, tree in (("fixture", src), ("installed", dst)):
            if tree is not None:
                try:
                    snapshot = [(node.getRoleName(), node.name,
                                 node.getState().contains(atspi.STATE_SHOWING),
                                 current_text(node) if node.getRoleName() == "text" else "")
                                for node in peek(tree)]
                    print("MING_QA_CHECKSUM_A11Y " + json.dumps(
                        {"window": kind, "nodes": snapshot[:70]}, ensure_ascii=False), flush=True)
                except Exception as error:
                    print(f"MING_QA_CHECKSUM_A11Y {kind} snapshot unavailable: {type(error).__name__}", flush=True)
        raise
    finally:
        if xid:
            subprocess.run(["wmctrl", "-ic", xid], check=False, timeout=8)
        for process in (src_proc, ref):
            if process is None or process.poll() is not None:
                continue
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    main()
