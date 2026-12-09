#!/usr/bin/python3
"""Read only the exact released first-run name-form args; do not run the launcher or Polkit."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

import pyatspi as atspi

TITLE = "设置账户"
USER_SAMPLE = "Ming 用户"


def invoke(*args):
    return subprocess.check_output(args, text=True, timeout=7)


def candidate_arguments(source):
    m = re.search(r'\n    FORM=\$\(dialog (--form .*?) 2>/dev/null\)', source, re.S)
    if m is None:
        raise AssertionError("stock account name form not found")
    args = shlex.split(m[1].replace("\\\n", ""))
    if (len(args) != 6 or args[0:2] != ["--form", "--title=" + TITLE]
            or not args[2].startswith("--text=下一步将由系统安全窗口创建本机管理员密码")
            or args[3:] != ["--field=显示名称:", "--width=440", USER_SAMPLE]):
        raise AssertionError("unexpected account name form arguments")
    return args


def descendants(root):
    pending = [root]
    while pending:
        n = pending.pop()
        yield n
        pending.extend(child for child in n if child is not None)


def eventually(predicate, label, seconds=10):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        result = predicate()
        if result:
            return result
        time.sleep(.08)
    raise RuntimeError(label)


def launch(method, args):
    child = subprocess.Popen(["/usr/bin/yad", "--center", *args], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
    try:
        def find():
            candidates = [n for app in atspi.Registry.getDesktop(0) for n in app
                          if n is not None and n.name == TITLE]
            xids = [line.split() for line in invoke("wmctrl", "-lp").splitlines()
                    if line.endswith(" " + TITLE) and int(line.split()[2]) == child.pid]
            if len(candidates) == 1 and len(xids) == 1:
                return candidates[0], xids[0][0]

        top, xid = eventually(find, "stock Yad window owner and name not observed")
        invoke("wmctrl", "-ia", xid)

        def button():
            for n in descendants(top):
                if n.getRoleName() not in {"button", "push button"}:
                    continue
                if n.name in {"OK", "确定"} and n.getState().contains(atspi.STATE_SHOWING):
                    return n

        accept = eventually(button, "stock OK button not visible")
        if method == "keyboard_exact_focus":
            for _ in range(7):
                if accept.getState().contains(atspi.STATE_FOCUSED):
                    break
                invoke("xdotool", "key", "Tab")
                time.sleep(.14)
            else:
                raise RuntimeError("stock OK button was not keyboard-focused, no submission")
            invoke("xdotool", "key", "--clearmodifiers", "space")
        else:
            box = accept.queryComponent().getExtents(atspi.WINDOW_COORDS)
            x, y = box.x + box.width//2, box.y + box.height//2
            if not (0 < x < 800 and 0 < y < 500 and box.width > 6 and box.height > 6):
                raise RuntimeError("stock OK button geometry invalid")
            invoke("xdotool", "mousemove", "--window", xid, str(x), str(y),
                   "mousedown", "1", "sleep", ".18", "mouseup", "1")
        output, _ = child.communicate(timeout=6)
        assert child.returncode == 0 and output.strip().split("|", 1)[0] == USER_SAMPLE
        print("MING_QA_OOBE_YAD " + json.dumps({
            "method": method, "stock_name_form_rc": child.returncode,
            "stock_initial_value_roundtrip": True, "polkit_called": False,
        }), flush=True)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=4)


if __name__ == "__main__":
    assert os.getuid() == 65534
    method = os.environ["MING_QA_YAD_METHOD"]
    assert method in {"keyboard_exact_focus", "mouse_dwell"}
    args = candidate_arguments(Path("/candidate/modules/03_desktop.sh").read_text())
    launch(method, args)
