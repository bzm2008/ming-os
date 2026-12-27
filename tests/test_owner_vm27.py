"""Local negative tests for the CI-only harness. No D-Bus, VM, secret or host probe."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
COMMIT = "a"*40
DIGEST = "b"*64
PIN = f"123456789 {COMMIT} {DIGEST}"
BUILD = dict(version="27.0.0-rc.1", build_id="2700-rc1-aaaaaaaaaaaa-20261227T091234Z",
             source_commit=COMMIT, iso_sha256=DIGEST, iso_size=24, architecture="amd64",
             profile="vm-test", release_eligible=False)


@pytest.fixture()
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT/"tools/vm27"))
    monkeypatch.setenv("OMP_THREAD_LIMIT", "1")
    import owner_probe
    return owner_probe


@pytest.mark.parametrize("field,bad", [
    ("version", "27.0.0-beta.3"), ("profile", "release"), ("architecture", "arm64"),
    ("build_id", "2700-rc1-000000000000-20261227T091234Z"), ("iso_size", True),
    ("release_eligible", 0), ("source_commit", "b"*40), ("iso_sha256", "f"*64),
])
def test_rejects_mismatched_build(probe, field, bad):
    with pytest.raises(RuntimeError):
        probe.candidate(PIN, dict(BUILD, **{field: bad}), COMMIT)


def test_pin_and_ci_guard(probe, monkeypatch, tmp_path):
    report = probe.candidate(PIN+"\n", BUILD, COMMIT)
    assert report["iso_run"] == "123456789" and report["passed"] is False
    for malformed in ("", PIN+"\n"+PIN, PIN+" extra", PIN.replace("123456789", "1.2.3")):
        with pytest.raises(RuntimeError):
            probe.candidate(malformed, BUILD, COMMIT)
    with pytest.raises(RuntimeError):
        probe.candidate(PIN, BUILD, "0"*40)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(RuntimeError, match="CI only"):
        probe.main(tmp_path)


def test_incomplete_or_forged_output_is_never_forwarded(probe, tmp_path):
    vm = SimpleNamespace(report=probe.candidate(PIN, BUILD, COMMIT),
                         report_path=tmp_path/"report.json", alive=lambda: None,
                         work=tmp_path, phase="owner-check", cursor=0)
    trace = tmp_path/"owner-check.serial"
    trace.write_bytes(b"other-log\nMING_OWNER:session;MING_OWNER:private-guest-error;")
    assert probe.event(vm, "session") == "session"
    with pytest.raises(RuntimeError):
        probe.event(vm, "initial-denied")
    data = vm.report_path.read_text()
    assert "private-guest-error" not in data and "other-log" not in data
    assert json.loads(data)["passed"] is False
    assert not probe.accepts("firewall", "normal") and not probe.accepts("firewall", "denied")
    assert probe.accepts("firewall", "verified") and probe.accepts("firewall", "limited")


def test_denied_means_only_the_broker_denied_it(probe, monkeypatch):
    class Failure(Exception):
        pass
    gio = SimpleNamespace(DBusError=SimpleNamespace(get_remote_error=lambda exc: str(exc)))
    glib = SimpleNamespace(Error=Failure, Variant=lambda *_: None)
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Gio=gio, GLib=glib))
    guest = probe.guest
    for reason in ("org.freedesktop.DBus.Error.AccessDenied", "org.freedesktop.DBus.Error.ServiceUnknown",
                   "org.freedesktop.DBus.Error.Timeout", "org.mingos.Developer1.Failed", guest.SERVICE+".Denied"):
        def fail(*_):
            raise Failure(reason)
        monkeypatch.setattr(guest, "invoke", fail)
        if reason == guest.SERVICE+".Denied":
            assert guest.request(None, guest.CHECK) is None
        else:
            with pytest.raises(Failure):
                guest.request(None, guest.CHECK)
    for action in ["restart-print", "restart-bluetooth", "run-command"]:
        with pytest.raises(RuntimeError):
            guest.request(None, action)


class Accessible:
    def __init__(self, role, name="", count=0, flags=("visible", "focus", "sensitive"), children=()):
        self.role, self.name, self.count = role, name, count
        self.flags, self.children = flags, children

    def get_child_count(self):
        return len(self.children)

    def get_child_at_index(self, i):
        return self.children[i]

    def get_role(self):
        return self.role

    def get_state_set(self):
        return SimpleNamespace(contains=lambda flag: flag in self.flags)

    def get_text_iface(self):
        return SimpleNamespace(get_character_count=lambda: self.count)

    def get_selection_iface(self):
        return None

    def get_name(self):
        assert self.role != "password"
        return self.name


@pytest.mark.parametrize("case", ["ok", "focus", "disabled", "text", "duplicate", "identity", "message", "visible"])
def test_challenge_must_be_empty_focused_unique_and_identified(probe, case):
    flags = {"visible", "focus", "sensitive"} - {case, "sensitive" if case == "disabled" else ""}
    field = Accessible("password", count=int(case == "text"), flags=flags)
    children = [Accessible("label", "other" if case == "message" else "expected"),
                Accessible("account", "other" if case == "identity" else "mingtester"), field]
    if case == "duplicate":
        children.append(field)
    result = probe.guest.prompt_state(Accessible("dialog", children=children), "expected",
                                     SimpleNamespace(LABEL="label", COMBO_BOX="account", PASSWORD_TEXT="password"),
                                     SimpleNamespace(SHOWING="visible", FOCUSED="focus", SENSITIVE="sensitive"))
    assert (result == "ready") == (case == "ok")


def test_cancel_and_invalid_prompt_never_submit(probe, monkeypatch):
    seen = []
    vm = SimpleNamespace(key=seen.append)
    monkeypatch.setattr(probe, "event", lambda vm, stage: stage)
    probe.authorize(vm, None, "cancel")
    assert seen == ["esc"]
    monkeypatch.setattr(probe, "event", lambda vm, stage: "no-entry")
    with pytest.raises(RuntimeError):
        probe.authorize(vm, None, "verify")
    assert seen == ["esc"]


def test_flow_includes_lock_and_real_session_boundaries(probe, monkeypatch):
    from contextlib import nullcontext
    seen = []
    vm = SimpleNamespace(report=probe.candidate(PIN, BUILD, COMMIT))
    monkeypatch.setattr(probe, "bound", lambda *_: None)
    monkeypatch.setattr(probe, "prepare", lambda *_: None)
    monkeypatch.setattr(probe, "save", lambda *_: None)
    monkeypatch.setattr(probe, "verify_install", lambda *_: None)
    monkeypatch.setattr(probe, "appliance", lambda *_: nullcontext((None, None)))
    monkeypatch.setattr(probe, "boot", lambda vm, phase, secret: seen.append(phase))
    monkeypatch.setattr(probe, "login", lambda *_: seen.append("login"))
    monkeypatch.setattr(probe, "logout", lambda *_: seen.append("logout"))
    monkeypatch.setattr(probe, "unlock", lambda *_: seen.append("unlock"))
    monkeypatch.setattr(probe, "submit", lambda *_: seen.append("submit"))
    monkeypatch.setattr(probe.run, "normal_power", lambda vm, action: seen.append(action))
    vm.key = seen.append

    def fake_event(vm, name):
        assert name == probe.ORDER[len(vm.report["events"])]
        result = "limited" if name == "firewall" else name
        vm.report["events"].append(result)
        return result

    monkeypatch.setattr(probe, "event", fake_event)
    probe.exercise_owner(vm, None)
    assert vm.report["firewall"] == "limited" and vm.report["passed"]
    assert seen == ["shutdown", "owner-check", "esc", "submit", "submit", "submit", "unlock",
                    "submit", "logout", "login", "submit", "reboot", "owner-reboot", "shutdown"]


def test_only_sanitized_summary_is_exported():
    import yaml
    workflow = yaml.safe_load((ROOT/".github/workflows/ming-27-owner.yml").read_text())
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    steps = workflow["jobs"]["owner"]["steps"]
    assert steps[-1]["with"]["path"] == "${{ runner.temp }}/owner-report.json"
    for step in steps:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], universal_newlines=True, check=True)
    assert "unshare --net -- env -i" in steps[-2]["run"]


def test_lingering_autostart_waits_for_new_revoke_and_rechecks_original_connection(probe, monkeypatch):
    guest = probe.guest
    events, calls = ["locked"], []
    bus = SimpleNamespace(close_sync=lambda *_: calls.append("disconnected"))

    def observe(condition, timeout):
        assert timeout == 95 and not condition()
        events.append("locked")
        assert condition()

    monkeypatch.setattr(guest, "mark", calls.append)
    monkeypatch.setattr(guest, "wait", observe)
    monkeypatch.setattr(guest, "request", lambda sender, action: calls.append((sender, action)))
    guest.wait_for_exit("logout-ready", bus, events)
    assert calls == ["logout-ready", (bus, "verify-firewall"), "disconnected"]


def test_runner_validates_its_actual_network_namespace(probe,monkeypatch):
    ids = {"/proc/self/ns/net":10,"/proc/1/ns/net":11}
    routes=["Iface Destination"]
    interfaces=[(1,"lo")]
    monkeypatch.setattr(probe,"os",SimpleNamespace(stat=lambda p:SimpleNamespace(st_ino=ids[p])))
    monkeypatch.setattr(probe,"Path",lambda p:SimpleNamespace(read_text=lambda:"\n".join(routes)))
    monkeypatch.setattr(probe.socket,"if_nameindex",lambda:interfaces)
    assert probe.private_network()
    ids["/proc/1/ns/net"]=10
    assert not probe.private_network()
    ids["/proc/1/ns/net"]=11
    routes.append("eth0 00000000")
    assert not probe.private_network()
    routes.pop()
    interfaces.append((2,"eth0"))
    assert not probe.private_network()


def test_unlock_requires_the_original_denial_and_two_stable_empty_frames(probe, monkeypatch):
    events = list(probe.ORDER[:probe.ORDER.index("locked-denied")])
    events[events.index("firewall")] = "limited"
    vm = SimpleNamespace(report={"events": events})
    attempts = []
    states = iter([True, False, True, True])
    monkeypatch.setattr(probe, "save", lambda *_: None)
    monkeypatch.setattr(probe, "frame", lambda _: SimpleNamespace(size=probe.SIZE))
    monkeypatch.setattr(probe, "empty_lock", lambda im: next(states))
    monkeypatch.setattr(probe, "submit", lambda *_: attempts.append("submit"))
    monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=lambda: 0,
                                                     sleep=lambda _: attempts.append("read")))
    with pytest.raises(RuntimeError, match="locked denial"):
        probe.unlock(vm, None)
    assert attempts == []
    events.append("locked-denied")
    probe.unlock(vm, None)
    assert attempts == ["read"] * 4 + ["submit"]


def test_nonempty_prompt_never_receives_input(probe, monkeypatch):
    events = list(probe.ORDER[:probe.ORDER.index("locked-denied")+1])
    events[events.index("firewall")] = "verified"
    vm = SimpleNamespace(report={"events": events})
    ticks = iter([0, 1, 2, 21])
    monkeypatch.setattr(probe, "save", lambda *_: None)
    monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    monkeypatch.setattr(probe, "frame", lambda _: probe.Image.new("RGB", probe.SIZE, "white"))
    monkeypatch.setattr(probe, "submit", lambda *_: pytest.fail("not allowed"))
    with pytest.raises(TimeoutError, match="empty lock"):
        probe.unlock(vm, None)


def test_logout_needs_its_own_tile_and_confirmation_not_the_help_text(probe, monkeypatch):
    from PIL import ImageDraw
    image = probe.Image.new("RGB", probe.SIZE, "white")
    pen = ImageDraw.Draw(image)
    monkeypatch.setattr(probe, "ocr", lambda *_: "注销")
    with pytest.raises(RuntimeError):
        probe.logout_target(image)
    pen.rectangle((488, 412, 492, 440), (49, 128, 111))
    pen.rectangle((486, 485, 518, 490), (28, 53, 51))
    assert probe.logout_target(image) == (502, 426)
    monkeypatch.setattr(probe, "ocr", lambda *_: "锁屏")
    with pytest.raises(RuntimeError):
        probe.logout_target(image)
    image = probe.Image.new("RGB", probe.SIZE, "white")
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((565, 442, 714, 491), 12, "#087358")
    for wrong in ("注销、重启或关机前，请先保存", "确定要重启吗？", "确认关机", "注销"):
        monkeypatch.setattr(probe, "ocr", lambda *_: wrong)
        with pytest.raises(RuntimeError):
            probe.logout_confirmation(image)
    monkeypatch.setattr(probe, "ocr", lambda _im, box, *_: "确定要注销吗？" if box[1] < 410 < box[3] else "")
    assert probe.logout_confirmation(image) == (640, 467)
    pen.rectangle((525, 409, 546, 465), "#087358")
    with pytest.raises(RuntimeError):
        probe.logout_confirmation(image)
