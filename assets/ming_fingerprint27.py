#!/usr/bin/python3 -IB
"""Local-only fprintd UI and PAM eligibility probe. No password or template I/O."""
from pathlib import Path
import os
import pwd
import re
import subprocess
import sys
import threading
import time

SERVICE = "net.reactivated.Fprint"
DEVICE = SERVICE + ".Device"
MANAGER = "/net/reactivated/Fprint/Manager"
FINGER = "right-index-finger"
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def output(*args):
    return subprocess.run(args, env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=2, check=True).stdout.decode("ascii").strip()


def valid_password(user, status, aging):
    fields = status.split()
    if len(fields) != 7 or fields[:2] != [user, "P"] or len(status.splitlines()) != 1:
        return False
    # Conservative local profile. Let accounts with custom ageing policies
    # use the original password path, including any required password change.
    info = {}
    for line in aging.splitlines():
        key, sep, value = line.partition(":")
        if not sep or not value.strip() or key.strip() in info:
            return False
        info[key.strip()] = value.strip()
    return (all(info.get(item) == "never" for item in
                ("Password expires", "Password inactive", "Account expires"))
            and bool(re.fullmatch(r"[A-Za-z]{3} +[0-9]{1,2}, [0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2}",
                                  info.get("Last password change", ""))))


def eligible(user):
    if (os.getuid() != os.geteuid() or not re.fullmatch("[a-z_][a-z0-9_-]{0,31}", user)
            or user in ("minglive", "ming-setup", "nobody")):
        return False
    uid = pwd.getpwnam(user).pw_uid
    if not 1000 <= uid < 60000 or os.getuid() not in (0, uid):
        return False
    records = [line.split(":") for line in Path("/etc/passwd").read_text().splitlines()]
    matches = [r for r in records if len(r) == 7 and (r[0] == user or r[2] == str(uid))]
    if (len(matches) != 1 or matches[0][:3] != [user, "x", str(uid)]
            or matches[0][5] != "/home/" + user
            or matches[0][6] not in ("/bin/bash", "/bin/sh", "/usr/bin/bash")):
        return False
    return valid_password(user, output("/usr/bin/passwd", "-S", user),
                          output("/usr/bin/chage", "-l", user))


class Sensor:
    """One fresh system bus connection per operation. Closing releases claims."""
    def __init__(self, cancel):
        from gi.repository import Gio, GLib
        self.gio, self.glib, self.cancel = Gio, GLib, cancel
        flags = Gio.DBusConnectionFlags
        self.bus = Gio.DBusConnection.new_for_address_sync(
            "unix:path=/run/dbus/system_bus_socket",
            flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, cancel)
        self.bus.set_exit_on_close(False)
        self.path = None

    def open(self):
        self.path, = self.bus.call_sync(SERVICE, MANAGER, SERVICE + ".Manager", "GetDefaultDevice",
            None, self.glib.VariantType.new("(o)"), self.gio.DBusCallFlags.NONE, 3000, self.cancel).unpack()
        if not self.path.startswith("/net/reactivated/Fprint/Device/"):
            raise ValueError("unsupported sensor")

    def call(self, method, argument=None, *, interactive=False):
        flags = self.gio.DBusCallFlags
        args = None if argument is None else self.glib.Variant("(s)", (argument,))
        return self.bus.call_sync(SERVICE, self.path, DEVICE, method, args, None,
                flags.ALLOW_INTERACTIVE_AUTHORIZATION if interactive else flags.NONE,
                60000 if interactive else 3500, self.cancel).unpack()

    def fingers(self, user=""):
        try:
            names, = self.call("ListEnrolledFingers", user)
        except self.glib.Error as exc:
            if self.gio.DBusError.get_remote_error(exc) == SERVICE + ".Error.NoEnrolledPrints":
                return []
            raise
        if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
            raise ValueError("invalid enrollment list")
        return names

    def enroll(self, context, progress):
        result = []
        def status(_bus, _sender, _path, _interface, _name, params):
            event, done = params.unpack()
            if done:
                result.append(event == "enroll-completed")
            elif event == "enroll-stage-passed":
                progress("已采集一次，请抬起右手食指后再次触碰。")
            else:
                progress("请调整右手食指的位置，再试一次。")
        token = self.bus.signal_subscribe(SERVICE, DEVICE, "EnrollStatus", self.path,
                       None, self.gio.DBusSignalFlags.NONE, status)
        try:
            self.call("EnrollStart", FINGER, interactive=True)
            progress("请多次触碰指纹传感器，每次抬起右手食指。")
            deadline = time.monotonic() + 70
            while not result and not self.cancel.is_cancelled() and time.monotonic() < deadline:
                context.iteration(False)
                if self.bus.is_closed() or not self.bus.get_unique_name():
                    break
                time.sleep(.04)
            if result != [True] or self.cancel.is_cancelled():
                raise ValueError("enrollment incomplete")
        finally:
            self.bus.signal_unsubscribe(token)
            if not self.cancel.is_cancelled():
                self.call("EnrollStop")


