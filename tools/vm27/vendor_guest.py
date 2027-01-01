"""Disposable installed Gtk session. The optional cold-boot settings check has a separate scope."""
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
from xml.etree import ElementTree


ROOT = Path("/usr/local/lib/ming-qa-vendor")
PROBE = ROOT / "vendor_guest.py"
ENTRY = "/etc/xdg/autostart/ming-qa-vendor.desktop"
WIRE = "/run/ming-qa-vendor/events"
HOME = Path("/home/mingtester")
RESULT = HOME / ".cache/ming-qa-vendor.json"
STORE = "/usr/local/bin/ming-store"
HELPER = "/usr/local/sbin/ming-store-control"
CATALOG = Path("/usr/share/ming-os/store/catalog/vendor-official.json")
APPS = {
    "workbuddy": ("workbuddy", "WorkBuddy", "5.11.8", "workbuddy.desktop",
                  "916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22",
                  ("download.codebuddy.cn", "www.workbuddy.cn")),
    "wechat": ("wechat", "微信", "4.1.13.29", "wechat.desktop",
               "d5b21c6e21186a58b2c2fd41712a4ef90f9452735931a6b8500e85c5b0913b0b",
               ("dldir1v6.qq.com",)),
    "qq": ("linuxqq", "QQ", "3.2.36-55723", "qq.desktop",
           "68da7d61a0798f79e65788fb8c07497e1800954c3b7110e510a576d21312f48c",
           ("qqdl.gtimg.cn", "im.qq.com")),
    "tencent-meeting": ("wemeet", "腾讯会议", "3.26.10.401", "wemeetapp.desktop",
                        "70f37b029209c0ef91be9813eebf6650c6cb9a00f7c718490158773e2fe6acaf",
                        ("updatecdn.meeting.qq.com",)),
    "xmind": ("xmind-vana", "Xmind", "27.2.4042-202612282018", "xmind.desktop",
              "3d49f29317b092d87fb0a7f01f6ca16d2fabe8564eb3d890bcac7feab058bd49",
              ("dl3.xmind.app",)),
    "utools": ("utools", "uTools", "8.1.1", "utools.desktop",
               "bf36ec8d627a7a266f76b95b790ab550771d6a204bcd19e1028e4a313928b4b3",
               ("open.u-tools.cn", "res.u-tools.cn")),
}
WORKBUDDY_URL = ("https://download.codebuddy.cn/workbuddy/saas/linux-x64-deb/"
                 "WorkBuddy-linux-x64-deb-5.11.8.45417984-2cb2a2cb.deb")
WORKBUDDY_METADATA = "https://www.workbuddy.cn/v2/update?platform=workbuddy-linux-x64-deb"
WORKBUDDY_DESKTOP = "1a0fa377ae80c18f6c55419d5b5c0a0584cbaa4ab14545564e7f390ef8d35d0e"
CORE = Path("/usr/local/lib/ming-os/ming-store-core.py")
MARKET = CORE.with_name("ming_market27.py")
TITLES = {"wechat": "微信", "qq": "QQ（腾讯聊天）", "tencent-meeting": "腾讯会议",
          "workbuddy": "WorkBuddy（腾讯 AI 办公助手）", "xmind": "Xmind（思维导图）", "utools": "uTools（快捷启动工具）"}
QUERIES = {"workbuddy": "腾讯 AI 办公助手", "qq": "腾讯聊天", "wechat": "微信",
           "tencent-meeting": "腾讯会议", "xmind": "Xmind", "utools": "uTools"}
RENDERER_CHECKS = {"qq", "xmind", "utools"}
OFFICE_VERSION = "27.0.1"
OFFICE_COMMIT = "5669ed59e2f33d0004cc076e3dfb1892e824be9c"
OFFICE_BUILD = "2701-release-5669ed59e2f3-20261231T110035Z"
OFFICE_APP = "tencent-meeting"
CANDIDATE_PROFILES = {"27.0.0-rc.3": ("beta-candidate", "rc3"),
                      "27.0.0": ("release-candidate", "release"),
                      OFFICE_VERSION: ("release-candidate", "release")}
STEPS = ("session", "detail", "review", "consent", "prompt", "authorized", "installed", "offline",
         "first", "closed", "reopened", "exited", "remove", "removed", "done")
