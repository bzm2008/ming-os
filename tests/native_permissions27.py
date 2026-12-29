"""Xvfb controls: real grant decisions, capture rejection and live loopback shutdown."""
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("desktop/shell/tests", "assets", "apps/ming-recorder", "apps/ming-share")]
from jade27 import isolated_display


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wait(condition, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
        if condition():
            return
        time.sleep(.003)
    raise AssertionError("permission interaction timed out")


def pump(seconds=.25):
    end = time.monotonic() + seconds
    wait(lambda: time.monotonic() >= end)


def capture(tag):
    subprocess.run(["import", "-window", "root", str(output / (tag + ".png"))],
                   stdin=subprocess.DEVNULL, check=True, timeout=10)


def answer(parent, response):
    def active():
        return [w for w in Gtk.Window.get_toplevels()
                if isinstance(w, Gtk.MessageDialog) and w.get_visible() and w.get_transient_for() == parent]
    wait(active)
    dialog, = active()
    pump()
    if response == 1:
        capture("recorder-consent")
    dialog.response(response)
    pump()


def exercise(home):
    os.environ.update(HOME=str(home), XDG_DATA_HOME=str(home / "data"), XDG_CONFIG_HOME=str(home / "config"),
                      XDG_CACHE_HOME=str(home / "cache"), XDG_SESSION_TYPE="x11", GSETTINGS_BACKEND="memory")
    import ming_permissions27 as access
    from ming_share import Network
    studio = load("apps/ming-recorder/main.py", "studio")
    share = load("apps/ming-share/ui.py", "peer")
    panel = load("assets/ming-permissions.py", "permissions")
    Adw.init()
    app = studio.Recorder()
    assert app.register(None) and not app.get_is_remote()
    app.activate()
    wait(lambda: app.start_button.get_mapped())
    app.audio.set_selected(2)
    app.start_button.emit("clicked")
    assert not app.capture
    answer(app.window, 1)
    assert not app.capture
    state = access.read()
    assert all(access.rule(state, "ming-recorder", key)["decision"] == "deny"
               for key in ("microphone", "screen"))
    app.x11_fallback.set_active(True)
    app.start_button.emit("clicked")
    pump()
    assert not app.capture and app.screenshot_cancel is None and "拒绝" in app.message.get_text()
    app.window.close()
    pump()
    # No real interface, LAN connection, QR or invite leaves this temporary session.
    network = Network("lo", ipaddress.ip_interface("127.0.0.1/8"))
    peer = share.Window(app, addresses=lambda: [network])
    peer.present()
    pump()
    peer.enable.emit("clicked")
    assert not peer.host
    answer(peer, 2)
    wait(lambda: peer.host is not None and peer.host.thread.is_alive())
    assert peer.host.server_address[0] == "127.0.0.1"
    port = peer.host.server_address[1]
    with socket.create_connection(("127.0.0.1", port), timeout=2):
        pass
    access.set_access("ming-share", "listen", "deny")
    wait(lambda: not peer.host)
    pump()
    with socket.socket() as client:
        client.settimeout(2)
        assert client.connect_ex(("127.0.0.1", port)) != 0
    peer.enable.emit("clicked")
    assert not peer.host and not peer.starting
    peer.close()
    pump()
    # Same GTK center code as Settings. The only catalog is the two source apps.
    panel.installed = lambda: ([("native", key, value[0]) for key, value in access.NATIVE.items()], None)
    center = panel.Center(app)
    center.present()
    wait(lambda: center.selected and center.body.get_first_child() and center.box.get_sensitive())
    pump()
    capture("access")
    center.picker.set_selected(1)
    wait(lambda: center.selected[1] == "ming-share" and center.box.get_sensitive())
    pump()
    capture("share-after-revoke")
    assert not any("127.0.0.1" in str(event) for event in access.read()["events"])
    center.close()
    (output / "access.json").write_text(json.dumps(
        dict(recorder_denied=True, x11_fallback_stopped=True, real_loopback_listener=True,
             closed_after_revoke=True, next_start_denied=True, isolated_xvfb=True,
             microphone_device_accessed=False, real_lan=False), indent=2))


if __name__ == "__main__":
    assert __debug__ and sys.platform == "linux" and isolated_display()
    assert os.getuid() == os.geteuid() >= 1000 and Path("/.dockerenv").is_file()
    output = Path(os.environ["MING_UI_EVIDENCE_DIR"]).resolve(strict=True)
    assert output.parent == Path("/home/mingci/evidence") and output.stat().st_uid == os.getuid()
    import gi
    gi.require_version("Adw", "1")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, Adw, GLib
    errors = []
    original_hook = sys.excepthook

    def record(kind, error, tb):
        errors.append(kind.__name__)
        original_hook(kind, error, tb)
    sys.excepthook = record
    with tempfile.TemporaryDirectory() as folder:
        exercise(Path(folder))
    assert not errors, errors
