"""Unprivileged QA extension. Only the update boot has a restricted interface."""
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import domestic_guest as base
import vm_guest as local

require = base.require
ROOT = base.ROOT
ENTRY = ROOT / "daily_guest.py"
CORE = Path("/usr/local/lib/ming-os/ming-store-core.py")
TITLES = {"motrix":"Motrix（下载管理）", "marktext":"MarkText（Markdown 编辑器）"}
STEPS = {
    "old": ("session", "review", "authorization", "transaction", "launched", "done"),
    "new": ("session", "updates", "card", "review", "authorization", "claimed", "downloaded", "transaction", "done"),
    "reopen": ("session", "launched", "done"),
    "remove": ("session", "review", "authorization", "transaction", "done"),
}
ORIGINAL_PROMPT = base.prompt_message


def configure():
    local.configure()
    base.PROBE = ENTRY
    base.PHASES = tuple(STEPS)
    base.EVENTS = tuple(dict.fromkeys(v for seq in STEPS.values() for v in seq))
    base.ELECTRON = set(TITLES)
    base.WEBKIT = set()
    base.MARKER = base.HOME / "Ming-升级保留.md"
    base.CONTENT = "# 离线回归\n\nMing OS 27 · 合成资料，保留中文和数字 123。\n".encode()
    base.ERRORS += ("page-timeout", "page-unavailable", "home-busy", "unexpected-network", "not-pristine", "no-card", "no-dialog", "no-update", "consent",
                    "network-failed", "digest-refused", "candidate-changed", "cannot-remove", "dependency-request",
                    "unsafe-process", "wrong-card", "inactive", "window-open", "untrusted-provider", "upgrade-audit")
    base.FLAGS += ("daily_home_busy", "daily_home_ready", "daily_selected", "daily_partial", "daily_reading",
                   "daily_center", "daily_no_updates", "daily_meta", "daily_title", "exact_provider", "localized_card", "updates_page", "update_clicked", "vendor_notice",
                   "no_app_while_downloading", "disconnected", "version_changed", "previous_launcher_verified",
                   "synthetic_readback", "download_observed", "launcher_removed", "request_bound", "cold_reopen")


def network(phase):
    adapters = [p for p in Path("/sys/class/net").iterdir() if p.name != "lo"]
    require(len(adapters) == int(phase == "new"), "unexpected-network")
    if not adapters:
        return False
    try:
        return (adapters[0] / "carrier").read_text().strip() == "1"
    except OSError:
        return False


def guarded(build, app):
    dmi = Path("/sys/class/dmi/id")
    uid = os.getuid()
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and app in TITLES
            and Path(__file__) == Path(__file__).resolve() == ENTRY and uid == os.geteuid() and 1000 <= uid < 60000
            and pwd.getpwuid(uid).pw_name == "mingtester" and Path(pwd.getpwuid(uid).pw_dir) == base.HOME
            and not Path("/run/live").exists() and Path("/etc/ming-ota-slot").read_text().strip() == "A"
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == "MingQADaily", "identity")
    for file in (ENTRY, ROOT / "domestic_guest.py", ROOT / "vm_guest.py", ROOT / "plan.json", CORE, Path(base.STORE)):
        require(file.resolve() == file and file.is_file() and file.stat().st_uid == 0
                and not file.stat().st_mode & 0o022, "identity")
    phase = (dmi / "product_version").read_text().strip()
    plan = json.loads((ROOT / "plan.json").read_bytes())
    data = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(phase in STEPS and app == plan["app"] == plan["package"] and data["profile"] == "release-candidate"
            and data["version"] == "27.0.0" and data["architecture"] == "amd64" and data["release_eligible"] is True
            and data["xiahai_included"] is False and data["build_id"] == build and data["source_commit"] == plan["commit"]
            and re.fullmatch("[a-f0-9]{40}", data["source_commit"])
            and re.fullmatch("2700-release-" + plan["commit"][:12] + r"-[0-9]{8}T[0-9]{6}Z", build), "identity")
    if phase == "new":
        for _ in range(40):
            if any(p.name != "lo" for p in Path("/sys/class/net").iterdir()):
                break
            time.sleep(.2)
    require(not network(phase), "unexpected-network")
    return phase, plan


