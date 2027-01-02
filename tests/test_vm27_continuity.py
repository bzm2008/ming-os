"""The upgrade gate must reject a transient welcome and stale personal state."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
VM = ROOT / "tools/vm27"


@pytest.fixture
def qa(monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    monkeypatch.syspath_prepend(str(ROOT / "apps/ming-tools"))
    monkeypatch.syspath_prepend(str(ROOT / "desktop/shell"))
    monkeypatch.delitem(sys.modules, "journal", raising=False)
    import continuity_checks as checks
    import continuity_guest as guest

    return guest, checks


class ReadOnlyHome:
    """Minimal read-only guestfs view over synthetic personal files."""

    def __init__(self, home):
        self.home = home
        self.changed_uid = None

    def local(self, path):
        return self.home / Path(path).relative_to("/mingtester")

    def lstatns(self, path):
        info = self.local(path).lstat()
        return dict(st_uid=1001 if path == self.changed_uid else 1000,
                    st_gid=1000, st_mode=info.st_mode, st_nlink=info.st_nlink)

    def ls(self, path):
        return [item.name for item in self.local(path).iterdir()]

    def realpath(self, path):
        return str(Path("/mingtester") / self.local(path).resolve().relative_to(self.home))

    def read_file(self, path):
        return self.local(path).read_bytes()

    def checksum(self, algorithm, path):
        return hashlib.new(algorithm, self.read_file(path)).hexdigest()


@pytest.fixture
def profile(qa, tmp_path, monkeypatch):
    guest, checks = qa
    home = tmp_path.resolve() / "mingtester"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    for env in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(env, raising=False)
    for path, content in ((guest.ACCOUNT, b"configured\n"),
                          (guest.SETTINGS, b'{"oobe":{"completed":true}}')):
        (home / path).parent.mkdir(parents=True)
        guest.new_file(home / path, content, 0o600)
    mask = os.umask(0o027)
    try:
        guest.exercise(home, "seed")
    finally:
        os.umask(mask)
    return ReadOnlyHome(home)


def test_application_reads_same_profile_across_both_returns(qa, profile):
    guest, checks = qa
    before = checks.verify_home(profile, False)
    guest.exercise(profile.home, "recovered")
    assert before == checks.verify_home(profile, False)
    guest.exercise(profile.home, "upgraded")
    edited = checks.verify_home(profile, True)
    checks.compare_edits(before, edited)
    assert edited["journal_revision"] == 2 and edited["dock_order"] == 1
    for phase in ("returned", "persisted"):
        guest.exercise(profile.home, phase)
        assert edited == checks.verify_home(profile, True)
    with pytest.raises(AssertionError):
        guest.exercise(profile.home, "upgraded")


@pytest.mark.parametrize("damage", ["old-note", "old-pins", "grid", "missing-document",
                                    "permission", "owner", "initial-setup", "old-document"])
def test_silent_restore_and_permission_changes_fail(qa, profile, damage):
    guest, checks = qa
    home = profile.home
    old = {key: (home / key).read_bytes() for key in (guest.SETTINGS, guest.DATABASE)}
    guest.exercise(home, "upgraded")
    if damage == "old-note":
        (home / guest.DATABASE).write_bytes(old[guest.DATABASE])
    elif damage == "old-pins":
        (home / guest.SETTINGS).write_bytes(old[guest.SETTINGS])
    elif damage == "grid":
        (home / guest.GRID).write_bytes(b'{"version":2,"tiles":[]}')
    elif damage == "missing-document":
        (home / guest.SECOND).rename(home / "missing")
    elif damage == "permission":
        (home / guest.SECOND).chmod(0o644)
    elif damage == "owner":
        profile.changed_uid = "/mingtester/" + guest.SECOND
    elif damage == "initial-setup":
        data = json.loads((home / guest.SETTINGS).read_bytes())
        data["oobe"]["completed"] = False
        (home / guest.SETTINGS).write_text(json.dumps(data))
    else:
        (home / "previous.txt").write_bytes(b"stale")
    with pytest.raises((AssertionError, ValueError)):
        guest.exercise(home, "returned")
        checks.verify_home(profile, True)


def test_kernel_watch_needs_positive_control_and_no_late_relaunch(qa):
    _, checks = qa
    seed = b"PREVIOUS_BOOT_A_seed PREVIOUS_WATCH_READY PREVIOUS_OOBE_OPEN PREVIOUS_DESKTOP_A_seed PREVIOUS_WATCH_END"
    checks.session_evidence(seed, "installed", "A")
    with pytest.raises(AssertionError):
        checks.session_evidence(seed.replace(b"PREVIOUS_OOBE_OPEN", b""), "installed", "A")
    clean = b"PREVIOUS_BOOT_B_upgraded PREVIOUS_WATCH_READY PREVIOUS_DESKTOP_B_upgraded PREVIOUS_WATCH_END"
    checks.session_evidence(clean, "upgraded", "B")
    for bad in (clean.replace(b"PREVIOUS_WATCH_END", b"PREVIOUS_OOBE_OPEN PREVIOUS_WATCH_END"),
                clean.replace(b"PREVIOUS_WATCH_READY", b""), clean.replace(b"PREVIOUS_WATCH_END", b""),
                clean.replace(b"BOOT_B", b"BOOT_A"), clean + clean):
        with pytest.raises((AssertionError, ValueError)):
            checks.session_evidence(bad, "upgraded", "B")


def test_original_media_and_guest_commands(qa):
    _, checks = qa
    import previous_guest as previous

    assert checks.BASELINES["beta2"][1] == (
        "52026451619 12e35b9c888fc156fdadee61848f85d665b7aa7b "
        "81764c8d0c833094b3a9463ceaaf766c14fa3e61ba07854685420859b76355b8")
    for script in (previous.OBSERVE, previous.STAGE):
        subprocess.run(["bash", "-n"], input=script, universal_newlines=True, check=True, timeout=5)
    assert "ming-ota-ab-stage" in previous.STAGE
    assert "runuser -u mingtester" in previous.OBSERVE and "grub-reboot" in previous.OBSERVE
    assert all(token not in previous.OBSERVE for token in
               ("force-rollback", "observe-boot", "grub-set-default", "ming-ota-ab begin"))


@pytest.mark.parametrize("version,channel", [("27.0.0-beta.3", "beta3"), ("27.0.0-rc.1", "rc1"), ("27.0.0-rc.2", "rc2"), ("27.0.0-rc.3", "rc3")])
def test_identity_is_pinned_to_the_actual_channel(qa, tmp_path, monkeypatch, version, channel):
    pytest.importorskip("PIL")
    import previous_transition as transition
    monkeypatch.setenv("CANDIDATE_SHA", "test")
    folder = tmp_path.resolve()
    iso = folder / f"ming-os-{version}-amd64.iso"
    iso.write_bytes(b"not a bootable disk")
    digest = hashlib.sha256(iso.read_bytes()).hexdigest()
    sha = "a" * 40
    pin = f"123 {sha} {digest}"
    receipt = dict(version=version, architecture="amd64", source_commit=sha, iso_sha256=digest,
                   profile="vm-test", release_eligible=False, iso_size=iso.stat().st_size,
                   build_id=f"2700-{channel}-{sha[:12]}-20261227T060000Z")
    if channel == "rc3":
        from candidate_identity import KEY
        receipt.update(profile="beta-candidate", release_eligible=True, xiahai_included=False)
        source = folder / "sources"
        source.mkdir()
        inventory = json.dumps({"commit": sha}).encode()
        (source / "manifest.json").write_bytes(inventory)
        notices = b"synthetic notice archive fixture"
        (source / "notices.tar.gz").write_bytes(notices)
        profile = dict(embedded={k: v for k, v in receipt.items() if k not in ("iso_size", "iso_sha256")},
                       compressed_readback=True, qa_hooks_installed=False, ship_authorized=False,
                       default_tls_pair_embedded=False, machine_identity="first-installed-boot",
                       production_signed=False, ota_public_key_sha256=KEY,
                       source_inventory_sha256=hashlib.sha256(inventory).hexdigest(),
                       notice_archive_sha256=hashlib.sha256(notices).hexdigest())
        (folder / "profile.json").write_text(json.dumps(profile))
        (folder / "index-check.json").write_text(json.dumps({"security_candidates": 0}))
    (folder / "build.json").write_text(json.dumps(receipt))
    assert transition.media(folder, pin, version)[0] == iso
    if channel == "rc3":
        for change in ({"profile": "vm-test", "release_eligible": False},
                       {"xiahai_included": True}, {"release_eligible": 1}):
            (folder / "build.json").write_text(json.dumps(dict(receipt, **change)))
            with pytest.raises((ValueError, AssertionError)):
                transition.media(folder, pin, version)
    receipt["build_id"] = receipt["build_id"].replace(channel, "beta2")
    (folder / "build.json").write_text(json.dumps(receipt))
    with pytest.raises((AssertionError, ValueError)):
        transition.media(folder, pin, version)


@pytest.mark.parametrize("phase,state,saved,once,incompatible", [
    ("pending", "pending", None, "B", False),
    ("rejected", "rollback_required", "A", "A", False),
    ("rejected", "rollback_required", "A", "A", True),
    ("recovered", "rolled_back", "A", None, True),
    ("upgraded", "confirmed", "B", "A", False),
    ("returned", "confirmed", "B", None, False),
    ("persisted", "confirmed", "B", None, False),
])
def test_transaction_and_grub_are_both_required(qa, monkeypatch, phase, state, saved, once, incompatible):
    pytest.importorskip("PIL")
    import previous_transition as transition

    entry = transition.ENTRY
    new = dict(iso_sha256="a" * 64, version="27.0.0-rc.1", build_id="test-candidate")
    tx = dict(status=state, checksum=new["iso_sha256"], version=new["version"], build_id=new["build_id"],
              previous_slot="A", target_slot="B", previous_entry=entry + "A", target_entry=entry + "B",
              boot_target=saved, failure_reason=("无法确认本地用户迁移，返回原系统。应用资料格式、版本或读写状态无法安全兼容。"
                                                if incompatible else "Ming OS A/B health check failed"))
    env = (f"saved_entry={entry}{saved}\n" if saved else "") + (f"next_entry={entry}{once}\n" if once else "")

    class StoppedDisk:
        mount = None

        def mount_ro(self, device, root):
            assert root == "/" and self.mount is None
            self.mount = device

        def umount_all(self):
            self.mount = None

        def read_file(self, path):
            if self.mount == "home":
                assert path == transition.TRANSACTION
                return json.dumps(tx).encode()
            assert path == "/grub/grubenv" and self.mount == "boot"
            return env.encode()

    monkeypatch.setattr(transition, "verify_home", lambda g, edited: edited)
    parts = dict(home="home", boot="boot")
    result = transition.read_state(StoppedDisk(), parts, new, phase, incompatible=incompatible)
    assert result["home"] == (state == "confirmed")
    env += "next_entry=wrong\n"
    with pytest.raises(AssertionError):
        transition.read_state(StoppedDisk(), parts, new, phase, incompatible=incompatible)
    assert env.endswith("next_entry=wrong\n")
    env = env[:-len("next_entry=wrong\n")]
    tx["status"] = "pending" if state != "pending" else "confirmed"
    with pytest.raises(AssertionError):
        transition.read_state(StoppedDisk(), parts, new, phase, incompatible=incompatible)


def test_beta3_is_an_immutable_source_only_for_rc(qa):
    _, checks = qa
    assert checks.baselines("27.0.0-beta.3") == ["beta1", "beta2"]
    assert checks.baselines("27.0.0-rc.1") == ["beta1", "beta2", "beta3"]
    assert checks.baselines("27.0.0-rc.2") == ["beta1","beta2","beta3","rc1"]
    assert checks.baselines("27.0.0-rc.3") == ["beta1","beta2","beta3","rc1"]
    assert checks.BASELINES["rc1"][1].endswith("96ae6b7820f3ed0ccf5aca77d4b7d180c7e48235c47f196a246de22cb6fc2376")
    assert checks.BASELINES["beta3"] == (
        "27.0.0-beta.3", "52089195496 986965b22738498f8c5b7f82781796ea990840be "
        "283bbfb1f314f405cc94dc038ebec25e3191d61cecde095e1ad1806a2368b03e")
    with pytest.raises(ValueError):
        checks.baselines("27.0.0")


@pytest.mark.parametrize("kind", ("notes", "settings"))
def test_preflight_fixture_is_valid_data_with_unsupported_schema(qa, profile, kind):
    import runpy
    import sqlite3

    guest, checks = qa
    validator = runpy.run_path(str(ROOT / "assets/ming-state-compat.py"))
    path = profile.home / checks.FAULT_FILES[kind]
    saved = path.read_bytes()
    changed = checks.incompatible_fixture(kind, saved)
    assert saved != changed and saved == path.read_bytes()
    if kind == "notes":
        if not hasattr(sqlite3.Connection, "deserialize"):
            pytest.skip("the deployed Debian Python SQLite reader supports deserialize")
        validator["validate_journal"](saved)
        db = sqlite3.connect(":memory:")
        try:
            db.deserialize(changed)
            assert db.execute("PRAGMA user_version").fetchone()[0] == 2
            assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert db.execute("SELECT body FROM entries").fetchall() == [(guest.NOTES[0],)]
        finally:
            db.close()
        with pytest.raises(ValueError, match="unsupported shared state"):
            validator["validate_journal"](changed)
    else:
        validator["validate_settings"](json.loads(saved))
        assert json.loads(changed) == dict(json.loads(saved), schema_version=2)
        with pytest.raises(ValueError, match="unsupported shared state"):
            validator["validate_settings"](json.loads(changed))


def test_failure_report_has_no_raw_guest_data(qa):
    _, checks = qa
    data = b"not for export PREVIOUS_STAGING\nPREVIOUS_STAGED_BAD\nPREVIOUS_STAGE_FAILURE_LOGIN\n"
    data += b"PREVIOUS_STAGE_FAILURE_STATEFUL\nPREVIOUS_APP_CHECK_mingtester\nPREVIOUS_WATCH_END"
    assert checks.stage_events(data) == ["STAGING", "STAGE_FAILURE_LOGIN", "WATCH_END"]


@pytest.mark.parametrize("source,target", [
    ("27.0.0-beta.3","27.0.0-rc.1"), ("27.0.0-beta.3","27.0.0-rc.3"), ("27.0.0-rc.1","27.0.0-rc.3")
])
@pytest.mark.parametrize("rc,reason,expected", [
    (2, "state", True), (1, "state", False), (2, "group", False),
    (2, "other", False), (2, "partial", False), (0, "state", False),
])
def test_only_exact_stage_rejection_can_pass(qa, tmp_path, rc, reason, expected, source, target):
    import previous_guest

    _, checks = qa
    # Exercise the real QA classification in a private directory. There is
    # no VM, mounted system, GRUB command, privileged service or reboot.
    start = "if /usr/local/sbin/ming-ota-ab-stage"
    code = previous_guest.STAGE[previous_guest.STAGE.index(start):]
    code = code.replace(start, "if fake_stage").replace(">/dev/ttyS0", "")
    code = code.replace("$(cat /etc/ming-version)", source).replace("@NEW_VERSION@", target)
    code = code.replace("/home/.ming-ota/ab-transaction.json", "./transaction")
    (tmp_path / "expect-refusal").touch()
    messages = {
        "state": "应用数据格式或读写版本不兼容，已停止升级并保留原有资料。",
        "partial": "应用数据格式或读写版本不兼容，已停止升级并保留原有资料。",
        "group": "无法安全保留原有用户组或文件访问权限，已停止升级。",
        "other": "a generic error",
    }
    output = messages[reason] + "\n"
    if reason != "partial":
        output += "ming-ota-ab-stage: 无法确认账户和个人资料可安全升级及回滚，原系统未更改\n"
    script = 'set -euo pipefail\nMING_OTA_AB_TRUSTED_STAGING_ROOT=.\nfake_stage() { cat ./fixture >&2; return %d; }\n' % rc
    (tmp_path / "fixture").write_text(output)
    result = subprocess.run(["bash", "-c", script + code], cwd=tmp_path,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
    assert (result.returncode == 0) is expected
    expected_event = {"state": "STATE", "partial": "STATE", "group": "GROUP", "other": "OTHER"}[reason]
    events = ["UNEXPECTED_ACCEPTANCE" if rc == 0 else "STAGE_FAILURE_" + expected_event]
    if expected:
        events.append("PREFLIGHT_REFUSED")
    assert checks.stage_events(result.stdout) == events
    assert not any(m.encode() in result.stdout for m in messages.values())


def test_skip_answer_must_remain_bound_to_original_owner(qa):
    _, checks = qa
    token = "a" * 32
    receipt = dict(schema=1, build_id="installed-beta3", profile_inode=99, id=token, uid=1000, gid=1000)

    class Enrollment:
        answer = ("S " + token + "\n").encode("ascii")

        def read_file(self, path):
            return self.answer if path.endswith("/answer") else json.dumps(receipt).encode()

        def realpath(self, path):
            return path

        def lstatns(self, path):
            system = path.endswith(".json")
            return dict(st_uid=0 if system else 1000, st_gid=1000, st_ino=99,
                        st_nlink=1, st_mode=0o100644 if system else 0o100600)

    disk = Enrollment()
    old = {"build_id": receipt["build_id"]}
    assert len(checks.first_run_proof(disk, old)) == 32
    for answer in ("P " + token + "\n", "S " + "b"*32 + "\n", ""):
        disk.answer = answer.encode()
        with pytest.raises(AssertionError):
            checks.first_run_proof(disk, old)
    disk.answer = Enrollment.answer
    receipt["uid"] += 1
    with pytest.raises(AssertionError):
        checks.first_run_proof(disk, old)


def test_refusal_readback_checks_every_inactive_block_and_boot_record(qa, profile):
    pytest.importorskip("PIL")
    import previous_transition as transition

    class Standby:
        sentinel = b"standby-notes"
        raw = b"unmounted standby filesystem"
        mount = None
        tx = False

        def __init__(self):
            self.boot = {path: path.encode() for path in
                         ("/grub/grubenv", "/grub/grub.cfg", "/ming-slots/B/vmlinuz", "/ming-slots/B/initrd.img")}

        def mount_ro(self, device, root):
            assert root == "/" and self.mount is None and device in ("B", "boot", "home")
            self.mount = device

        def umount_all(self):
            self.mount = None

        def checksum_device(self, algorithm, device):
            assert self.mount is None and device == "B" and algorithm == "sha256"
            return hashlib.sha256(self.raw).hexdigest()

        def checksum(self, algorithm, path):
            if self.mount == "boot":
                return hashlib.new(algorithm, self.boot[path]).hexdigest()
            assert self.mount == "home"
            return profile.checksum(algorithm, path)

        def exists(self, path):
            assert self.mount == "home" and path == transition.TRANSACTION
            return self.tx

        def is_symlink(self, path):
            return False

        def ls(self, path):
            if self.mount == "B":
                assert path == "/"
                return ["lost+found", transition.SENTINEL[1:]]
            return profile.ls(path)

        def read_file(self, path):
            if self.mount == "B":
                assert path == transition.SENTINEL
                return self.sentinel
            return profile.read_file(path)

        def __getattr__(self, name):
            assert self.mount == "home" and name in ("realpath", "lstatns")
            return getattr(profile, name)

    def snapshot(disk):
        return transition.refusal_state(disk, {name: name for name in ("B", "boot", "home")}, "notes")

    disk = Standby()
    before = snapshot(disk)
    assert snapshot(disk) == before
    disk.raw += b"changed without removing the marker"
    assert snapshot(disk) != before
    for path in disk.boot:
        disk = Standby()
        disk.boot[path] += b"changed"
        assert snapshot(disk) != before
    disk = Standby()
    disk.tx = True
    with pytest.raises(AssertionError):
        snapshot(disk)
    disk = Standby()
    disk.sentinel = b"replaced"
    with pytest.raises(AssertionError):
        snapshot(disk)


def test_rc3_observer_keeps_historical_profile_and_binds_new_media(qa, monkeypatch):
    import previous_guest as previous

    sha = "a" * 40
    def media(version, profile, eligible):
        channel = version.split("-")[1].replace(".", "")
        return dict(version=version, source_commit=sha, build_id=f"2700-{channel}-{sha[:12]}-20261228T090102Z",
                    profile=profile, release_eligible=eligible, architecture="amd64", xiahai_included=False,
                    iso_sha256="b"*64)

    class Guest:
        def __init__(self):
            self.files = {}

        def exists(self, path):
            return path in self.files

        def write(self, path, data):
            self.files[path] = data

        def ln_s(self, source, destination):
            assert not self.exists(destination)
            self.files[destination] = source

    rc2 = media("27.0.0-rc.2", "vm-test", False)
    rc3 = media("27.0.0-rc.3", "beta-candidate", True)
    old = Guest()
    previous.install(old, rc2, "A")
    historical = old.files[previous.ROOT + "/observe"].decode()
    assert '.profile=="vm-test" and .release_eligible==false' in historical
    assert "2700-rc2-" in historical and sha in historical
    newer = Guest()
    previous.install(newer, rc3, "B")
    current = newer.files[previous.ROOT + "/observe"].decode()
    assert '.profile=="beta-candidate" and .release_eligible==true and .xiahai_included==false' in current
    assert '.profile=="vm-test"' not in current and "2700-rc3-" in current and sha in current
    subprocess.run(["bash", "-n"], input=current, universal_newlines=True, check=True, timeout=5)
    # The independently authenticated RC2→RC3 suite specializes OBSERVE first.
    monkeypatch.setattr(previous, "OBSERVE", previous.OBSERVE.replace(
        '.profile=="vm-test" and .release_eligible==false', '.profile=="beta-candidate" and .release_eligible==true'))
    already_specialized = Guest()
    previous.install(already_specialized, rc3, "B")
    assert already_specialized.files[previous.ROOT + "/observe"].decode() == current
    for invalid, slot in ((rc3, "A"), (dict(rc3, release_eligible=False), "B"),
                          (dict(rc3, source_commit="c"*40), "B"),
                          (dict(rc2, profile="beta-candidate"), "A")):
        rejected = Guest()
        with pytest.raises(AssertionError):
            previous.install(rejected, invalid, slot)
        assert rejected.files == {}
