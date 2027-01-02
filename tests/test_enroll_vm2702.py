"""Only fabricated state and pixels. Does not launch a VM, authenticate or read a system account."""
from contextlib import nullcontext
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest


@pytest.fixture(scope="module")
def lab():
    path = Path(__file__).resolve().parents[1] / "tools/qa/enroll2702/probe.py"
    spec = importlib.util.spec_from_file_location("enroll_vm2702", path)
    obj = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", list(sys.path)), patch.dict(sys.modules), patch.dict(os.environ):
        # Other VM and OSTree suites have modules with the same short names.
        for name in ("run", "initial_owner", "interaction_gui", "owner_probe", "update_fixture",
                     "update_gui", "code_rows", "enroll_guest", "settings_button", "lock_sample", "greeter_guard"):
            sys.modules.pop(name, None)
        spec.loader.exec_module(obj)
    return obj


def test_private_only_source_binding(lab, monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "d" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "10001")
    monkeypatch.setenv("CI", "false")
    with pytest.raises(RuntimeError):
        lab.require_runner()
    build = dict(source_commit="d" * 40, version="27.0.2")
    profile = dict(run=10001, source_ref=lab.BRANCH, production_signed=False, ship_authorized=False)
    lab.bind(build, profile)
    for other in (dict(run=10002), dict(source_ref="main"), dict(production_signed=True),
                  dict(ship_authorized=True)):
        with pytest.raises(RuntimeError):
            lab.bind(build, {**profile, **other})
    for other in (dict(source_commit="c" * 40), dict(version="27.0.1")):
        with pytest.raises(RuntimeError):
            lab.bind({**build, **other}, profile)


def test_buttons_must_be_unique_whole_labels_in_bounds(lab):
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\ttext\n"
    row = "5\t1\t1\t1\t1\t210\t240\t144\t42\t以后再说\n"
    def find(lines):
        return lab.control(header + lines, (250, 54, 1030, 744), "以后再说", 3)
    assert find(row) == (344, 141)
    assert find(row.replace("以后再说", "选择以后再说")) is None
    assert find(row.replace("210", "-210")) is None
    assert find(row.replace("240", "2540")) is None
    with pytest.raises(RuntimeError):
        find(row + row.replace("1\t210", "2\t210"))


def test_no_click_replay_on_transport_failure(lab, monkeypatch):
    monkeypatch.setattr(lab, "observe", lambda *args: (623, 501))
    calls = []
    def click(x, y):
        calls.append((x, y))
        raise TimeoutError()
    with pytest.raises(RuntimeError):
        lab.press(SimpleNamespace(click=click), "以后再说")
    assert calls == [(623, 501)]