def catalog(plan):
    core = runpy.run_path(str(CORE))
    app = plan["app"]
    provider = core["VendorOfficialProvider"]()
    item = provider.get(app)
    resolved = provider.resolve(app)
    require(core["matches_publisher_deb"](app, item) and core["matches_publisher_deb"](app, resolved)
            and base.reviewed_removal_entry(item, plan) and item.get("install_method") == "vendor-deb"
            and item["download_url"] == plan["url"] and item["download_size"] == plan["new"]["size"]
            and resolved["resolved_version"] == plan["new"]["version"] and resolved["resolved_architecture"] == "amd64"
            and resolved["sha256"] == plan["new"]["sha256"], "untrusted-provider")
    title = runpy.run_path(str(CORE.with_name("ming_market27.py")))["title"](item)
    require(title == TITLES[app], "untrusted-provider")
    return item


def same_version(plan, stage):
    return base.check["package_state"](plan["package"]) == {
        "installed":True, "version":plan[stage]["version"], "architecture":"amd64"}


def preflight(data, plan, phase):
    require({p.name for p in base.MEDIA.iterdir()} == {"old.deb"}, "media")
    item = catalog(plan)
    plan["vendor"] = item
    data["exact_provider"] = True
    if phase in ("old", "remove"):
        local.preflight(data, plan, phase, after_update=(phase == "remove"))
        if phase == "remove":
            require(same_version(plan, "new") and base.marker() and data["profile_files"] > 0
                    and successful_update(base.check["journal"](plan["app"]), plan), "readback")
        return
    media = base.check["run"]("findmnt", "-rn", "-M", str(base.MEDIA), "-o", "FSTYPE,OPTIONS").split()
    require(len(media) == 2 and media[0] == "iso9660"
            and {"ro","nosuid","nodev","noexec"} <= set(media[1].split(","))
            and base.verify_file(base.MEDIA / "old.deb", plan["old"]), "media")
    data.update(input_verified=True, media_readonly=True, offline=phase != "new")
    local.staging(data)
    require(data["staging_clean"] and not base.check["vendor_processes"](plan["app"])
            and not base.check["run"]("dpkg", "--audit") and not base.owner["focused_agent"](), "not-pristine")
    stage = "old" if phase == "new" else "new"
    require(same_version(plan, stage) and base.marker() and data["profile_files"] > 0, "state")
    if phase == "new":
        require(not base.check["journal"](plan["app"]), "not-pristine")
        owned = set(base.check["run"]("dpkg-query", "-L", plan["package"]).splitlines())
        base.launcher(data, plan, owned, plan["old"]["payload"])
        data["previous_launcher_verified"] = True
    else:
        require(successful_update(base.check["journal"](plan["app"]), plan), "readback")


def successful_update(rows, plan):
    if len(rows) != 1:
        return False
    row = rows[0]
    state = row.get("installed_state") or {}
    return (row.get("provider") == "vendor-official" and row.get("app_id") == plan["app"]
            and row.get("action") == "update" and row.get("ok") is True and row.get("state") == "succeeded"
            and state.get("installed") is True and state.get("version") == plan["new"]["version"]
            and state.get("architecture") == "amd64")


def request_identity(packet, uid, name, plan, action):
    return (action in ("update","remove") and type(packet) is dict and type(packet.get("uid")) is int
            and re.fullmatch("[0-9a-f]{32}", name) is not None and
            (packet.get("uid"), packet.get("action"), packet.get("request_id"), packet.get("app_id"),
             packet.get("provider"), packet.get("expected_version")) ==
            (uid, action, name, plan["app"], "vendor-official", plan["new"]["version"]))


def matching_request(plan, phase):
    if phase == "old":
        return local.matching_request(plan, phase)
    require(phase in ("new","remove"), "request")
    uid = os.getuid()
    runtime = Path("/run/user") / str(uid)
    require(os.environ.get("XDG_RUNTIME_DIR") == str(runtime), "request")
    folder = runtime / "ming-os/store/requests"
    files = list(folder.glob("*.json"))
    if len(files) != 1:
        return False
    path, = files
    info = path.lstat()
    action = "update" if phase == "new" else "remove"
    if not (path.resolve() == path and stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
            and not info.st_mode & 0o077 and 0 < info.st_size < 16384
            and request_identity(json.loads(path.read_bytes()), uid, path.stem, plan, action)
            and base.owned_pkexec([base.CONTROL, action, path.stem])):
        return False
    base.data["request_bound"] = True
    return True


def card_matches(labels, plan):
    return (TITLES[plan["app"]] in labels and
            (plan["package"] + " · " + plan["new"]["version"] + " · 厂商官方") in labels)


def notice_matches(heading, body, plan, default, close):
    parts = body.splitlines()
    return (heading == "从厂商下载并安装%s？" % plan["vendor"]["name"]
            and default == close == "cancel" and len(parts) >= 3 and parts[1] == "github.com"
            and parts[0].startswith(plan["new"]["version"] + " · amd64 · ")
            and "SHA256" in body and "HTTPS" in body and "未验证厂商签名" in body)


