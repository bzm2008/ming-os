"""One isolated wrapper invocation. Runner supplies only private synthetic paths."""
import builtins
import os
import sys
import time

_, script, lib, case, parent_start = sys.argv
assert sys.flags.isolated and os.getuid() and os.getuid() == os.geteuid()
home = os.environ["HOME"]
variable = "MING_ESR_DOWNLOAD_PORTAL"
assert os.environ[variable] == "1000/f123"
actions = []
uid = str(os.getuid())
class TestPath(list):
    def insert(self, where, item):
        if item == "/usr/local/lib/ming-os":
            item = lib
        return super().insert(where, item)
sys.path = TestPath(sys.path)

def forbid(event, args):
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.posix_spawn", "os.system", "os.fork")):
        raise SystemExit("unexpected external action " + event)
sys.addaudithook(forbid)

def notify(command, **options):
    assert command[0] == "/usr/bin/notify-send"
    actions.append("notify")

def simulate(routes):
    from pathlib import Path
    from types import SimpleNamespace
    directory = Path(home)/"volume"
    info = directory.stat()
    root = routes.storage.Root(directory, info.st_dev, info.st_ino, 2048*routes.MIB, 1500*routes.MIB, True, True)
    ident = "626b7786-5e87-4c2f-847d-768650b14f22"
    target = routes.Target(ident, root, 1, True)
    def targets(where):
        assert str(where) == home
        actions.append("target")
        return [target]
    routes.targets = targets
    os.fstatvfs = lambda fd: SimpleNamespace(f_bavail=1500, f_frsize=routes.MIB, f_flag=0)
    mount = Path("/run/user") / uid / "doc"
    routes.storage.mounts = lambda: {mount: ("0:1", "/", "fuse.portal", ())}
    original_directory = routes._directory
    original_stat = Path.stat
    Path.stat = lambda path, *a, **kw: info if path == mount else original_stat(path, *a, **kw)
    def resolve(path):
        if path == mount / "aa11" / "Ming Downloads":
            actions.append("exposed")
            return original_directory(directory / "Ming Downloads")
        return original_directory(path)
    routes._directory = resolve

    class Portal:
        def Get(self, name, prop, **options):
            assert prop == "version"
            return 4
        def AddFull(self, fds, flags, recipient, permissions, **options):
            assert flags == 9 and not recipient and not permissions
            assert os.path.samestat(os.fstat(fds[0]), (directory / "Ming Downloads").stat())
            actions.append("portal")
            return ["aa11"], {}
        def GetMountPoint(self, **options):
            return os.fsencode(mount) + b"\0"
    sys.modules["dbus"] = SimpleNamespace(
        SessionBus=lambda: SimpleNamespace(get_object=lambda *a, **kw: Portal()),
        Interface=lambda obj, *a: obj, types=SimpleNamespace(UnixFd=lambda fd: fd))

original_import = builtins.__import__
configured = False
def controlled_import(name, *args, **kw):
    global configured
    mod = original_import(name, *args, **kw)
    if name == "subprocess":
        mod.Popen = notify
    if name == "ming_storage_routes" and not configured:
        assert mod.__file__ == lib + "/ming_storage_routes.py"
        assert variable not in os.environ
        configured = True
        if case == "enabled":
            simulate(mod)
        else:
            def unexpected(*a):
                raise SystemExit("unexpected disk discovery")
            mod.targets = unexpected
    return mod
builtins.__import__ = controlled_import

def capture(path, args):
    end = time.perf_counter_ns()
    assert configured and path == "/usr/bin/firefox-esr" and args == ["firefox-esr", "--class", "ming-browser", "about:blank"]
    if case == "enabled":
        assert os.environ.get(variable) == uid + "/aa11", actions
        assert actions == ["target", "target", "target", "portal", "exposed", "target"], actions
    elif case in ("malformed", "symlink", "writable", "untrusted", "hardlink", "bad_uuid"):
        assert os.environ.get(variable) == "ask" and actions == ["notify"], actions
    else:
        assert variable not in os.environ and not actions, actions
    suspects = ("secrets", "hashlib", "subprocess", "tempfile", "mimetypes", "xml.etree.ElementTree")
    print(end - int(parent_start), end - start, ",".join(m for m in suspects if m in sys.modules) or "-")
    raise SystemExit(0)

os.execv = capture
sys.argv = [script, "--class", "ming-browser", "about:blank"]
start = time.perf_counter_ns()
with open(script, "rb") as stream:
    exec(compile(stream.read(), script, "exec"), {"__file__": script, "__name__": "__main__"})
raise SystemExit("did not execute browser")