def test_only_an_exact_synthetic_card_can_be_read(lab, monkeypatch):
    from PIL import Image, ImageDraw
    gray = Image.new("L", (434, 542), "white")
    draw = ImageDraw.Draw(gray)
    for row in (190, 221):
        for col in range(20):
            x = 55 + (col + col//4)*13
            draw.rectangle((x, row, x+9, row+16), fill=48)
    lines = lab.code_rows.boxes(gray)
    assert len(lines) == 2
    malformed = gray.copy()
    ImageDraw.Draw(malformed).rectangle((55, 190, 65, 207), fill=255)
    assert not lab.code_rows.boxes(malformed)
    for result, ok in ((b"0123 4567 8901 2345 6789\n", True), (b"0"*19, False),
                       (b"0"*21, False), (b"O" + b"0"*19, False)):
        monkeypatch.setattr(lab.code_rows.subprocess, "check_output", lambda *a, **k: result)
        assert bool(lab.code_rows.read_lines(gray, lines)) is ok


def test_unrecognized_reset_screen_never_accepts_input(lab, monkeypatch):
    called = []
    vm = SimpleNamespace(key=called.append)
    def reject(_vm, check, timeout):
        assert timeout > 0
        assert not check("设置本机密码 新密码 再次输入密码")
        assert not check("离线恢复码 新密码")
        assert check("重设本机密码 离线恢复码 新密码 再次输入密码")
        raise TimeoutError()
    monkeypatch.setattr(lab, "wait_text", reject)
    with pytest.raises(TimeoutError):
        lab.reset(vm, "0"*40, "a"*20)
    with pytest.raises(RuntimeError):
        lab.reset(vm, "0"*39, "a"*20)
    assert not called


class SyntheticAccount:
    def __init__(self, configured=False):
        self.db = {
            "/etc/passwd": "ming:x:1000:1000:设备拥有者:/home/ming:/bin/bash\n".encode(),
            "/etc/group": b"sudo:x:27:ming\n",
            "/etc/shadow": b"root:!:\nming-setup:*:\nming-recover:!:\nming:" +
                           (b"$y$" + b"x"*50 if configured else b"!") + b":\n",
            "/home/ming/.config/ming/settings.json": b'{"oobe":{"completed":true}}',
            "/home/.ming-first-run/answer": b"S " + b"f"*32 + b"\n",
        }

    def read_file(self, path):
        return self.db[path]

    def realpath(self, path):
        return path

    def is_file(self, path):
        return path in self.db

    def filesize(self, path):
        return len(self.db[path])


def test_skip_cannot_enable_empty_credentials_or_exempt_groups(lab):
    for protected in (False, True):
        fake = SyntheticAccount(protected)
        assert lab.verify_identity(fake, protected) is None
        with pytest.raises(RuntimeError):
            lab.verify_identity(fake, not protected)
    for key, value in (("/etc/group", b"sudo:x:27:ming\nautologin:x:98:ming\n"),
                       ("/etc/group", b"sudo:x:27:ming\nnopasswdlogin:x:99:ming\n"),
                       ("/etc/shadow", b"root:!:\nming-setup:!:\nming-recover:!:\nming::\n"),
                       ("/home/.ming-first-run/answer", b"P " + b"f"*32 + b"\n")):
        fake = SyntheticAccount()
        fake.db[key] = value
        with pytest.raises(RuntimeError):
            lab.verify_identity(fake, False)


def test_private_file_requires_owner_mode_and_single_link(lab):
    info = dict(st_uid=1000, st_nlink=1, st_mode=0o100600)
    fs = SimpleNamespace(is_file=lambda _: True, realpath=lambda p: p, filesize=lambda _: 7,
                         lstatns=lambda _: info, read_file=lambda _: b"enroll\n")
    assert lab.read_owned(fs, "/request") == b"enroll\n"
    for bad in (dict(st_uid=0), dict(st_nlink=2), dict(st_mode=0o100644)):
        with patch.dict(info, bad), pytest.raises(RuntimeError):
            lab.read_owned(fs, "/request")


def test_recovery_report_requires_both_password_results_and_no_repeated_challenge(lab):
    proof = dict(stage="verified", isolated_copy=True, owner_recognized=True, preinput_blank=True,
                 submitted_once=True, blank_card_returned=True, same_owner=True, red_rejection_band=True,
                 exact_denial=True, stable_denial=True, passed=True)
    data = dict(boots=list(lab.BOOTS), disk_checks=list(lab.CHECKS), repeated_submission_offered=False,
                denials=dict(incorrect=proof, superseded=proof))
    for field in ("skip_confirmed", "local_session_after_reboot", "settings_request",
                  "sudo_noninteractive_denied", "sudo_empty_denied", "polkit_noninteractive_exec_denied",
                  "polkit_pam_empty_denied", "local_seat_only_observed",
                  "sshd_xrdp_dropbear_absent", "unbound_denied", "mismatch_denied",
                  "incorrect_password_denied", "password_login", "wrong_code_denied_original_login",
                  "old_password_denied", "new_password_login", "consumed_code_no_longer_enrolled",
                  "password_login_after_reboot", "recovery_tested"):
        data[field] = True
    lab.verify_report(data)
    for invalid in (dict(denials={}), dict(denials=dict(incorrect=proof, superseded={**proof, "exact_denial": False})),
                    dict(boots=data["boots"][:-1]), dict(unbound_denied=False), dict(old_password_denied=1),
                    dict(wrong_code_denied_original_login=False), dict(new_password_login=False),
                    dict(repeated_submission_offered=True), dict(disk_checks=["skipped"])):
        with pytest.raises(RuntimeError):
            lab.verify_report({**data, **invalid})


def test_recovery_record_is_not_read_and_is_gone_after_use(lab):
    markers = {"/etc/ming-update/owner-claimed.json", "/etc/ming-update/seen-owner-request-1000",
               "/home/.ming-first-run/recovery-v1.json"}
    info = dict(st_uid=0, st_mode=0o100600, st_nlink=1)
    fs = SimpleNamespace(realpath=lambda p: p, exists=markers.__contains__, is_file=markers.__contains__,
                         is_symlink=lambda p: False, lstatns=lambda p: info)
    lab.proofs(fs, "protected")
    with pytest.raises(RuntimeError):
        lab.proofs(fs, "recovered")
    with patch.dict(info, st_mode=0o100640), pytest.raises(RuntimeError):
        lab.proofs(fs, "protected")
    markers.remove("/home/.ming-first-run/recovery-v1.json")
    lab.proofs(fs, "recovered")


def test_negative_polkit_check_requires_a_real_challenge_and_explicit_denial(lab, monkeypatch):
    # Exercise the ctypes dialog adapter without loading a PAM library. The
    # fake allocator only owns empty in-process Python buffers.
    import ctypes as c
    keep = []
    def alloc(length):
        buf = c.create_string_buffer(length)
        keep.append(buf)
        return c.addressof(buf)

    def calloc(count, length):
        return alloc(count * length)

    def strdup(value):
        assert value == b""
        return alloc(1)

    def start(service, account, conv, _handle):
        assert service == b"polkit-1" and account == b"ming"
        callback = conv._obj.callback
        count, questions, output, data = callback.argtypes
        message = questions._type_._type_(style, None)
        replies = output._type_()
        assert callback(count(1), c.pointer(c.pointer(message)), c.byref(replies), None) == 0
        assert bool(replies[0].reply) == (style == 1)
        return 0

    def authenticate(*args):
        return decision

    def end(*args):
        return 0

    fake = SimpleNamespace(calloc=calloc, strdup=strdup, pam_start=start,
                           pam_authenticate=authenticate, pam_end=end)
    monkeypatch.setattr(c, "CDLL", lambda *a: fake)
    monkeypatch.setattr(lab.guest, "Path", lambda *a: SimpleNamespace(is_file=lambda: True))
    style, decision = 1, 7
    lab.guest.empty_polkit_pam_denied()
    for style, decision in ((4, 7), (1, 0), (1, 4)):
        with pytest.raises(RuntimeError):
            lab.guest.empty_polkit_pam_denied()


def test_synthetic_state_machine_keeps_keyboard_data_out_of_report(lab, monkeypatch, tmp_path):
    # Stub each VM I/O boundary, never host subprocesses, login, groups or disks.
    report = dict(boots=["live", "installed"], disk_checks=[])
    stages = []
    keys = []
    buttons = []
    vm = SimpleNamespace(fresh_owner=True, size=lab.SIZE, key=keys.append, report=report, out=tmp_path,
                         save=stages.append, boot=report["boots"].append)
    monkeypatch.setattr(lab.time, "sleep", lambda *_: None)
    monkeypatch.setattr(lab, "move", lambda *_: None)
    monkeypatch.setattr(lab, "press", lambda machine, label, **kw: buttons.append(label))
    monkeypatch.setattr(lab, "desktop", lambda *_: None)
    monkeypatch.setattr(lab, "wait_text", lambda *a, **kw: None)
    monkeypatch.setattr(lab, "await_restart", lambda *_: None)
    monkeypatch.setattr(lab, "disk_check", lambda machine, phase: report["disk_checks"].append(phase))
    monkeypatch.setattr(lab.run, "normal_power", lambda *_: None)
    monkeypatch.setattr(lab.initial_owner, "inspect_screen", lambda *_: None)

    def alternate(machine, secret):
        machine.boot("unbound")
        lab.open_recovery(machine, "unbound-recovery")
        lab.no_binding(machine, secret)
        report["unbound_denied"] = True

    monkeypatch.setattr(lab, "unbound", alternate)
    negative = []
    clone = SimpleNamespace(boot=negative.append, key=lambda _: None)
    monkeypatch.setattr(lab, "stopped_clone", lambda *_: nullcontext(clone))
    def accepted(image, before, sample):
        sample.update(blank_card_returned=True, same_owner=True, red_rejection_band=True, exact_denial=True)
        return True
    monkeypatch.setattr(lab.greeter_guard, "rejected", accepted)
    monkeypatch.setattr(lab, "desktop_icons", lambda _: False)
    def inspect(machine, check, timeout):
        if machine is clone and check is not lab.greeter_guard.blank:
            return check(None)
        return "0"*40
    monkeypatch.setattr(lab, "observe", inspect)
    monkeypatch.setattr(lab.secrets, "choice", lambda *_: "b")
    with pytest.raises(lab.Completed):
        lab.lifecycle(vm, "a"*20, True)
    lab.verify_report(report)
    assert buttons[:2] == ["以后再说", "继续进入桌面"]
    assert lab.settings_button.BUTTONS == ("设置本机密码", "立即重启设置")
    assert not any(label in buttons for label in lab.settings_button.BUTTONS)
    assert stages.count("settings-actions") == 1
    assert buttons.count("忘记密码") == buttons.count("重启并恢复") == 4
    assert buttons.count("我已保存") == 1
    entries = "".join(keys).split("ret")
    assert entries.count("0"*40) == 1 and entries.count("2" + "0"*39) == 1
    assert negative == ["observe-incorrect", "observe-superseded"]
    assert entries[-3:] == ["b"*20, "b"*20, ""]
    for value in entries:
        if value:
            assert value not in str((stages, report))


def test_primary_actions_need_both_the_full_row_and_the_label(lab, monkeypatch):
    from PIL import Image, ImageDraw
    screen = Image.new("RGB", lab.SIZE, "white")
    draw = ImageDraw.Draw(screen)
    monkeypatch.setattr(lab, "ocr", lambda *args: "我已保存")
    assert lab.owner_button(screen, "我已保存") is None
    draw.rectangle((435, 520, 844, 559), fill=(8, 115, 88))
    assert lab.owner_button(screen, "返回登录") is None
    assert lab.owner_button(screen, "我已保存") == (640, 540)


def test_settings_click_requires_unique_visible_control_and_same_dialog_cancel(lab, monkeypatch):
    driver = lab.settings_button
    monkeypatch.setitem(sys.modules, "pyatspi", SimpleNamespace(STATE_SHOWING=25, STATE_VISIBLE=30))
    monkeypatch.setattr(driver, "owner", lambda bus, peer: 310)
    trees = {"root": ["app"], "app": ["dialog"], "dialog": ["confirm", "entry"]}
    labels = {"confirm": "立即重启设置", "cancel": "取消", "second": "立即重启设置"}
    visible = {name: True for name in labels}
    def obj(peer, path, **kw):
        key = path.split("/")[-1]
        def children(**kw):
            assert key != "entry"
            return [("app", name) for name in trees.get(key, [])]
        return SimpleNamespace(
            GetRoleName=lambda **kw: "button" if key in labels else key,
            Get=lambda *a, **kw: labels[key], GetChildren=children,
            GetState=lambda **kw: [(1 << 25) | ((1 << 30) if visible[key] else 0)])
    bus = SimpleNamespace(get_object=obj)
    def find():
        return driver.target(bus, 310, labels["confirm"])
    assert find() is None
    trees["dialog"].append("cancel")
    assert find() == ("app", "confirm")
    visible["confirm"] = False
    assert find() is None
    visible["confirm"] = True
    trees["dialog"].append("second")
    with pytest.raises(RuntimeError):
        find()


def test_atspi_confirmation_no_second_click_on_lost_response(lab, monkeypatch):
    driver = lab.settings_button
    calls = []
    bus = SimpleNamespace(get_object=lambda *args, **kw: SimpleNamespace(GetAddress=lambda **kw: "synthetic"))
    def send(index, **kwargs):
        calls.append(index)
        if len(calls) == 2:
            raise TimeoutError()
        return True
    action = SimpleNamespace(GetActions=lambda **kw: ["other", "点击"],
                             GetName=lambda i, **kw: ["other", "click"][i], DoAction=send)
    monkeypatch.setitem(sys.modules, "dbus", SimpleNamespace(
        SessionBus=lambda: bus, bus=SimpleNamespace(BusConnection=lambda _: bus), Interface=lambda *_: action))
    monkeypatch.setattr(driver, "owner", lambda *_: 310)
    monkeypatch.setattr(driver, "target", lambda spi, pid, name: ("app", name))
    monkeypatch.setattr(driver.time, "sleep", lambda _: None)
    stages = []
    with pytest.raises(TimeoutError):
        driver.drive(SimpleNamespace(pid=310, poll=lambda: None), stages.append)
    assert stages == ["settings", "first-click", "dialog", "confirm-click"]
    assert calls == [1, 1]
    action.GetName = lambda *args, **kw: "click"
    with pytest.raises(RuntimeError):
        driver.button_index(action)


def test_optional_lock_ignores_wrong_surface_and_only_accepts_one_mask(lab, monkeypatch):
    from PIL import Image, ImageDraw
    lock = lab.lock_sample
    def image(dots):
        im = Image.new("RGB", (1280, 800), "black")
        draw = ImageDraw.Draw(im)
        draw.rectangle((34, 32, 58, 56), fill=(130, 215, 212))
        draw.rectangle((548, 673, 754, 704), fill=(237, 248, 244))
        for x in dots:
            draw.ellipse((x-2, 686, x+2, 691), fill=(15, 82, 72))
        return im
    assert lock.one_mask(image([647]))
    assert not lock.one_mask(image([]))
    assert not lock.one_mask(image([641, 653]))
    monkeypatch.setattr(lock, "frame", lambda _: image([]))
    monkeypatch.setattr(lock.time, "sleep", lambda _: None)
    clock = iter([0, 1, 99])
    monkeypatch.setattr(lock.time, "monotonic", lambda: next(clock))
    sample = {}
    with pytest.raises(TimeoutError):
        lock.measure(SimpleNamespace(), sample)
    assert sample["samples"] == 0 and sample["upper_ms"] is None


def test_optional_failures_do_not_change_main_boot_or_disk_state(lab, monkeypatch):
    class Rejected(Exception):
        pass

    def reject():
        raise Rejected()

    monkeypatch.setattr(lab, "require_runner", reject)
    vm = SimpleNamespace(report=dict(boots=[], disk_checks=[], lock_observations={}), save=lambda _: None)
    lab.optional_lock(vm)
    lab.optional_lock(vm, "x"*20)
    assert vm.report["boots"] == [] and vm.report["disk_checks"] == []
    for mode in ("shade", "password"):
        assert vm.report["lock_observations"][mode]["passed"] is False
        assert vm.report["lock_observations"][mode]["error"] == "Rejected"


def test_shade_not_eliminated_by_center_chevron_overlap(lab, monkeypatch):
    from PIL import Image, ImageDraw
    lock = lab.lock_sample
    im = Image.new("RGB", (1280, 800), "black")
    draw = ImageDraw.Draw(im)
    draw.rectangle((34, 32, 58, 56), fill=(130, 215, 212))
    draw.rectangle((500, 140, 770, 215), fill=(19, 60, 56))
    monkeypatch.setattr(lock, "empty_lock", lambda _: True)
    monkeypatch.setattr(lock, "ocr", lambda *args: "")
    info = {}
    for y in (742, 709):
        for x in range(542, 750, 16):
            draw.rectangle((x, y-6, x+3, y+6), fill="white")
        if y == 742:
            assert not lock.shade(im, info)
    assert lock.shade(im, info) and info["warning_band"] and info["wake_band"]
    assert info["old_empty_gate"] and not info["ocr_warning"]
    monkeypatch.setattr(lock, "ordinary_prompt", lambda _: True)
    assert not lock.shade(im, info)


def test_wrong_login_stops_at_unknown_card_and_never_retries(lab, monkeypatch):
    vm = SimpleNamespace(report={}, save=lambda _: None)
    sent = []
    clone = SimpleNamespace(boot=lambda _: None)
    monkeypatch.setattr(lab, "stopped_clone", lambda *_: nullcontext(clone))
    monkeypatch.setattr(lab.initial_owner, "inspect_screen", lambda *_: None)
    monkeypatch.setattr(lab.initial_owner, "typed", lambda target, _: sent.append(target))

    def fail(target, check, timeout):
        raise TimeoutError()

    monkeypatch.setattr(lab, "observe", fail)
    lab.wrong_login(vm, None, "incorrect")
    assert not sent and vm.report["incorrect_password_denied"] is False
    assert vm.report["denials"]["incorrect"]["stage"] == "empty-prompt"

    def fail_after(target, check, timeout):
        if check is lab.greeter_guard.blank:
            return True
        raise TimeoutError()

    monkeypatch.setattr(lab, "observe", fail_after)
    lab.wrong_login(vm, None, "superseded")
    assert sent == [clone] and vm.report["old_password_denied"] is False
    assert vm.report["denials"]["superseded"]["stage"] == "rejection"


def test_rejection_requires_red_static_message_same_owner_and_blank_prompt(lab, monkeypatch):
    from PIL import Image, ImageDraw
    guard = lab.greeter_guard
    im = Image.new("RGB", (1280, 800), "white")
    draw = ImageDraw.Draw(im)
    draw.ellipse((757, 462, 795, 500), fill=(8, 115, 88))
    draw.rectangle((589, 295, 676, 336), fill=(14, 97, 86))
    draw.rectangle((566, 363, 713, 391), fill=(28, 53, 51))
    draw.rectangle((525, 475, 619, 490), fill=(132, 148, 146))
    before = guard.blank(im)
    assert before and not guard.rejected(im, before, {})
    draw.rectangle((529, 405, 741, 420), fill=(163, 49, 45))
    monkeypatch.setattr(guard, "ocr", lambda *a: "无法验证此账户")
    assert not guard.rejected(im, before, {})
    monkeypatch.setattr(guard, "ocr", lambda *a: "验证失败")
    flags = {}
    assert guard.rejected(im, before, flags) and flags["same_owner"]
    assert not guard.rejected(im, b"", {})
    draw.rectangle((525, 475, 619, 490), fill="white")
    assert not guard.rejected(im, before, {})
