"""Only a temporary device tree and a private D-Bus. No host display or login1."""
import json
import os
from pathlib import Path
import runpy
import socket
import stat
import sys
import time

RUNTIME = Path("/tmp/private-runtime")
BUS = RUNTIME / "test-bus"
ADDRESS = "unix:path=" + str(BUS)
SYS = Path("/tmp/fixture/devices")
ROOT = SYS / "backlight"
DRM = SYS / "drm"
PANEL = DRM / "card0-LVDS-1"
NAME = "org.freedesktop.login1"
INTERFACE = NAME + ".Session"
OBJECT = "/org/freedesktop/login1/session/auto"
DEVICE = "intel_backlight"
PREFERRED = ROOT / DEVICE
OTHER = ROOT / "acpi_video0"
COMMAND = ["busctl", "--system", "call", NAME, OBJECT, INTERFACE, "SetBrightness",
           "ssu", "backlight", DEVICE]


def guard():
    assert __debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
    assert os.getuid() == os.geteuid() != 0 and Path("/.dockerenv").is_file()
    assert socket.if_nameindex() == [(1, "lo")]
    assert Path.home() == Path("/tmp/fixture") and Path.home().resolve() == Path.home()
    assert os.environ["DBUS_SYSTEM_BUS_ADDRESS"] == os.environ["DBUS_SESSION_BUS_ADDRESS"] == ADDRESS
    assert BUS.resolve() == BUS and stat.S_ISSOCK(BUS.lstat().st_mode) and BUS.stat().st_uid == os.getuid()
    assert RUNTIME.stat().st_mode & 0o077 == 0
    assert not any(Path(path).exists() for path in ("/run/dbus/system_bus_socket", "/run/systemd/private",
                                                     "/dev/dri", "/dev/snd"))
    assert os.environ["PATH"] == "/usr/bin:/bin"
    assert Path("/usr/bin/busctl").stat().st_uid == 0
    assert os.environ["DISPLAY"].startswith(":") and not os.environ.get("WAYLAND_DISPLAY")


guard()
report = dict(passed=False, virtual=True, physical=False, real_logind=False, host_bus=False,
              private_responder=True, physical_keys=False, calls=[], cases=[], busctl_launches=[])


def stage(label):
    report["stage"] = label
    Path("/proof/report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print("Backlight:", label, flush=True)


def audit(event, args):
    if event in ("open", "os.listdir", "os.scandir", "pathlib.Path.glob") and args and not isinstance(args[0], int):
        if args[0] is not None and os.fsdecode(args[0]).startswith(("/sys/class/backlight", "/sys/class/drm")):
            report["guard_violation"] = "non-fixture-device"
            raise PermissionError("unexpected device path")
    if event != "subprocess.Popen":
        return
    executable, argv, _, env = args
    command = Path(os.fsdecode(executable)).name
    if command in ("brightnessctl", "ddcutil", "xrandr"):
        report["guard_violation"] = "unexpected-fallback"
        raise PermissionError("unexpected secondary route")
    if command == "busctl":
        guard()
        if not (env["DBUS_SYSTEM_BUS_ADDRESS"] == ADDRESS and argv[:-1] == COMMAND
                and argv[-1].isdecimal() and 0 < int(argv[-1]) <= 400):
            report["guard_violation"] = "unexpected-bus-request"
            raise PermissionError("unexpected bus request")
        report["busctl_launches"].append(int(argv[-1]))


sys.addaudithook(audit)
stage("setup")
sys.path.insert(0, "/source/desktop/shell")
from ming_shell import levels27
from ming_shell.hotkeys27 import MediaKeys
from gi.repository import Gio, GLib

ui = runpy.run_path("/source/assets/ming-settings.py", run_name="backlight_settings")
Gtk, Adw = ui["Gtk"], ui["Adw"]
Adw.init()


def prepare():
    PANEL.mkdir(parents=True)
    (PANEL / "status").write_text("connected\n")
    external = DRM / "card1-HDMI-A-1"
    external.mkdir()
    (external / "status").write_text("connected\n")
    for node, kind, limit, raw in ((PREFERRED, "raw", 400, 120), (OTHER, "firmware", 100, 19)):
        node.mkdir(parents=True)
        (node / "max_brightness").write_text(str(limit))
        (node / "brightness").write_text(str(raw))
        (node / "actual_brightness").symlink_to("brightness")
        (node / "type").write_text(kind)
        (node / "device").symlink_to(PANEL if node == PREFERRED else external)
    # Inject only the default filesystem roots in this isolated interpreter.
    # Widget, media handlers, selector, opener, subprocess runner and readback
    # remain the exact production functions, including their worker threads.
    assert levels27.read_control.__defaults__ == (None, "/sys/class/backlight")
    assert levels27.write_control.__kwdefaults__["fs_root"] == "/sys/class/backlight"
    assert levels27.external_ports.__defaults__ == ("/sys/class/drm",)
    levels27.read_control.__defaults__ = (None, ROOT)
    levels27.write_control.__kwdefaults__["fs_root"] = ROOT
    levels27.external_ports.__defaults__ = (DRM,)
    assert levels27.read_control("brightness")["target"] == str(PREFERRED)


def dbus_request(connection, key, signature, values):
    return connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                key, GLib.Variant(signature, values), None,
                                Gio.DBusCallFlags.NONE, 500, None).unpack()[0]


