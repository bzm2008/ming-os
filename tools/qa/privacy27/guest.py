"""Disposable, ordinary-user installed Ming session. No device inputs or raw logs."""
import json
import os
from pathlib import Path
import pwd
import runpy
import sys
import time

HERE = Path("/usr/local/lib/ming-qa-privacy.py")
HOME = Path("/home/mingtester")
LIB = Path("/usr/local/lib/ming-os")
WIRE = Path("/run/ming-qa-privacy/ready")
CACHE = HOME / ".cache/ming-qa-privacy"
STAGES = ("start", "portal", "catalog", "control", "confirm", "denied", "boundary", "verified")
RESOURCES = ("camera", "microphone", "screen", "location", "notifications", "background")


def identity():
    assert os.getuid() == os.geteuid() >= 1000 and pwd.getpwuid(os.getuid()).pw_name == "mingtester"
    assert Path(__file__).resolve() == HERE and HERE.stat().st_uid == 0 and not HERE.stat().st_mode & 0o022
    assert Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAOwner"
    assert Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
    assert not Path("/run/live/medium").exists() and os.listdir("/sys/class/net") == ["lo"]
    assert Path("/etc/ming-ota-slot").read_text().strip() == "A"
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    assert receipt["version"] == "27.0.0" and receipt["profile"] == "release-candidate"
    assert receipt["architecture"] == "amd64" and receipt["build_id"] == sys.argv[1]


def wait(check, timeout=18):
    from gi.repository import GLib
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for _ in range(16):
            if not GLib.MainContext.default().iteration(False):
                break
        if check():
            return
        time.sleep(.01)
    raise TimeoutError()


def widgets(root):
    yield root
    item = root.get_first_child()
    while item:
        yield from widgets(item)
        item = item.get_next_sibling()


def exercise(report, second):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk
    sys.path[:0] = [str(LIB / "ming-recorder"), str(LIB)]
    panel = runpy.run_path("/usr/local/bin/ming-permissions", run_name="ming_installed_permissions_qa")
    recorder = runpy.run_path(str(LIB / "ming-recorder/main.py"), run_name="ming_installed_recorder_qa")
    Adw.init()
    app = recorder["Recorder"]()
    assert app.register(None) and not app.get_is_remote()
    app.activate()
    wait(app.start_button.get_mapped)
    report["stage"] = "portal"
    portal = panel["sandbox"].Portal()
    try:
        report["interfaces"] = sorted(portal.available())
        assert set(report["interfaces"]) <= set(RESOURCES)
    finally:
        portal.close()
    report["stage"] = "catalog"
    center = panel["Center"](app)
    center.present()
    wait(lambda: center.selected and center.body.get_first_child() and center.box.get_sensitive())

    def select(kind, app_id=None):
        entry = next(i for i, (typ, key, _) in enumerate(center.entries)
                     if typ == kind and (not app_id or key == app_id))
        center.picker.set_selected(entry)
        wait(lambda: center.selected == center.entries[entry] and center.box.get_sensitive()
             and center.body.get_first_child())

    assert ("native", "ming-share") in [entry[:2] for entry in center.entries]
    select("native", "ming-recorder")
    report["stage"] = "control"

    def selectors():
        return [widget for widget in widgets(center.body) if isinstance(widget, Gtk.DropDown)]

    def values():
        return [menu.get_selected_item().get_string() for menu in selectors()]

    if not second:
        assert values() == ["每次询问", "每次询问"]
        selectors()[0].set_selected(2)
        wait(lambda: center.get_visible_dialog() is not None)
        dialog = center.get_visible_dialog()
        assert isinstance(dialog, Adw.AlertDialog) and dialog.get_default_response() == "cancel"
        report["stage"] = "confirm"
        button, = [item for item in widgets(dialog) if isinstance(item, Gtk.Button)
                   and item.get_label() == "确认更改"]
        wait(button.get_mapped)
        button.emit("clicked")
        wait(lambda: center.get_visible_dialog() is None and center.box.get_sensitive()
             and center.body.get_first_child())
    assert values() == ["拒绝", "每次询问"]
    report["stage"] = "denied"
    # Submit only after independently reading the installed policy. No media
    # source, microphone, portal selection or monitor capture is ever approved.
    state = panel["access"].read()
    assert state["rules"]["ming-recorder/screen"]["decision"] == "deny"
    app.x11_fallback.set_active(True)
    app.audio.set_selected(2)
    app.start_button.emit("clicked")
    wait(lambda: "拒绝" in app.message.get_text())
    assert not app.capture and not app.privacy_pending and app.screenshot_cancel is None
    app.window.close()
    report["stage"] = "boundary"
    select("ordinary")
    assert not selectors()
    assert any(isinstance(w, Adw.ActionRow) and "无法监控" in w.get_subtitle() for w in widgets(center.body))
    select("native", "ming-recorder")
    assert values() == ["拒绝", "每次询问"]
    center.present()
    wait(center.get_mapped)
    report["stage"] = "verified"
    return center


def main():
    identity()
    if sys.argv[2:] == ["relay"]:
        for _ in range(240):
            if WIRE.exists():
                print("MING_PRIVACY_DONE", flush=True)
                return
            time.sleep(1)
        raise TimeoutError()
    assert not sys.argv[2:] and Path.home() == HOME and HOME.resolve() == HOME
    assert Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") == HOME / ".config"
    assert CACHE.parent.resolve() == CACHE.parent and CACHE.parent.stat().st_uid == os.getuid()
    CACHE.mkdir(mode=0o700, exist_ok=True)
    assert CACHE.resolve() == CACHE and CACHE.stat().st_uid == os.getuid()
    second = (CACHE / "first.json").is_file()
    report = {"stage": "start", "interfaces": [], "line": 0}
    try:
        center = exercise(report, second)
    except Exception as exc:
        trace = exc.__traceback__
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                report["line"] = trace.tb_lineno
            trace = trace.tb_next
    with (CACHE / ("second.json" if second else "first.json")).open("x") as output:
        json.dump(report, output)
    WIRE.touch(exist_ok=False)
    if report["stage"] == "verified" and report["line"] == 0:
        end = time.monotonic() + 5
        wait(lambda: time.monotonic() > end)
        center.close()


if __name__ == "__main__":
    if not (__debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform == "linux"):
        raise SystemExit(2)
    main()
