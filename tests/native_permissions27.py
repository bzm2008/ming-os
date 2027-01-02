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


def children(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from children(child)
        child = child.get_next_sibling()


def choose_share(center, decision, confirm):
    """Go through the real selector, alert and async readback, not the policy helper."""
    menu, = [item for item in children(center.body) if isinstance(item, Gtk.DropDown)]
    options = [menu.get_model().get_string(i) for i in range(menu.get_model().get_n_items())]
    assert options == ["每次询问", "允许", "拒绝"]
    menu.set_selected(options.index(decision))
    wait(lambda: center.get_visible_dialog() is not None)
    pump()
    dialog = center.get_visible_dialog()
    assert isinstance(dialog, Adw.AlertDialog) and dialog.get_default_response() == "cancel"
    label = "确认更改" if confirm else "取消"
    button, = [item for item in children(dialog) if isinstance(item, Gtk.Button) and item.get_label() == label]
    before = center.body.get_first_child()
    button.emit("clicked")
    wait(lambda: center.get_visible_dialog() is None and center.box.get_sensitive()
         and center.body.get_first_child() and center.body.get_first_child() != before)
    current, = [item for item in children(center.body) if isinstance(item, Gtk.DropDown)]
    assert current.get_selected_item().get_string() == (decision if confirm else "每次询问")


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
    # The desktop catalog alone is synthetic. The application windows, decisions
    # and policy file are those used by the installed apps.
    panel.installed = lambda: ([
        *(("native", key, value[0]) for key, value in access.NATIVE.items()),
        ("ordinary", "demo", "示例常规软件"),
    ], None)
    center = panel.Center(app)
    center.present()
    wait(lambda: center.selected and center.body.get_first_child() and center.box.get_sensitive())
    pump()
    capture("access")
    center.picker.set_selected(1)
    wait(lambda: center.selected[1] == "ming-share" and center.box.get_sensitive())
    choose_share(center, "拒绝", False)
    assert access.rule(access.read(), "ming-share", "listen")["decision"] == "ask"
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
    choose_share(center, "拒绝", True)
    wait(lambda: not peer.host)
    pump()
    with socket.socket() as client:
        client.settimeout(2)
        assert client.connect_ex(("127.0.0.1", port)) != 0
    peer.enable.emit("clicked")
    assert not peer.host and not peer.starting
    peer.close()
    pump()
    center.reload()
    wait(lambda: center.selected[1] == "ming-share" and center.box.get_sensitive())
    pump()
    capture("share-after-revoke")
    # A fresh app window must honour refusal without reopening the listener
    # or asking again. Restoring "ask" must never itself start a session.
    peer = share.Window(app, addresses=lambda: [network])
    peer.present()
    pump()
    peer.enable.emit("clicked")
    pump()
    assert not peer.host and not peer.starting
    events = access.read()["events"]
    assert [event[-1] for event in events if event[1] == "ming-share"] == ["once", "use", "deny", "deny", "deny"]
    assert not any("127.0.0.1" in str(event) for event in events)
    choose_share(center, "每次询问", True)
    assert not peer.host and not peer.starting
    peer.enable.emit("clicked")
    answer(peer, Gtk.ResponseType.DELETE_EVENT)
    assert not peer.host and not peer.starting
    assert access.rule(access.read(), "ming-share", "listen")["decision"] == "ask"
    peer.close()
    center.picker.set_selected(2)
    wait(lambda: center.selected[0] == "ordinary" and center.box.get_sensitive())
    assert not any(isinstance(item, Gtk.DropDown) for item in children(center.body))
    assert any(isinstance(item, Adw.ActionRow) and "无法监控" in item.get_subtitle() for item in children(center.body))
    pump()
    capture("ordinary-app-boundary")
    center.close()
    (output / "access.json").write_text(json.dumps(
        dict(recorder_denied=True, x11_fallback_stopped=True, real_loopback_listener=True,
             closed_after_revoke=True, next_start_denied=True, isolated_xvfb=True,
             gtk_cancel_preserved=True, gtk_revoke_readback=True, refusal_on_reopen=True,
             ask_restored_and_dismissed=True, ordinary_app_no_controls=True,
             real_desktop_catalog=False, microphone_device_accessed=False, real_lan=False), indent=2))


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
