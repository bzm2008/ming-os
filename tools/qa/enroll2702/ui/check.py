"""Disposable user session. No authenticators, system bus or reboot capability."""
import importlib.util
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import code_rows
import settings_button as driver

TMP = Path("/tmp/home")
OUT = Path("/proof/controls.json")


def guard():
    assert (__debug__ and sys.flags.isolated and os.getuid() == os.geteuid() != 0
            and Path("/.dockerenv").exists() and Path.home().resolve(strict=True) == TMP
            and [n for _, n in socket.if_nameindex()] == ["lo"]
            and not Path("/run/dbus/system_bus_socket").exists()
            and not Path("/run/systemd/private").exists() and os.getenv("GTK_A11Y") == "atspi"
            and os.getenv("DBUS_SESSION_BUS_ADDRESS") and os.getenv("DISPLAY", "").startswith(":"))


def gtk():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gtk, Adw, GLib
    Adw.init()
    return Gtk, Adw, GLib


def children(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from children(child)
        child = child.get_next_sibling()


def settings():
    Gtk, Adw, GLib = gtk()
    spec = importlib.util.spec_from_file_location("owner_settings", "assets/ming-settings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = module.MingSettingsApp()
    assert app.get_application_id() == driver.APP and app.register(None) and not app.get_is_remote()
    counts = dict(prompt=0, reboot_intercepted=0, deferred=0)
    original = module.MingSettings.request_owner_enrollment

    def open_dialog(win, button):
        assert button == win.first_pass_button and button.get_mapped() and button.is_sensitive()
        counts["prompt"] += 1
        original(win, button)

    def dispatch(cmd, timeout=20, on_done=None):
        if cmd == ["/usr/libexec/ming-login-state"]:
            counts["deferred"] += 1
            GLib.idle_add(on_done, 0, "deferred", "")
        elif cmd == ["/usr/bin/systemctl", "reboot"]:
            counts["reboot_intercepted"] += 1
        elif on_done:
            GLib.idle_add(on_done, 1, "", "offline")

    module.run_capture_async = dispatch
    module.MingSettings.request_owner_enrollment = open_dialog
    window = module.MingSettings(app, "account")
    assert window.native_shell
    window.present()
    loop = GLib.MainLoop()

    def observe():
        button = window.first_pass_button
        if button.get_mapped() and button.get_width() > 0 and "scroll_required" not in counts:
            scroll = button.get_ancestor(Gtk.ScrolledWindow)
            ok, rect = button.compute_bounds(scroll)
            assert ok and rect.get_height() > 0
            counts["scroll_required"] = (rect.get_y() < 0 or rect.get_y()+rect.get_height() > scroll.get_height())
            write_tmp(counts)
        for dialog in Gtk.Window.list_toplevels():
            if not isinstance(dialog, Adw.MessageDialog) or not dialog.get_mapped():
                continue
            controls = {label.get_text(): b for b in children(dialog) if isinstance(b, Gtk.Button)
                        and b.get_mapped() and b.get_width() > 0 for label in children(b)
                        if isinstance(label, Gtk.Label)}
            if not all(t in controls for t in ("取消", driver.BUTTONS[1])):
                continue
            bounds = [controls[t].compute_bounds(dialog)[1] for t in ("取消", driver.BUTTONS[1])]
            counts["same_row"] = abs(bounds[0].get_y()-bounds[1].get_y()) < 3
        if counts["reboot_intercepted"]:
            write_tmp(counts)
            loop.quit()
            return False
        return True

    GLib.timeout_add(60, observe)
    loop.run()


def write_tmp(data):
    p = TMP / "signal.tmp"
    p.write_text(json.dumps(data))
    p.replace(TMP / "signal")


def digits():
    # Static calibration pattern, not a generated or valid enrollment. Render
    # with the product's GTK CSS. Only compare the anonymous pixels in memory.
    from Xlib import X
    from Xlib.display import Display
    from PIL import Image
    Gtk, _, GLib = gtk()
    win = Gtk.Window(decorated=False)
    win.set_default_size(1280, 800)
    css = Gtk.CssProvider()
    css.load_from_data(runpy.run_path("tools/iso27/owner/view.py")["STYLE"])
    Gtk.StyleContext.add_provider_for_display(win.get_display(), css, 650)
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                    halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    panel.add_css_class("owner-card")
    panel.set_size_request(400, -1)
    win.set_child(panel)
    sample = "".join(str((i*7+3) % 10) for i in range(40))
    for offset in (0, 20):
        groups = [sample[i:i+4] for i in range(offset, offset+20, 4)]
        line = Gtk.Label(label=" ".join(groups), xalign=0, wrap=True, max_width_chars=32)
        line.add_css_class("owner-code")
        panel.append(line)
    win.present()
    loop = GLib.MainLoop()
    GLib.timeout_add(650, loop.quit)
    loop.run()
    conn = Display()
    try:
        raw = conn.screen().root.get_image(0, 0, 1280, 800, X.ZPixmap, 0xffffffff)
        image = Image.frombytes("RGB", (1280, 800), raw.data, "raw", "BGRX")
        return code_rows.read(image) == sample
    finally:
        conn.close()
        win.destroy()


def main():
    report = {"passed": False, "stages": [], "vm": False, "real_reboot": False}
    def save():
        OUT.write_text(json.dumps(report, indent=2))
    def stage(name):
        assert name in driver.STAGES
        report["stages"].append(name)
        save()
    save()
    try:
        proc = subprocess.Popen([sys.executable, "-IB", __file__, "--settings"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic()+15
            while not (TMP / "signal").exists():
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(.1)
            time.sleep(.5)
            driver.drive(proc, stage)
            assert proc.wait(timeout=8) == 0
            path = TMP / ".config/ming-os/request-owner-setup"
            st = path.lstat()
            report["request_private"] = bool(path.resolve(strict=True) == path and path.is_file()
                and st.st_uid == os.getuid() and st.st_nlink == 1 and st.st_mode & 0o7777 == 0o600
                and path.read_bytes() == b"enroll\n")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=3)
            if (TMP / "signal").is_file():
                report["ui"] = json.loads((TMP / "signal").read_bytes())
    except Exception as error:
        report["controller_lines"] = [f.lineno for f in traceback.extract_tb(error.__traceback__)[-4:]]
    save()
    report["synthetic_digits"] = digits()
    ui = report.get("ui", {})
    report["passed"] = bool(report["synthetic_digits"] and report.get("request_private") and
        not report.get("controller_lines") and ui.get("prompt") == ui.get("reboot_intercepted") == 1
        and ui.get("deferred", 0) > 0 and "same_row" in ui and ui.get("scroll_required") is False and
        report["stages"] == ["settings", "first-click", "dialog", "confirm-click", "dispatched"])
    save()
    print("Settings / synthetic glyph checks", report["passed"])
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    guard()
    if sys.argv[1:] == ["--settings"]:
        settings()
    else:
        raise SystemExit(main())