# WorkBuddy may keep a tray process. Never reinterpret closing a window
# as exit. Power off before both the next launch and a new removal challenge.
COLD_STEPS = {
    "install": STEPS[:9] + ("window-closed", "done"),
    "reopen": ("session", "detail", "closed", "reopened", "window-closed", "done"),
    "remove": ("session", "detail", "prompt", "authorized", "removed", "done"),
}
EVENTS = STEPS + ("window-closed",)
ERRORS = ("launch-observation-failed", "dependency-review-refused", "desktop-changed", "wrong-phase",
          "window-open", "brand-unapproved", "bad-session", "bad-receipt", "no-store", "no-product", "no-detail", "no-consent",
          "no-focus", "no-dialog", "no-message", "no-user", "no-entry", "no-request", "no-agent",
          "agent-ambiguous", "agent-identity", "agent-hidden", "agent-unmanaged", "agent-multiple",
          "agent-not-active", "agent-no-keyboard-focus", "agent-focus-refused", "agent-focus-lost",
          "store-retained-focus", "session-locked", "entry-not-empty", "entry-not-sensitive",
          "entry-not-focused", "entry-not-readable", "entry-count",
          "auth-not-observed", "auth-timeout", "install-timeout", "no-carrier", "still-online",
          "auth-prompt-remained", "auth-focus-lost", "request-not-claimed", "user-log-missing",
          "ui-not-updated", "authorization_cancelled", "authorization_agent_missing",
          "scope-size", "scope-focus", "scope-surface", "scope-pid", "scope-pixels", "scope-empty",
          "scope-guard", "scope-hidden", "scope-entry", "scope-target", "scope-flatpak", "scope-membership",
          "scope-kind", "scope-controls", "scope-button",
          "unsafe-desktop-entry", "sandbox-disabled", "privacy-boundary", "button-missing", "no-window", "unstable-window", "no-renderer", "still-running",
          "remove-auth-required", "remove-timeout", "readback", "unsafe-state", "unexpected",
          "network_failed", "integrity_failed", "dependency_failed", "authorization_failed",
          "insufficient_space", "provider_unavailable", "identity_mismatch", "candidate_changed",
          "readback_failed", "invalid_package", "dpkg_lock", "refresh_warning", "timeout", "failed")


OBSERVATIONS = ("search-confirmed", "localized-title", "approved-provider", "cached-dependencies", "network-dependencies-refused",
                "background-resident", "normal-exit", "renderer-unconfirmed", "no-prior-process",
                "launch-observation-unavailable", "agent-raised", "request-claimed", "ui-resolving", "ui-downloading", "ui-verifying",
                "ui-installing", "ui-readback", "ui-refreshing", "ui-cancelled", "ui-authorization",
                "dpkg-installed", "receipt-available", "agent-dismissed", "auth-window-retained")


def require(ok, name="unsafe-state"):
    if not ok:
        raise RuntimeError(name)


def identity(build, app):
    require(__debug__ and sys.platform == "linux" and Path(__file__).resolve() == PROBE
            and os.getuid() == os.geteuid() and 1000 <= os.getuid() < 60000
            and pwd.getpwuid(os.getuid()).pw_name == "mingtester"
            and Path(pwd.getpwuid(os.getuid()).pw_dir) == HOME and app in APPS
            and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAVendor"
            and not Path("/run/live").exists() and Path("/etc/ming-ota-slot").read_text().strip() == "A")
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(receipt.get("version") in CANDIDATE_PROFILES, "bad-receipt")
    profile, tag = CANDIDATE_PROFILES[receipt["version"]]
    office = receipt["version"] == OFFICE_VERSION
    if office:
        require((app, receipt["source_commit"], build) == (OFFICE_APP, OFFICE_COMMIT, OFFICE_BUILD),
                "bad-receipt")
    require(receipt["build_id"] == build and receipt["profile"] == profile and receipt["architecture"] == "amd64"
            and (tag == "release" or app in {"wechat", "qq", "tencent-meeting"})
            and receipt["release_eligible"] is True and re.fullmatch("[0-9a-f]{40}", receipt["source_commit"])
            and (tag != "release" or receipt.get("xiahai_included") is False)
            and re.fullmatch(("2701-" if office else "2700-") + tag + "-" + receipt["source_commit"][:12] + r"-[0-9]{8}T[0-9]{6}Z", build),
            "bad-receipt")