def probe(user):
    # PAM independently verifies the print and account. This probe can
    # only make the choice available, never return an authentication verdict.
    from gi.repository import Gio
    sensor = Sensor(Gio.Cancellable())
    try:
        sensor.open()
        return eligible(user) and bool(sensor.fingers(user if os.getuid() == 0 else ""))
    finally:
        sensor.bus.close_sync(None)


def perform(action, cancel, progress):
    from gi.repository import GLib
    user = pwd.getpwuid(os.getuid()).pw_name
    context = GLib.MainContext.new()
    context.push_thread_default()
    sensor = None
    try:
        sensor = Sensor(cancel)
        sensor.open()
        if not eligible(user):
            return "password"
        fingers = sensor.fingers()
        if action == "check":
            return "enrolled" if fingers else "available"
        sensor.call("Claim", "", interactive=True)
        try:
            if not eligible(user) or sensor.fingers() != fingers:
                raise ValueError("account or device changed")
            if action == "enroll" and not fingers:
                sensor.enroll(context, progress)
                if FINGER not in sensor.fingers():
                    raise ValueError("enrollment not read back")
                return "enrolled"
            if action == "delete" and fingers:
                sensor.call("DeleteEnrolledFingers2", interactive=True)
                if sensor.fingers():
                    raise ValueError("deletion not read back")
                return "removed"
            raise ValueError("unsupported operation")
        finally:
            if not cancel.is_cancelled():
                sensor.call("Release")
    finally:
        context.pop_thread_default()
        if sensor is not None:
            sensor.bus.close_sync(None)


def group():
    from gi.repository import Adw, Gio, GLib, Gtk
    box = Adw.PreferencesGroup(title="指纹登录与解锁",
        description="仅用于本机登录与锁屏。指纹由本机指纹服务或传感器保管，不上传。仍需记住本机密码。")
    row = Adw.ActionRow(title="指纹传感器", subtitle="正在检测…")
    box.add(row)
    button = Gtk.Button(valign=Gtk.Align.CENTER, visible=False)
    refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="重新检测指纹传感器",
                         valign=Gtk.Align.CENTER)
    row.add_suffix(button)
    row.add_suffix(refresh)
    messages = {
        "password": "需要已设置密码且状态正常的本机个人账户。请先在账户设置中检查密码。",
        "absent": "未检测到受支持的传感器，或指纹服务不可用。请检查设备后重新检测。",
        "available": "支持指纹识别。录入右手食指后可在登录页选择指纹，或在锁屏按 F8。",
        "enrolled": "已录入。登录页选择指纹登录，或在锁屏按 F8。删除会移除本机账户在此设备上的全部指纹。",
        "removed": "已确认删除。请使用本机密码登录。",
        "error": "未能确认操作结果。请检查设备和本机授权后重新检测。",
        "cancelled": "已停止操作，请重新检测以核对传感器状态。"
    }
    pending = None
    next_action = None

    def display(state):
        nonlocal next_action
        row.set_subtitle(messages[state])
        next_action = {"available": "enroll", "removed": "enroll", "enrolled": "delete"}.get(state)
        button.set_visible(next_action is not None)
        button.set_label("删除指纹" if next_action == "delete" else "录入指纹")

    def start(action):
        nonlocal pending, next_action
        if pending is not None or not row.get_mapped():
            return
        pending = cancel = Gio.Cancellable()
        next_action = None
        button.set_label("取消")
        button.set_visible(action != "check")
        refresh.set_sensitive(False)
        row.set_subtitle("正在检测…" if action == "check" else "请按系统提示完成本机密码验证…")

        def finish(state):
            nonlocal pending
            if pending is cancel:
                pending = None
                refresh.set_sensitive(True)
                if row.get_mapped():
                    display("cancelled" if cancel.is_cancelled() else state)
                else:
                    button.set_visible(False)

        def notice(text):
            if pending is cancel and not cancel.is_cancelled():
                row.set_subtitle(text)

        def worker():
            try:
                state = perform(action, cancel, lambda text: GLib.idle_add(notice, text))
            except Exception:
                state = "absent" if action == "check" else "error"
            GLib.idle_add(finish, state)

        threading.Thread(target=worker, daemon=True).start()

    def clicked(_):
        if pending:
            pending.cancel()
        elif next_action == "enroll":
            start("enroll")
        elif next_action == "delete":
            dialog = Adw.MessageDialog.new(row.get_root(), "删除此设备上本账户的所有指纹？",
                                          "删除后只能用本机密码登录和解锁。")
            dialog.add_response("cancel", "取消")
            dialog.add_response("delete", "删除指纹")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.connect("response", lambda _, response: start("delete") if response == "delete" else None)
            dialog.present()

    button.connect("clicked", clicked)
    refresh.connect("clicked", lambda _: start("check"))
    row.connect("map", lambda _: start("check"))
    row.connect("unmap", lambda _: pending.cancel() if pending else None)
    return box


if __name__ == "__main__":
    try:
        ready = len(sys.argv) == 2 and sys.flags.isolated and probe(sys.argv[1])
    except Exception:
        ready = False
    raise SystemExit(0 if ready else 1)
