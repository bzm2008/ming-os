"""One unprivileged installed guest. Activate real controls; never interact with vendor content."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import select
import stat
import sys
import time

ENTRY = Path("/usr/local/lib/ming-qa-domestic/portable_guest.py")
CENTER = "/usr/local/lib/ming-os/ming-compat/center.py"
HOME = Path("/home/mingtester")
MEDIA = Path("/run/mingdom27")
MANUAL = "MingLocalFixture"
MANUAL_RAN = HOME / ".cache/ming-fixture-unexpected-launch"
LOADER_LINK = "runtime/default/lib64/ld-linux-x86-64.so.2"
SYSTEM_LOADER = Path("/lib64/ld-linux-x86-64.so.2")
CANONICAL_LOADER = Path("/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
PRODUCTS = {
    "saber": ("Saber", "Saber（手写笔记）", "AppImage · 课堂手写笔记与草图", "usr/bin/saber"),
    "localsend": ("LocalSend", "LocalSend（局域网互传）", "AppImage · 同一网络下发送文件与文字", "localsend_app"),
}
PHASES = {
    "old": ("session", "local-preview", "local-installed", "launched", "closed", "done"),
    "new": ("session", "card", "preview", "cancelled", "review", "approved", "updated", "disconnected", "done"),
    "reopen": ("session", "card", "current", "launched", "closed", "done"),
    "remove": ("session", "card", "removal", "removed", "done"),
}
MANUAL_EVENTS = ("session", "manual-preview", "manual-installed", "manual-source", "manual-removed", "done")
# Surface only a fixed reason from the delivered GTK error UI. Never keep
# an upstream response, arbitrary label, user filename or a temporary URL.
TRANSFER_FAILURES = {
    "无法核对官方发布记录，请稍后重试。": "metadata-unavailable",
    "官方发布版本或资产已变更，请等待重新核验。": "metadata-rejected",
    "下载重定向不符合官方发行路径。": "redirect-rejected",
    "官方安装包不可用或大小不符。": "payload-rejected",
    "下载超时。": "transfer-timeout",
    "下载中断，安装包不完整。": "transfer-incomplete",
    "安装包 SHA256 核验失败。": "transfer-digest",
    "无法确认结果，请检查网络、安装盘和兼容中心。": "transfer-unconfirmed",
}
ERRORS = tuple(TRANSFER_FAILURES.values()) + ("system-loader", "source-mismatch", "manual-control", "identity", "network", "runtime-mode", "no-window", "not-private", "launch-path", "not-readonly",
          "preflight", "readback", "changed", "card-missing", "detail-panel", "version-panel", "update-notice", "panel", "no-carrier", "not-updated", "not-removed",
          "unknown", "no-exit", "cleanup", "no-click", "no-process-observed", "process-lost",
          "no-window-pid", "not-viewable", "undersized", "unstable-window", "not-painted", "pid-changed", "unexpected-launch", "cancel-failed", "unsafe-process", "state")
MARKER = HOME / "Saber-保留测试.md"
CONTENT = "合成课堂笔记 · 27\n第一节  0123456789\n".encode()


def require(ok, reason="state"):
    if not ok:
        raise RuntimeError(reason)


def steps(app):
    return {"manual": MANUAL_EVENTS, **PHASES} if app == "localsend" else PHASES


def marker_file(pair):
    return HOME / "LocalSend-保留测试.md" if pair["app"] == "localsend" else MARKER


def media_file(pair, phase):
    return MEDIA / ((MANUAL if phase == "manual" else pair["name"]) + ".AppImage")


def source_visible(text, plan):
    return (f"更新来源 · GitHub / {plan['repository']}" in text.splitlines()
            and f"当前 {plan['old']['tag'][1:]} · 可更新到 {plan['new']['tag'][1:]}" in text.splitlines()
            and "没有已验证的更新来源" not in text)


def manual_state(plan, present):
    digest = plan["manual"]["sha256"]
    root = HOME / ".local/opt/appimages/managed" / digest
    record = root / "metadata.json"
    file = root / (digest + ".AppImage")
    desktop = HOME / ".local/share/applications" / ("ming-appimage-" + digest + ".desktop")
    require(not os.path.lexists(MANUAL_RAN), "unexpected-launch")
    if not present:
        require(not any(os.path.lexists(p) for p in (record, file, desktop)), "manual-control")
        return
    for path in (record, file, desktop):
        info = path.lstat()
        require(path.resolve() == path and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_nlink == 1 and not info.st_mode & 0o022, "manual-control")
    require(hash_file(file) == digest and json.loads(record.read_bytes()) == dict(
                name=MANUAL, size=plan["manual"]["size"], schema=1, sha256=digest, app_id=digest, architecture="amd64")
            and "Exec=/usr/local/bin/ming-appimage-installer run " + digest in desktop.read_text().splitlines(),
            "manual-control")


def paths(pair):
    identity = pair["old"]["sha256"]
    root = HOME / ".local/opt/appimages/managed" / identity
    desktop = HOME / ".local/share/applications" / ("ming-appimage-" + identity + ".desktop")
    return dict(meta=root / "metadata.json", desktop=desktop,
                **{k: root / (pair[k]["sha256"] + ".AppImage") for k in ("old", "new")})


def guarded(build, name):
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform == "linux"
            and Path(__file__).resolve() == Path(__file__) == ENTRY and os.getuid() == os.geteuid() >= 1000
            and pwd.getpwuid(os.getuid()).pw_name == "mingtester" and Path.home() == HOME == HOME.resolve()
            and name in PRODUCTS and not Path("/run/live").exists()
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == "MingQAPortable"
            and Path("/etc/ming-ota-slot").read_text().strip() == "A", "identity")
    for file in (ENTRY, ENTRY.with_name("plan.json"), ENTRY.with_name("domestic_guest.py"),
                 ENTRY.with_name("publisher_guest.py"), Path(CENTER), Path("/usr/local/bin/ming-store")):
        require(file.resolve() == file and file.is_file() and file.stat().st_uid == 0
                and not file.stat().st_mode & 0o022, "identity")
    phase = (dmi / "product_version").read_text().strip()
    pair = json.loads(ENTRY.with_name("plan.json").read_bytes())
    account = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(phase in steps(name) and pair["app"] == name and pair["name"] == PRODUCTS[name][0]
            and pair["mode"] in ("fuse", "extract")
            and account["source_commit"] == pair["commit"] and account["build_id"] == build
            and account["architecture"] == "amd64" and account["release_eligible"] is True
            and account["profile"] == "release-candidate" and account["version"] == "27.0.0"
            and account["xiahai_included"] is False, "identity")
    return phase, pair


def hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def apps():
    result = set()
    names = {pair["app"], pair["app"] + ".appimage", Path(PRODUCTS[pair["app"]][3]).name,
             *(pair[k]["sha256"] + ".appimage" for k in ("old", "new"))}
    if "manual" in pair:
        names.add(pair["manual"]["sha256"] + ".appimage")
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if entry.stat().st_uid != os.getuid():
                    continue
                exe = Path(os.readlink(entry / "exe"))
                if exe.name.lower() in names:
                    result.add(int(entry.name))
                elif exe.name == "AppRun" and any(
                        b"APPIMAGE=" + bytes(paths(pair)[k]) in (entry / "environ").read_bytes().split(b"\0")
                        for k in ("old", "new")):
                    result.add(int(entry.name))
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                pass
    return result


def offline():
    return set(os.listdir("/sys/class/net")) == {"lo"}


def installed(stage):
    files = paths(pair)
    for k, file in files.items():
        if stage is None or k not in (stage, "meta", "desktop"):
            require(not os.path.lexists(file), "changed")
            continue
        info = file.lstat()
        require(file.resolve() == file and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_nlink == 1 and not info.st_mode & 0o022, "readback")
    if stage:
        active = pair[stage]
        meta = json.loads(files["meta"].read_bytes())
        require(meta["schema"] == 1 and meta["app_id"] == pair["old"]["sha256"] and meta["name"] == pair["name"]
                and files[stage].stat().st_size == meta["size"] == active["size"]
                and hash_file(files[stage]) == meta["sha256"] == active["sha256"]
                and files[stage].stat().st_mode & 0o100 and
                ("Exec=/usr/local/bin/ming-appimage-installer run " + meta["app_id"]) in
                files["desktop"].read_text().splitlines(), "readback")
    require(not list((HOME / ".cache").glob("ming-portable-*")), "cleanup")


def launch_mode(executable, root, mount, mode, uid, app="saber"):
    """Require a real RO FUSE mount or a private extraction tree, never infer from CLI flags."""
    require(app in PRODUCTS and executable == root / PRODUCTS[app][3] and executable.resolve() == executable
            and root.is_absolute() and root.resolve() == root and root not in (Path("/"), HOME, Path("/tmp")),
            "launch-path")
    if mode == "fuse":
        require(mount["target"] == str(root) and mount["fstype"].startswith("fuse")
                and "ro" in mount["options"].split(","), "not-readonly")
    else:
        require(mode == "extract" and not mount["fstype"].startswith("fuse"), "runtime-mode")
        info = root.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o077, "not-private")
        for path in (executable, *(p for p in executable.parents if root in p.parents)):
            info = path.lstat()
            require(info.st_uid == uid and not info.st_mode & 0o022, "not-private")
    return stat.S_IMODE(root.stat().st_mode)


# Only these scalar diagnostics can leave the disposable VM. Path strings, argv,
# environment contents and pixels stay in memory. Absence is not proof of exit.
FLAGS = frozenset("""
    clicked manager_seen container_seen executable_seen unreadable same_uid fresh_pid
    payload_env appdir_env exact_inode executable_hash same_start stable_identity
    wmctrl_pid x11_pid x11_visible x11_bounds x11_brand x11_painted
    process_lost single_arg direct_child exit_observed extract_requested image_env_seen elf_candidate