def relay(build, app):
    # Only relay known enums from this exact fixture process. Never forward
    # arbitrary text, clipboard, titles, application output or credentials.
    expected = [b"/usr/bin/python3", b"-IB", bytes(PROBE), build.encode(), app.encode(), b""]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        channel.settimeout(680)
        sender = None
        for _ in range(48):
            payload, meta, flags, _ = channel.recvmsg(64, socket.CMSG_SPACE(12))
            require(not flags and len(meta) == 1)
            level, kind, data = meta[0]
            require(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS)
            pid, uid, _gid = struct.unpack("iII", data)
            require(uid == os.getuid() and pid > 1 and (sender is None or sender == pid))
            require(Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") == expected)
            sender = pid
            event = payload.decode("ascii")
            require(event in EVENTS + ERRORS + OBSERVATIONS)
            prefix = "MING_VENDOR_METRIC:" if event in OBSERVATIONS else "MING_VENDOR27:"
            print(prefix + event + ";", flush=True)
            if event == "done" or event in ERRORS:
                return


def mark(event):
    require(event in EVENTS + ERRORS + OBSERVATIONS)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(event.encode("ascii"), WIRE)


def local_request(app, version, action="install"):
    require(action == "install" or (app == "workbuddy" and action == "remove"), "no-request")
    runtime = Path("/run/user") / str(os.getuid())
    if os.environ.get("XDG_RUNTIME_DIR") != str(runtime):
        return False
    folder = runtime / "ming-os/store/requests"
    files = list(folder.glob("*.json"))
    if len(files) != 1:
        return False
    path = files[0]
    info = path.lstat()
    if (path.resolve() != path or not path.is_file() or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or not 0 < info.st_size <= 16384 or not re.fullmatch("[a-f0-9]{32}", path.stem)):
        return False
    obj = json.loads(path.read_bytes())
    if (obj.get("uid"), obj.get("provider"), obj.get("app_id"), obj.get("expected_version"),
            obj.get("action"), obj.get("request_id")) != (
            os.getuid(), "vendor-official", app, version, action, path.stem):
        return False
    # pkexec is the child of the authenticated store, not a background dialog.
    for child in Path("/proc/self/task").glob("*/children"):
        try:
            pids = child.read_text().split()
        except OSError:
            continue
        for pid in pids:
            try:
                cmd = Path("/proc", pid, "cmdline").read_bytes().split(b"\0")
                if (cmd[0] in (b"pkexec", b"/usr/bin/pkexec") and
                        cmd[1:] == [HELPER.encode(), action.encode(), path.stem.encode(), b""]):
                    return True
            except OSError:
                continue
    return False


def agent_window():
    """Find a single mapped top-level dialog by package, uid and PID, never by title."""
    run = check["run"]
    pids = run("pgrep", "-u", str(os.getuid()), "-x", "lxpolkit", allowed=(0, 1)).split()
    if not pids:
        return "no-agent", None
    if len(pids) != 1 or not pids[0].isdigit():
        return "agent-ambiguous", None
    pid = pids[0]
    proc = Path("/proc") / pid
    if (proc.stat().st_uid != os.getuid() or
            (proc / "exe").resolve(strict=True) != Path("/usr/bin/lxpolkit").resolve(strict=True)):
        return "agent-identity", None
    visible = run("xdotool", "search", "--onlyvisible", "--pid", pid, allowed=(0, 1)).splitlines()
    if not visible:
        return "agent-hidden", None
    clients = run("xprop", "-root", "_NET_CLIENT_LIST")
    ids = [wid for wid in re.findall(r"0x[0-9a-fA-F]+", clients) if str(int(wid, 16)) in visible]
    if len(ids) != 1:
        return "agent-multiple" if ids else "agent-unmanaged", None
    wid = ids[0]
    if run("xdotool", "getwindowpid", wid, allowed=(0, 1)) != pid:
        return "agent-identity", None
    if owner["focused_agent"]() == int(pid):
        return "focused", wid
    active = run("xdotool", "getactivewindow", allowed=(0, 1))
    if active == str(int(wid, 16)):
        return "agent-no-keyboard-focus", wid
    who = run("xdotool", "getwindowfocus", "getwindowpid", allowed=(0, 1))
    return ("store-retained-focus" if who == str(os.getpid()) else "agent-not-active"), wid


def focus_verified_agent():
    # The Store confirmation dialog can finish unmapping *after* the separate
    # auth agent appeared. Ask the WM to raise only that verified top level.
    # This sends no text, clicks or password. A fresh full check is mandatory.
    state, wid = agent_window()
    if wid and state != "focused":
        result = subprocess.run(["wmctrl", "-i", "-a", wid], timeout=3, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if result.returncode:
            return "agent-focus-refused"
    return state


def entry_detail():
    """Diagnose an already identified agent after message and user checks."""
    pid = owner["focused_agent"]()
    if not pid:
        return "agent-focus-lost"
    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if not app or app.get_process_id() != pid:
            continue
        pending, entries = [app], []
        for _ in range(90):
            if not pending:
                break
            widget = pending.pop()
            if widget is None:
                continue
            if widget.get_role() == Atspi.Role.PASSWORD_TEXT:
                if widget.get_state_set().contains(Atspi.StateType.SHOWING):
                    entries.append(widget)
                continue
            pending.extend(widget.get_child_at_index(n) for n in range(min(24, widget.get_child_count())))
        if len(entries) != 1:
            return "entry-count"
        field = entries[0]
        if not field.get_state_set().contains(Atspi.StateType.SENSITIVE):
            return "entry-not-sensitive"
        if field.get_text_iface() is None:
            return "entry-not-readable"
        if field.get_text_iface().get_character_count() != 0:
            return "entry-not-empty"
        if not field.get_state_set().contains(Atspi.StateType.FOCUSED):
            component = field.get_component_iface()
            if component is not None:
                component.grab_focus()
            return "entry-not-focused"
    return "no-entry"


def mapped(widget):
    if widget is None or not widget.get_mapped():
        return
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from mapped(child)
        child = child.get_next_sibling()


def button(root, title):
    hits = [w for w in mapped(root) if isinstance(w, Gtk.Button) and w.is_sensitive()
            and (w.get_label() == title or (not w.get_label() and labels(w) == [title]))]
    if len(hits) == 1:
        return hits[0]
    return None


def labels(root):
    return [w.get_text() for w in mapped(root) if isinstance(w, Gtk.Label)]


def activate(widget):
    require(widget is not None and widget.get_mapped() and widget.is_sensitive(), "button-missing")
    require(widget.activate(), "button-missing")


def nic_carrier():
    nets = [p for p in Path("/sys/class/net").iterdir() if p.name != "lo"]
    require(len(nets) == 1)
    try:
        return (nets[0] / "carrier").read_text().strip()
    except OSError:
        return ""


def approved_workbuddy(core):
    # Deliberately call the installed provider. The raw website record confers
    # no installation rights and the fixture never changes the approval set.
    item = core["VendorOfficialProvider"]().resolve("workbuddy")
    pin = core["BRAND_DEB_PINS"]["workbuddy"]
    require(core["matches_brand_deb"]("workbuddy", item)
            and pin["selector"] == WORKBUDDY_METADATA and pin["product_version"] == "5.11.8.45417984"
            and item["download_url"] == WORKBUDDY_URL and item["download_size"] == 450449560
            and item["desktop_sha256"] == WORKBUDDY_DESKTOP
            and item["identity"] == {"type": "sha256", "sha256": APPS["workbuddy"][4]}
            and item["sha256"] == APPS["workbuddy"][4] and item["resolved_version"] == APPS["workbuddy"][2]
            and item["resolved_architecture"] == "amd64" and item["enabled"] is True
            and item["protected"] is False and item["installation_mode"] == "catalog", "brand-unapproved")
    return item


def result_path(phase):
    require(phase in COLD_STEPS, "wrong-phase")
    return RESULT if phase == "install" else RESULT.with_suffix("." + phase + ".json")


def cached_plan(body, details):
    """Only a finite, local, non-upgrading plan from the signed repository."""
    count = re.fullmatch(r"需补齐 ([1-9][0-9]?) 个依赖包  ·  无需联网\n下载 0 B  ·  预计新增占用 [0-9.]+ (?:[KMG]i)?B", body)
    rows = details.split("\n\n")
    return bool(count and len(rows) == int(count[1]) and all(re.fullmatch(
        r"[a-z0-9][a-z0-9+.-]{0,179}  [0-9][a-zA-Z0-9.+:~-]{0,239}\n"
        r"(?:Ming OS 内置签名仓库|Debian trixie(?:-security|-updates)? main)  ·  本地已校验  ·  新增 [0-9.]+ (?:[KMG]i)?B",
        row) for row in rows))


class Probe:
    def __init__(self, app):
        self.app = app
        self.pkg, self.name, self.version, self.desktop, self.digest, self.hosts = APPS[app]
        self.phase = "install"
        if app == "workbuddy":
            path = ROOT / "phase"
            require(path.resolve() == path and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022,
                    "wrong-phase")
            self.phase = path.read_text()
            require(self.phase in COLD_STEPS, "wrong-phase")
            try:
                self.item = approved_workbuddy(runpy.run_path(str(CORE)))
            except Exception:
                raise RuntimeError("brand-unapproved") from None
            mark("approved-provider")
        else:
            self.item, = [s for s in json.loads(CATALOG.read_bytes())["applications"] if s["app_id"] == app]
        self.steps = COLD_STEPS[self.phase] if app == "workbuddy" else STEPS
        self.result = result_path(self.phase)
        self.action = "remove" if self.phase == "remove" else "install"
        self.modern = MARKET.is_file()
        self.title = self.name
        if self.modern:
            self.title = runpy.run_path(str(MARKET))["title"](self.item)
            require(self.title == TITLES[app], "bad-receipt")
        require(self.modern or app != "workbuddy", "bad-receipt")
        require((self.item["package_name"], self.item["version"], self.item["name"], self.item["architectures"],
                 self.item["identity"]["sha256"], self.item["desktop_ids"]) ==
                (self.pkg, self.version, self.name, ["amd64"], self.digest, [self.desktop]), "bad-receipt")
        policy = ElementTree.parse("/usr/share/polkit-1/actions/org.mingos.store.manage.policy")
        action = policy.find("./action[@id='org.mingos.store.manage']")
        self.message = action.findtext("message")
        require(self.message and action.findtext("annotate[@key='org.freedesktop.policykit.exec.path']") == HELPER
                and action.findtext("defaults/allow_active") == "auth_admin_keep", "bad-receipt")
        require(HOME == Path.home() == HOME.resolve() and HOME.stat().st_uid == os.getuid()
                and (HOME / ".config/ming-os/oobe-account-done").read_text().strip() == "configured"
                and json.loads((HOME / ".config/ming/settings.json").read_bytes())["oobe"]["completed"] is True
                and RESULT.parent.resolve() == RESULT.parent and not self.result.exists() and not self.result.is_symlink(), "bad-session")
        self.bus = owner["connect"]()
        require(owner["session"](self.bus)[1] is False and owner["focused_agent"]() is None, "bad-session")
        require(not self.running(), "still-running")
        rows = check["journal"](app)
        if self.phase == "install":
            require(not check["package_state"](self.pkg)["installed"] and not rows, "bad-session")
        else:
            require(len(rows) == 1 and rows[0]["action"] == "install" and rows[0]["state"] == "succeeded"
                    and rows[0]["ok"] is True and check["package_state"](self.pkg) == {
                        "installed": True, "version": self.version, "architecture": "amd64"}, "bad-session")
            self.owned = set(check["run"]("dpkg-query", "-L", self.pkg).splitlines())
            self.require_offline()
            mark("no-prior-process")
        self.stage = "session"
        self.start = time.monotonic()
        self.data = {"windows": []}
        self.boundary = None
        self.check_scope = (app == "tencent-meeting" and
                            json.loads(Path("/etc/ming-os-build.json").read_bytes())["profile"] == "release-candidate")
        self.samples = []
        self.sample_after = 0
        self.failure = "no-product"
        self.stable = None
        self.passive = None
        self.focus_attempts = 0
        self.next_activation = 0
        self.seen = set()
        self.next_sample = 0
        self.search_requested = False
        mark("session")

    def require_offline(self):
        if self.phase == "install":
            require(nic_carrier() == "0", "still-online")
        else:
            require({p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}, "still-online")

    def review_dependencies(self, windows):
        dialogs = [w for w in windows if isinstance(w, Adw.MessageDialog)]
        if not dialogs:
            return
        require(len(dialogs) == 1 and self.action == "install", "dependency-review-refused")
        dialog = dialogs[0]
        if not dialog.is_active() or "cached-dependencies" in self.seen:
            return
        body = dialog.get_body() or ""
        if "需要联网" in body:
            self.note("network-dependencies-refused")
        extra = labels(dialog.get_extra_child())
        allowed = (dialog.get_heading() == "补齐依赖并继续安装？"
                   and dialog.get_default_response() == dialog.get_close_response() == "cancel"
                   and len(extra) == 1 and cached_plan(body, extra[0])
                   and button(dialog, "补齐依赖并安装") and not owner["focused_agent"]()
                   and owner["session"](self.bus)[1] is False and not self.running())
        if not allowed:
            if dialog.get_heading() == "补齐依赖并继续安装？" and button(dialog, "取消"):
                activate(button(dialog, "取消"))
            raise RuntimeError("dependency-review-refused")
        self.note("cached-dependencies")
        activate(button(dialog, "补齐依赖并安装"))

    def running(self):
        return check["vendor_processes"](self.app)

    def note(self, event):
        if event not in self.seen:
            mark(event)
            self.seen.add(event)

    def installation_progress(self, age, main):
        # Once submission begins, do not touch the password field again.
        # A lost challenge must abort the one input sequence, never retry.
        pending = bool(list((Path("/run/user") / str(os.getuid()) / "ming-os/store/requests").glob("*.json")))
        focused = owner["focused_agent"]()
        if age < 2.9 and pending and not focused:
            raise RuntimeError("auth-focus-lost")
        if not pending:
            self.note("request-claimed")
        if not focused:
            self.note("agent-dismissed")
        if pending and focused and age > 9:
            self.note("auth-window-retained")
        if pending and age > 22:
            raise RuntimeError("auth-prompt-remained" if focused else "request-not-claimed")
        if age < self.next_sample:
            return
        self.next_sample = age + 1
        text = "\n".join(labels(main))
        for phrase, stage in (("正在解析可信软件来源", "ui-resolving"), ("正在下载软件包", "ui-downloading"),
                              ("正在校验软件身份", "ui-verifying"), ("正在执行软件操作", "ui-installing"),
                              ("正在读回安装状态", "ui-readback"), ("正在刷新桌面入口", "ui-refreshing"),
                              ("等待管理员授权", "ui-authorization"), ("等待系统授权", "ui-authorization"),
                              ("授权被取消", "ui-cancelled"), ("已取消授权", "ui-cancelled")):
            if phrase in text:
                self.note(stage)
        if self.action == "install" and not pending and "dpkg-installed" not in self.seen:
            try:
                if check["package_state"](self.pkg)["installed"]:
                    self.note("dpkg-installed")
            except RuntimeError:
                pass

    def advance(self, name, failure):
        require(self.steps[self.steps.index(self.stage) + 1] == name)
        self.stage, self.start, self.failure = name, time.monotonic(), failure
        mark(name)

    def diagnose_launch(self, age, final=False):
        if self.app not in diagnostics["TARGETS"] or len(self.samples) >= 16:
            return
        if not final and age < self.sample_after:
            return
        self.sample_after = next((n for n in (2, 5, 12, 40, 60) if n > age), 100)
        try:
            processes = self.running()
            row, target = diagnostics["desktop_entry"](Gio, self.desktop, self.owned)
            row.update(diagnostics["process_observations"](processes, self.owned, target, driver["renderer_status"]))
            row.update(diagnostics["window_observations"](processes, check["run"]))
            row.update(phase=self.stage, elapsed_ms=int(age * 1000))
            self.samples.extend(diagnostics["verified"]([row]))
        except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
            self.note("launch-observation-unavailable")

    def record(self, name):
        with self.result.open("x", encoding="utf-8") as out:
            result = dict(self.data, stage=self.stage, result=name)
            if self.samples:
                result["launch_samples"] = self.samples
            json.dump(result, out)
        mark(name)
        # Keep the sender alive until SO_PASSCRED has been checked.
        time.sleep(.5)
        Gio.Application.get_default().quit()

    def poll(self):
        try:
            return self.tick()
        except Exception as exc:
            code = str(exc) if type(exc) is RuntimeError and str(exc) in ERRORS else "unexpected"
            try:
                self.record(code)
            except Exception:
                os._exit(2)
            return False

    def tick(self):
        if self.phase != "install":
            self.require_offline()
        age = time.monotonic() - self.start
        limit = 360 if self.stage == "authorized" else 65 if self.stage in ("offline", "closed", "remove") else 35
        require(age < limit, self.failure)
        windows = [w for w in Gtk.Window.list_toplevels() if w.get_mapped()]
        main = next((w for w in windows if isinstance(w, Adw.ApplicationWindow)), None)
        if self.stage == "session":
            if not main or (self.phase == "install" and nic_carrier() != "0"):
                return True
            if (self.modern or self.app in {"xmind", "utools"}) and not self.search_requested:
                searches = [w for w in mapped(main) if isinstance(w, Gtk.SearchEntry)]
                require(len(searches) == 1, "no-product")
                searches[0].set_text(QUERIES[self.app])
                self.search_requested = True
                return True
            if self.modern:
                searches = [w for w in mapped(main) if isinstance(w, Gtk.SearchEntry)]
                if (len(searches) != 1 or searches[0].get_text() != QUERIES[self.app]
                        or not any(label.startswith("搜索结果 · ") for label in labels(main))):
                    return True
                self.note("search-confirmed")
            cards = [w for w in mapped(main) if isinstance(w, Gtk.Button) and w.has_css_class("store-shortcut")
                     and self.title in labels(w)
                     and button(w.get_parent(), "安装" if self.phase == "install" else "打开") is not None]
            if len(cards) == 1:
                activate(cards[0])
                self.advance("detail", "no-detail")
            return True
        if self.stage == "detail":
            if not main or not button(main, "安装" if self.phase == "install" else "卸载"):
                return True
            text = "\n".join(labels(main))
            if self.title not in labels(main) or not all(value in text for value in ("厂商官方", self.version, "amd64", self.pkg)):
                return True
            if self.modern:
                rows = [w._detail_item for w in mapped(main) if isinstance(w, Adw.ActionRow)
                        and getattr(w, "_detail_item", None)]
                require(len(rows) == 1 and rows[0].get("source_id") == "vendor-official"
                        and all(rows[0].get(key) == self.item[key] for key in
                                ("app_id", "version", "package_name", "download_url", "desktop_ids", "identity"))
                        and rows[0].get("enabled") is True and rows[0].get("installation_mode") == "catalog",
                        "identity_mismatch")
                self.note("localized-title")
            if self.phase != "install":
                self.require_offline()
                if not main.is_active() or not button(main, "打开"):
                    return True
                require(not self.running() and not owner["focused_agent"](), "still-running")
                if self.phase == "reopen":
                    self.advance("closed", "no-window")
                else:
                    activate(button(main, "卸载"))
                    self.advance("prompt", "no-dialog")
                return True
            activate(button(main, "安装"))
            self.advance("review", "no-consent")
            return True
        if self.stage == "review":
            dialog = next((w for w in windows if isinstance(w, Adw.MessageDialog)), None)
            if not dialog or not button(dialog, "继续授权"):
                return True
            require(dialog.get_heading() == "从厂商下载并安装%s？" % self.name and
                    all(t in dialog.get_body() for t in (self.hosts[0], self.version, "SHA256", "amd64"))
                    and dialog.get_default_response() == "cancel" and dialog.get_close_response() == "cancel",
                    "no-consent")
            if age < 1 or not dialog.is_active() or owner["focused_agent"]():
                return True
            self.advance("consent", "no-dialog")
            return True
        if self.stage == "consent":
            if age < 6:
                return True
            dialog, = [w for w in windows if isinstance(w, Adw.MessageDialog)]
            require(dialog.is_active() and not owner["focused_agent"]() and not self.running())
            activate(button(dialog, "继续授权"))
            self.advance("prompt", "no-dialog")
            return True
        if self.stage == "prompt":
            if not local_request(self.app, self.version, self.action):
                self.failure = "no-request"
                return True
            if owner["focused_agent"]() is None:
                if age > 1 and age >= self.next_activation and self.focus_attempts < 3:
                    self.failure = focus_verified_agent()
                    if self.failure in ("store-retained-focus", "agent-not-active", "agent-no-keyboard-focus"):
                        self.note("agent-raised")
                    self.next_activation = age + 3
                    self.focus_attempts += 1
                else:
                    self.failure, _ = agent_window()
                if self.failure == "focused":
                    self.failure = "agent-focus-lost"
                return True
            state = owner["inspect_prompt"](self.message)
            if state != "ready":
                self.failure = state if state in ERRORS else "no-dialog"
                if state == "no-entry":
                    self.failure = entry_detail()
                return True
            require(owner["session"](self.bus)[1] is False, "session-locked")
            require(not self.running() and local_request(self.app, self.version, self.action), "no-request")
            if not owner["focused_agent"]() or owner["inspect_prompt"](self.message) != "ready":
                self.failure = "agent-focus-lost"
                return True
            # End all field inspection before the host may send a single input batch.
            self.advance("authorized", "remove-timeout" if self.phase == "remove" else "install-timeout")
            return True
        if self.stage in ("authorized", "remove"):
            removing = self.stage == "remove" or self.phase == "remove"
            if self.stage == "remove" and owner["focused_agent"]():
                raise RuntimeError("remove-auth-required")
            if self.stage == "authorized":
                self.installation_progress(age, main)
                if not removing:
                    self.review_dependencies(windows)
                else:
                    require(not self.running(), "still-running")
            rows = check["journal"](self.app)
            if len(rows) < (2 if removing else 1):
                if not removing and "dpkg-installed" in self.seen and button(main, "打开"):
                    raise RuntimeError("user-log-missing")
                return True
            if not removing:
                self.note("receipt-available")
                self.failure = "ui-not-updated"
            row = rows[-1]
            require(row.get("action") == ("remove" if removing else "install"), "readback")
            state = row.get("state")
            require(state == "succeeded" and row.get("ok") is True,
                    state if state in ERRORS else "readback")
            require(row["installed_state"]["installed"] is (not removing), "readback")
            installed = check["package_state"](self.pkg)
            if removing:
                require(not installed["installed"] and not self.running()
                        and not (Path("/usr/share/applications") / self.desktop).exists(), "readback")
                if main and "已卸载" in labels(main) and button(main, "安装"):
                    self.advance("removed", "readback")
                return True
            require(installed == {"installed": True, "version": self.version, "architecture": "amd64"}
                    and not self.running() and not owner["focused_agent"](), "readback")
            if main and button(main, "打开") and button(main, "卸载"):
                self.owned = set(check["run"]("dpkg-query", "-L", self.pkg).splitlines())
                require("/usr/share/applications/" + self.desktop in self.owned, "readback")
                self.advance("installed", "still-online")
            return True
        if self.stage == "installed":
            if nic_carrier() == "0" and not self.running():
                if self.check_scope:
                    require(not owner["focused_agent"](), "unsafe-state")
                    self.failure = "privacy-boundary"
                    if self.boundary is None:
                        self.boundary = permissions["Boundary"](Gio.Application.get_default(), self.owned)
                        return True
                    scope = self.boundary.tick()
                    if scope is None:
                        return True
                    self.data["permission_scope"] = dict(scope,launches=[])
                self.advance("offline", "no-window")
            return True
        if self.stage in ("offline", "closed"):
            self.require_offline()
            if not self.stable:
                if age < 1:
                    return True
                require(not self.running())
                if self.app in diagnostics["TARGETS"]:
                    self.diagnose_launch(age, final=True)
                    require(self.samples and self.samples[-1]["phase"] == self.stage
                            and self.samples[-1]["entry_owned"] and self.samples[-1]["entry_visible"],
                            "unsafe-desktop-entry")
                    require(not self.samples[-1]["entry_disables_sandbox"], "sandbox-disabled")
                    if self.app == "workbuddy":
                        desktop = Path("/usr/share/applications") / self.desktop
                        require(hashlib.sha256(desktop.read_bytes()).hexdigest() == WORKBUDDY_DESKTOP
                                and self.samples[-1]["exec_owned"], "desktop-changed")
                self.sample_after = 0
                activate(button(main, "打开"))
                self.stable = (None, time.monotonic())
                return True
            self.diagnose_launch(age)
            sample = driver["window"](self.app, self.owned)
            if self.app == "workbuddy" and self.passive is not None:
                if self.passive.tick(self, check, owner, sample):
                    return True
            if not sample:
                self.stable = (None, time.monotonic())
                return True
            if self.stable[0] != sample[:2]:
                self.stable = (sample[:2], time.monotonic())
                return True
            if time.monotonic() - self.stable[1] < 4:
                return True
            observed = dict(size=sample[2], stable_seconds=4)
            if self.app == "workbuddy":
                action = ROOT / "tray_action.py"
                if self.passive is None and "passive_samples" not in self.data and action.is_file():
                    require(action.resolve() == action and action.stat().st_uid == 0
                            and not action.stat().st_mode & 0o022, "readback")
                    if age >= 40:
                        self.data["passive_samples"] = [dict(elapsed_ms=0, state="time-limit",
                                                              processes=None, isolation=None)]
                    else:
                        require(check["run"]("xdotool", "getwindowpid", sample[1]) == sample[0], "unstable-window")
                        self.passive = runpy.run_path(str(action))["PassiveObservation"](sample)
                        self.data["passive_samples"] = self.passive.rows
                        if self.passive.tick(self, check, owner, sample):
                            return True
                previous = len(self.samples)
                self.diagnose_launch(age, final=True)
                require(len(self.samples) == previous + 1 and self.samples[-1]["phase"] == self.stage
                        and self.samples[-1]["owned_processes"] > 0, "launch-observation-failed")
                require(not any(row["process_sandbox_off"] for row in self.samples), "sandbox-disabled")
                observed.update(driver["renderer_status"](self.running()))
                if not observed["renderer_restricted"]:
                    self.note("renderer-unconfirmed")
            elif self.app in RENDERER_CHECKS:
                observed.update(driver["renderer_status"](self.running()))
                self.diagnose_launch(age, final=True)
                require(observed["renderer_restricted"], "no-renderer")
                if self.app in diagnostics["TARGETS"]:
                    require(not any(row["process_sandbox_off"] for row in self.samples), "sandbox-disabled")
            self.data["windows"].append(observed)
            pid, wid, _ = sample
            if self.check_scope:
                self.data["permission_scope"]["launches"].append(permissions["package_window"](pid,self.owned))
            require(check["run"]("xdotool", "getwindowpid", wid) == pid, "unstable-window")
            if self.app == "workbuddy":
                self.require_offline()
                probe = runpy.run_path(str(ROOT / "session_probe.py"))["SessionProbe"]
                # Only an explicitly staged cold-boot trial may inspect the
                # pre-login Help > Settings entry. The primary observations
                # above are immutable even if the separate panel has a renderer.
                trial = ROOT / "buddy_settings.py"
                if self.phase == "reopen" and trial.is_file():
                    require(trial.resolve() == trial and trial.stat().st_uid == 0
                            and not trial.stat().st_mode & 0o022 and trial.stat().st_nlink == 1, "readback")
                    reviewer = runpy.run_path(str(trial))
                    result = reviewer["observe"](self, check, owner, sample, Atspi,
                                                 runpy.run_path(str(ROOT / "tray_action.py")))
                    self.data["prelogin_panel"] = result
                    require(result["safe_return"], "unstable-window")
                    self.require_offline()
                self.residence = probe(self.app, self.owned, self.running(), int(pid))
                action = ROOT / "tray_action.py"
                if action.is_file():
                    require(action.resolve() == action and action.stat().st_uid == 0
                            and not action.stat().st_mode & 0o022, "readback")
                    self.tray_visible = runpy.run_path(str(action))["observe_visible"](self, check, owner)
                    self.require_offline()
                    require(check["run"]("xdotool", "getwindowpid", wid) == str(pid), "window-open")
            check["run"]("wmctrl", "-i", "-c", wid)
            self.advance("first" if self.stage == "offline" else "reopened", "still-running")
            return True
        if self.stage in ("first", "reopened"):
            if self.app == "workbuddy":
                self.require_offline()
                if age < 9:
                    return True
                processes = self.running()
                self.data.setdefault("remaining_at_nine", len(processes))
                if processes and age < 20:
                    self.residence.sample(processes)
                    return True
                status = diagnostics["window_observations"](processes, check["run"])
                require(status["mapped"] == 0, "window-open")
                row = self.residence.finish(processes)
                self.data.update(close_remaining=len(processes), window_closed=True, residence=row)
                if processes:
                    self.note("background-resident")
                elif not (row["fatal_signal_exits"] or row["other_signal_exits"] or row["nonzero_exits"]):
                    self.note("normal-exit")
                self.advance("window-closed", "readback")
                return True
            if self.running():
                return True
            self.stable = None
            main.present()
            self.advance("closed" if self.stage == "first" else "exited", "no-window")
            return True
        if self.stage == "exited":
            if age < 1 or not main.is_active():
                return True
            require(not self.running() and not owner["focused_agent"]())
            activate(button(main, "卸载"))
            self.advance("remove", "remove-timeout")
            return True
        require(self.stage in ("removed", "window-closed") and not check["run"]("dpkg", "--audit"), "readback")
        if self.stage == "window-closed" and self.app == "workbuddy":
            self.require_offline()
            action = ROOT / "tray_action.py"
            if action.is_file():
                require("tray_action" not in self.data and "residence" in self.data and
                        action.resolve() == action and action.stat().st_uid == 0
                        and not action.stat().st_mode & 0o022, "readback")
                self.data["tray_action"] = runpy.run_path(str(action))["exercise"](self, check, owner)
                self.require_offline()
        self.record("done")
        return False


if __name__ == "__main__":
    build_id, app_id = sys.argv[1:3]
    identity(build_id, app_id)
    if sys.argv[3:] == ["relay"]:
        relay(build_id, app_id)
        raise SystemExit(0)
    require(len(sys.argv) == 3)
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("Atspi", "2.0")
        from gi.repository import Gio, Gtk, Adw, GLib, Atspi
        owner = runpy.run_path(str(ROOT / "owner_guest.py"))
        driver = runpy.run_path(str(ROOT / "fixture_user.py"))
        diagnostics = runpy.run_path(str(ROOT / "launch_diagnostics.py"))
        permissions = runpy.run_path(str(ROOT / "permission_boundary.py"),run_name="ming_vendor_scope")
        check = driver["CHECK"]
        time.sleep(5)
        Atspi.init()
        probe = Probe(app_id)
    except Exception as exc:
        mark(str(exc) if type(exc) is RuntimeError and str(exc) in ERRORS else "bad-session")
        time.sleep(.5)
        raise SystemExit(1)
    GLib.timeout_add(280, probe.poll)
    sys.argv = [STORE] if probe.modern else [STORE, "--search=" + probe.pkg]
    runpy.run_path(STORE, run_name="__main__")
