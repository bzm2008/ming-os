#!/usr/bin/env python3
"""Read-only signed-out Settings UI with the genuine local account broker."""
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pyatspi as atspi


def load_broker():
    path = Path("/usr/local/lib/ming-os/ming_sca.py")
    spec = importlib.util.spec_from_file_location("ming_sca", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class EmptyTestKeyring:
    """Deliberately synthetic empty store. Never touch a user's keyring."""
    lookups = 0

    async def lookup(self):
        self.lookups += 1
        return None

    async def store(self, *_args):
        raise AssertionError("Unexpected authorization attempt in a read-only test")

    async def clear(self):
        raise AssertionError("Unexpected sign-out attempt in a read-only test")


class NoUpstream:
    requests = 0

    def __call__(self, *_args, **_kwargs):
        self.requests += 1
        raise AssertionError("Upstream must not be contacted")


def exe(*args):
    return subprocess.check_output(args, text=True, timeout=10)


def normalize(s):
    return "".join((s or "").split()).strip("。")


def view(node):
    pending = [node]
    while pending:
        n = pending.pop()
        if n is None:
            continue
        yield n
        pending.extend(reversed(list(n)))


def showing(node):
    return node.getState().contains(atspi.STATE_SHOWING)


def desktop_window():
    windows = [n for app in atspi.Registry.getDesktop(0) for n in app
               if n is not None and normalize(n.name) == normalize("Ming 设置") and n.getRoleName() == "frame"]
    if len(windows) > 1:
        raise RuntimeError("More than one actual Settings window in the ephemeral session")
    return windows[0] if windows else None


async def wait(label, pred):
    end = time.monotonic() + 22
    while time.monotonic() < end:
        value = pred()
        if value:
            return value
        await asyncio.sleep(.12)
    raise RuntimeError("Missing verified UI element: " + label)


def click_account(n):
    # Exact Chinese navigation label, not an account-login action.
    rows = [x for x in view(n) if showing(x) and normalize(x.name) == "账户" and x.getRoleName() == "label"]
    if len(rows) != 1:
        return False
    rect = rows[0].queryComponent().getExtents(atspi.DESKTOP_COORDS)
    x, y = rect.x + rect.width//2, rect.y + rect.height//2
    if rect.width < 6 or rect.height < 6 or not (0 <= x < 1280 and 0 <= y < 900):
        return False
    exe("xdotool", "mousemove", str(x), str(y), "click", "1")
    return True


async def run():
    assert os.getuid() == 65534 and os.environ.get("XDG_SESSION_TYPE") == "x11"
    keyring, upstream = EmptyTestKeyring(), NoUpstream()
    broker = load_broker().ScaBroker(Path(os.environ["XDG_RUNTIME_DIR"]), keyring=keyring, request_upstream=upstream)
    await broker.start()
    proc = None
    try:
        proc = subprocess.Popen(["/usr/local/bin/ming-control-center"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        app = await wait("native Settings window", desktop_window)
        await wait("click exact Settings navigation account label", lambda: click_account(app))
        required = {"Scallion账户", "Scallion主站", "管理Scallion登录", "未登录"}
        def observed():
            names = {normalize(n.name) for n in view(app) if showing(n)}
            return required <= names and bool(keyring.lookups)
        await wait("all account entry labels and genuine signed-out status lookup", observed)
        assert upstream.requests == 0
        windows = [row.split(None, 4) for row in exe("wmctrl", "-lp").splitlines() if row.endswith(" Ming 设置")]
        if len(windows) != 1:
            raise RuntimeError("Unexpected Settings window count")
        xid, _, pid, _, _ = windows[0]
        assert int(pid) == proc.pid
        frame = Path.home()/"settings-sca-readonly.png"
        exe("import", "-window", xid, str(frame))
        print("MING_QA_COMPONENT_SETTINGS_SCA " + json.dumps({
            "scope": "exact GTK Settings and genuine local broker; synthetic empty keyring in an offline Debian 13 4GiB component",
            "frame_sha256": hashlib.sha256(frame.read_bytes()).hexdigest(),
            "present": sorted(required), "upstream_requests": 0, "real_credentials": False,
        }, ensure_ascii=False), flush=True)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=4)
        await broker.close()


if __name__ == "__main__":
    asyncio.run(run())