class Responder:
    def __init__(self):
        self.mode = "reject"
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        assert dbus_request(self.bus, "RequestName", "(su)", (NAME, 4)) == 1
        self.schema = Gio.DBusNodeInfo.new_for_xml("""
        <node><interface name="org.freedesktop.login1.Session">
        <method name="SetBrightness">
        <arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="u" direction="in"/>
        </method></interface></node>""")
        self.registration = self.bus.register_object(OBJECT, self.schema.interfaces[0], self.receive, None, None)
        assert self.registration

    def receive(self, connection, sender, path, interface, method, parameters, invocation):
        try:
            assert (path, interface, method) == (OBJECT, INTERFACE, "SetBrightness")
            assert parameters.get_type_string() == "(ssu)"
            subsystem, name, raw = parameters.unpack()
            assert subsystem == "backlight" and name == DEVICE and 0 < raw <= 400
            pid = dbus_request(connection, "GetConnectionUnixProcessID", "(s)", (sender,))
            proc = Path("/proc") / str(pid)
            assert proc.stat().st_uid == os.getuid() and (proc / "exe").resolve() == Path("/usr/bin/busctl")
            assert (PREFERRED / "brightness").stat().st_mode & 0o222 == 0
            report["calls"].append(dict(mode=self.mode, client="busctl", interface=interface,
                                        path=path, method=method, signature="ssu", subsystem=subsystem,
                                        device=name, raw=raw))
            if self.mode == "reject":
                invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "Synthetic refusal")
                return
            assert self.mode in ("accept", "mismatch")
            # Simulate the driver applying the request. A separate regular
            # actual_brightness file deliberately stays stale in mismatch mode.
            tmp = PREFERRED / "new-value"
            with tmp.open("x") as stream:
                stream.write(str(raw))
                os.fchmod(stream.fileno(), 0o400)
            tmp.replace(PREFERRED / "brightness")
            invocation.return_value(GLib.Variant("()", ()))
        except Exception as exc:
            report["responder_error"] = type(exc).__name__
            invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", "Invalid test call")

    def close(self):
        self.bus.unregister_object(self.registration)
        dbus_request(self.bus, "ReleaseName", "(s)", (NAME,))


def pump(condition):
    context = GLib.MainContext.default()
    until = time.monotonic() + 6
    while time.monotonic() < until:
        for _ in range(20):
            if not context.pending():
                break
            context.iteration(False)
        if condition():
            return
        time.sleep(.005)
    raise RuntimeError("private widget or media callback did not settle")


