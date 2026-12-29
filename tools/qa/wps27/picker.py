"""Offline Store handoff through the real Gtk.FileDialog. Never authorize a package.

Only for the non-legacy old phase of the guarded MingQADomestic VM, after
brands27 preflight and before its separate, existing installation exercise.
"""
import hashlib
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time


ROOT = Path("/usr/local/lib/ming-qa-domestic")
HOME = Path("/home/mingtester")
CACHE = HOME / ".cache"
MEDIA = Path("/run/mingdom27/old.deb")
PACKAGE = "wps-office"
VERSION = "12.1.2.30327.AK.preread.sw"
SIZE = 574534378
SHA = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
TITLE = "WPS Office（金山办公）"
CHOOSER = "选择 WPS 官方 64 位 DEB"
STEPS = ("guard", "input", "search", "get", "local", "chooser", "selected", "preview",
         "dependencies", "unchanged", "cancel", "clean", "closed")
FLAGS = tuple("picker_" + s for s in STEPS) + ("picker_private_copy", "picker_media_direct",
                                             "picker_package_unchanged")
ERRORS = tuple("picker-" + s for s in STEPS) + ("picker-timeout", "picker-state", "picker-trace")


def require(ok, code="picker-guard"):
    if not ok:
        raise RuntimeError(code)


def pinned(plan):
    old = plan["old"]
    return (plan["app"] == "wps" and plan["legacy"] is False and plan["package"] == PACKAGE
            and (old["version"], old["sha256"], old["size"]) == (VERSION, SHA, SIZE))


def summary_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stamp(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode), "picker-state")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_uid, info.st_nlink, info.st_mode & 0o7777)


def snapshot(base):
    # Even a failed or rolled-back attempt must not touch the package logs.
    files = (Path("/var/lib/dpkg/status"), Path("/var/lib/apt/extended_states"),
             Path("/var/log/dpkg.log"), Path("/var/log/ming-package-installer.log"), base.JOURNAL)
    require(base.marker() and set(os.listdir("/sys/class/net")) == {"lo"}
            and base.check["package_state"](PACKAGE) == {"installed": False}
            and not base.check["vendor_processes"]("wps") and not base.owner["focused_agent"](),
            "picker-state")
    return tuple(stamp(path) if os.path.lexists(path) else None for path in files)


def private_stages():
    return list(CACHE.glob("ming-wps-check-*")) + list(CACHE.glob("ming-wps-web-*"))


def clean(base):
    return (not private_stages() and not any(
        any((path / "ming-os/store/local-deb").glob("*.deb")) for path in
        (CACHE, Path(os.environ["XDG_RUNTIME_DIR"]))))


def media_input(base, directory):
    """The ISO may be root-owned. Never chown or remount it for this test."""
    source = stamp(MEDIA)
    require(source[2] == SIZE and source[5] in (0, os.getuid())
            and base.verify_file(MEDIA, base.plan["old"]), "picker-input")
    if source[5] == os.getuid() and source[6] == 1:
        return MEDIA
    require(shutil.disk_usage(directory).free >= 2 * SIZE + 128 * 1024**2, "picker-input")
    target = directory / "old.deb"
    with MEDIA.open("rb") as src, target.open("xb") as out:
        shutil.copyfileobj(src, out, 1024**2)
        out.flush()
        os.fchmod(out.fileno(), 0o400)
    require(stamp(MEDIA) == source and base.verify_file(target, base.plan["old"]), "picker-input")
    return target


def replay(data, trace, rc):
    # Only a strict prefix of consecutive one-byte milestones is admissible.
    require(len(trace) <= len(STEPS) and trace == bytes(range(len(trace))), "picker-trace")
    for step in STEPS[:len(trace)]:
        data["picker_" + step] = True
    if len(trace) < len(STEPS):
        raise RuntimeError("picker-" + STEPS[len(trace)])
    require(rc == 0, "picker-closed")


def before_install(base, build):
    """Called in vm_guest immediately after Session() performed old preflight."""
    script = ROOT / "picker.py"
    require(base.phase == "old" and pinned(base.plan) and base.data.get("preview_matches") is True
            and base.data.get("media_readonly") is True and base.data.get("approval_exact") is True
            and base.HOME == Path.home() == HOME and base.MEDIA / "old.deb" == MEDIA
            and stamp(script)[5:] == (0, 1, 0o644) and CACHE.resolve() == CACHE
            and CACHE.stat().st_uid == os.getuid() and not CACHE.stat().st_mode & 0o022)
    baseline = snapshot(base)
    source = stamp(MEDIA)
    require(clean(base), "picker-state")
    hints = " ".join(summary_hash(base.plan[k]) for k in ("summary", "details")).encode("ascii")
    with tempfile.TemporaryDirectory(prefix="ming-qa-input-", dir=CACHE) as temp:
        directory = Path(temp)
        path = media_input(base, directory)
        base.data.update(picker_private_copy=path != MEDIA, picker_media_direct=path == MEDIA)
        original = stamp(path)
        r, w = os.pipe()
        try:
            os.set_blocking(r, False)
            try:
                proc = subprocess.run(
                    ["/usr/bin/python3", "-IB", str(script), build, str(w)], pass_fds=(w,),
                    cwd=directory, input=hints, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=75, check=False)
            except subprocess.TimeoutExpired:
                raise RuntimeError("picker-timeout") from None
            finally:
                os.close(w)
            trace = os.read(r, 128)
        finally:
            os.close(r)
        replay(base.data, trace, proc.returncode)
        require(stamp(path) == original and stamp(MEDIA) == source, "picker-state")
    require(not directory.exists() and clean(base) and snapshot(base) == baseline
            and not base.check["run"]("dpkg", "--audit") and not base.profile("wps"), "picker-state")
    base.data["picker_package_unchanged"] = True


