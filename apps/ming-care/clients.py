"""Reuse Ming Shell's EWMH client enumeration and close protocol. Never signal PIDs."""
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import sys

from metrics import process
from storage import CareError


@dataclass(frozen=True)
class Client:
    xid: int
    pid: int
    app: str
    hung: bool
    closable: bool


@lru_cache(maxsize=1)
def shell():
    for path in ("/usr/lib/ming-os", "/usr/local/lib/ming-os"):
        if (Path(path) / "ming_shell/dock.py").is_file():
            sys.path.append(path)
            break
    try:
        from ming_shell import dock, dock_model, x11
        return dock._xlib(), dock, dock_model, x11
    except ImportError:
        return None, None, None, None


def windows(close=None):
    lib, dock, model, x11 = shell()
    display = lib.XOpenDisplay(None) if lib else None
    if not display:
        return None
    result = []
    try:
        with x11._XErrorTrap(lib, display):
            delete = dock._intern(display, lib, "WM_DELETE_WINDOW")
            for window in dock.read_windows(display, lib):
                if not model.is_dockable(window):
                    continue
                def prop(name):
                    return dock.get_property(display, lib, window.xid, name)[2]
                pid = (prop("_NET_WM_PID") or [None])[0]
                if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
                    continue
                app = window.wm_class or window.wm_instance
                item = Client(window.xid, pid, app, prop("_MING_WM_HUNG") == [1],
                              bool(delete and delete in prop("WM_PROTOCOLS")))
                if close and item == close:
                    if item.closable and dock.send_close_window(item.xid, display=display, lib=lib):
                        return True
                    return False
                result.append(item)
        return False if close else result
    finally:
        lib.XCloseDisplay(display)


def request_close(item, task, lookup=process, dispatch=windows):
    current = lookup(Path("/proc") / str(item.pid))
    if (not current or not task or task.pid != item.pid or task.uid != os.getuid()
            or item.pid in (1, os.getpid(), os.getppid()) or not item.closable
            or task.identity != current.identity or not dispatch(item)):
        raise CareError("窗口状态已变化或不支持正常关闭，请刷新后重试。")


# Only installed applications from the system directory. Never replay argv or a window title.
REOPEN = {
    "firefox": "firefox-esr", "firefox-esr": "firefox-esr", "org.gnome.texteditor": "org.gnome.TextEditor",
    "vlc": "vlc", "mpv": "mpv", "ming-store": "ming-store", "ming-settings": "ming-settings",
    "ming-files": "ming-files", "ming-care": "ming-care", "ming-backup": "ming-backup",
    "ming-recorder": "ming-recorder", "ming-updates": "ming-updates", "ming-calculator": "ming-calculator",
    "org.gnome.calculator": "org.gnome.Calculator", "libreoffice-writer": "libreoffice-writer",
    "libreoffice-calc": "libreoffice-calc", "libreoffice-impress": "libreoffice-impress",
    "org.gnome.evince": "org.gnome.Evince", "chromium": "chromium",
}


def desktop_file(item):
    key = REOPEN.get(item.app.casefold())
    if key:
        path = Path("/usr/share/applications") / (key + ".desktop")
        if path.is_file():
            return str(path)
    return None
