#!/usr/bin/env python3
"""Run Linux D-Bus and native host in a throwaway session; no real keyring, HTTP or HOME."""
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import runpy
import select
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve()
TREE = HERE.parents[3]
AI = TREE / "system/ming-ai"
HOST = TREE / "apps/ming-browser/native-host/ming-browser-host"
if HERE == Path('/usr/local/lib/ming-qa-skylight/session.py'):
    AI = Path('/usr/local/lib/ming-os')
    HOST = Path('/usr/lib/ming-os/ming-browser-host')
PYTHON = [sys.executable, "-IB"]
NAME = "os.ming.AI1"


def serve():
    sys.path.insert(0, str(AI))
    import ming_sca
    os.chdir(Path.home())

    class Keyring:
        async def lookup(self):
            expiry = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 120}).encode()).decode().rstrip("=")
            return {"token": f"fixture.{expiry}.local", "username": "合成"}

    @asynccontextmanager
    async def upstream(client, method, path, **kwargs):
        class Content:
            async def iter_chunked(self, size):
                if path == ming_sca.MODEL_API + "/usage":
                    yield b'{"mode":"free"}'
                    return
                assert path == ming_sca.DESKTOP_CHAT
                data = kwargs["json"]
                assert data["model"] == "free"
                prompt = data["messages"][0]["content"]
                if not data.get("stream"):
                    yield b'{"choices":[{"message":{"content":"fixture-answer"}}]}'
                    return
                yield b'data: {"choices":[{"delta":{"content":"fixture-answer"}}]}\n\n'
                if prompt == "wait":
                    try:
                        await asyncio.sleep(25)
                    except asyncio.CancelledError:
                        Path("closed").touch()
                        raise
                yield b'data: [DONE]\n\n'
        headers = {"X-Scallion-Billing-Source": "free", "X-Request-ID": kwargs["headers"].get("Idempotency-Key")}
        yield SimpleNamespace(status=200, headers=headers, content=Content(), content_type=(
            "text/event-stream" if (kwargs.get("json") or {}).get("stream") else "application/json"))

    original = ming_sca.ScaBroker
    ming_sca.ScaBroker = lambda *a, **kw: original(*a, **kw, keyring=Keyring(), request_upstream=upstream)
    runpy.run_path(str(AI / "ming-ai"), run_name="__main__")


def stream(prompt):
    data = json.dumps({"type": "stream", "prompt": prompt}).encode()
    host = subprocess.Popen([*PYTHON, str(HOST), "--ndjson"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            bufsize=0)
    try:
        host.stdin.write(struct.pack("=I", len(data)) + data)
        host.stdin.flush()
        def read():
            assert select.select([host.stdout], [], [], 7)[0], "native host reply deadline"
            return json.loads(host.stdout.readline())
        first = read()
        assert first == {"type": "delta", "text": "fixture-answer", "seq": 1}, (
            "first native event", first.get("type"), first.get("code"))
        if prompt != "wait":
            assert read() == {"type": "done", "delta_count": 1, "char_count": len("fixture-answer")}
        host.stdin.close()
        assert host.wait(timeout=4) == 0
    finally:
        if host.poll() is None:
            host.kill()
        host.wait(timeout=2)


def check():
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus(private=True)
    assert not bus.name_has_owner(NAME)
    leaks = []
    watch = bus.add_signal_receiver(lambda *values: leaks.append(True), dbus_interface=NAME)
    # The native host requests StartServiceByName, which needs an activation
    # record in the private bus, not only a process holding the name.
    daemon = dbus.Interface(bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"), "org.freedesktop.DBus")
    assert NAME in daemon.ListActivatableNames()
    bus.start_service_by_name(NAME)
    try:
        assert bus.name_has_owner(NAME)
        proxy = dbus.Interface(bus.get_object(NAME, "/os/ming/AI1", introspect=False), NAME)
        assert proxy.Chat("test", {}, signature="sa{sv}", timeout=6) == "fixture-answer"
        stream("sample")
        stream("wait")
        context = GLib.MainContext.default()
        for _ in range(100):
            while context.pending():
                context.iteration(False)
            if Path("closed").exists():
                break
            time.sleep(.05)
        assert Path("closed").exists(), "native host disconnect did not cancel broker request"
        assert not leaks, "another connection received private output"
        print(json.dumps(dict(legacy_chat=True, stream=True, private=True, cancellation=True, fixture_only=True)))
    finally:
        watch.remove()
        # dbus-run-session owns the activated service and closes its bus.
        bus.close()


if __name__ == "__main__":
    if sys.platform != "linux" or not __debug__:
        raise SystemExit("Use Linux Python with dbus-python, GI and aiohttp, without -O.")
    if len(sys.argv) == 1:
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            env = dict(HOME=folder, PATH="/usr/bin:/bin", XDG_RUNTIME_DIR=folder, XDG_CONFIG_HOME=folder+"/config",
                       XDG_DATA_HOME=folder+"/data", LANG="C.UTF-8", MING_QA_SESSION=folder)
            services = Path(env["XDG_DATA_HOME"]) / "dbus-1/services"
            services.mkdir(parents=True, mode=0o700)
            import shlex
            command = shlex.join([*PYTHON, str(HERE), "serve"])
            (services / (NAME + ".service")).write_text(
                f"[D-BUS Service]\nName={NAME}\nExec={command}\n", encoding="utf-8")
            subprocess.run(["/usr/bin/dbus-run-session", "--", *PYTHON, str(HERE), "check"],
                           cwd=folder, env=env, check=True, timeout=45)
    else:
        assert Path(os.environ["XDG_RUNTIME_DIR"]) == Path(os.environ["MING_QA_SESSION"]) == Path.home()
        assert "DBUS_SESSION_BUS_ADDRESS" in os.environ
        {"serve":serve,"check":check}[sys.argv[1]]()
