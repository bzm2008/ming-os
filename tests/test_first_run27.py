"""Only use synthetic private directories, never the invoking user's profile."""
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def rig(tmp_path):
    spec = importlib.util.spec_from_file_location("first_run", REPO/"assets/ming-first-run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Exercise the real descriptor checks in a user-owned fake filesystem.
    module.SYSTEM_UID = os.geteuid()
    module.USER_MIN = min(os.geteuid(), 1000)
    root = tmp_path.resolve()
    (root/"etc/ming-update").mkdir(parents=True)
    (root/"etc/ming-os-build.json").write_text('{"build_id":"install-a"}')
    (root/"home/lost+found").mkdir(parents=True)
    owner = SimpleNamespace(pw_name="test", pw_dir="/home/test",
                            pw_uid=os.geteuid(), pw_gid=os.getegid())
    return module, root, owner


def enroll(m, root, owner):
    assert m.inspect_empty_home(root)
    (root/"home/test").mkdir()
    assert m.provision(root, owner)


@pytest.mark.parametrize("choice,expected", [("skip", "S"), ("finish", "D")])
def test_first_install_and_session_restart(rig, choice, expected):
    m, root, owner = rig
    enroll(*rig)
    assert m.status(root, owner, "pending") and m.status(root, owner, "pending")
    assert m.status(root, owner, choice)
    assert not m.status(root, owner, "pending")
    assert m.status(root, owner, "finish")
    assert (root/"home/.ming-first-run/answer").read_text().startswith(expected+" ")
    # Reusing either the original installation or just its home cannot enroll it again.
    assert not m.inspect_empty_home(root)
    assert not m.status(root, owner, "pending")


@pytest.mark.parametrize("name", ["old", ".ming-ota", ".hidden"])
def test_preserved_volume_never_issues_a_ticket(rig, name):
    m, root, owner = rig
    (root/"home"/name).write_bytes(b"retained")
    assert not m.inspect_empty_home(root)
    assert not m.provision(root, owner)
    assert (root/"home"/name).read_bytes() == b"retained"
    assert not (root/"home/.ming-first-run").exists()


def test_new_root_or_reused_uid_cannot_claim_installation(rig):
    m, root, owner = rig
    enroll(*rig)
    marker = root/"etc/ming-update/empty-home.json"
    payload = marker.read_bytes()
    marker.unlink()
    with pytest.raises(FileNotFoundError):
        m.status(root, owner, "pending")
    marker.write_bytes(payload)
    (root/"etc/ming-os-build.json").write_text('{"build_id":"upgrade-b"}')
    with pytest.raises(ValueError):
        m.status(root, owner, "pending")
    (root/"etc/ming-os-build.json").write_text('{"build_id":"install-a"}')
    (root/"home/test").rename(root/"home/previous")
    (root/"home/test").mkdir()
    with pytest.raises(ValueError):
        m.status(root, owner, "pending")


def test_symlink_and_broken_receipt_are_not_followed_or_recreated(rig):
    m, root, owner = rig
    enroll(*rig)
    answer = root/"home/.ming-first-run/answer"
    saved = answer.read_bytes()
    answer.write_bytes(b"P wrong\n")
    with pytest.raises(ValueError):
        m.status(root, owner, "pending")
    answer.write_bytes(saved)
    answer.chmod(0o644)
    with pytest.raises(ValueError):
        m.status(root, owner, "finish")
    kept = root/"home/test/real"
    answer.rename(kept)
    answer.symlink_to(kept)
    with pytest.raises(OSError):
        m.status(root, owner, "skip")
    assert kept.read_bytes() == saved


def test_installation_order_and_separate_account_marker():
    config = (REPO/"tools/iso27/calamares-config").read_text().split("- exec:")[1]
    assert config.index("  - fstab") < config.index("shellprocess@ming-first") < config.index("  - users")
    target = (REPO/"tools/iso27/target").read_text()
    assert target.index("oobe-account-done") < target.index("ming-first-run provision")
    assert "oobe-account-done" not in (REPO/"assets/ming-first-run.py").read_text()
