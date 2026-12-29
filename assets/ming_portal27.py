"""Per-user Flatpak policy, portal decisions, and per-document revocation.

Never write a global override, grant a filesystem, remove another application's
decision, or equate a portal decision with a native X11 restriction.
"""
import configparser
import os
import re
import subprocess
import xml.etree.ElementTree as ET

import ming_permissions27 as access

PORTALS = {
    "camera": ("devices", "camera", "Camera"),
    "microphone": ("devices", "microphone", "Device"),
    "location": ("location", "location", "Location"),
    "notifications": ("notifications", "notification", "Notification"),
    "background": ("background", "background", "Background"),
}
STATIC = {
    "network": ("shared", "network", "--share=network", "--unshare=network"),
    "audio": ("sockets", "pulseaudio", "--socket=pulseaudio", "--nosocket=pulseaudio"),
}
FILES = ("xdg-documents", "xdg-download", "xdg-pictures", "xdg-videos", "xdg-music", "xdg-desktop")
SERVICE = "org.freedesktop.impl.portal.PermissionStore"
OBJECT = "/org/freedesktop/impl/portal/PermissionStore"
DOCUMENTS = "org.freedesktop.portal.Documents"


def flatpak(*options):
    if os.getuid() == 0 or os.getuid() != os.geteuid():
        raise PermissionError("请在普通桌面会话管理个人权限。")
    result = subprocess.run(["/usr/bin/flatpak", *options], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12,
                            env=dict(os.environ, LC_ALL="C.UTF-8"))
    if result.returncode or len(result.stdout) > 2 * 1024 * 1024:
        raise ValueError("无法核实 Flatpak 配置，请刷新后重试。")
    return result.stdout.decode("utf-8")


def applications():
    result = {}
    errors = 0
    for installation in ("--system", "--user"):
        try:
            lines = flatpak("list", installation, "--app", "--columns=application,name")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            errors += 1
            continue
        for line in lines.splitlines():
            app, _, name = line.partition("\t")
            if access.APP_ID.fullmatch(app) and len(app) <= 255:
                result[app] = name[:100] if name and name.isprintable() else app
    if errors == 2:
        raise ValueError("无法读取已安装的 Flatpak 应用。")
    return result


def require_app(app):
    if not access.APP_ID.fullmatch(app) or app not in applications():
        raise ValueError("应用已被移除或身份不明确，请刷新列表。")


def fields(section, key):
    return tuple(item for item in section.get(key, "").split(";") if item and not item.startswith("!"))


def effective(app):
    require_app(app)
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.read_string(flatpak("info", "--show-permissions", app))
    context = parser["Context"] if parser.has_section("Context") else {}
    return {key: fields(context, key) for key in ("shared", "sockets", "devices", "filesystems")}


def set_static(app, key, allow):
    if key not in STATIC or type(allow) is not bool:
        raise ValueError("不支持的沙盒操作。")
    require_app(app)
    group, resource, grant, revoke = STATIC[key]
    flatpak("override", "--user", grant if allow else revoke, app)
    if (resource in effective(app)[group]) != allow:
        raise ValueError("未能确认沙盒权限，请重新检查当前授权。")
    access.log_change(app, key, "allow" if allow else "deny")


def revoke_folder(app, directory):
    # Remove precisely one pre-existing XDG grant. Never write a caller path.
    if directory not in FILES or directory not in {
            value.split(":", 1)[0] for value in effective(app)["filesystems"]}:
        raise ValueError("目录授权已发生变化。")
    flatpak("override", "--user", "--nofilesystem=" + directory, app)
    if any(value.split(":", 1)[0] == directory for value in effective(app)["filesystems"]):
        raise ValueError("未能确认目录授权已移除。")
    access.log_change(app, "file", "revoke")


class Portal:
    def __init__(self):
        import dbus
        self.bus = dbus.SessionBus(private=True)
        self.store = dbus.Interface(self.bus.get_object(SERVICE, OBJECT, introspect=False), SERVICE)

    def close(self):
        self.bus.close()

    def available(self):
        import dbus
        target = self.bus.get_object("org.freedesktop.portal.Desktop",
                                     "/org/freedesktop/portal/desktop", introspect=False)
        tree = dbus.Interface(target, "org.freedesktop.DBus.Introspectable").Introspect(timeout=4)
        if not tree or len(tree) > 512 * 1024:
            raise ValueError("未能识别桌面门户。")
        names = {child.attrib.get("name", "") for child in ET.fromstring(str(tree)).findall("interface")}
        return {key for key, (_, _, interface) in PORTALS.items()
                if "org.freedesktop.portal." + interface in names}

    def get(self, app, key):
        import dbus
        table, resource, _ = PORTALS[key]
        try:
            entries, _ = self.store.Lookup(table, resource, signature="ss", timeout=3)
        except dbus.DBusException as exc:
            if exc.get_dbus_name() != "org.freedesktop.portal.Error.NotFound":
                raise
            return ()
        return tuple(str(item) for item in entries.get(app, []))

    def change(self, app, key, decision):
        import dbus
        require_app(app)
        if decision not in ("deny", "ask", "allow") or key not in PORTALS:
            raise ValueError("不支持的门户权限。")
        table, resource, _ = PORTALS[key]
        if decision == "ask":
            if self.get(app, key):
                self.store.DeletePermission(table, resource, app, signature="sss", timeout=5)
            expected = ()
        else:
            if key == "location":
                if decision != "deny":
                    raise ValueError("请在使用定位时由系统确认位置精度。")
                expected = ("NONE", "0")
            else:
                expected = ("yes" if decision == "allow" else "no",)
            self.store.SetPermission(table, True, resource, app, dbus.Array(expected, signature="s"),
                                     signature="sbssas", timeout=5)
        if self.get(app, key) != expected:
            raise ValueError("未能确认权限设置。")
        access.log_change(app, key, "reset" if decision == "ask" else decision)

    def _documents(self):
        import dbus
        return dbus.Interface(self.bus.get_object(DOCUMENTS, "/org/freedesktop/portal/documents",
                                                   introspect=False), DOCUMENTS)

    def documents(self, app):
        result = {}
        for doc, name in self._documents().List(app, signature="s", timeout=4, byte_arrays=True).items():
            if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(doc)):
                value = os.fsdecode(bytes(name).rstrip(b"\0"))
                if os.path.isabs(value) and value.isprintable():
                    result[str(doc)] = value
        return result

    def revoke(self, app, doc, expected):
        require_app(app)
        if self.documents(app).get(doc) != expected:
            raise ValueError("授权已更新，请刷新列表。")
        documents = self._documents()
        name, grants = documents.Info(doc, signature="s", byte_arrays=True, timeout=4)
        permissions = grants.get(app)
        if not permissions or os.fsdecode(bytes(name).rstrip(b"\0")) != expected:
            raise ValueError("文件身份或授权已变化。")
        documents.RevokePermissions(doc, app, permissions, signature="ssas", timeout=5)
        if doc in self.documents(app):
            raise ValueError("未能确认文档授权已撤回。")
        access.log_change(app, "file", "revoke")
