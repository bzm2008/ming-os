"""Synthetic acceptance driver. Only interacts with the installed GTK Store and its ordinary controls."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import socket
import struct
import subprocess
import sys
import time

PROBE = "/usr/local/lib/ming-publisher-qa.py"
ENTRY = "/etc/xdg/autostart/ming-publisher-qa.desktop"
STORE = "/usr/local/bin/ming-store"
HOME = Path("/home/mingtester")
WIRE = "/run/ming-qa-publisher/events"
APP = "io.github.mihnea_radulescu.quickpdfjoin"
TITLE = "Quick PDF Join"
LOCAL_TITLE = "Quick PDF Join（PDF 合并）"
RUNTIME = "org.freedesktop.Platform/x86_64/26.08"
# Scope this installed pilot to the exact successful two-document test.
APP_COMMIT = "7369149ae490ff9a8d4279e2aa9f5690448637fbf0e8048d82b45675c160915e"
RUNTIME_COMMIT = "55c0997eecae4eeeb6701b6f95c830388eee17280bb4d9e48f5e50368200188b"
APP_REF = "app/" + APP + "/x86_64/stable"
RUNTIME_REF = "runtime/" + RUNTIME
ORIGIN = "ming-flathub"
URL = "https://dl.flathub.org/repo/"
FINGERPRINT = "6E5C05D979C76DAF93C081354184DD4D907A7CAE"
MARKER = HOME / ".var/app" / APP / "data/ming-private-fixture.txt"
DOCUMENT = b"Synthetic publisher receipt 27\n"
DESKTOP = HOME / ".local/share/flatpak/exports/share/applications" / (APP + ".desktop")
REPORTS = {name: HOME / (".cache/ming-publisher-" + name + ".json") for name in ("install", "offline")}
STEPS = {
    "install": ("session", "search", "detail", "source-plan", "approve-source", "source-ready",
                "runtime-plan", "runtime-ready", "app-plan", "installed", "disconnected", "done"),
    "offline": ("session", "search", "detail", "readback", "window", "closed", "reopened", "exited", "confirm-remove",
                "removed", "done")}
ERRORS = ("identity", "state", "store", "search-missing", "panel", "source", "network", "no-carrier", "no-relay-route", "runtime", "app",
          "not-installed", "missing-window", "window-gone", "exit", "remove", "retention", "timeout", "unknown")
DIGEST = re.compile("[0-9a-f]{64}")


def require(ok, code="state"):
    if not ok:
        raise RuntimeError(code)


def phase_identity(build):
    product = Path("/sys/class/dmi/id/product_name").read_text().strip()
    phase = {"MingPublisherInstall": "install", "MingPublisherOffline": "offline"}[product]
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(__debug__ and Path(__file__).resolve() == Path(PROBE) and os.getuid() == os.geteuid() != 0
            and pwd.getpwuid(os.getuid()).pw_name == "mingtester" and not Path("/run/live").exists()
            and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
            and Path("/etc/ming-ota-slot").read_text().strip() == "A"
            and receipt["build_id"] == build and receipt["profile"] == "release-candidate"
            and receipt["architecture"] == "amd64" and receipt["release_eligible"] is True
            and receipt["version"] == "27.0.0" and receipt["xiahai_included"] is False
            and re.fullmatch("2700-release-" + receipt["source_commit"][:12] + r"-[0-9]{8}T[0-9]{6}Z", build),
            "identity")
    return phase


def relay(build, phase):
    expected = [b"/usr/bin/python3", b"-IB", PROBE.encode(), build.encode(), b""]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        channel.settimeout(900)
        sender = None
        for step in STEPS[phase]:
            payload, meta, flags, _ = channel.recvmsg(64, socket.CMSG_SPACE(12))
            require(not flags and len(meta) == 1)
            level, kind, data = meta[0]
            pid, uid, _ = struct.unpack("iII", data)
            require(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS and uid == os.getuid()
                    and pid > 1 and sender in (None, pid)
                    and Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") == expected)
            sender = pid
            observed = payload.decode("ascii")
            require(observed in ERRORS or observed == step)
            print("MING_PUBLISHER:" + observed + ";", flush=True)
            if observed in ERRORS:
                return


def mark(value):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as wire:
        wire.sendto(value.encode("ascii"), WIRE)


def command(*args):
    return subprocess.check_output(args, universal_newlines=True, timeout=10,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL).strip()


def checked_ref(ref):
    def read(field):
        return command("flatpak", "info", "--user", "--show-" + field, ref)
    commit = read("commit")
    require(read("origin") == ORIGIN and DIGEST.fullmatch(commit), "not-installed")
    return commit


def installed():
    return APP in command("flatpak", "list", "--user", "--app", "--columns=application").splitlines()


def running():
    return APP in command("flatpak", "ps", "--columns=application").splitlines()


def carrier():
    adapters = [p for p in Path("/sys/class/net").iterdir() if p.name != "lo"]
    require(len(adapters) == 1, "network")
    try:
        return (adapters[0] / "carrier").read_text().strip() == "1"
    except OSError:
        return False


def relay_routes():
    # Restricted slirp can intentionally omit a default route. Only the two
    # on-link guestfwd endpoints need to be reachable. Route queries send no
    # packets and never add a route or enable a network service.
    routes = []
    for address in ("10.0.2.100", "10.0.2.101"):
        try:
            fields = command("/usr/sbin/ip", "-4", "route", "get", address).split()
        except (subprocess.CalledProcessError, FileNotFoundError):
            return False
        if (not fields or fields[0] != address or "via" in fields or "dev" not in fields or "src" not in fields
                or fields[fields.index("dev")+1] == "lo" or fields[fields.index("src")+1] != "10.0.2.15"):
            return False
        routes.append(fields[fields.index("dev")+1])
    return len(set(routes)) == 1


def children(root):
    if root is None or not root.get_mapped():
        return
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from children(child)
        child = child.get_next_sibling()


def labels(root):
    return [w.get_text() for w in children(root) if isinstance(w, Gtk.Label)]


def button(root, text):
    found = [w for w in children(root) if isinstance(w, Gtk.Button) and w.is_sensitive()
             and (w.get_label() == text or (not w.get_label() and labels(w) == [text]))]
    return found[0] if len(found) == 1 else None


def click(widget):
    require(widget is not None and widget.get_mapped() and widget.is_sensitive(), "panel")
    widget.grab_focus()
    require(widget.activate(), "panel")


def pdf_window():
    if not running():
        return None
    for line in command("wmctrl", "-lx").splitlines():
        parts = line.split(None, 4)
        if len(parts) != 5 or parts[2].lower() != "quickpdfjoin.quickpdfjoin" or not re.fullmatch("0x[0-9a-f]+", parts[0]):
            continue
        geo = command("xdotool", "getwindowgeometry", "--shell", parts[0])
        fields = dict(row.split("=", 1) for row in geo.splitlines() if "=" in row)
        size = [int(fields[k]) for k in ("WIDTH", "HEIGHT")]
        if size[0] >= 350 and size[1] >= 250 and "IsViewable" in command("xwininfo", "-id", parts[0]):
            return parts[0], size
    return None


def expected_description(text, ref):
    require(URL in text and FINGERPRINT in text and "GPG" in text
            and "下载上限" in text and "安装约" in text and "Context" in text, "panel")
    found = re.search(re.escape(ref) + r"\n提交 ([a-f0-9]{64})\n下载上限 ([0-9,]+) 字节 · 安装约 ([0-9,]+) 字节", text)
    require(found, "panel")
    commit, download, size = found.groups()
    return dict(commit=commit, download=int(download.replace(",", "")), size=int(size.replace(",", "")))


class Driver:
    def __init__(self, phase):
        self.phase = phase
        self.step = "begin"
        self.data = {}
        self.initial_window = None
        self.reopened = False
        self.next("start", "store")
        require(HOME == Path.home() == HOME.resolve() and HOME.stat().st_uid == os.getuid()
                and not REPORTS[phase].exists() and not REPORTS[phase].is_symlink()
                and (HOME / ".config/ming-os/oobe-account-done").read_text().strip() == "configured"
                and json.loads((HOME / ".config/ming/settings.json").read_bytes())["oobe"]["completed"] is True)
        if phase == "install":
            require(not carrier() and not installed() and not running() and not MARKER.exists()
                    and not command("flatpak", "remotes", "--user", "--columns=name"), "source")
        else:
            require(os.listdir("/sys/class/net") == ["lo"] and installed() and not running(), "network")
            old = json.loads(REPORTS["install"].read_bytes())
            require(old["app"]["commit"] == checked_ref(APP_REF)
                    and old["runtime"]["commit"] == checked_ref(RUNTIME_REF)
                    and MARKER.read_bytes() == DOCUMENT and DESKTOP.is_file(), "retention")
        mark("session")

    def next(self, step, error, limit=65):
        self.step, self.error, self.limit = step, error, limit
        self.started = time.monotonic()

    def finish(self, result):
        self.data["result"] = result
        with REPORTS[self.phase].open("x") as stream:
            json.dump(self.data, stream)
        mark(result)
        time.sleep(.45)
        Gio.Application.get_default().quit()
        return False

    def tick(self):
        try:
            return self.advance()
        except Exception as exc:
            return self.finish(str(exc) if str(exc) in ERRORS else "unknown")

    def advance(self):
        age = time.monotonic() - self.started
        require(age < self.limit, self.error)
        main = next((w for w in Gtk.Window.list_toplevels() if isinstance(w, Adw.ApplicationWindow)
                     and w.get_mapped()), None)
        if main is None:
            return True
        text = "\n".join(labels(main))
        if self.step == "start":
            searches = [w for w in children(main) if isinstance(w, Gtk.SearchEntry)]
            if len(searches) == 1:
                searches[0].set_text(TITLE)
                mark("search")
                self.next("search", "search-missing")
        elif self.step == "search":
            cards = [w for w in children(main) if isinstance(w, Gtk.Button) and w.has_css_class("store-shortcut")
                     and LOCAL_TITLE in labels(w) and any(s.startswith("Flatpak · ") for s in labels(w))
                     and button(w.get_parent(), "查看") is not None]
            if len(cards) == 1:
                click(cards[0])
                self.next("detail", "panel")
        elif self.step == "detail" and button(main, "检查软件源与安装计划"):
            require("个人应用 · Flathub" in text and APP in text, "panel")
            mark("detail")
            if self.phase == "install":
                click(button(main, "检查软件源与安装计划"))
                self.next("source", "source")
            else:
                click(button(main, "查看本机安装状态"))
                self.next("readback", "not-installed")
        elif self.step == "source" and button(main, "添加个人软件源"):
            require(URL in text and FINGERPRINT in text and ORIGIN in text and not carrier(), "source")
            mark("source-plan")
            self.next("approve", "source")
        elif self.step == "approve" and age > 2:
            require(button(main, "添加个人软件源") and FINGERPRINT in text and not carrier(), "source")
            mark("approve-source")
            self.next("connect", "network")
        elif self.step == "connect":
            if not carrier():
                self.error = "no-carrier"
                return True
            if not relay_routes():
                self.error = "no-relay-route"
                return True
            require(FINGERPRINT in text and URL in text, "source")
            click(button(main, "添加个人软件源"))
            self.next("source-applied", "source")
        elif self.step == "source-applied" and "个人软件源已添加" in text:
            require(command("flatpak", "remotes", "--user", "--columns=name") == ORIGIN
                    and not installed(), "source")
            mark("source-ready")
            click(button(main, "检查软件源与安装计划"))
            self.next("runtime", "runtime", 95)
        elif self.step == "runtime" and button(main, "仅安装共享运行时"):
            self.data["runtime"] = expected_description(text, RUNTIME_REF)
            self.data["app"] = expected_description(text, APP_REF)
            require(self.data["runtime"]["commit"] == RUNTIME_COMMIT
                    and self.data["app"]["commit"] == APP_COMMIT, "app")
            mark("runtime-plan")
            self.next("runtime-click", "runtime")
        elif self.step == "runtime-click" and age > 1.5:
            require(expected_description(text, RUNTIME_REF) == self.data["runtime"] and not installed(), "runtime")
            click(button(main, "仅安装共享运行时"))
            self.next("runtime-applied", "runtime", 480)
        elif self.step == "runtime-applied" and "运行时已安装" in text:
            require(checked_ref(RUNTIME_REF) == self.data["runtime"]["commit"] and not installed(), "runtime")
            mark("runtime-ready")
            click(button(main, "检查软件源与安装计划"))
            self.next("app", "app", 95)
        elif self.step == "app" and button(main, "安装此应用"):
            require(expected_description(text, APP_REF) == self.data["app"]
                    and self.data["runtime"]["commit"] in text, "app")
            mark("app-plan")
            self.next("app-click", "app")
        elif self.step == "app-click" and age > 1.5:
            require(expected_description(text, APP_REF) == self.data["app"] and not installed(), "app")
            click(button(main, "安装此应用"))
            self.next("app-applied", "app", 380)
        elif self.step == "app-applied" and button(main, "卸载…"):
            require(checked_ref(APP_REF) == self.data["app"]["commit"] and installed() and not running()
                    and DESKTOP.is_file(), "not-installed")
            mark("installed")
            self.next("disconnected", "network")
        elif self.step == "disconnected" and not carrier():
            require(not running() and checked_ref(RUNTIME_REF) == self.data["runtime"]["commit"], "network")
            MARKER.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            require(MARKER.parent.resolve() == MARKER.parent)
            with MARKER.open("xb") as stream:
                stream.write(DOCUMENT)
            MARKER.chmod(0o600)
            mark("disconnected")
            return self.finish("done")
        elif self.step == "readback" and button(main, "卸载…"):
            require(checked_ref(APP_REF) in text and ORIGIN in text and not running(), "not-installed")
            mark("readback")
            click(button(main, "打开"))
            self.next("launch", "missing-window")
        elif self.step == "launch":
            window = pdf_window()
            if window:
                if not self.initial_window:
                    self.initial_window = window, time.monotonic()
                if self.initial_window[0] == window and time.monotonic() - self.initial_window[1] >= 4:
                    self.data["second_size" if self.reopened else "size"] = window[1]
                    mark("reopened" if self.reopened else "window")
                    self.next("close", "window-gone")
        elif self.step == "close" and age > 4:
            require(pdf_window() == self.initial_window[0], "window-gone")
            command("wmctrl", "-ic", self.initial_window[0][0])
            self.next("closed", "exit")
        elif self.step == "closed" and not running():
            if not self.reopened:
                mark("closed")
                self.reopened = True
                self.initial_window = None
                self.next("open-again", "missing-window")
                return True
            mark("exited")
            click(button(main, "卸载…"))
            self.next("remove", "remove")
        elif self.step == "open-again" and age >= 1:
            require(not running() and checked_ref(APP_REF) == APP_COMMIT, "not-installed")
            click(button(main, "打开"))
            self.next("launch", "missing-window")
        elif self.step == "remove" and button(main, "确认卸载"):
            require("保留应用资料" in text and "共享运行时" in text and button(main, "取消"), "remove")
            mark("confirm-remove")
            click(button(main, "确认卸载"))
            self.next("removed", "remove", 145)
        elif self.step == "removed" and "已卸载，保留了应用资料" in text:
            require(not installed() and not DESKTOP.exists() and not DESKTOP.is_symlink()
                    and MARKER.read_bytes() == DOCUMENT and checked_ref(RUNTIME_REF)
                    and command("flatpak", "remotes", "--user", "--columns=name") == ORIGIN, "retention")
            self.data["preserved"] = hashlib.sha256(DOCUMENT).hexdigest()
            mark("removed")
            return self.finish("done")
        return True


if __name__ == "__main__":
    build_id = sys.argv[1]
    phase_name = phase_identity(build_id)
    if sys.argv[2:] == ["relay"]:
        relay(build_id, phase_name)
        raise SystemExit(0)
    require(len(sys.argv) == 2)
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk, Gio, GLib, Adw
        time.sleep(6)
        driver = Driver(phase_name)
    except Exception:
        mark("identity")
        time.sleep(0.6)
        raise SystemExit(1)
    GLib.timeout_add(270, driver.tick)
    sys.argv = [STORE]
    runpy.run_path(STORE, run_name="__main__")
