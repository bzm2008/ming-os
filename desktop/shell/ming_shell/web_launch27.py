"""Enable the legacy WebKitGTK web-process sandbox for selected native desktops.

Only the child launch environment is changed. This does not confine the
native parent process, grant network access or change desktop activation.
"""
import os


ENTRIES = {
    "/usr/share/applications/InkNote.desktop": "inknote",
    "/usr/share/applications/NoteBoard.desktop": "noteboard",
    "/usr/share/applications/NoteGen.desktop": "note-gen",
    "/usr/share/applications/Handy.desktop": "handy",
    "/usr/share/applications/vibe.desktop": "vibe",
}
FORCE = "WEBKIT_FORCE_SANDBOX"
DISABLE = "WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS"


def context(info, gio):
    path = getattr(info, "get_filename", lambda: None)()
    program = ENTRIES.get(path)
    if not program:
        return None
    if (info.get_executable() not in (program, "/usr/bin/" + program)
            or info.get_boolean("DBusActivatable") or os.path.realpath(path) != path):
        raise ValueError("应用启动入口已变化，请在商店检查版本和来源。")
    launch = gio.AppLaunchContext.new()
    launch.unsetenv(DISABLE)
    launch.setenv(FORCE, "1")
    state = [line for line in launch.get_environment()
             if line.startswith((FORCE + "=", DISABLE + "="))]
    if state != [FORCE + "=1"]:
        raise ValueError("无法启用网页内容隔离，已停止打开应用。")
    return launch


def open_desktop(info, gio, files):
    # A failure must never trigger a second, less protected launch.
    return info.launch(files, context(info, gio))
