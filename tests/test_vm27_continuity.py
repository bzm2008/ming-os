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


@pytest.mark.parametrize("version,channel", [("27.0.0-beta.3", "beta3"), ("27.0.0-rc.1", "rc1")])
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
    (folder / "build.json").write_text(json.dumps(receipt))
    assert transition.media(folder, pin, version)[0] == iso
    receipt["build_id"] = receipt["build_id"].replace(channel, "beta2")
    (folder / "build.json").write_text(json.dumps(receipt))
    with pytest.raises(AssertionError):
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
