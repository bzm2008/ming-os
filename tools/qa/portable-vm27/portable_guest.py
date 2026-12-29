"""One unprivileged installed guest. Activate real controls; never interact with vendor content."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import sys
import time

ENTRY = Path("/usr/local/lib/ming-qa-domestic/portable_guest.py")
CENTER = "/usr/local/lib/ming-os/ming-compat/center.py"
HOME = Path("/home/mingtester")
MEDIA = Path("/run/mingdom27/Saber.AppImage")
TITLE = "Saber（手写笔记）"
SUBTITLE = "AppImage · 课堂手写笔记与草图"
PHASES = {
    "old": ("session", "local-preview", "local-installed", "launched", "closed", "done"),
    "new": ("session", "card", "preview", "cancelled", "review", "approved", "updated", "disconnected", "done"),
    "reopen": ("session", "card", "current", "launched", "closed", "done"),
    "remove": ("session", "card", "removal", "removed", "done"),
}
ERRORS = ("identity", "network", "runtime-mode", "no-window", "not-private", "launch-path", "not-readonly",
          "preflight", "readback", "changed", "card-missing", "panel", "no-carrier", "not-updated", "not-removed",
          "unknown", "no-exit", "cleanup", "unexpected-launch", "cancel-failed", "unsafe-process", "state")
MARKER = HOME / "Saber-保留测试.md"
CONTENT = "合成课堂笔记 · 27\n第一节  0123456789\n".encode()


def require(ok, reason="state"):
    if not ok:
        raise RuntimeError(reason)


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
            and name == "saber" and not Path("/run/live").exists()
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
    require(phase in PHASES and pair["app"] == name and pair["mode"] in ("fuse", "extract")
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
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if entry.stat().st_uid == os.getuid() and Path(os.readlink(entry / "exe")).name.lower() in (
                        "saber", "saber.appimage", *(pair[k]["sha256"] + ".appimage" for k in ("old", "new"))):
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
        require(meta["schema"] == 1 and meta["app_id"] == pair["old"]["sha256"] and meta["name"] == "Saber"
                and files[stage].stat().st_size == meta["size"] == active["size"]
                and hash_file(files[stage]) == meta["sha256"] == active["sha256"]
                and files[stage].stat().st_mode & 0o100 and
                ("Exec=/usr/local/bin/ming-appimage-installer run " + meta["app_id"]) in
                files["desktop"].read_text().splitlines(), "readback")
    require(not list((HOME / ".cache").glob("ming-portable-*")), "cleanup")


def launch_mode(executable, root, mount, mode, uid):
    """Require a real RO FUSE mount or a private extraction tree, never infer from CLI flags."""
    require(executable == root / "usr/bin/saber" and executable.resolve() == executable
            and root.is_absolute() and root.resolve() == root and root not in (Path("/"), HOME, Path("/tmp")),
            "launch-path")
    if mode == "fuse":
        require(mount["target"] == str(root) and mount["fstype"].startswith("fuse")
                and "ro" in mount["options"].split(","), "not-readonly")
    else:
        require(mode == "extract" and not mount["fstype"].startswith("fuse"), "runtime-mode")
        info = root.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o077, "not-private")
        for path in (root / "usr", root / "usr/bin", executable):
            info = path.lstat()
            require(info.st_uid == uid and not info.st_mode & 0o022, "not-private")
    return stat.S_IMODE(root.stat().st_mode)


def process(pid, wid, stage):
    proc = Path("/proc") / str(pid)
    require(pid in apps() and proc.stat().st_uid == os.getuid()
            and ui.command("xdotool", "getwindowpid", wid) == str(pid), "unsafe-process")
    status = (proc / "status").read_text().splitlines()
    uid, = (row for row in status if row.startswith("Uid:"))
    require(list(map(int, uid.split()[1:])) == [os.getuid()] * 4, "unsafe-process")
    argv = (proc / "cmdline").read_bytes().lower()
    environ = dict(s.split(b"=", 1) for s in (proc / "environ").read_bytes().split(b"\0") if b"=" in s)
    require(all(flag not in argv for flag in (b"--no-sandbox", b"--disable-setuid-sandbox", b"--disable-gpu-sandbox"))
            and b"QTWEBENGINE_DISABLE_SANDBOX" not in environ and b"--no-sandbox" not in
            environ.get(b"QTWEBENGINE_CHROMIUM_FLAGS", b""), "unsafe-process")
    require(environ.get(b"APPIMAGE") == bytes(paths(pair)[stage]) and b"APPDIR" in environ, "launch-path")
    exe = Path(os.readlink(proc / "exe"))
    root = Path(os.fsdecode(environ[b"APPDIR"]))
    mount, = json.loads(ui.command("findmnt", "-J", "-T", str(exe), "-o", "TARGET,FSTYPE,OPTIONS"))["filesystems"]
    require(root == exe.parents[2] and root.is_absolute() and root.resolve() == root, "launch-path")
    base.data.update(observed_root_mode=stat.S_IMODE(root.stat().st_mode),
                     observed_fuse=mount["fstype"].startswith("fuse"),
                     observed_readonly="ro" in mount["options"].split(","))
    mode = launch_mode(exe, root, mount, pair["mode"], os.getuid())
    base.data["writable_copyright_count"] = sum(
        bool(p.lstat().st_mode & 0o002) for p in (root / "usr/share/doc").glob("*/copyright")
        if not p.is_symlink() and p.resolve() == p and p.is_file())
    require(hash_file(proc / "exe") == pair[stage]["executable_sha256"], "launch-path")
    return root, mode


def observe_window(stage):
    require(offline(), "network")
    pids = apps()
    for line in ui.command("wmctrl", "-lp").splitlines():
        fields = line.split(None, 4)
        if len(fields) < 4 or not fields[2].isdigit() or int(fields[2]) not in pids:
            continue
        wid, pid = fields[0], int(fields[2])
        require(re.fullmatch("0x[0-9a-fA-F]+", wid), "no-window")
        if "IsViewable" not in ui.command("xwininfo", "-id", wid):
            continue
        info = dict(r.split("=", 1) for r in ui.command("xdotool", "getwindowgeometry", "--shell", wid).splitlines()
                    if "=" in r)
        width, height = int(info["WIDTH"]), int(info["HEIGHT"])
        if width >= 320 and height >= 200:
            return pid, wid, width, height
    return None


def preflight():
    require((offline() if phase != "new" else not offline() and not ui.carrier())
            and not apps() and not os.path.lexists(base.result(phase)), "preflight")
    base.data["fuse_accessible"] = os.access("/dev/fuse", os.R_OK | os.W_OK)
    require(base.data["fuse_accessible"] == (pair["mode"] == "fuse"), "runtime-mode")
    fmt, options = ui.command("findmnt", "-rn", "-M", str(MEDIA.parent), "-o", "FSTYPE,OPTIONS").split()
    require(fmt == "iso9660" and {"ro", "noexec", "nodev", "nosuid"} <= set(options.split(","))
            and list(MEDIA.parent.iterdir()) == [MEDIA] and MEDIA.resolve() == MEDIA
            and hash_file(MEDIA) == pair["old"]["sha256"], "preflight")
    installed(None if phase == "old" else "old" if phase == "new" else "new")
    if phase == "old":
        with os.fdopen(os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(CONTENT)
    require(MARKER.resolve() == MARKER and MARKER.read_bytes() == CONTENT, "state")
    base.mark("session")


def preview_matches(text, plan):
    expected = ("更新 Saber · amd64 · 个人 AppImage",
                f"https://github.com/{plan['repository']}/releases/tag/{plan['new']['tag']}",
                f"当前 {plan['old']['tag'][1:]} → {plan['new']['tag'][1:]} · {plan['new']['size']:,} 字节",
                "SHA256 " + plan["new"]["sha256"], "位置 " + str(paths(plan)["meta"].parent))
    return all(line in text.splitlines() for line in expected) and "未验证厂商签名" in text and "个人文件" in text


class Driver:
    def __init__(self):
        self.go("local" if phase == "old" else "search", "panel")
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

        if self.state == "local" and control("安装到我的账户"):
            require(str(MEDIA) in text and pair["old"]["sha256"] in text and "无法确认发布者" in text, "panel")
            base.mark("local-preview")
            ui.click(control("安装到我的账户"))
            self.go("local-ready", "readback")
        elif self.state == "local-ready" and control("打开") and control("卸载…"):
            require(str(paths(pair)["old"]) in text, "readback")
            installed("old")
            base.mark("local-installed")
            ui.click(control("打开"))
            self.go("window", "no-window", 85)
        elif self.state == "search":
            search = [w for w in ui.children(window) if isinstance(w, ui.Gtk.SearchEntry)]
            if len(search) == 1:
                search[0].set_text("Saber")
                self.go("card", "card-missing")
        elif self.state == "card":
            matches = [w for w in ui.children(window) if isinstance(w, ui.Gtk.Button)
                       and w.has_css_class("store-shortcut") and TITLE in ui.labels(w)
                       and SUBTITLE in ui.labels(w)]
            if len(matches) == 1:
                detail = ui.button(matches[0].get_parent(), "查看")
                ui.click(detail)
                base.mark("card")
                self.go("detail", "panel")
        elif self.state == "detail" and control("查看本机状态"):
            require(TITLE in text and "个人应用 · AppImage" in text, "panel")
            ui.click(control("查看本机状态"))
            self.go("status", "panel")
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
                    ui.click(control("打开"))
                    self.go("window", "no-window", 85)
                else:
                    ui.click(control("卸载…"))
                    self.go("remove", "panel")
        elif self.state in ("preview", "review") and control("确认更新"):
            require(preview_matches(text, pair) and control("取消"), "panel")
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
            require(preview_matches(text, pair), "panel")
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
                raise RuntimeError("not-updated")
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

    def launched(self):
        require(offline(), "network")
        if self.state == "exit":
            if not apps() and not os.path.lexists(self.root):
                installed(self.stage)
                base.mark("closed")
                base.finish("done")
            return
        self.stage = "old" if phase == "old" else "new"
        window = observe_window(self.stage)
        if not window or window != self.first:
            self.first = window
            self.since = time.monotonic()
            return
        if time.monotonic() - self.since < 5:
            return
        pid, wid, width, height = window
        self.root, mode = process(pid, wid, self.stage)
        base.data.update(pid=pid, width=width, height=height, root_mode=mode, sampled_seconds=5,
                         executable_verified=True, offline=True, runtime_verified=True)
        base.mark("launched")
        ui.command("wmctrl", "-i", "-c", wid)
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
    base.EVENTS, base.ERRORS = PHASES[phase], ERRORS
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
        sys.argv = [CENTER, str(MEDIA)] if phase == "old" else [base.STORE]
        runpy.run_path(sys.argv[0], run_name="__main__")
    except Exception as exc:
        base.finish(str(exc) if type(exc) is RuntimeError and str(exc) in ERRORS else "unknown")


if __name__ == "__main__":
    start()