def preview_matches(labels, expected):
    return ({"软件安装", "安装 " + TITLE, "版本 " + VERSION + "　·　本地安装包", "amd64",
             "wps-office.deb", "已比对金山官网样本", "本次下载的私有暂存目录", "依赖检查",
             "文件大小、SHA256、包名、版本和架构均与商店记录一致。未验证厂商签名。请自行阅读厂商协议。"}
            <= set(labels) and any("无需联网" in line and summary_hash(line) == expected for line in labels))


def selected_only(chooser, path):
    selected = chooser.get_files()
    if selected.get_n_items() != 1:
        return False
    item = selected.get_item(0)
    return item.is_native() and item.get_path() == str(path)


def product_row(item):
    return (item.get("app_id") == "wps" and item.get("source_id") == "vendor-official"
            and item.get("package_name") == PACKAGE and item.get("installation_mode") == "user-provided"
            and item.get("vendor_homepage") == "https://linux.wps.cn/")


class Picker:
    def __init__(self, base, fd, hints):
        self.base, self.fd, self.hints = base, fd, hints
        self.index = 0
        self.window = self.chooser = self.dialog = None
        self.start = time.monotonic()

    def mark(self, step):
        require(step == STEPS[self.index])
        os.write(self.fd, bytes([self.index]))
        self.index += 1

    def active(self, window):
        if not window or not window.get_mapped() or not window.is_active():
            return False
        run = self.base.check["run"]
        return (run("/usr/bin/xdotool", "getactivewindow", "getwindowpid", allowed=(0, 1))
                == str(os.getpid()))

    def press(self, widget, step):
        require(widget and self.active(widget.get_root()))
        require(step in ("search", "get", "local", "selected", "cancel")
                and step == STEPS[self.index])
        self.base.ui["activate"](widget)
        self.mark(step)

    def advance(self):
        base, ui = self.base, self.base.ui
        Gtk, Adw = base.Gtk, base.Adw
        step = STEPS[self.index]
        require(not base.owner["focused_agent"]() and set(os.listdir("/sys/class/net")) == {"lo"})
        windows = [w for w in Gtk.Window.list_toplevels() if w.get_mapped()]
        if step == "search":
            windows = [w for w in windows if isinstance(w, Adw.ApplicationWindow) and self.active(w)]
            if len(windows) != 1:
                return
            self.window, = windows
            app = self.window.get_application()
            require(app and not app.get_is_remote())
            hits = [w for w in ui["mapped"](self.window) if isinstance(w, Gtk.Button)
                    and w.has_css_class("store-shortcut") and TITLE in ui["labels"](w)
                    and ui["button"](w.get_parent(), "获取")]
            if len(hits) == 1:
                self.press(hits[0], step)
        elif step == "get":
            rows = [w for w in ui["mapped"](self.window)
                    if isinstance(w, Adw.ActionRow) and product_row(getattr(w, "_detail_item", {}))]
            if len(rows) == 1 and self.active(self.window):
                self.press(ui["button"](rows[0], "获取 WPS"), step)
        elif step == "local":
            dialogs = [w for w in windows if isinstance(w, Adw.MessageDialog)
                       and w.get_transient_for() == self.window and self.active(w)
                       and w.get_heading() == "从金山官网获取 WPS？"]
            if len(dialogs) == 1:
                dialog, = dialogs
                require(dialog.get_response_label("local") == "已有 DEB"
                        and dialog.get_default_response() == "cancel")
                self.press(ui["button"](dialog, "已有 DEB"), step)
        elif step == "chooser":
            dialogs = [w for w in windows if isinstance(w, Gtk.FileChooserDialog)
                       and w.get_title() == CHOOSER and w.get_transient_for() == self.window
                       and self.active(w)]
            if len(dialogs) != 1:
                return
            self.chooser, = dialogs
            require(self.chooser.get_action() == Gtk.FileChooserAction.OPEN
                    and not self.chooser.get_select_multiple())
            self.chooser.set_file(base.Gio.File.new_for_path(str(self.path)))
            self.mark(step)
        elif step == "selected":
            if not self.active(self.chooser) or not selected_only(self.chooser, self.path):
                return
            require(stamp(self.path) == self.original)
            button = self.chooser.get_widget_for_response(Gtk.ResponseType.ACCEPT)
            if button and button.is_sensitive():
                self.press(button, step)
        elif step == "preview":
            if not self.active(self.window) or self.chooser.get_mapped():
                return
            dialog = self.window.get_visible_dialog()
            if not dialog or not preview_matches(ui["labels"](dialog), self.hints[0]):
                return
            require(ui["button"](dialog, "授权并安装") and ui["button"](dialog, "取消"))
            self.dialog = dialog
            self.mark(step)
        elif step == "dependencies":
            if self.hints[1] != summary_hash(""):
                details = [w for w in ui["mapped"](self.dialog) if isinstance(w, Gtk.Expander)
                           and w.get_label() == "查看依赖明细" and w.is_sensitive()]
                require(len(details) == 1)
                if not details[0].get_expanded():
                    details[0].set_expanded(True)
                    return
                if not any(summary_hash(t) == self.hints[1] for t in ui["labels"](details[0])):
                    return
            self.mark(step)
        elif step == "unchanged":
            stage, = private_stages()
            file = stage / "wps-office.deb"
            require(stage.name.startswith("ming-wps-check-") and stage.stat().st_uid == os.getuid()
                    and stage.stat().st_mode & 0o777 == 0o700
                    and stamp(file)[5:] == (os.getuid(), 1, 0o400)
                    and base.verify_file(file, base.plan["old"]) and snapshot(base) == self.baseline)
            self.mark(step)
        elif step == "cancel":
            require(self.window.get_visible_dialog() == self.dialog and self.active(self.window)
                    and preview_matches(ui["labels"](self.dialog), self.hints[0]))
            button = ui["button"](self.dialog, "取消")
            require(button and button.has_css_class("deb-cancel") and button.get_label() == "取消")
            self.press(button, step)
        elif step == "clean":
            if self.window.get_visible_dialog() is not None or not clean(base):
                return
            require(snapshot(base) == self.baseline and stamp(self.path) == self.original)
            self.mark(step)
            self.window.close()

    def tick(self):
        try:
            require(time.monotonic() - self.start < 62)
            self.advance()
            return STEPS[self.index] != "closed"
        except Exception:
            # Fail closed. No fallback keystrokes or interaction with a foreign
            # portal, polkit prompt, download page or vendor process.
            if self.window:
                self.window.get_application().quit()
            return False