def settings_page():
    class Page:
        native_shell = True

        def toast(self, message):
            raise RuntimeError(message)

    for key in ("page_scroller", "button_row", "backend_switch_row", "backend_set_async",
                "backend_get_async", "build_levels"):
        setattr(Page, key, getattr(ui["MingSettings"], key))
    page = Page()
    window = Gtk.Window(default_width=780, default_height=720)
    window.set_child(page.build_levels())
    window.present()
    row = page.level_controls.controls[1]
    pump(lambda: window.get_mapped() and not row.busy and row.target == str(PREFERRED))
    assert row.scale.get_sensitive() and row.value.get_text() == "30%"
    return window, row


def main():
    prepare()
    service = Responder()
    stage("settings")
    window, row = settings_page()
    replies = []
    keys = MediaKeys(GLib.idle_add, lambda kind, response: replies.append((kind, response)))

    def press(action):
        before = len(replies)
        temp, path = RUNTIME / "next", RUNTIME / "ming/osd-request"
        temp.write_text(action + "\n")
        temp.replace(path)
        keys.receive(path)
        keys.receive(path)
        pump(lambda: not keys.busy and not keys.pending and len(replies) == before + 1)
        kind, result = replies[-1]
        assert kind == "brightness" and result["backend"] == "logind"
        row.refresh()
        pump(lambda: not row.busy)
        return result

    def check(level, requested, actual, calls, message="", result=None, device=PREFERRED):
        pump(lambda: not row.busy and not row.pending and not row.timer)
        state = levels27.read_control("brightness")
        assert state["target"] == row.target == str(device)
        assert state["raw"] == actual and state["requested_raw"] == requested
        assert state["level"] == level and row.value.get_text() == str(level) + "%"
        assert round(row.scale.get_value()) == level and row.scale.get_sensitive()
        assert (OTHER / "brightness").read_text() == "19"
        assert len(report["calls"]) == len(report["busctl_launches"]) == calls
        assert "guard_violation" not in report and "responder_error" not in report
        if result is not None:
            assert result["ok"] == (not message) and result["level"] == level
            note = result["reason"]
        else:
            note = row.note.get_text()
            assert row.note.has_css_class("ming-level-reason") == bool(message)
        assert message in note
        report["cases"].append(dict(case=report["stage"], device=device.name, actual_raw=actual,
                                    requested_raw=requested, gtk_level=level, calls=calls,
                                    expected_error=bool(message), note=note))

    try:
        stage("gtk-direct")
        row.scale.set_value(41)
        check(41, 164, 164, 0)
        (PREFERRED / "brightness").chmod(0o400)
        assert not os.access(PREFERRED / "brightness", os.W_OK)
        service.mode = "accept"
        stage("gtk-bus")
        row.scale.set_value(53)
        check(53, 212, 212, 1)
        stage("media-up")
        result = press("brightness-up")
        check(63, 252, 252, 2, result=result)
        service.mode = "reject"
        stage("media-down-denied")
        result = press("brightness-down")
        check(63, 252, 252, 3, "未成功", result)
        service.mode = "mismatch"
        stage("gtk-mismatched-readback")
        old = PREFERRED / "old-actual"
        old.write_text("252")
        old.replace(PREFERRED / "actual_brightness")
        row.scale.set_value(72)
        check(63, 288, 252, 4, "读回不一致")
        stage("gtk-target-changed")
        row.scale.set_value(82)
        assert row.pending and row.pending[2] == str(PREFERRED)
        moved = OTHER / "connected"
        moved.symlink_to(PANEL)
        moved.replace(OTHER / "device")
        moved = PREFERRED / "disconnected"
        moved.symlink_to(DRM / "card1-HDMI-A-1")
        moved.replace(PREFERRED / "device")
        check(19, 19, 19, 4, "设备已切换", device=OTHER)
        assert (PREFERRED / "brightness").read_text() == "288"
        assert [call["raw"] for call in report["calls"]] == report["busctl_launches"] == [212, 252, 212, 288]
    finally:
        keys.stop()
        row.close()
        window.destroy()
        service.close()
    report["passed"] = True
    stage("verified")


if __name__ == "__main__":
    try:
        main()
    finally:
        stage(report["stage"])