def quiet():
    require(not base.owner["focused_agent"]() and not base.check["vendor_processes"](base.plan["app"]),
            "unsafe-process")


def visible_page(labels, plan, data):
    # Keep only a fixed vocabulary. No window contents or raw errors.
    for key, text in (("daily_reading", "正在读取软件目录"), ("daily_center", "统一更新中心"),
                      ("daily_no_updates", "本机目录未发现新版本"), ("daily_partial", "部分软件未能检查更新"),
                      ("daily_meta", plan["package"] + " · " + plan["new"]["version"] + " · 厂商官方"),
                      ("daily_title", TITLES[plan["app"]])):
        if text in labels:
            data[key] = True
    require("页面加载超时" not in labels, "page-timeout")
    require("页面暂不可用" not in labels, "page-unavailable")


class Session(local.Session):
    def review(self, main):
        if base.phase == "old":
            return super().review(main)
        quiet()
        ui, plan = base.ui, base.plan
        labels = ui["labels"](main)
        visible_page(labels, plan, base.data)
        if not self.search:
            if "正在读取软件目录" in labels:
                base.data["daily_home_busy"] = True
                self.reason = "home-busy"
                return None
            base.data["daily_home_ready"] = "浏览软件目录" in labels
        if base.phase == "remove":
            if not self.search:
                boxes = [w for w in ui["mapped"](main) if isinstance(w, base.Gtk.SearchEntry)]
                require(len(boxes) == 1, "cannot-remove")
                boxes[0].set_text(plan["vendor"]["name"])
                self.search = True
                self.start, self.reason = time.monotonic(), "cannot-remove"
                return None
            candidates = [w for w in ui["mapped"](main) if isinstance(w, base.Gtk.Button)
                          and w.has_css_class("store-shortcut") and TITLES[plan["app"]] in ui["labels"](w)
                          and ui["button"](w.get_parent(), "打开")]
            if len(candidates) == 1:
                ui["activate"](candidates[0])
                return None
            rows = [w._detail_item for w in ui["mapped"](main) if getattr(w, "_detail_item", None)]
            if len(rows) != 1:
                return None
            item, = rows
            require(item["source_id"] == "vendor-official" and base.reviewed_removal_entry(item, plan)
                    and same_version(plan, "new"), "cannot-remove")
            return ui["button"](main, "卸载")
        require(base.phase == "new", "unexpected")
        if not self.search:
            rows = [w for w in ui["mapped"](main) if isinstance(w, base.Gtk.ListBoxRow)
                    and getattr(w, "page_name", "") == "updates" and "更新" in ui["labels"](w)]
            if len(rows) != 1:
                return None
            rows[0].get_parent().select_row(rows[0])
            base.data["daily_selected"] = bool(rows[0].is_selected())
            self.search = True
            self.start = time.monotonic()
            self.reason = "no-card"
            base.mark("updates")
            return None
        if "其他已安装软件" not in labels:
            return None
        base.data["updates_page"] = True
        cards = [w for w in ui["mapped"](main) if w.has_css_class("ming-store-app-card")
                 and card_matches(ui["labels"](w), plan)]
        if not cards:
            return None
        require(len(cards) == 1, "wrong-card")
        button = ui["button"](cards[0], "更新")
        require(button and getattr(button, "store_action", "") == "update" and same_version(plan, "old")
                and base.owner["session"](self.bus)[1] is False, "wrong-card")
        self.card = cards[0]
        self.step, self.reason, self.start = "confirm", "no-dialog", time.monotonic()
        base.data.update(localized_card=True, update_clicked=True)
        base.mark("card")
        ui["activate"](button)
        return None

    def confirm(self):
        dialogs = [w for w in base.Gtk.Window.list_toplevels() if w.get_mapped() and isinstance(w, base.Adw.MessageDialog)]
        require(time.monotonic() - self.start < 30, "no-dialog")
        if not dialogs:
            return True
        require(len(dialogs) == 1, "consent")
        dialog, = dialogs
        accept = base.ui["button"](dialog, "继续授权")
        if not dialog.is_active() or not accept or time.monotonic() - self.start < .7:
            return True
        require(notice_matches(dialog.get_heading(), dialog.get_body(), base.plan, dialog.get_default_response(),
                               dialog.get_close_response()) and base.owner["session"](self.bus)[1] is False, "consent")
        quiet()
        self.step, self.start, self.reason = "prompt", time.monotonic(), "request"
        base.data["vendor_notice"] = True
        base.mark("review")
        base.ui["activate"](accept)
        return True

    def tick(self):
        try:
            if self.step == "confirm":
                return self.confirm()
            if self.step == "transaction" and base.phase == "new":
                age = time.monotonic() - self.start
                require(age < 365, "transaction-timeout")
                self.updated(age)
                return True
            return super().tick()
        except Exception as exc:
            base.failed(exc)

    def updated(self, age):
        if age < 2.9:
            require(base.owner["focused_agent"](), "focus-lost")
            return
        if base.owner["focused_agent"]():
            require(age < 16, "authorization-timeout")
            return
        quiet()
        if not getattr(self, "claimed", False):
            requests = Path("/run/user") / str(os.getuid()) / "ming-os/store/requests"
            if list(requests.glob("*.json")):
                require(age < 24, "request")
                return
            self.claimed = True
            base.mark("claimed")
        dialogs = [w for w in base.Gtk.Window.list_toplevels() if w.get_mapped() and isinstance(w, base.Adw.MessageDialog)]
        # Neither reviewed new release needs a package beyond the predecessor.
        # Never authorize an unexpected dependency or another network source.
        if dialogs:
            require(len(dialogs) == 1 and dialogs[0].get_heading() == "补齐依赖并继续安装？", "consent")
            cancel = base.ui["button"](dialogs[0], "取消")
            if cancel:
                base.ui["activate"](cancel)
            raise RuntimeError("dependency-request")
        labels = base.ui["labels"](self.card)
        rows = base.check["journal"](base.plan["app"])
        if any("正在下载软件包" in v for v in labels):
            base.data["download_observed"] = True
        done = any(any(t in v for t in ("正在校验软件身份","正在执行软件操作","正在读回安装状态","正在刷新桌面入口"))
                   for v in labels)
        if not getattr(self, "detached", False) and (done or rows):
            self.detached = True
            base.mark("downloaded")
        if not rows:
            return
        reason = {"network_failed":"network-failed","integrity_failed":"digest-refused",
                  "candidate_changed":"candidate-changed"}.get(rows[-1].get("state"), "no-update")
        require(successful_update(rows, base.plan), reason)
        if network("new") or not base.ui["button"](self.card, "卸载"):
            return
        require(same_version(base.plan, "new") and not base.check["run"]("dpkg", "--audit"), "readback")
        require(base.marker() and self.initial and self.initial == base.profile(base.plan["app"]), "state")
        base.data.update(no_app_while_downloading=True, disconnected=True, version_changed=True,
                         store_journal=True, authenticated=True, package_readback=True, audit_clean=True,
                         marker_retained=True, profile_retained=True, synthetic_readback=True)
        base.mark("transaction")
        base.finish("done")


