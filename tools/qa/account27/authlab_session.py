"""Run as the sole synthetic standard UID in the authlab tmpfs only."""
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time


HOME = Path("/home/minglabnp27")
BASE = Path("/usr/libexec/ming-authlab")


def require(ok):
    if not ok:
        raise RuntimeError("assertion failed")


def run(args, data=b""):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=10, check=True).stdout.strip()


def state(expected):
    require(run(["/usr/libexec/ming-login-state"]) == expected)


def welcome():
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk
    sys.path.insert(0, "/usr/lib/ming-os")
    import ming_oobe
    config = HOME/".config/ming/settings.json"
    require(not config.exists())
    outcome = []

    def widgets(widget):
        yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from widgets(child)
            child = child.get_next_sibling()

    def act():
        try:
            windows = [w for w in Gtk.Window.list_toplevels() if w.get_mapped()]
            if not windows:
                return True
            window, = windows
            visible = [w for w in widgets(window) if w.get_mapped()]
            labels = [w.get_text() for w in visible if isinstance(w, Gtk.Label)]
            buttons = {w.get_label(): w for w in visible if isinstance(w, Gtk.Button) and w.is_sensitive()}
            if not outcome:
                require("建议设置本机密码。当前只能遮屏，任何人都能唤醒并查看文件。" in labels
                        and "设置本机密码" in buttons)
                buttons["暂不设置，继续"].emit("clicked")
                outcome.append("declined")
                return True
            require(window.step == "language" and "暂不设置，继续" not in buttons)
            buttons["稍后设置"].emit("clicked")
            outcome.append("skipped")
        except Exception:
            os._exit(1)
        return False

    GLib.timeout_add(950, act)
    require(ming_oobe.run_gui() == 0 and outcome == ["declined", "skipped"])
    require(json.loads(config.read_bytes())["oobe"]["completed"] is True)
    state(b"empty")


def inspect(kind):
    # Inspect two small pre-input indicator bands and the red rejection
    # glyphs only. No frame, key, text or error payload leaves this process.
    from Xlib import X, display
    from PIL import Image
    conn = display.Display()
    try:
        root = conn.screen().root
        require(root.get_geometry().width == 1280 and root.get_geometry().height == 800)
        def count(x, y, w, h, red=False):
            raw = root.get_image(x, y, w, h, X.ZPixmap, 0xffffffff)
            im = Image.frombytes("RGB", (w, h), raw.data, "raw", "BGRX")
            if red:
                return sum(r > g+65 and r > b+70 for r, g, b in im.getdata())
            return sum(min(rgb) > 200 for rgb in im.getdata())
        if kind == "rejected":
            return count(526, 673, 228, 32, True) > 55
        top = count(505, 696, 270, 26)
        bottom = count(505, 729, 270, 26)
        return bottom > 130 and (top > 240 if kind == "shade" else 6 < top < 135)
    finally:
        conn.close()


def wait_for(proc, kind):
    until = time.monotonic()+8
    while time.monotonic() < until:
        require(proc.poll() is None)
        if inspect(kind):
            return
        time.sleep(.15)
    raise TimeoutError()


def check_lock(case, secret):
    shade = case == "shade"
    proc = subprocess.Popen(["/usr/bin/ming-lock"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    def key(name):
        run(["/usr/bin/xdotool", "key", "--clearmodifiers", name])
    def submit(value):
        run(["/usr/bin/xdotool", "type", "--delay", "10", "--file", "-"], value)
        key("Return")
    try:
        wait_for(proc, "shade" if shade else "prompt")
        if shade:
            key("Return")
            time.sleep(.45)
            require(proc.poll() is None and inspect("shade"))
            key("space")
            require(proc.wait(timeout=6) == 0 and b"privacy shade dismissed" in proc.stderr.read())
            return
        key("space")
        key("Escape")
        time.sleep(.25)
        require(proc.poll() is None and inspect("prompt"))
        trial = secret if case != "unlock" else secret[:-1]+(b"x" if secret[-1:] != b"x" else b"y")
        submit(trial)
        wait_for(proc, "rejected")
        require(proc.poll() is None)
        if case == "unlock":
            submit(secret)
            require(proc.wait(timeout=7) == 0 and b"unlocked, exiting" in proc.stderr.read())
        else:
            key("Escape")
            wait_for(proc, "prompt")
            key("space")
            time.sleep(.35)
            require(proc.poll() is None)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=4)


def exercise(case):
    require(__debug__ and sys.platform == "linux" and os.getuid() == os.geteuid() == 45927
            and Path(__file__).resolve(strict=True) == BASE/"authlab_session.py"
            and HOME == Path.home() == HOME.resolve(strict=True) and HOME.stat().st_uid == os.getuid()
            and os.environ["USER"] == pwd.getpwuid(os.getuid()).pw_name == HOME.name
            and not os.getgroups() and run(["/usr/bin/id", "-nG"]) == HOME.name.encode()
            and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAAuthLab"
            and os.listdir("/sys/class/net") == ["lo"] and not Path("/run/dbus/system_bus_socket").exists())
    for folder in ("/etc", "/home"):
        row, = [r.split() for r in Path("/proc/self/mountinfo").read_text().splitlines() if r.split()[4] == folder]
        require(row[row.index("-")+1] == "tmpfs" and row[3] == "/")
    if case != "set":
        require(os.environ.get("DISPLAY") == ":93")
    secret = sys.stdin.buffer.read(128)
    require(secret == b"" if case in ("skip", "shade") else re.fullmatch(b"[a-z]{32}", secret))
    state({"skip": b"empty", "shade": b"empty", "set": b"empty", "unlock": b"password",
           "expired": b"password", "locked": b"locked"}[case])
    if case in ("expired", "locked"):
        aging = run(["/usr/bin/chage", "-l", HOME.name])
        line, = [s for s in aging.splitlines() if s.startswith(b"Account expires")]
        expiry = line.partition(b":")[2].strip()
        require(b"1970" in expiry if case == "expired" else expiry == b"never")
    if case == "skip":
        welcome()
    elif case == "set":
        # A normal self-service PAM password change on an existing NP account.
        # No privileged account service, PKEXEC_UID or synthetic polkit decision.
        run(["/usr/bin/passwd"], (secret+b"\n")*2)
        state(b"password")
    else:
        check_lock(case, secret)
    print("ok")


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2)
        exercise(sys.argv[1])
    except Exception:
        raise SystemExit(1) from None
