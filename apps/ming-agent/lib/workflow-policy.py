"""Ask the session Sentinel about one user-selected file. No path in argv."""
import json
import os
import re
import sys


def allowed(data, bus):
    import dbus
    if not isinstance(data, dict) or set(data) != {"operation", "path", "bytes", "sha256"}:
        return False
    operation, path = data["operation"], data["path"]
    if (operation not in ("file.write", "file.delete") or not os.path.isabs(path)
            or not path.lower().endswith(".docx") or len(path) > 2048
            or any(not c.isprintable() for c in path)
            or type(data["bytes"]) is not int or not 0 < data["bytes"] <= 350000
            or not re.fullmatch("[0-9a-f]{64}", data["sha256"])):
        return False
    service = "os.ming.Sentinel1"
    proxy = bus.get_object(service, "/os/ming/Sentinel1")
    args = {"path": path, "bytes": dbus.UInt32(data["bytes"]), "sha256": data["sha256"]}
    if operation == "file.delete":
        args.update(is_directory=dbus.Boolean(False), entry_count=dbus.UInt32(1))
    ok, changes = dbus.Interface(proxy, service).RequestPermission(
        operation, dbus.Dictionary(args, signature="sv"), timeout=119)
    return bool(ok) and not changes


if __name__ == "__main__":
    try:
        import dbus
        data = sys.stdin.buffer.read(16385)
        if len(data) <= 16384 and allowed(json.loads(data), dbus.SessionBus()):
            print("allowed")
            sys.exit(0)
    except Exception:
        pass
    sys.exit(1)