""".split())
COUNTS = {"manager_pid": 2**24, "container_pid": 2**24, "application_pid": 2**24, "exit_code": 255,
          "exit_signal": 127, "max_width": 65535, "max_height": 65535, "samples": 4096}
REQUIRED = frozenset("""
    clicked executable_seen same_uid fresh_pid payload_env appdir_env exact_inode executable_hash
    same_start stable_identity x11_pid x11_visible x11_bounds x11_brand x11_painted
""".split())


def report_fields(fields):
    require(type(fields) is dict and all(
        type(v) is bool if key in FLAGS else key in COUNTS and type(v) is int and 0 <= v <= COUNTS[key]
        for key, v in fields.items()), "readback")
    return fields


def verified_launch(data, pid):
    return (report_fields(data).get("application_pid") == pid and type(pid) is int and 1 < pid < 2**24
            and all(data.get(key) is True for key in REQUIRED))


def failure_code(data):
    if not data.get("clicked"):
        return "no-click"
    if data.get("process_lost") and not data.get("x11_pid"):
        return "process-lost"
    if not any(data.get(k) for k in ("manager_seen", "container_seen", "elf_candidate", "executable_seen")):
        return "no-process-observed"
    for key, code in (("executable_seen", "no-window"), ("x11_pid", "no-window-pid"),
                      ("x11_visible", "not-viewable"), ("x11_bounds", "undersized"),
                      ("stable_identity", "unstable-window"), ("x11_painted", "not-painted")):
        if not data.get(key):
            return code
    return "no-window"


def process_stat(proc):
    # /proc/PID/stat fields 3 onwards. comm may contain spaces and parentheses.
    fields = (proc / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    return int(fields[19]), int(fields[1]), fields[0] == b"Z", int(fields[49])


def exit_fields(status):
    result = {"exit_observed": True}
    if os.WIFEXITED(status):
        result["exit_code"] = os.WEXITSTATUS(status)
    elif os.WIFSIGNALED(status):
        result["exit_signal"] = os.WTERMSIG(status)
    return result


def painted(image):
    # Same content threshold as vm27/ab_guest. Exclude borders and decorations.
    width, height = image.size
    inner = image.crop((20, 50, width-20, height-18)).convert("L")
    hist = inner.histogram()
    minimum = max(180, inner.width * inner.height // 1400)
    return sum(hist[:120]) > minimum and sum(hist[150:]) > minimum


class Launch:
    """Observe the original clicked handler, never replace it or synthesize a launch."""
    def __init__(self, stage, button):
        from Xlib import display
        self.display = display.Display()
        self.stage = stage
        self.data = base.data["launch"] = {}
        self.initial = {int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()}
        self.seen = {}
        self.checked = {}
        self.started = time.monotonic()
        self.finished = False
        self.container = paths(pair)[stage]
        self.package = self.container.stat()
        self.desktop_digest = hash_file(paths(pair)["desktop"])
        self.expected = b"/usr/local/bin/ming-appimage-installer\0run\0" + pair["old"]["sha256"].encode()
        button.connect_after("clicked", self.clicked)
        ui.click(button)

    def clicked(self, _button):
        self.data["clicked"] = True
        self.fast_tick()

    def fast_tick(self):
        # Observe short-lived Python helpers or an AppImage runtime that exits
        # before the usual GTK polling interval. Never reap the product's child.
        if self.finished or time.monotonic()-self.started > 8:
            return False
        if self.data.get("clicked"):
            try:
                self.sample()
            except (OSError, ValueError):
                self.data["unreadable"] = True
        return True

    def sample(self):
        info = self.data
        info["samples"] = info.get("samples", 0) + 1
        candidates = set(self.seen)
        for file in Path("/proc/self/task").glob("*/children"):
            try:
                candidates.update(map(int, file.read_bytes().split()))
            except OSError:
                continue
        # Descendants and previously known AppImage children are hints only.
        for parent in tuple(candidates):
            try:
                candidates.update(map(int, Path(f"/proc/{parent}/task/{parent}/children").read_bytes().split()))
            except OSError:
                continue
        live = set()
        for pid in sorted(candidates - self.initial):
            proc = Path("/proc") / str(pid)
            try:
                if proc.stat().st_uid != os.getuid():
                    continue
                start, ppid, zombie, status = process_stat(proc)
                if self.seen.get(pid, start) != start:
                    continue
                if zombie:
                    if pid in self.seen:
                        info.update(exit_fields(status))
                    continue
                exe = (proc / "exe").stat()
                if os.path.samestat(exe, self.package):
                    info.update(container_seen=True, container_pid=pid)
                    if b"--appimage-extract-and-run" in (proc / "cmdline").read_bytes().split(b"\0"):
                        info["extract_requested"] = True
                elif (proc / "cmdline").read_bytes().rstrip(b"\0").endswith(self.expected):
                    info.update(manager_seen=True, manager_pid=pid)
                elif pid in self.seen or ppid in self.seen:
                    if not self.probe_elf(proc, start, exe):
                        continue
                else:
                    continue
                if ppid == os.getpid():
                    info["direct_child"] = True
                self.seen[pid] = start
                live.add(pid)
            except PermissionError:
                info["unreadable"] = True
            except (FileNotFoundError, ProcessLookupError):
                continue
        info["process_lost"] = bool(self.seen and not live)

    def probe_elf(self, proc, start, exe):
        # Check the actual process even if it never creates an X11 client.
        # Only descendants or same-uid candidates from the installed app qualify.
        key = (proc.name, start, exe.st_dev, exe.st_ino)
        if key in self.checked:
            return self.checked[key]
        if b"APPIMAGE=" + bytes(self.container) not in (proc / "environ").read_bytes().split(b"\0"):
            return False
        self.data["image_env_seen"] = True
        if not 0 < exe.st_size <= 128 * 1024**2 or hash_file(proc / "exe") != pair[self.stage]["executable_sha256"]:
            self.checked[key] = False
            return False
        if not os.path.samestat(exe, (proc / "exe").stat()) or process_stat(proc)[0] != start:
            return False
        self.data.update(executable_seen=True, application_pid=int(proc.name))
        self.checked[key] = True
        return True

    def windows(self):
        from Xlib import X, error
        d = self.display
        clients = d.screen().root.get_full_property(d.intern_atom("_NET_CLIENT_LIST"), X.AnyPropertyType)
        if not clients:
            return
        for wid in list(clients.value)[:96]:
            try:
                w = d.create_resource_object("window", int(wid))
                prop = w.get_full_property(d.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
                if prop and prop.format == 32 and len(prop.value) == 1:
                    yield w, int(prop.value[0])
            except error.XError:
                continue

    def observe(self):
        from Xlib import X, error
        require(offline(), "network")
        if not self.data.get("clicked"):
            return None
        self.sample()
        pids = apps()
        windows = list(self.windows())
        for pid in pids:
            if pid in self.initial:
                continue
            proc = Path("/proc") / str(pid)
            try:
                start, _, zombie, _ = process_stat(proc)
                if zombie or proc.stat().st_uid != os.getuid():
                    continue
                exe = (proc / "exe").stat()
                if not os.path.samestat(exe, self.package):
                    self.data["elf_candidate"] = True
                    if self.probe_elf(proc, start, exe):
                        self.seen.setdefault(pid, start)
            except OSError:
                continue
        for w, pid in windows:
            # Identity is anchored to a fresh process, the exact installed
            # AppImage and its internal ELF, not a title, class or argv alias.
            if pid in self.initial or pid not in self.seen:
                continue
            proc = Path("/proc") / str(pid)
            try:
                start, _, zombie, _ = process_stat(proc)
                if zombie or start != self.seen[pid] or proc.stat().st_uid != os.getuid():
                    continue
                self.data.update(x11_pid=True, fresh_pid=True)
                if not self.probe_elf(proc, start, (proc / "exe").stat()):
                    continue
                if w.get_attributes().map_state != X.IsViewable:
                    continue
                self.data["x11_visible"] = True
                g = w.get_geometry()
                self.data["max_width"] = max(g.width, self.data.get("max_width", 0))
                self.data["max_height"] = max(g.height, self.data.get("max_height", 0))
                if not (320 <= g.width <= 4096 and 200 <= g.height <= 4096):
                    continue
                self.data["x11_bounds"] = True
                title = w.get_full_property(self.display.intern_atom("_NET_WM_NAME"), X.AnyPropertyType)
                text = bytes(title.value).decode("utf8", "replace") if title and title.format == 8 else ""
                brand = pair["app"] in (text + " " + str(w.get_wm_class()) + " " + str(w.get_wm_name())).casefold()
                if not brand:
                    continue
                self.data["x11_brand"] = True
                return pid, hex(w.id), g.width, g.height, start
            except (error.XError, FileNotFoundError, ProcessLookupError):
                continue
        return None

    def stopped(self):
        if apps() or self.data.get("unreadable"):
            return False
        for pid, start in tuple(self.seen.items()):
            try:
                tick, _, zombie, _ = process_stat(Path(f"/proc/{pid}"))
                if tick == start and not zombie:
                    return False
            except (FileNotFoundError, ProcessLookupError):
                pass
        return True

    def hidden_resident(self, pid, start):
        # Closing a tray app may hide the window without exiting. Never click
        # inside it, kill it or turn the test network on in this boot.
        from Xlib import X, error
        live = apps()
        if pid not in live:
            return False
        proc = Path(f"/proc/{pid}")
        try:
            clients = list(self.windows())
            if not clients:
                return False
            for window, owner in clients:
                if owner in live and window.get_attributes().map_state == X.IsViewable:
                    return False
            return (process_stat(proc)[0] == start and
                    hash_file(proc / "exe") == pair[self.stage]["executable_sha256"])
        except (OSError, error.XError):
            return False

    def drawn(self, pid, wid, width, height):
        from Xlib import X, error
        from PIL import Image
        try:
            w = self.display.create_resource_object("window", int(wid, 16))
            prop = w.get_full_property(self.display.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
            g = w.get_geometry()
            if (not prop or prop.format != 32 or list(prop.value) != [pid]
                    or w.get_attributes().map_state != X.IsViewable
                    or (g.width, g.height) != (width, height) or g.depth not in (24, 32)):
                return False
            raw = w.get_image(0, 0, width, height, X.ZPixmap, 0xffffffff)
            return bool(raw and len(raw.data) == width*height*4
                        and painted(Image.frombytes("RGB", (width, height), raw.data, "raw", "BGRX")))
        except error.XError:
            return False


# Only for a failed primary launch on a NIC-free boot. No diagnostic event
# contributes to launch success. No stderr bytes, filenames or free text leave
# this process, including on a parse error or timeout.
ERROR_CLASSES = {
    "loader": (b"error while loading shared libraries", b"cannot open shared object file", b"symbol lookup error"),
    "abi": (b"glibc_", b"glibcxx_", b"cxxabi_", b"undefined symbol", "未定义的符号".encode()),
    "undefined_symbol": (b"undefined symbol:", "未定义的符号".encode()),
    "shared_object_missing": (b"cannot open shared object file: no such file or directory",
                              "无法打开共享对象文件: 没有那个文件或目录".encode()),
    "fuse": (b"fuse:", b"fuse error", b"libfuse", b"fusermount", b"cannot mount appimage"),
    "extract": (b"failed to extract", b"error extracting", b"squashfs error", b"extraction failed"),
    "display": (b"cannot open display", b"failed to open display", b"unable to init gtk"),
    "graphics": (b"glx", b"egl", b"opengl", b"libgl error", b"failed to create gl context", b"mesa-loader"),
    "flutter": (b"flutter", b"dartvm", b"unhandled exception"),
    "denied": (b"permission denied", b"operation not permitted"),
    "invalid_cpu": (b"illegal instruction",),
    "space": (b"no space left on device",),
    "fatal": (b"segmentation fault", b"aborted", b"fatal error"),
}
LIBRARIES = ("libgtk-3", "libflutter_linux_gtk", "libayatana-appindicator3", "libwebkit2gtk-4.1",
             "libsecret-1", "libkeybinder-3.0", "libmpv", "libfuse", "libsqlite3", "libGL", "libEGL",
             "libgstreamer-1.0", "libstdc++", "libappindicator3", "libnotify", "libX11", "libfreetype")


ABI_FAMILIES = ("GLIBC", "GLIBCXX", "CXXABI", "GCC", "GOMP", "LIBATOMIC")
ABI_NODE = re.compile(r"\b(" + "|".join(ABI_FAMILIES) + r")_([0-9]{1,3}(?:\.[0-9]{1,3}){1,3})(?![.\w])")
SOURCES = ("os", "bundle", "unknown")


def missing_versions(raw):
    """Only an explicit loader version-not-found diagnostic qualifies.
    Emit the highest numeric node per family and path class; never the path.
    """
    found = {}
    for line in raw[:65536].decode("utf8", "replace").splitlines():
        if len(line) > 4096:
            continue
        for match in ABI_NODE.finditer(line):
            prefix = line[:match.start()]
            before = re.search(r"""(?:version|版本)\s*[`'“‘"]?$""", prefix)
            if not before or not re.match(r"""['’”"]?\s*(?:not found\b|未找到|没有找到|找不到)""", line[match.end():]):
                continue
            path = prefix[:before.start()].rstrip(" :").split(": ")[-1]
            source = "unknown"
            if re.fullmatch(r"/(?:usr/)?lib(?:64|/x86_64-linux-gnu)?/[^/ :]+[.]so(?:[.][0-9]+)*", path):
                source = "os"
            elif re.match(r"/tmp/(?:[.]mount_|appimage_extracted_)[^/]+/", path):
                source = "bundle"
            family, version = match.groups()
            key = f"missing_{family}_{source}"
            found[key] = max(found.get(key, []), list(map(int, version.split("."))))
    return found


def classify(raw):
    lower = raw[:65536].lower()
    result = {key: True for key, needles in ERROR_CLASSES.items() if any(n in lower for n in needles)}
    versions = missing_versions(raw)
    if versions:
        result.update(versions, abi=True)
    if result.get("loader") or result.get("shared_object_missing"):
        for lib in LIBRARIES:
            if lib.lower().encode() + b".so" in lower:
                result["loader_" + lib] = True
    return result


def control_fields(fields):
    flags = set(ERROR_CLASSES) | {"loader_" + lib for lib in LIBRARIES} | {
        "attempted", "pid_callback", "gio_signal", "exit_observed", "stderr_seen",
        "sample_capped", "timed_out", "unavailable"}
    nodes = {f"missing_{family}_{source}" for family in ABI_FAMILIES for source in SOURCES}
    require(type(fields) is dict and all(type(v) is bool if key in flags else
            (type(v) is list and 2 <= len(v) <= 4 and all(type(n) is int and 0 <= n <= 999 for n in v))
            if key in nodes else key in ("exit_code", "exit_signal") and type(v) is int and 0 <= v <= 255
            for key, v in fields.items()), "readback")
    return fields


def desktop_control(launch, result):
    require(Path(__file__) == ENTRY and sys.flags.isolated and sys.dont_write_bytecode
            and phase in ("old", "reopen") and offline() and os.getuid() == os.geteuid() >= 1000
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAPortable"
            and not result and launch.data.get("clicked") and launch.stopped(), "identity")
    from gi.repository import GLib, Gio
    installed(launch.stage)
    desktop = paths(pair)["desktop"]
    require(hash_file(desktop) == launch.desktop_digest, "changed")
    info = Gio.DesktopAppInfo.new_from_filename(str(desktop))
    command = "/usr/local/bin/ming-appimage-installer run " + pair["old"]["sha256"]
    require(info and info.should_show() and info.get_filename() == str(desktop)
            and info.get_commandline() == command and not info.get_boolean("DBusActivatable")
            and not info.get_boolean("Terminal") and offline() and launch.stopped(), "desktop")
    context = Gio.AppLaunchContext.new()
    pids, signals = [], []

    def launched(_ctx, app, data):
        if data and app.get_filename() == str(desktop):
            signals.append(data.unpack().get("pid"))

    context.connect("launched", launched)
    result["attempted"] = True
    readfd, writefd = os.pipe()
    try:
        try:
            with open(os.devnull, "r+b") as null:
                ok = info.launch_uris_as_manager_with_fds(
                    [], context, GLib.SpawnFlags.DO_NOT_REAP_CHILD, None, None,
                    lambda app, pid, *_: pids.append(pid), None, null.fileno(), null.fileno(), writefd)
        finally:
            os.close(writefd)
        require(ok and len(pids) == 1 and type(pids[0]) is int and pids[0] > 1, "desktop")
        result.update(pid_callback=True, gio_signal=signals == pids)
        deadline, sample = time.monotonic() + 10, bytearray()
        while time.monotonic() < deadline and offline():
            if select.select([readfd], [], [], .2)[0]:
                chunk = os.read(readfd, 4096)
                sample.extend(chunk[:max(0, 65536-len(sample))])
                if chunk and len(sample) == 65536:
                    result["sample_capped"] = True
                if not chunk:
                    time.sleep(.08)
            child, status = os.waitpid(pids[0], os.WNOHANG)
            if child:
                result.update(exit_fields(status))
                while len(sample) < 65536 and select.select([readfd], [], [], 0)[0]:
                    chunk = os.read(readfd, min(4096, 65536-len(sample)))
                    if not chunk:
                        break
                    sample.extend(chunk)
                break
        else:
            result["timed_out"] = True
        result.update(stderr_seen=bool(sample), **classify(bytes(sample)))
    finally:
        os.close(readfd)


def runtime_loader(root):
    link = root / LOADER_LINK
    require(link.parent.resolve(strict=True) == link.parent and link.is_symlink()
            and os.readlink(link) == str(SYSTEM_LOADER)
            and link.resolve(strict=True) == SYSTEM_LOADER.resolve(strict=True) == CANONICAL_LOADER,
            "system-loader")
    for path in (CANONICAL_LOADER, *CANONICAL_LOADER.parents, SYSTEM_LOADER, SYSTEM_LOADER.parent):
        require(path.lstat().st_uid == path.stat().st_uid == 0 and not path.stat().st_mode & 0o022, "system-loader")
    require(CANONICAL_LOADER.is_file() and os.path.samestat(link.stat(), CANONICAL_LOADER.stat()), "system-loader")
    return hash_file(CANONICAL_LOADER)


def process(pid, wid, stage, start, info):
    proc = Path("/proc") / str(pid)
    require(proc.stat().st_uid == os.getuid() and process_stat(proc)[0] == start
            and ui.command("xdotool", "getwindowpid", wid) == str(pid)
            and "IsViewable" in ui.command("xwininfo", "-id", wid), "unsafe-process")
    lines = (line.split() for line in ui.command("wmctrl", "-lp").splitlines())
    wm_pids = {int(parts[2]) for parts in lines
               if len(parts) >= 3 and re.fullmatch("0x[0-9a-fA-F]+", parts[0])
               and int(parts[0], 16) == int(wid, 16) and parts[2].isdigit() and int(parts[2]) > 0}
    info["wmctrl_pid"] = wm_pids == {pid}
    require(not wm_pids or wm_pids == {pid}, "pid-changed")
    status = (proc / "status").read_text().splitlines()
    uid, = (row for row in status if row.startswith("Uid:"))
    require(list(map(int, uid.split()[1:])) == [os.getuid()] * 4, "unsafe-process")
    info["same_uid"] = True
    argv = (proc / "cmdline").read_bytes().lower()
    info["single_arg"] = len(argv.rstrip(b"\0").split(b"\0")) == 1
    environ = dict(s.split(b"=", 1) for s in (proc / "environ").read_bytes().split(b"\0") if b"=" in s)
    require(all(flag not in argv for flag in (b"--no-sandbox", b"--disable-setuid-sandbox", b"--disable-gpu-sandbox"))
            and b"QTWEBENGINE_DISABLE_SANDBOX" not in environ and b"--no-sandbox" not in
            environ.get(b"QTWEBENGINE_CHROMIUM_FLAGS", b""), "unsafe-process")
    info["payload_env"] = environ.get(b"APPIMAGE") == bytes(paths(pair)[stage])
    info["appdir_env"] = bool(environ.get(b"APPDIR"))
    require(info["payload_env"] and info["appdir_env"], "launch-path")
    root = Path(os.fsdecode(environ[b"APPDIR"]))
    exe = root / PRODUCTS[pair["app"]][3]
    require(exe.resolve(strict=True) == exe and exe.is_file()
            and os.path.samestat(exe.stat(), (proc / "exe").stat()), "launch-path")
    info["exact_inode"] = True
    mount, = json.loads(ui.command("findmnt", "-J", "-T", str(exe), "-o", "TARGET,FSTYPE,OPTIONS"))["filesystems"]
    require(root in exe.parents and root.is_absolute() and root.resolve() == root, "launch-path")
    base.data.update(observed_root_mode=stat.S_IMODE(root.stat().st_mode),
                     observed_fuse=mount["fstype"].startswith("fuse"),
                     observed_readonly="ro" in mount["options"].split(","))
    mode = launch_mode(exe, root, mount, pair["mode"], os.getuid(), pair["app"])
    if pair["app"] == "localsend":
        for name, field in (("AppRun", "launcher_sha256"), ("AppRun.env", "environment_sha256")):
            component = root / name
            details = component.lstat()
            require(component.resolve() == component and stat.S_ISREG(details.st_mode)
                    and 0 < details.st_size <= 4 * 1024**2 and hash_file(component) == pair[stage][field]
                    and (pair["mode"] == "fuse" or (details.st_uid == os.getuid() and not details.st_mode & 0o022)),
                    "launch-path")
        base.data["wrapper_verified"] = True
        base.data["system_loader_sha256"] = runtime_loader(root)
    base.data["writable_copyright_count"] = sum(
        bool(p.lstat().st_mode & 0o002) for p in (root / "usr/share/doc").glob("*/copyright")
        if not p.is_symlink() and p.resolve() == p and p.is_file())
    require(hash_file(proc / "exe") == pair[stage]["executable_sha256"], "launch-path")
    info["executable_hash"] = True
    require(process_stat(proc)[0] == start and os.path.samestat(exe.stat(), (proc/"exe").stat()), "pid-changed")
    info["same_start"] = True
    return root, mode


def preflight():
    require((offline() if phase != "new" else not offline() and not ui.carrier())
            and not apps() and not os.path.lexists(base.result(phase)), "preflight")
    base.data["fuse_accessible"] = os.access("/dev/fuse", os.R_OK | os.W_OK)
    require(base.data["fuse_accessible"] == (pair["mode"] == "fuse"), "runtime-mode")
    media = media_file(pair, phase)
    fmt, options = ui.command("findmnt", "-rn", "-M", str(MEDIA), "-o", "FSTYPE,OPTIONS").split()
    require(fmt == "iso9660" and {"ro", "noexec", "nodev", "nosuid"} <= set(options.split(","))
            and list(MEDIA.iterdir()) == [media] and media.resolve() == media
            and hash_file(media) == pair["manual" if phase == "manual" else "old"]["sha256"], "preflight")
    if pair["app"] == "localsend":
        manual_state(pair, False)
    installed(None if phase in ("manual", "old") else "old" if phase == "new" else "new")
    if phase == "manual":
        os.environ["MING_QA_RESULT"] = str(MANUAL_RAN)
        base.mark("session")
        return
    marker = marker_file(pair)
    if phase == "old":
        with os.fdopen(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(CONTENT)
    require(marker.resolve() == marker and marker.read_bytes() == CONTENT, "state")
    base.mark("session")


def transfer_failure(text):
    # A refusal still requires intact original bytes, metadata, entry point
    # and a clean staging area. A partial transaction is a different failure.
    installed("old")
    matches = [code for notice, code in TRANSFER_FAILURES.items() if notice in text]
    return matches[0] if len(matches) == 1 else "not-updated"


def preview_matches(text, plan):
    expected = (f"更新 {plan['name']} · amd64 · 个人 AppImage",
                f"https://github.com/{plan['repository']}/releases/tag/{plan['new']['tag']}",
                f"当前 {plan['old']['tag'][1:]} → {plan['new']['tag'][1:]} · {plan['new']['size']:,} 字节",
                "SHA256 " + plan["new"]["sha256"], "位置 " + str(paths(plan)["meta"].parent))
    notice = ("仅从官方发布下载并核对系统内置摘要，未验证厂商签名。不会自动运行。"
              "启动后可访问本账户的文件和网络，不受额外沙盒隔离。")
    return all(line in text.splitlines() for line in expected) and notice in text


class Driver:
    def __init__(self):
        self.go("local" if phase in ("manual", "old") else "search", "panel")
        self.first = None

    def go(self, state, failure, seconds=55):
        self.state, self.failure, self.limit = state, failure, time.monotonic() + seconds

    def tick(self):
        try:
            self.step()
        except Exception as exc:
            base.finish(str(exc) if type(exc) is RuntimeError and str(exc) in ERRORS else "unknown")
        return True

    def step(self):
        if self.state == "window" and time.monotonic() >= self.limit:
            original = failure_code(self.launch.data)
            self.launch.finished = True
            if self.launch.data.get("clicked"):
                control = base.data["control"] = {}
                try:
                    if self.launch.stopped():
                        desktop_control(self.launch, control)
                except Exception:
                    control["unavailable"] = True
            raise RuntimeError(original)
        require(time.monotonic() < self.limit, self.failure)
        if self.state in ("window", "exit"):
            self.launched()
            return
        require(not apps(), "unexpected-launch")
        if phase != "new":
            require(offline(), "network")
        elif self.state not in ("connect", "confirm-click", "transfer", "disconnect"):
            require(not ui.carrier(), "network")
        windows = [w for w in ui.Gtk.Window.list_toplevels() if isinstance(w, Adw.ApplicationWindow)
                   and w.get_mapped()]
        if len(windows) != 1:
            return
        window, = windows
        text = "\n".join(ui.labels(window))

        def control(label):
            return ui.button(window, label)

        if phase == "manual":
            self.manual(text, control)
            return
        if self.state == "local" and control("安装到我的账户"):
            require(str(media_file(pair, phase)) in text and pair["old"]["sha256"] in text
                    and "无法确认发布者" in text, "panel")
            base.mark("local-preview")
            ui.click(control("安装到我的账户"))
            self.go("local-ready", "readback")
        elif self.state == "local-ready" and control("打开") and control("卸载…"):
            require(str(paths(pair)["old"]) in text, "readback")
            installed("old")
            if pair["app"] == "localsend":
                require(source_visible(text, pair) and control("查看商店更新…")
                        and not control("查看商店版本…"), "source-mismatch")
                base.data["update_source_verified"] = True
            base.mark("local-installed")
            self.open(control("打开"))
        elif self.state == "search":
            search = [w for w in ui.children(window) if isinstance(w, ui.Gtk.SearchEntry)]
            if len(search) == 1:
                search[0].set_text(pair["name"])
                self.go("card", "card-missing")
        elif self.state == "card":
            matches = [w for w in ui.children(window) if isinstance(w, ui.Gtk.Button)
                       and w.has_css_class("store-shortcut") and PRODUCTS[pair["app"]][1] in ui.labels(w)
                       and PRODUCTS[pair["app"]][2] in ui.labels(w)]
            if len(matches) == 1:
                detail = ui.button(matches[0].get_parent(), "查看")
                ui.click(detail)
                base.mark("card")
                self.go("detail", "detail-panel")
        elif self.state == "detail" and control("查看本机状态"):
            require(PRODUCTS[pair["app"]][1] in text and "个人应用 · AppImage" in text, "panel")
            ui.click(control("查看本机状态"))
            self.go("status", "version-panel")
        elif self.state == "status":
            if phase == "new" and control("预览更新"):
                require("可更新" in text and str(paths(pair)["old"]) in text, "panel")
                ui.click(control("预览更新"))
                self.go("preview", "panel")
            elif phase in ("reopen", "remove") and control("打开") and control("卸载…"):
                require("已是商店当前版本" in text and str(paths(pair)["new"]) in text
                        and not control("预览更新"), "readback")
                if phase == "reopen":
                    base.mark("current")
                    self.open(control("打开"))
                else:
                    ui.click(control("卸载…"))
                    self.go("remove", "panel")
        elif self.state in ("preview", "review") and control("确认更新"):
            require(preview_matches(text, pair) and control("取消"), "update-notice")
            if self.state == "preview":
                base.mark("preview")
                ui.click(control("取消"))
                self.go("cancelled", "cancel-failed")
            else:
                self.go("connect", "no-carrier")
                base.mark("review")
        elif self.state == "cancelled" and control("预览更新"):
            installed("old")
            require("可更新" in text and not ui.carrier(), "cancel-failed")
            base.mark("cancelled")
            ui.click(control("预览更新"))
            self.go("review", "panel")
        elif self.state == "connect" and ui.carrier() and ui.relay_routes():
            require(preview_matches(text, pair), "update-notice")
            def confirmed(_button):
                require(self.state == "confirm-click", "panel")
                self.go("transfer", "not-updated", 315)
                base.mark("approved")

            consent = control("确认更新")
            consent.connect_after("clicked", confirmed)
            self.go("confirm-click", "panel")
            ui.click(consent)
        elif self.state == "transfer":
            if control("重试检查"):
                raise RuntimeError(transfer_failure(text))
            if control("打开") and "已更新。" in text and "已是商店当前版本" in text:
                require(str(paths(pair)["new"]) in text and not control("预览更新"), "readback")
                installed("new")
                base.mark("updated")
                self.go("disconnect", "network")
        elif self.state == "disconnect" and not ui.carrier():
            base.mark("disconnected")
            base.finish("done")
        elif self.state == "remove" and control("确认卸载"):
            require(control("取消") and pair["new"]["sha256"] in text and "保留个人资料" in text, "panel")
            base.mark("removal")
            ui.click(control("确认卸载"))
            self.go("removed", "not-removed")
        elif self.state == "removed" and control("预览安装"):
            require("尚未安装" in text and "已卸载。" in text, "not-removed")
            installed(None)
            base.mark("removed")
            base.finish("done")

    def manual(self, text, control):
        require(offline(), "network")
        if self.state == "local" and control("安装到我的账户"):
            require(str(media_file(pair, "manual")) in text and pair["manual"]["sha256"] in text
                    and "无法确认发布者" in text, "manual-control")
            base.mark("manual-preview")
            ui.click(control("安装到我的账户"))
            self.go("manual-ready", "manual-control")
        elif self.state == "manual-ready" and control("卸载…"):
            manual_state(pair, True)
            base.mark("manual-installed")
            require("没有已验证的更新来源。" in text and "更新来源 · GitHub" not in text
                    and control("选择新版本…") and not any(control(label) for label in (
                        "查看商店更新…", "查看商店版本…", "预览更新", "确认更新", "恢复上一版本…")), "source-mismatch")
            base.mark("manual-source")
            ui.click(control("卸载…"))
            self.go("manual-confirm", "manual-control")
        elif self.state == "manual-confirm" and control("移除应用"):
            require(MANUAL in text and "保留个人配置" in text and control("取消"), "manual-control")
            ui.click(control("移除应用"))
            self.go("manual-removed", "manual-control")
        elif self.state == "manual-removed" and control("选择软件包…"):
            manual_state(pair, False)
            installed(None)
            require(MANUAL not in text and hash_file(media_file(pair, "manual")) == pair["manual"]["sha256"],
                    "manual-control")
            base.mark("manual-removed")
            base.finish("done")

    def open(self, button):
        from gi.repository import GLib
        require(offline(), "network")
        self.stage = "old" if phase == "old" else "new"
        self.launch = Launch(self.stage, button)
        GLib.timeout_add(30, self.launch.fast_tick)
        self.go("window", "no-window", 85)

    def launched(self):
        require(offline(), "network")
        if self.state == "exit":
            exited = not apps() and not os.path.lexists(self.root)
            if not exited:
                if pair["app"] != "localsend" or time.monotonic() - self.closed_at < 15:
                    return
                base.data["resident_after_close"] = self.first[0] in apps()
                if not self.launch.hidden_resident(self.first[0], self.first[4]):
                    return
            self.launch.display.close()
            installed(self.stage)
            if pair["app"] == "localsend":
                base.data["resident_after_close"] = not exited
            base.mark("closed")
            base.finish("done")
            return
        window = self.launch.observe()
        if not window or window != self.first:
            self.first = window
            self.since = time.monotonic()
            return
        if time.monotonic() - self.since < 5:
            return
        pid, wid, width, height, start = window
        info = self.launch.data
        info["stable_identity"] = True
        self.root, mode = process(pid, wid, self.stage, start, info)
        info["application_pid"] = pid
        if not self.launch.drawn(pid, wid, width, height):
            self.since = time.monotonic() - 4
            return
        info["x11_painted"] = True
        require(process_stat(Path("/proc") / str(pid))[0] == start
                and verified_launch(info, pid), "pid-changed")
        self.launch.finished = True
        base.data.update(pid=pid, width=width, height=height, root_mode=mode, sampled_seconds=5,
                         executable_verified=True, offline=True, runtime_verified=True)
        base.mark("launched")
        ui.command("wmctrl", "-i", "-c", wid)
        self.closed_at = time.monotonic()
        self.go("exit", "no-exit", 35)


def start():
    global base, ui, phase, pair, Adw
    build, name = sys.argv[1:3]
    phase, pair = guarded(build, name)
    sys.path.insert(0, str(ENTRY.parent))
    import domestic_guest as base
    import publisher_guest as ui
    sys.path.pop(0)
    base.PROBE = ENTRY
    base.phase, base.data = phase, {}
    base.EVENTS, base.ERRORS = steps(name)[phase], ERRORS
    if sys.argv[3:] == ["relay"]:
        base.relay(build, name)
        return
    require(len(sys.argv) == 3)
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk, Adw, GLib
        ui.Gtk = Gtk
        time.sleep(6)
        preflight()
        GLib.timeout_add(300, Driver().tick)
        sys.argv = [CENTER, str(media_file(pair, phase))] if phase in ("old", "manual") else [base.STORE]
        runpy.run_path(sys.argv[0], run_name="__main__")
    except Exception as exc:
        base.finish(str(exc) if type(exc) is RuntimeError and str(exc) in ERRORS else "unknown")


if __name__ == "__main__":
    start()
