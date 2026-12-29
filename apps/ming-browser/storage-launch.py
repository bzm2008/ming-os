#!/usr/bin/python3 -I
"""Use an ephemeral document portal directory for managed ESR downloads.

Accept no path from the environment, the desktop file or web content. Only
the fixed directory and access already held by this ordinary user are exported.
No sharing with sandboxed applications, no persistent export or profile edits.
"""
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

LIB = Path("/usr/local/lib/ming-os")
sys.path.insert(0, str(LIB))
VARIABLE = "MING_ESR_DOWNLOAD_PORTAL"
INTERFACE = "org.freedesktop.portal.Documents"


def export(folder, home):
    import dbus
    import ming_storage_routes as routes

    # Handle only a single flat, non-hidden browser download folder. Refuse
    # existing links, shared entries, nested mounts and special files.
    with os.scandir(folder.directory) as entries:
        for index, entry in enumerate(entries):
            if index >= 8192:
                raise ValueError("文件过多，无法快速核对下载目录。")
            info = entry.stat(follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or info.st_dev != folder.target.root.device):
                raise ValueError("下载目录有链接、子目录或异常文件。")
    folder.verify(home, 128 * routes.MIB)
    bus = dbus.SessionBus()
    obj = bus.get_object(INTERFACE, "/org/freedesktop/portal/documents", introspect=False)
    props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
    if int(props.Get(INTERFACE, "version", signature="ss", timeout=4)) < 4:
        raise ValueError("当前文件门户不支持目录。")
    portal = dbus.Interface(obj, INTERFACE)
    directory = os.open(".", os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder.directory)
    try:
        # reuse_existing | export_directory. Do not set the persistent bit.
        ids, _ = portal.AddFull([dbus.types.UnixFd(directory)], 1 | 8, "", [],
                                signature="ahusas", timeout=6)
    finally:
        os.close(directory)
    doc_id, = ids
    if not re.fullmatch("[a-f0-9]{1,16}", str(doc_id)):
        raise ValueError("文件门户返回异常。")
    mount = Path("/run/user") / str(os.getuid()) / "doc"
    reported = os.fsdecode(bytes(portal.GetMountPoint(timeout=4)).rstrip(b"\0"))
    if reported != str(mount) or not routes.storage.mounts().get(mount, ("", "", "", ()))[2].startswith("fuse"):
        raise ValueError("文件门户未正确挂载。")
    path = mount / str(doc_id) / folder.path.name
    with routes._directory(path) as exposed:
        if os.fstat(exposed).st_dev != mount.stat().st_dev:
            raise ValueError("文件门户目标已变化。")
    folder.verify(home, 128 * routes.MIB)
    return f"{os.getuid()}/{doc_id}"


def preference(home, routes):
    if not routes.policy(home)["enabled"]:
        return None
    with routes.lease(home, "browser", 128 * routes.MIB) as folder:
        if not folder or folder.path.name != "Ming Downloads":
            raise ValueError("授权位置已变化。")
        return export(folder, home)


def main():
    os.environ.pop(VARIABLE, None)
    if os.getuid() != os.geteuid() or not os.getuid():
        return 1
    try:
        import ming_storage_routes as routes
        value = preference(Path.home(), routes)
    except Exception:
        # Opening a browser must not require a second disk or a session bus.
        # Preserve the native save dialog instead of defaulting to a new disk.
        value = "ask"
        try:
            subprocess.Popen(["/usr/bin/notify-send", "若蘅 · 请确认下载位置",
                              "授权盘或文件门户不可用，可能已离线或空间不足。请手动选择位置，恢复后重启若蘅。"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    if value:
        os.environ[VARIABLE] = value
    os.execv("/usr/bin/firefox-esr", ["firefox-esr", *sys.argv[1:]])


if __name__ == "__main__":
    sys.exit(main())