def child():
    require(len(sys.argv) == 3 and sys.flags.isolated and __debug__
            and Path(__file__).resolve() == ROOT / "picker.py"
            and stamp(ROOT / "picker.py")[5:] == (0, 1, 0o644))
    build, channel = sys.argv[1:]
    require(Path("/proc/%d/cmdline" % os.getppid()).read_bytes().split(b"\0") == [
        b"/usr/bin/python3", b"-IB", bytes(ROOT / "vm_guest.py"), build.encode(), b"wps", b""])
    fd = int(channel)
    require(fd > 2 and stat.S_ISFIFO(os.fstat(fd).st_mode))
    os.set_inheritable(fd, False)
    sys.path.insert(0, str(ROOT))
    import vm_guest
    vm_guest.configure()
    base = vm_guest.base
    phase, base.plan = vm_guest.guarded(build, "wps")
    require(phase == "old" and pinned(base.plan) and Path.home() == HOME and base.marker())
    hints = sys.stdin.buffer.read(130).decode("ascii").split(" ")
    require(len(hints) == 2 and all(re.fullmatch("[0-9a-f]{64}", hint) for hint in hints))
    picker = Picker(base, fd, hints)
    picker.mark("guard")
    directory = Path.cwd()
    require(directory.parent == CACHE and directory.resolve() == directory
            and re.fullmatch("ming-qa-input-[a-z0-9_]{8}", directory.name)
            and directory.stat().st_uid == os.getuid() and directory.stat().st_mode & 0o777 == 0o700)
    picker.path = MEDIA if stamp(MEDIA)[5:7] == (os.getuid(), 1) else directory / "old.deb"
    picker.original = stamp(picker.path)
    require(picker.original[5:7] == (os.getuid(), 1)
            and (picker.path == MEDIA or picker.original[7] == 0o400)
            and base.verify_file(picker.path, base.plan["old"]) and stamp(picker.path) == picker.original)
    picker.mark("input")
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gtk, Adw, Gio, GLib
    base.Gtk, base.Adw, base.Gio = Gtk, Adw, Gio
    base.owner = runpy.run_path(str(ROOT / "owner_guest.py"))
    base.check = runpy.run_path(str(ROOT / "fixture_user.py"))["CHECK"]
    base.check["OWNED_EXECUTABLE_PACKAGES"]["wps"] = PACKAGE
    base.ui = runpy.run_path(str(ROOT / "vendor_guest.py"), init_globals={"Gtk": Gtk})
    picker.baseline = snapshot(base)
    GLib.timeout_add(230, picker.tick)
    sys.argv = [base.STORE, "--search=wps"]
    try:
        runpy.run_path(base.STORE, run_name="__main__")
    except SystemExit as exit_status:
        require(exit_status.code == 0)
    require(not picker.window.get_mapped() and clean(base) and snapshot(base) == picker.baseline)
    picker.mark("closed")


if __name__ == "__main__":
    child()