def main():
    configure()
    build, app = sys.argv[1:3]
    base.phase, base.plan = guarded(build, app)
    if sys.argv[3:] == ["relay"]:
        return base.relay(build, app)
    require(len(sys.argv) == 3)
    base.data = {}
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("Atspi", "2.0")
        from gi.repository import Gtk, Adw, Gio, GLib, Atspi
        base.Gtk, base.Adw, base.Gio, base.Atspi = Gtk, Adw, Gio, Atspi
        base.owner = runpy.run_path(str(ROOT / "owner_guest.py"))
        base.driver = runpy.run_path(str(ROOT / "fixture_user.py"))
        base.diagnostics = runpy.run_path(str(ROOT / "launch_diagnostics.py"))
        base.check = base.driver["CHECK"]
        base.check["OWNED_EXECUTABLE_PACKAGES"][app] = base.plan["package"]
        base.ui = runpy.run_path(str(ROOT / "vendor_guest.py"), init_globals={
            "Gtk": Gtk, "Atspi": Atspi, "owner": base.owner, "check": base.check})
        base.preflight = preflight
        base.matching_request = matching_request
        base.prompt_message = lambda phase: ORIGINAL_PROMPT("old" if phase == "old" else "remove")
        Atspi.init()
        time.sleep(5)
        session = Session()
        if base.phase == "reopen":
            base.plan["reopen"] = base.plan["new"]
            base.launch(base.data, base.plan)
            require(base.marker() and not network("reopen") and not base.check["run"]("dpkg","--audit"), "state")
            base.data.update(cold_reopen=True, synthetic_readback=True, marker_retained=True, audit_clean=True)
            base.finish("done")
        GLib.timeout_add(230, session.tick)
        sys.argv = ([base.STORE, "--local-deb", str(base.MEDIA / "old.deb")] if base.phase == "old" else [base.STORE])
        runpy.run_path(base.STORE, run_name="__main__")
    except Exception as exc:
        base.failed(exc)


if __name__ == "__main__":
    main()
