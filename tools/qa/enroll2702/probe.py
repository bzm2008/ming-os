"""Offline 27.0.2 first-owner flow. Only a fixed-vocabulary JSON report leaves /tmp."""
import copy
from contextlib import contextmanager
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import resource
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "vm27"))
sys.path.insert(0, str(HERE))
import code_rows
import enroll_guest as guest
import initial_owner
import greeter_guard
import lock_sample
import settings_button
import run
from interaction_gui import move
from owner_probe import frame, private_network
from qinglan_pixels import desktop_icons
from update_fixture import appliance, identity, require
from update_gui import ocr

ROOT = Path("/home/runner/work/_temp")
BRANCH = "refs/heads/codex/ming-os-27-0-2"
SIZE = (1280, 800)
CARD = (250, 54, 1030, 744)
DMI = "type=1,manufacturer=QEMU,product=Ming2702QA,version=enroll"
OOBE = r"欢迎使用MingOS|稍后设置|选择桌面外观"
BOOTS = ("live", "installed", "deferred", "unbound", "unbound-recovery", "protected",
         "first-recovery", "incorrect-code", "reset", "new-password", "spent-code", "reuse-denied")
CHECKS = ("skipped", "requested", "protected", "recovered")
DESKTOP = r"我的存储|应用商店|若蘅浏览器|铭荼"


def require_runner():
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and os.geteuid() == 0
            and os.getenv("GITHUB_REF") == BRANCH and os.getenv("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.getenv("CI") == os.getenv("GITHUB_ACTIONS") == "true"
            and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.getenv("TEST_BUILT_2702") == "1" and os.getenv("LIBGUESTFS_BACKEND") == "direct"
            and private_network() and Path("/dev/kvm").is_char_device()
            and ROOT.resolve(strict=True) == ROOT, "offline hosted job only")


def bind(build, profile):
    require(build["version"] == "27.0.2" and build["source_commit"] == os.environ["GITHUB_SHA"]
            and str(profile["run"]) == os.environ["GITHUB_RUN_ID"] and profile["source_ref"] == BRANCH
            and profile["production_signed"] is False and profile["ship_authorized"] is False,
            "wrong test build or job")


class Machine(run.VM):
    def boot(self, name, iso=None):
        require_runner()
        plan = BOOTS
        if getattr(self, "observer", None) is not None:
            require(self.observer in ("shade", "password", "incorrect", "superseded") and iso is None,
                    "invalid observation boot")
            plan = ("observe-" + self.observer,)
        require(self.report["boots"] == list(plan[:len(self.report["boots"])])
                and len(self.report["boots"]) < len(plan) and plan[len(self.report["boots"])] == name
                and (name == "live") == (iso is not None)
                and (iso is None or iso == ROOT / "media/ming-os-27.0.2-amd64.iso")
                and identity(self) == self.build and self.memory == 2048 and self.firmware == "bios"
                and self.disk_gib == 48 and self.fresh_owner and not self.flags,
                "unexpected VM")
        popen = run.subprocess.Popen

        def launch(cmd, *args, **kw):
            expected = [
                "qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "2048",
                "-smp", "4", "-vga", "std", "-display", "none", "-nic", "none", "-no-reboot",
                "-device", "qemu-xhci", "-device", "usb-tablet", "-qmp",
                f"unix:{self.monitor},server=on,wait=off", "-drive", f"file={self.disk},if=virtio,format=qcow2",
                "-serial", f"file:{self.work}/{name}.serial"]
            tail = ["-cdrom", str(iso), "-boot", "order=d"] if iso else ["-boot", "order=c"]
            require(cmd == expected + tail, "unexpected drives, network or arguments")
            # No serial transcripts. The disposable VM ID is identical across all boots.
            return popen(expected[:-1] + ["null", "-smbios", DMI] + tail, *args, **kw)

        with patch.object(run.subprocess, "Popen", launch):
            super().boot(name, iso)
        media = json.loads((self.out / f"{name}-media.json").read_bytes())
        require(self.call("query-kvm")["enabled"] and media["network"] == "none"
                and (iso or media["drives"] == [dict(name="disposable.qcow2", type="qcow2", readonly=False)]),
                "boot did not use the isolated disk")
        self.report["boots"].append(name)

    def save(self, stage):
        self.report["stage"] = stage
        temp = self.report_path.with_suffix(".tmp")
        with temp.open("x") as output:
            json.dump(self.report, output, indent=2)
        temp.replace(self.report_path)
        print("Enrollment stage", stage, flush=True)


