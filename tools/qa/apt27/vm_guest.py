"""Autostart in the disposable, already installed owner session. No admin API."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_case as case
from vm_case import APP, VERSION, ORDERS, ERRORS, require

ROOT = Path("/usr/local/lib/ming-qa-apt27")
PROBE = ROOT / "vm_guest.py"
HOME = Path("/home/mingtester")
STORE = "/usr/local/bin/ming-store"
INSTALLER = "/usr/local/sbin/ming-package-installer"
JOURNAL = HOME / ".local/state/ming-os/store/transactions.jsonl"
STAGING = Path("/run/user") / str(os.getuid()) / "ming-os/store/local-deb"
CACHE_STAGE = HOME / ".cache/ming-os/store/local-deb"
PHASES = tuple(ORDERS)
FILES = ("architecture", "missing", "conflict", "valid")


def result(phase):
    return HOME / ".cache" / ("ming-apt27-" + phase + ".json")


def guarded(build):
    uid = os.getuid()
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and Path(__file__).resolve() == PROBE
            and uid == os.geteuid() and 1000 <= uid < 60000 and pwd.getpwuid(uid).pw_name == "mingtester"
            and HOME == Path(pwd.getpwuid(uid).pw_dir) and not Path("/run/live").exists()
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == "MingQAApt27"
            and set(os.listdir("/sys/class/net")) == {"lo"} and Path("/etc/ming-ota-slot").read_text().strip() == "A",
            "identity")
    phase = (dmi / "product_version").read_text().strip()
    manifest = ROOT / "plan.json"
    require(manifest.resolve() == manifest and manifest.stat().st_uid == 0 and not manifest.stat().st_mode & 0o022,
            "identity")
    plan = json.loads(manifest.read_bytes())
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(phase in PHASES and plan["app"] == APP and plan["dep"]["package"] in case.DEPS
            and set(plan["fixtures"]) == set(FILES) and build == receipt["build_id"]
            and re.fullmatch("[a-f0-9]{40}", receipt["source_commit"])
            and re.fullmatch("2700-release-" + receipt["source_commit"][:12] + r"-[0-9]{8}T[0-9]{6}Z", build)
            and receipt["version"] == "27.0.0" and receipt["profile"] == "release-candidate"
            and receipt["architecture"] == "amd64" and receipt["release_eligible"] is True
            and receipt["xiahai_included"] is False and not os.path.lexists(result(phase)), "identity")
    return phase, plan


def ready():
    require(owner["session"](bus)[1] is False and HOME == Path.home() == HOME.resolve()
            and os.environ.get("XDG_RUNTIME_DIR") == str(STAGING.parents[2])
            and not owner["focused_agent"]() and set(os.listdir("/sys/class/net")) == {"lo"}, "session-invalid")


def staged_files():
    return [path for root in (STAGING, CACHE_STAGE)
            for directory in (root,root.parents[2]/"ming-local-deb-private") for path in directory.glob("*.deb")]


def snapshot():
    ready()
    require(not staged_files() and not check["run"]("dpkg", "--audit")
            and all(check["package_state"](p) == {"installed": False} for p in (APP, dep["package"]))
            and not any(os.path.lexists(path) for path in (case.PROGRAM, case.DESKTOP)), "mutation")
    result = []
    for path in (Path("/var/lib/dpkg/status"), Path("/var/lib/apt/extended_states"), Path("/var/log/dpkg.log"),
                 Path("/var/log/ming-package-installer.log"), JOURNAL):
        if not os.path.lexists(path):
            result.append(None)
            continue
        info = path.stat()
        require(path.resolve() == path and path.is_file() and info.st_size < 32 * 1024**2, "mutation")
        result.append((info.st_ino, info.st_mtime_ns, info.st_size,
                       helpers["digest"](path) if os.access(path, os.R_OK) else None))
    return result


def installed():
    require(check["package_state"](APP) == dict(installed=True, version=VERSION, architecture="amd64")
            and check["package_state"](dep["package"]) == dict(installed=True, version=dep["version"],
                                                               architecture=dep["architecture"])
            and not staged_files() and not check["run"]("dpkg", "--audit"), "readback")
    require(JOURNAL.is_file() and JOURNAL.resolve() == JOURNAL and JOURNAL.stat().st_uid == os.getuid()
            and JOURNAL.stat().st_size < 1024**2, "journal")
    rows = [json.loads(line) for line in JOURNAL.read_bytes().splitlines() if line]
    local = [r for r in rows if r.get("provider") == "local-deb"]
    require(len(local) == 1 and local[0].get("app_id") == APP and local[0].get("action") == "install"
            and local[0].get("state") == "installed" and local[0].get("version") == VERSION, "install-failed")
    data.update(audit_clean=True, user_journal=True)


def launch(label):
    ready()
    installed()
    dependency_binary = Path("/usr/bin") / dep["package"]
    require(str(dependency_binary) in check["run"]("dpkg-query", "-L", dep["package"]).splitlines()
            and dependency_binary.is_file() and dependency_binary.stat().st_uid == 0
            and not dependency_binary.stat().st_mode & 0o022, "entry")
    owned = set(check["run"]("dpkg-query", "-L", APP).splitlines())
    for path, body in case.payload(dep["package"]).items():
        entry = Path(path)
        require(path in owned and entry.resolve() == entry and entry.stat().st_uid == 0
                and not entry.stat().st_mode & 0o022 and entry.read_bytes() == body, "entry")
    require(not os.path.lexists(HOME / ".local/share/applications" / (APP + ".desktop"))
            and not os.path.lexists("/usr/local/share/applications/" + APP + ".desktop"), "entry")
    info = Gio.DesktopAppInfo.new_from_filename(case.DESKTOP)
    require(info and info.get_filename() == case.DESKTOP and info.should_show()
            and info.get_commandline() == case.PROGRAM and info.get_executable() == case.PROGRAM
            and not info.get_boolean("DBusActivatable"), "entry")
    ready()
    title = "^Ming QA " + dep["package"] + " OK$"
    command = ("xdotool", "search", "--onlyvisible", "--name", title)
    run = check["run"]
    require(not run(*command, allowed=(0, 1)) and info.launch([], None), "window")
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        ids = run(*command, allowed=(0, 1)).splitlines()
        if ids:
            break
        time.sleep(.25)
    require(len(ids) == 1 and ids[0].isdigit(), "window")
    wid, = ids
    pid = run("xdotool", "getwindowpid", wid)
    proc = Path("/proc") / pid
    require(pid.isdigit() and int(pid) > 1 and proc.stat().st_uid == os.getuid()
            and (proc / "exe").samefile("/usr/bin/python3")
            and (proc / "cmdline").read_bytes().split(b"\0") ==
            [b"/usr/bin/python3", b"-I", case.PROGRAM.encode(), b""], "window")
    run("wmctrl", "-ia", hex(int(wid)))
    time.sleep(2)
    require(run(*command) == wid and run("xdotool", "getactivewindow") == wid
            and run("xdotool", "getwindowpid", wid) == pid, "window")
    shot(label)
    run("wmctrl", "-ic", hex(int(wid)))
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and proc.exists():
        GLib.MainContext.default().iteration(False)
        time.sleep(.2)
    require(not proc.exists() and not run(*command, allowed=(0, 1)), "normal-exit")
    data.update(normal_exit=True)
    mark(label)


def shot(label):
    ready()
    require(label in case.SHOTS[phase], "capture")
    data["screenshots"][label] = catalog.capture(label)


def local_input(label):
    key = label if label in FILES else "valid"
    source = ROOT / (key + ".deb")
    expected = plan["fixtures"][key]
    require(helpers["verify_file"](source, expected) and source.stat().st_uid == 0
            and not source.stat().st_mode & 0o022, "bad-archive")
    folder = HOME / "Downloads" / APP
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(folder.resolve() == folder and folder.stat().st_uid == os.getuid()
            and not folder.stat().st_mode & 0o077, "bad-archive")
    target = folder / ("依赖检查 " + key + ".deb")
    if not os.path.lexists(target):
        with target.open("xb") as stream:
            stream.write(source.read_bytes())
    require(helpers["verify_file"](target, expected) and target.stat().st_uid == os.getuid(), "bad-archive")
    return target


def matching_request():
    paths = staged_files()
    matched = (phase == "install" and len(paths) == 1
            and paths[0].parent in (STAGING,STAGING.parents[2]/"ming-local-deb-private")
            and paths[0].parent.stat().st_uid == os.getuid() and not paths[0].parent.stat().st_mode & 0o077
            and case.matches_stage(paths[0], os.getuid(), data["plans"]["review"], plan["fixtures"]["valid"])
            and helpers["owned_pkexec"]([INSTALLER, "install", paths[0]]))
    if matched and "path_audit" not in data:
        # Independently observe the normal desktop's directory creation modes.
        # No filesystem changes or privileged reads. Never export an identity,
        # filename, challenge, journal text or random request token.
        path = paths[0]
        policy = runpy.run_path("/usr/local/lib/ming-os/ming_install_review.py")
        audit = {"legacy_fallback":path.parent != STAGING}
        for key, node in (("run", STAGING.parents[4]), ("run_users", STAGING.parents[3]),
                          ("run_account", STAGING.parents[2]), ("run_ming", STAGING.parents[1]),
                          ("run_store", STAGING.parents[0]), ("run_deb", path.parent),
                          ("staged",path), ("home", HOME), ("cache",HOME / ".cache"),
                          ("cache_ming", CACHE_STAGE.parents[1]), ("cache_store",CACHE_STAGE.parent)):
            if node.exists():
                info = node.lstat()
                audit[key] = [info.st_mode & 0o777,info.st_uid in (0,os.getuid())]
        try:
            fd, _, expected = policy["private_source"](path,os.getuid(),HOME)
            os.close(fd)
            audit["reason"] = "accepted" if expected == path.stem[33:] else "digest"
        except policy["Refused"] as error:
            audit["reason"] = "refused" if error.code=="file_changed" else "other"
        except OSError:
            audit["reason"] = "unreadable"
        data["path_audit"] = audit
    return matched


def error_text(label, text):
    if label == "architecture":
        return all(w in text for w in ("架构", "arm64", "amd64"))
    if label == "missing":
        return case.ABSENT in text and "依赖" in text
    if label == "conflict":
        return "dpkg" in text and ("冲突" in text or "移除" in text)
    return False


class Review:
    def __init__(self, label):
        self.label = label
        self.path = local_input(label)
        self.approve = label == "review"
        self.retry = label == "offline"
        self.failed = self.cancelled = False
        self.started = time.monotonic()
        self.reason, self.step, self.raised = "preview", "inspect", 0
        self.settle = None
        if label in ("offline", "cancel", "review"):
            preview = runpy.run_path("/usr/local/lib/ming-os/ming_apt_plan.py")["preview"]
            self.plan = preview(self.path, APP, VERSION, local=True)
            data["plans"][label] = case.plan_check(self.plan, plan["fixtures"]["valid"], dep, label != "offline")
            if self.approve:
                require(data["plans"]["cancel"] == data["plans"]["review"], "inconsistent")

    def action(self, main):
        labels = ui["labels"](main)
        text = "\n".join(labels)
        install = ui["button"](main, "授权并安装")
        retry = ui["button"](main, "重新检查")
        if self.label == "architecture" and not retry:
            retry = ui["button"](main, "重新读取")
        cancel = ui["button"](main, "取消")
        if self.label in ORDERS["reject"]:
            require(not any(isinstance(w, Gtk.Button) and w.is_sensitive() and
                            ("授权并安装" in ui["labels"](w) or w.get_label() == "授权并安装")
                            for w in ui["mapped"](main)), "disabled")
        if not cancel or (not install and not retry):
            return
        require(self.path.name in labels and "请确认软件来源" in labels, "identity")
        if self.label != "architecture":
            require({"安装 " + APP, "版本 " + VERSION + "　·　本地安装包", "amd64", str(self.path.parent)}
                    <= set(labels), "identity")
        if self.label in ("architecture", "missing", "conflict"):
            require(retry and error_text(self.label, text), "wrong-error")
        else:
            require((retry if self.label == "offline" else install)
                    and case.summary_matches(text, self.plan), "summary")
            if self.retry:
                self.retry, self.step, self.reason = False, "retry", "retry"
                self.started = time.monotonic()
                retry.connect("notify::sensitive", self.retry_progress)
                ui["activate"](retry)
                return
            expand = [w for w in ui["mapped"](main) if isinstance(w, Gtk.Expander)
                      and w.get_label() == "查看依赖明细" and w.is_sensitive()]
            require(len(expand) == 1, "detail")
            if not expand[0].get_expanded():
                if self.label in ("offline", "review"):
                    if self.settle is None:
                        self.settle = time.monotonic()
                        return
                    if time.monotonic() - self.settle < .6:
                        return
                    shot(self.label + "-summary")
                    self.settle = None
                expand[0].set_expanded(True)
                return
            detail = "\n".join(ui["labels"](expand[0]))
            self.reason = "detail"
            if not case.detail_matches(detail, dep, self.plan["download_bytes"],
                                       self.plan["dependencies"][0]["installed_bytes"]):
                return
            scroll = expand[0].get_ancestor(Gtk.ScrolledWindow)
            if scroll:
                adj = scroll.get_vadjustment()
                adj.set_value(adj.get_upper() - adj.get_page_size())
        # Capture only settled review dialogs before any request is issued.
        if self.settle is None:
            self.settle = time.monotonic()
            return
        if time.monotonic() - self.settle < .6:
            return
        case.unchanged(before, snapshot())
        shot(self.label)
        if not self.approve:
            self.cancelled = True
            ui["activate"](cancel)
            return
        require(phase == "install" and data["no_write"] is True and install and not retry, "disabled")
        self.step, self.reason, self.started = "prompt", "request", time.monotonic()
        mark("review")
        ui["activate"](install)

    def retry_progress(self, button, _property):
        if self.step == "retry" and not button.is_sensitive():
            data["retried"] = True
            self.step, self.reason = "inspect", "preview"

    def challenge(self, age):
        self.reason = "request"
        if not matching_request():
            return
        self.reason = "agent"
        if not owner["focused_agent"]():
            if self.raised < 3 and age > self.raised * 3 + 1:
                ui["focus_verified_agent"]()
                self.raised += 1
            return
        self.reason = "message"
        message = helpers["prompt_message"]("old")
        if not message:
            return
        state = owner["inspect_prompt"](message)
        if state != "ready":
            if state == "no-entry":
                ui["entry_detail"]()
            self.reason = {"no-entry": "entry", "no-user": "user"}.get(state, "message")
            return
        require(owner["session"](bus)[1] is False and matching_request() and owner["focused_agent"]()
                and owner["inspect_prompt"](message) == "ready", "agent")
        self.step, self.reason, self.started = "transaction", "transaction-timeout", time.monotonic()
        mark("authorization")

    def transaction(self, main, age):
        # End all prompt inspection before host input. Only query focus here.
        if age < 2.9:
            require(owner["focused_agent"](), "focus-lost")
            return
        if owner["focused_agent"]():
            require(age < 18, "authorization-timeout")
            return
        if not main or not main.is_active():
            return
        if any(ui["button"](main, label) for label in ("重新检查", "重试安装", "重新读取")):
            raise RuntimeError("install-failed")
        if not ui["button"](main, "完成") or "软件已安装。" not in ui["labels"](main):
            return
        installed()
        data.update(authenticated=True)
        shot("installed")
        mark("transaction")
        launch("launched")
        finish("done")

    def tick(self):
        try:
            age = time.monotonic() - self.started
            require(age < (255 if self.step == "transaction" else 90), self.reason)
            main = next((w for w in Gtk.Window.list_toplevels()
                         if w.get_mapped() and isinstance(w, Adw.ApplicationWindow)), None)
            if self.step == "prompt":
                self.challenge(age)
            elif self.step == "transaction":
                self.transaction(main, age)
            elif main and main.is_active() and age > .6:
                require(not owner["focused_agent"](), "agent")
                if self.step == "retry":
                    if not ui["button"](main, "重新检查"):
                        data["retried"] = True
                        self.step, self.reason = "inspect", "preview"
                else:
                    self.action(main)
            return not self.cancelled
        except Exception as exc:
            finish(str(exc) if type(exc) is RuntimeError else "unexpected")

    def run(self):
        GLib.timeout_add(130, self.tick)
        sys.argv = [STORE, "--local-deb", str(self.path)]
        try:
            runpy.run_path(STORE, run_name="__main__")
        except SystemExit as exc:
            require(exc.code == 0 and self.cancelled and not self.approve, "cancel-failed")
        require(self.cancelled, "cancel-failed")
        case.unchanged(before, snapshot())
        data.update(no_write=True, audit_clean=True)
        mark(self.label)


def finish(code):
    if code not in ERRORS + ("done",):
        code = "unexpected"
    with result(phase).open("x") as stream:
        json.dump(dict(data, outcome=code), stream)
        stream.flush()
        os.fsync(stream.fileno())
    mark(code)
    time.sleep(.6)
    os._exit(0 if code == "done" else 1)


if __name__ == "__main__":
    build = sys.argv[1]
    phase, plan = guarded(build)
    dep = plan["dep"]
    # Reuse the installed-catalog PID/UID/argv-verified one-way relay. Only
    # test constants are scoped here. No product module or policy is changed.
    import guest as catalog
    catalog.PROBE, catalog.WIRE = PROBE, "/run/ming-qa-apt27/events"
    catalog.ORDERS, catalog.ERRORS, catalog.phase = ORDERS, ERRORS, phase
    mark = catalog.mark
    require(sys.argv[2:] in ([APP], [APP, "relay"]), "identity")
    if sys.argv[3:] == ["relay"]:
        catalog.relay(build, APP)
        raise SystemExit(0)
    data = {"screenshots": {}, "plans": {}}
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("Atspi", "2.0")
        from gi.repository import Gtk, Adw, Gio, GLib, Atspi
        owner = runpy.run_path(str(ROOT / "owner_guest.py"))
        check = runpy.run_path(str(ROOT / "check_session.py"))
        catalog.owner, catalog.check = owner, check
        helpers = runpy.run_path(str(ROOT / "domestic_guest.py"), init_globals={"Atspi": Atspi, "owner": owner})
        ui = runpy.run_path(str(ROOT / "vendor_guest.py"), init_globals={
            "Gtk": Gtk, "Atspi": Atspi, "owner": owner, "check": check})
        Atspi.init()
        time.sleep(5)
        bus = owner["connect"]()
        ready()
        mark("session")
        if phase == "relogin":
            launch("reopened")
        else:
            before = snapshot()
            if phase == "reject":
                require(not os.path.lexists(Path("/var/cache/apt/archives") / dep["file"]), "cache")
                for label in ORDERS["reject"][1:-1]:
                    Review(label).run()
            else:
                helpers["cache_preflight"]({}, [dep])
                Review("cancel").run()
                Review("review").run()
        finish("done")
    except Exception as exc:
        finish(str(exc) if type(exc) is RuntimeError else "unexpected")