def control(tsv, rect, label, scale):
    """Match an entire OCR line, never a caption embedded in a warning or another button."""
    rows = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] == "5" and row["text"] and row["text"].strip():
            key = tuple(row[field] for field in ("page_num", "block_num", "par_num", "line_num"))
            rows.setdefault(key, []).append(row)
    points = []
    for group in rows.values():
        text = re.sub(r"\s+", "", "".join(row["text"] for row in group))
        if label == "创建离线恢复码":
            text = text.lstrip("□口[]")
        if text != label:
            continue
        left = min(int(r["left"]) for r in group)
        top = min(int(r["top"]) for r in group)
        right = max(int(r["left"]) + int(r["width"]) for r in group)
        bottom = max(int(r["top"]) + int(r["height"]) for r in group)
        if (0 <= left < right <= scale * (rect[2] - rect[0])
                and 0 <= top < bottom <= scale * (rect[3] - rect[1])
                and 8 * scale <= bottom - top <= 32 * scale
                and 14 * scale <= right - left <= 280 * scale):
            points.append((rect[0] + (left + right) // (2 * scale),
                           rect[1] + (top + bottom) // (2 * scale)))
    require(len(points) <= 1, "ambiguous button")
    return points[0] if points else None


def observe(vm, inspect, timeout):
    until = time.monotonic() + timeout
    previous = None
    while time.monotonic() < until:
        time.sleep(.6)
        image = frame(vm)
        if image.size != SIZE:
            previous = None
            continue
        result = inspect(image)
        if result and result == previous:
            return result
        previous = result
    raise TimeoutError("no stable observation")


def wait_text(vm, check, timeout=45, rect=CARD):
    def inspect(image):
        for lang, mode in (("chi_sim+eng", 11), ("chi_sim", 6)):
            result = check(ocr(image, rect, lang, mode, 2))
            if result:
                return result
    return observe(vm, inspect, timeout)


def owner_button(image, label):
    # White on jade actions sometimes disappear in a page-wide OCR pass.
    # Read the interior of the matching full-width GTK row independently.
    # Exact non-input glyphs from 53148246574 BIOS + UEFI blank owner
    # screens. A short mismatch notice can shift the entire panel.
    refs = {"创建离线恢复码": ((498, 433, 598, 453),
             "145c0abdf471684d2d7a8a91054e5f3c71f925ffb0807b63735228dcb6b7fc5b"),
            "输入本机密码": ((489, 325, 565, 345),
             "435c5d68dd3585861a329cf35f8890ac56ddf70b515134a6755a8df822715b6e")}
    if label in refs:
        (x, y, right, bottom), expected = refs[label]
        matches = [(x+dx+30, y+dy+10) for dy in range(-24, 25) for dx in (-1, 0, 1)
                   if hashlib.sha256(image.crop((x+dx, y+dy, right+dx, bottom+dy)).convert("RGB")
                                     .tobytes()).hexdigest() == expected]
        require(len(matches) <= 1, "ambiguous form label")
        return matches[0] if matches else None
    if label not in ("我已保存", "返回登录", "以后再说", "继续进入桌面"):
        return None
    from PIL import ImageOps
    primary = label in ("我已保存", "返回登录")
    tone = (8, 115, 88) if primary else (235, 246, 242)
    bands = code_rows.runs([all(image.getpixel((x, y)) == tone for x in (515, 765))
                            for y in range(745)])
    found = []
    for top, bottom in bands:
        if not (280 <= top and 32 <= bottom - top <= 65):
            continue
        rect = (538, top + 3, 742, bottom - 3)
        source = ImageOps.invert(image) if primary else image
        if ocr(source, rect, "chi_sim", 7, 4) == label:
            found.append((640, (top + bottom)//2))
    require(len(found) <= 1, "ambiguous owner action")
    return found[0] if found else None


def press(vm, label, rect=CARD, timeout=25):
    def locate(image):
        if label in ("忘记密码", "重启并恢复"):
            point = greeter_guard.action(image, label)
            if point:
                return point
        for mode in (11, 6):
            point = control(ocr(image, rect, "chi_sim", mode, 3, True), rect, label, 3)
            if point:
                return point
        if rect == CARD:
            return owner_button(image, label)
    # TimeoutError is reserved for observation, never replay a click if
    # QMP lost a reply after dispatching the event.
    point = observe(vm, locate, timeout)
    try:
        vm.click(*point)
    except TimeoutError:
        raise RuntimeError("indeterminate click") from None


def desktop(vm, first):
    # No exporting the guest display or OCR text. A returning login must not
    # dismiss repeated setup, even if a desktop icon is visible behind it.
    if first:
        wait_text(vm, lambda text: bool(re.search(OOBE, text, re.I)), 90, (0, 0, *SIZE))
        vm.key("esc")

    def check(text):
        require(not initial_owner.valid_setup(text), "owner prompt repeated")
        if not first:
            require(not re.search(OOBE, text, re.I), "initial setup repeated")
        return not re.search(OOBE, text, re.I) and bool(re.search(DESKTOP, text))
    wait_text(vm, check, 75, (0, 0, *SIZE))
    time.sleep(2)


def read_owned(g, path, max_bytes=4096, mode=0o600):
    p = str(path)
    require(g.is_file(p) and g.realpath(p) == p and 0 < g.filesize(p) <= max_bytes, "unsafe file")
    entry = g.lstatns(p)
    require(entry["st_uid"] == 1000 and entry["st_nlink"] == 1 and entry["st_mode"] & 0o7777 == mode,
            "unexpected owner or mode")
    return g.read_file(p)


def verify_identity(g, protected):
    for name in ("/etc/passwd", "/etc/group", "/etc/shadow"):
        require(g.realpath(name) == name and g.is_file(name) and g.filesize(name) < 1024**2, "bad user database")
    owner, = [r for r in (line.split(":") for line in g.read_file("/etc/passwd").decode().splitlines())
              if 1000 <= int(r[2]) < 60000]
    require(owner[0] == "ming" and owner[2] == "1000" and owner[4:] == ["设备拥有者", "/home/ming", "/bin/bash"],
            "not the installed test user")
    groups = {r[0] for r in (line.split(b":") for line in g.read_file("/etc/group").splitlines())
              if b"ming" in r[3].split(b",")}
    require(b"sudo" in groups and not groups.intersection({b"autologin", b"nopasswdlogin"}),
            "unexpected login group")
    # No account rows, password fields, file digests or derived verifier
    # material are ever passed to the caller or serialized.
    def field(user):
        value, = [line.split(b":")[1] for line in g.read_file("/etc/shadow").splitlines()
                  if line.startswith(user + b":")]
        return value
    require(all(field(user).startswith((b"!", b"*")) for user in (b"root", b"ming-setup", b"ming-recover")),
            "system login enabled")
    value = field(b"ming")
    require((value.startswith((b"$y$", b"$6$")) and len(value) > 40) if protected else value == b"!",
            "unexpected synthetic login state")
    require(json.loads(g.read_file("/home/ming/.config/ming/settings.json"))["oobe"]["completed"] is True
            and re.fullmatch(rb"[DS] [a-f0-9]{32}\n", g.read_file("/home/.ming-first-run/answer")),
            "missing OOBE completion")


def install_observer(vm, g):
    # After OOBE, never before eligibility checks. Exact bytes on a stopped
    # disposable domain, no write mount of /home, no PAM or greeter changes.
    for path, data in (
            (guest.PROGRAM, (HERE / "enroll_guest.py").read_bytes()),
            (guest.BUTTON_SCRIPT, (HERE / "settings_button.py").read_bytes()),
            (guest.AUTOSTART, ("[Desktop Entry]\nType=Application\nName=Offline enrollment QA\n"
                               f"OnlyShowIn=Ming;\nExec=/usr/bin/python3 -IB {guest.PROGRAM} "
                               f"{vm.build['source_commit']}\n").encode())):
        parent = str(Path(path).parent)
        require(g.realpath(parent) == parent and not g.exists(path) and not g.is_symlink(path),
                "unexpected fixture location")
        g.write(path, data)
        g.chmod(0o644, path)
        require(g.read_file(path) == data, "fixture mismatch")


def proofs(g, phase):
    # Compare existence and ownership, never read recovery material. The
    # request is deliberately kept and consumed by a root-owned marker.
    for path, present in (
            ("/etc/ming-update/owner-pending.json", False),
            ("/etc/ming-update/owner-recovery-intent.json", False),
            ("/home/.ming-first-run/recovery-in-progress.json", False),
            ("/etc/ming-update/owner-claimed.json", True),
            ("/etc/ming-update/owner-deferred.json", phase in ("skipped", "requested")),
            ("/etc/ming-update/seen-owner-request-1000", phase in ("protected", "recovered")),
            ("/home/.ming-first-run/recovery-v1.json", phase == "protected")):
        if not present:
            require(not g.exists(path) and not g.is_symlink(path), "unexpected enrollment record")
            continue
        require(g.realpath(path) == path and g.is_file(path), "missing enrollment record")
        stat = g.lstatns(path)
        require(stat["st_uid"] == 0 and stat["st_mode"] & 0o7777 == 0o600 and stat["st_nlink"] == 1,
                "insecure enrollment record")


def disk_check(vm, phase):
    require_runner()
    require(phase in CHECKS, "unknown lifecycle step")
    with appliance(vm, phase != "skipped") as (g, build):
        require(build == vm.build, "installed identity mismatch")
        verify_identity(g, phase in ("protected", "recovered"))
        proofs(g, phase)
        request = str(guest.REQUEST)
        if phase == "requested":
            require(button_stage(vm, g) == "dispatched", "settings clicks incomplete")
        if phase != "skipped":
            require(read_owned(g, request) == b"enroll\n", "no private setup request")
        else:
            require(not g.exists(request) and not g.is_symlink(request), "unexpected pending request")
        if phase == "skipped":
            install_observer(vm, g)
        else:
            require(read_owned(g, guest.OUTPUT / "deferred") == b"checked\n"
                    and read_owned(g, guest.TEST_FILE) == guest.CONTENTS, "user session or data check failed")
        if "lock_observations" in vm.report and phase != "skipped":
            inode = g.lstatns(str(guest.TEST_FILE))["st_ino"]
            if phase == "requested":
                vm.document_inode = inode
            require(inode == vm.document_inode, "document replaced")
    vm.report["disk_checks"].append(phase)
    vm.save(phase)


def skip_first(vm, first):
    require(first and vm.fresh_owner and vm.size == SIZE and not (vm.out / "account.png").exists()
            and not (vm.out / "account-name.png").exists(), "guided installation required")
    vm.save("waiting-for-owner")
    initial_owner.inspect_screen(vm, True)
    vm.save("skip")
    press(vm, "以后再说")
    wait_text(vm, lambda t: "暂不设置密码" in t)
    vm.save("explicit-confirmation")
    press(vm, "继续进入桌面")
    vm.save("welcome")
    desktop(vm, True)
    vm.report["skip_confirmed"] = True
    vm.save("first-desktop")
    run.normal_power(vm, "reboot")
    disk_check(vm, "skipped")
    optional_lock(vm)
    vm.boot("deferred")
    desktop(vm, False)
    vm.report["local_session_after_reboot"] = True
    vm.save("deferred-desktop")
    move(vm, *guest.READY)


def twice(vm, first, second):
    initial_owner.typed(vm, first)
    time.sleep(.5)
    initial_owner.typed(vm, second)


def wrong_login(vm, wrong, mode):
    """One isolated attempt per negative. Never type again on that guest."""
    require(mode in ("incorrect", "superseded"), "unrecognized denial probe")
    field = "incorrect_password_denied" if mode == "incorrect" else "old_password_denied"
    vm.report[field] = False
    sample = dict(stage="clone", passed=False, isolated_copy=True)
    vm.report.setdefault("denials", {})[mode] = sample
    vm.save("negative-" + mode)
    try:
        with stopped_clone(vm, mode) as alt:
            sample["stage"] = "login"
            alt.boot("observe-" + mode)
            initial_owner.inspect_screen(alt, False)
            sample.update(stage="empty-prompt", owner_recognized=True)
            before = observe(alt, greeter_guard.blank, 20)
            sample.update(stage="rejection", preinput_blank=True)
            initial_owner.typed(alt, wrong)
            sample["submitted_once"] = True
            def denial(image):
                if desktop_icons(image):
                    sample["unexpected_desktop"] = True
                    raise RuntimeError("unexpected desktop")
                return greeter_guard.rejected(image, before, sample)
            observe(alt, denial, 45)
            sample["stable_denial"] = True
        sample.update(passed=True, stage="verified")
        vm.report[field] = True
    except Exception as error:
        # Keep the main path usable, but never turn missing negative evidence
        # into acceptance. The final gate requires BOTH independent refusals.
        sample["error"] = type(error).__name__
        sample["lines"] = [f.lineno for f in traceback.extract_tb(error.__traceback__)[-4:]]
    vm.save("observed-" + mode)


def enroll(vm, secret):
    initial_owner.inspect_screen(vm, True)
    vm.save("enrollment-form")
    other = ("c" if secret[0] != "c" else "d") + secret[1:]
    twice(vm, secret, other)
    wait_text(vm, lambda text: "密码不一致" in text)
    vm.report["mismatch_denied"] = True
    vm.save("password-retry")
    initial_owner.inspect_screen(vm, True)
    press(vm, "创建离线恢复码")
    # Clicking a checkbox takes focus. Re-focus the labelled empty field.
    press(vm, "输入本机密码")
    twice(vm, secret, secret)
    vm.save("one-time-code")
    wait_text(vm, lambda text: "请保存离线恢复码" in text)
    code = observe(vm, code_rows.read, 20)
    press(vm, "我已保存")
    vm.report.update(enrollment_card_observed=True, enrollment_acknowledged=True)
    time.sleep(3)
    vm.save("pam-positive")
    initial_owner.inspect_screen(vm, False)
    initial_owner.typed(vm, secret)
    desktop(vm, False)
    vm.report["password_login"] = True
    vm.save("password-desktop")
    return code


def await_restart(vm):
    vm.proc.wait(timeout=150)
    events = list(vm.terminal_events)
    for line in vm.stream:
        event = json.loads(line)
        if event.get("event") in ("RESET", "SHUTDOWN"):
            events.append(event)
    run.finish_power_monitor(vm, "reboot", events)


def button_stage(vm, g):
    stage = read_owned(g, guest.OUTPUT / "stage", 32).decode("ascii")
    require(stage in settings_button.STAGES, "unexpected settings observation")
    vm.report["settings_stage"] = stage
    return stage


def guest_diagnostic(vm, pending=False):
    # This is called only before the first password and only on an idle,
    # already recognized deferred desktop. Never serialize exception strings.
    try:
        if pending:
            # Only on a failed, pre-password guest. Never replay a click or
            # mistake diagnostic shutdown for the required organic reset.
            if vm.proc.poll() is None:
                vm.call("system_powerdown")
                vm.proc.wait(timeout=45)
        else:
            desktop(vm, False)
            run.normal_power(vm, "shutdown")
        with appliance(vm, True) as (g, build):
            require(build == vm.build, "wrong guest")
            if g.exists(str(guest.OUTPUT / "stage")):
                button_stage(vm, g)
            vm.report["private_request_present"] = (g.exists(str(guest.REQUEST))
                and read_owned(g, guest.REQUEST) == b"enroll\n")
            lines = json.loads(read_owned(g, guest.OUTPUT / "error", 100))
            if isinstance(lines, list) and len(lines) <= 4 and all(type(n) is int and 0 < n < 300 for n in lines):
                vm.report["guest_error_lines"] = lines
    except Exception:
        pass


def account_page(vm):
    wait_text(vm, lambda text: "账户" in text and ("登录状态" in text or "Scallion" in text
              or "应用与云服务" in text), rect=(0, 0, *SIZE))


def request_enrollment(vm):
    vm.save("settings")
    try:
        account_page(vm)
    except TimeoutError:
        guest_diagnostic(vm)
        raise
    vm.save("settings-actions")
    move(vm, *settings_button.GO)
    try:
        await_restart(vm)
    except Exception:
        guest_diagnostic(vm, pending=True)
        raise
    disk_check(vm, "requested")
    vm.report.update(settings_request=True, sudo_noninteractive_denied=True, sudo_empty_denied=True,
                     polkit_noninteractive_exec_denied=True, polkit_pam_empty_denied=True,
                     local_seat_only_observed=True, sshd_xrdp_dropbear_absent=True)


class Completed(Exception):
    """Stop after the isolated owner run instead of running unrelated desktop benchmarks."""


def open_recovery(vm, phase):
    initial_owner.inspect_screen(vm, False)
    vm.save("request-" + phase)
    # The greeter and login-help chooser are separate. Exclude the
    # bottom system bar and recognize the actual confirmation view.
    press(vm, "忘记密码", rect=(390, 300, 890, 715))
    wait_text(vm, lambda t: "忘记密码" in t and ("离线恢复码" in t or "恢复码不能解密磁盘" in t))
    press(vm, "重启并恢复", rect=(390, 130, 890, 715))
    await_restart(vm)
    vm.boot(phase)
    vm.save(phase)


@contextmanager
def stopped_clone(vm, mode):
    """Only one image copy exists at a time, built from a checked stopped guest."""
    def expired(*_):
        raise TimeoutError()

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.alarm(210)
        require_runner()
        expected = {"shade": ["skipped"], "incorrect": list(CHECKS[:3]),
                    "superseded": list(CHECKS), "password": list(CHECKS)}
        require(vm.proc.poll() == 0 and identity(vm) == vm.build
                and vm.report["disk_checks"] == expected[mode]
                and shutil.disk_usage(vm.work).free > 9*1024**3, "clone preconditions")
        with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as directory:
            alt = copy.copy(vm)
            alt.observer = mode
            alt.work = Path(directory)
            alt.out = alt.work / "private"
            alt.out.mkdir(mode=0o700)
            (alt.out / "build.json").write_text(json.dumps(vm.build))
            alt.report = dict(vm.report, boots=[])
            alt.report_path = alt.out / "branch.json"
            alt.monitor = alt.work / "qmp"
            alt.disk = alt.work / "disposable.qcow2"
            alt.proc = None
            subprocess.run(["qemu-img", "convert", "-f", "qcow2", "-O", "qcow2",
                            vm.disk, alt.disk], timeout=90, check=True)
            try:
                yield alt
            finally:
                signal.alarm(0)
                alt.stop()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def optional_lock(vm, secret=None):
    """Independent disposable observers never operate on the enrollment disk."""
    if "lock_observations" not in vm.report:
        return
    mode = "shade" if secret is None else "password"
    sample = {"passed": False, "stage": "clone", "isolated_copy": True}
    vm.report["lock_observations"][mode] = sample
    vm.save("optional-" + mode)

    try:
        with stopped_clone(vm, mode) as alt:
            sample["stage"] = "clone-login"
            alt.boot("observe-" + mode)
            if secret is not None:
                initial_owner.inspect_screen(alt, False)
                initial_owner.typed(alt, secret)
            desktop(alt, False)
            if secret is None:
                move(alt, *guest.READY)
                account_page(alt)
                # Require the specific deferred status, not general
                # text about setting a password elsewhere in Settings.
                wait_text(alt, lambda text: "尚未启用密码保护" in text or
                          "独立的本机设置界面" in text, 15, (300, 56, 1278, 740))
                sample.update(deferred_control=True)
            def returned():
                if secret is None:
                    account_page(alt)
                else:
                    desktop(alt, False)
            lock_sample.exercise(alt, observe, wait_text, returned, secret)
            sample["stage"] = "clone-shutdown"
            lock_sample.shutdown(alt, observe, wait_text)
            sample["stage"] = "document-readback"
            with appliance(alt, True) as (g, build):
                require(build == vm.build and read_owned(g, guest.TEST_FILE) == guest.CONTENTS,
                        "wrong clone or document")
                verify_identity(g, secret is not None)
                proofs(g, "skipped" if secret is None else "recovered")
                if secret is not None:
                    require(g.lstatns(str(guest.TEST_FILE))["st_ino"] == vm.document_inode,
                            "recovered document replaced")
            sample.update(document_readback=True, passed=True, stage="verified")
    except Exception as error:
        sample["error"] = type(error).__name__
        sample["lines"] = [f.lineno for f in traceback.extract_tb(error.__traceback__)[-4:]]
    finally:
        vm.save("observed-" + mode)


def unbound(vm, secret):
    # Only a checked, stopped, standalone synthetic disk. A separate qcow2
    # branch verifies that enrollment is optional without touching that disk.
    require_runner()
    require(vm.proc.poll() == 0 and identity(vm) == vm.build
            and vm.report["disk_checks"] == ["skipped", "requested"]
            and shutil.disk_usage(vm.work).free > 9*1024**3, "clone preconditions")
    vm.save("unbound-clone")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as directory:
        alt = copy.copy(vm)
        alt.work = Path(directory)
        alt.monitor = alt.work / "qmp"
        alt.disk = alt.work / "disposable.qcow2"
        alt.proc = None
        subprocess.run(["qemu-img", "convert", "-f", "qcow2", "-O", "qcow2",
                        vm.disk, alt.disk], timeout=120, check=True)
        try:
            alt.boot("unbound")
            initial_owner.inspect_screen(alt, True)
            twice(alt, secret, secret)
            time.sleep(3)
            open_recovery(alt, "unbound-recovery")
            no_binding(alt, secret)
            run.normal_power(alt, "shutdown")
            vm.report["unbound_denied"] = True
        finally:
            alt.stop()


def no_binding(vm, secret):
    wait_text(vm, lambda t: "未启用离线恢复" in t, 120)
    press(vm, "返回登录")
    initial_owner.inspect_screen(vm, False)
    initial_owner.typed(vm, secret)
    desktop(vm, False)


def reset(vm, code, replacement):
    require(re.fullmatch("[0-9]{40}", code), "unrecognized recovery input")
    wait_text(vm, lambda text: all(word in text for word in
              ("重设本机密码", "离线恢复码", "新密码", "再次输入密码")), 120)
    for digit in code:
        vm.key(digit)
    vm.key("ret")
    time.sleep(.5)
    twice(vm, replacement, replacement)


def recover(vm, code, secret):
    replacement = "".join(secrets.choice("abcdefghjkmnpqrstuvwx23456789") for _ in range(20))
    require(replacement != secret, "different test credential required")
    open_recovery(vm, "incorrect-code")
    wrong = ("2" if code[0] != "2" else "3") + code[1:]
    reset(vm, wrong, replacement)
    vm.save("waiting-recovery-refusal")
    wait_text(vm, lambda text: "恢复码无效或已使用" in text)
    vm.report["invalid_code_notice"] = True
    vm.save("original-password-login")
    press(vm, "返回登录")
    initial_owner.inspect_screen(vm, False)
    initial_owner.typed(vm, secret)
    desktop(vm, False)
    vm.report["wrong_code_denied_original_login"] = True
    run.normal_power(vm, "reboot")
    vm.boot("reset")
    open_recovery(vm, "new-password")
    reset(vm, code, replacement)
    del code, wrong
    vm.save("post-recovery")
    initial_owner.inspect_screen(vm, False)
    vm.report["login_after_recovery"] = True
    vm.save("replacement-password-login")
    initial_owner.typed(vm, replacement)
    desktop(vm, False)
    vm.report["new_password_login"] = True
    run.normal_power(vm, "reboot")
    # No second challenge is exposed after consumption. Verify that the same
    # entry point now reports no enrolled code and requires normal PAM again.
    vm.boot("spent-code")
    return replacement


def lifecycle(vm, secret, first):
    skip_first(vm, first)
    request_enrollment(vm)
    unbound(vm, secret)
    vm.boot("protected")
    code = enroll(vm, secret)
    run.normal_power(vm, "reboot")
    disk_check(vm, "protected")
    other = ("c" if secret[0] != "c" else "d") + secret[1:]
    wrong_login(vm, other, "incorrect")
    vm.boot("first-recovery")
    replacement = recover(vm, code, secret)
    del code
    open_recovery(vm, "reuse-denied")
    no_binding(vm, replacement)
    vm.report.update(consumed_code_no_longer_enrolled=True, repeated_submission_offered=False,
                     password_login_after_reboot=True, recovery_tested=True)
    run.normal_power(vm, "shutdown")
    disk_check(vm, "recovered")
    vm.report.update(data_preserved=True, oobe_repeated=False)
    vm.save("main-flow-verified")
    wrong_login(vm, secret, "superseded")
    optional_lock(vm, replacement)
    raise Completed()


def verify_report(report):
    required = ("skip_confirmed", "local_session_after_reboot", "settings_request",
                "sudo_noninteractive_denied", "sudo_empty_denied", "polkit_noninteractive_exec_denied",
                "polkit_pam_empty_denied", "local_seat_only_observed",
                  "sshd_xrdp_dropbear_absent", "unbound_denied", "mismatch_denied",
                "incorrect_password_denied", "password_login", "wrong_code_denied_original_login",
                "old_password_denied", "new_password_login", "consumed_code_no_longer_enrolled",
                "password_login_after_reboot", "recovery_tested")
    denials = report.get("denials", {})
    for mode in ("incorrect", "superseded"):
        denial = denials.get(mode, {})
        require(denial.get("stage") == "verified" and all(denial.get(flag) is True for flag in (
            "isolated_copy", "owner_recognized", "preinput_blank", "submitted_once", "blank_card_returned",
            "same_owner", "red_rejection_band", "exact_denial", "stable_denial", "passed")),
            "mandatory denial not proved")
    require(report["boots"] == list(BOOTS) and report["disk_checks"] == list(CHECKS)
            and report.get("repeated_submission_offered") is False
            and all(report.get(field) is True for field in required), "incomplete exercise")


def main():
    require_runner()
    require(sys.argv[1:] == ["bios"], "only the synthetic BIOS guest")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    media = ROOT / "media"
    require(media.resolve(strict=True) == media, "unexpected media path")
    build = json.loads((media / "build.json").read_bytes())
    profile = json.loads((media / "profile.json").read_bytes())
    bind(build, profile)
    os.environ["CANDIDATE_SHA"] = build["source_commit"]
    iso = run.verified_iso(media)
    require(initial_owner.detect(iso), "expected initial owner setup")
    out = ROOT / "enroll-bios"
    out.mkdir()
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as directory:
        work = Path(directory)
        scratch = work / "private"
        scratch.mkdir(mode=0o700)
        (scratch / "build.json").write_text(json.dumps(build))
        vm = Machine(work, scratch, "bios", 2048)
        vm.build = build
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.performance_check = None
        vm.report_path = out / "enroll-report.json"
        vm.report = dict(version=build["version"], source_commit=build["source_commit"], iso_sha256=build["iso_sha256"],
                         iso_size=build["iso_size"], run=profile["run"], firmware="bios", memory_mib=2048,
                         passed=False, boots=[], disk_checks=[], network=False, real_accounts=False,
                         remote_connection_tested=False, recovery_tested=False)
        if os.getenv("MING_ENROLL_LOCK_2702") == "1":
            vm.report["lock_observations"] = {}
        vm.save("install")
        try:
            with patch.object(run, "signin", lifecycle):
                run.exercise(vm, iso, 1)
            raise RuntimeError("enrollment flow was not called")
        except Completed:
            if not (vm.report.get("incorrect_password_denied") is True
                    and vm.report.get("old_password_denied") is True):
                vm.save("mandatory-denial-unconfirmed")
                raise SystemExit(1) from None
            verify_report(vm.report)
            require(vm.proc.poll() == 0, "unclean final shutdown")
            vm.report.update(passed=True, data_preserved=True, oobe_repeated=False)
            vm.save("complete")
        except Exception as error:
            vm.report["error"] = dict(kind=type(error).__name__, lines=[
                [Path(f.filename).name, f.lineno] for f in traceback.extract_tb(error.__traceback__)[-6:]])
            vm.save(vm.report["stage"])
            raise SystemExit(1) from None
        finally:
            vm.stop()


if __name__ == "__main__":
    main()
