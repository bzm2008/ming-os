"""Synthetic roots and mocked channels only. Never execute system account or disk commands."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from unittest.mock import Mock
import pytest

REPO = Path(__file__).resolve().parents[1]
ISO = REPO/"tools/iso27"
SOURCE = ISO/"owner"
STATUS = dict(ready=True, active_slot="A", inactive_slot="B")


def module(name):
    spec = importlib.util.spec_from_file_location("owner_"+name, SOURCE/(name+".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def put(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    path.chmod(mode)


@pytest.fixture
def owner(tmp_path, monkeypatch):
    item = module("owner")
    root = tmp_path.resolve()
    item.ROOT = root
    item.SYSTEM_UID = os.getuid()
    item.RUNTIME = root/"run/ming-owner"
    item.RUNTIME.mkdir(parents=True, mode=0o700)
    item.command = Mock(side_effect=AssertionError("system command in fixture"))
    item.sync = Mock()
    put(root/"etc/passwd", "root:x:0:0:root:/root:/bin/bash\n"
        "ming-setup:x:983:983::/nonexistent:/usr/sbin/nologin\n"
        "ming:x:1000:1000:设备拥有者:/home/ming:/bin/bash\n")
    put(root/"etc/group","ming-setup:x:983:\nming:x:1000:\n" +
        "".join(f"{g}:x:{100+i}:ming\n" for i,g in enumerate(item.GROUPS)))
    put(root/"etc/shadow", "root:!:42:0:99999:7:::\nming-setup:!:42:0:99999:7:::\nming:!:42:0:99999:7:::\n", 0o640)
    return item


@pytest.fixture
def ready(owner):
    root = owner.ROOT
    # Validate the actual fixed account fields before mapping ownership to
    # the unprivileged test runner's synthetic directory.
    actual = owner.identity
    assert actual(root)[0][2] == "1000"

    def identity(base):
        user, setup, shadow = actual(base)
        user[2:4] = [str(os.getuid()), str(os.getgid())]
        return user, setup, shadow
    owner.identity = identity
    build = dict(version="27.0.2", profile="release-candidate", architecture="amd64",
                 build_id="2702-release-"+"a"*12+"-20261231T000000Z", source_commit="a"*40, release_eligible=True)
    put(root/"etc/ming-os-build.json", build)
    put(root/"etc/ming-version", "27.0.2\n")
    put(root/"etc/hostname", "ming-0123abef\n")
    put(root/"etc/hosts", owner.hosts("ming-0123abef"))
    put(root/"etc/ming-ota-slot", "A\n")
    put(root/owner.STATE/"ota-ready", "ming-ab-v1\n")
    put(root/owner.STATE/"slots.json", {"fixture": True}, 0o600)
    put(root/owner.STATE/"install-mode.json", dict(schema="ming-install-mode/v1", mode="blank_ab", major_ota="ab_slot"))
    home = root/"home/ming"
    home.mkdir(mode=0o700, parents=True)
    put(home/".config/ming-os/oobe-account-done", "configured\n", 0o600)
    put(home/".profile", "fixture\n")
    shared = dict(build_id=build["build_id"], id="e"*32, home_inode=home.parent.stat().st_ino)
    put(root/owner.STATE/"empty-home.json", dict(shared, device=1))
    put(root/"home/.ming-first-run/installation.json", dict(shared, schema=1, uid=os.getuid(),
        gid=os.getgid(), profile_inode=home.stat().st_ino))
    put(root/"home/.ming-first-run/answer", "P "+"e"*32+"\n", 0o600)
    (root/"etc/systemd/system").mkdir(parents=True)
    owner.arm()
    assert owner.eligible(root, STATUS)["hostname"] == "ming-0123abef"
    return owner


@pytest.mark.parametrize("bad", [
    ("passwd", "other:x:1001:1001::/home/other:/bin/bash\n"),
    ("passwd", "admin:x:0:0::/root:/bin/bash\n"),
    ("group", "autologin:x:300:ming\n"), ("group", "nopasswdlogin:x:300:ming\n"),
    ("group", "extra:x:300:ming-setup\n")])
def test_exact_identity_only(owner, bad):
    path = owner.ROOT/"etc"/bad[0]
    put(path, path.read_text()+bad[1])
    with pytest.raises(ValueError):
        owner.identity(owner.ROOT)
    owner.command.assert_not_called()


@pytest.mark.parametrize("path,value,mode", [
    ("etc/ming-ota-slot", "B\n", 0o644),
    ("etc/ming-version", "27.0.0\n", 0o644),
    ("etc/hostname", "another-host\n", 0o644),
    ("etc/hosts", "127.0.1.1 other\n", 0o644),
    ("etc/ming-update/account-migration.json", "{}", 0o600),
    ("etc/ming-update/owner-claimed.json", "{}", 0o600),
    ("etc/ming-update/slots.json", '{"stale":true}', 0o600),
    ("etc/ming-update/install-mode.json", dict(schema="ming-install-mode/v1", mode="dual_boot_preserve", major_ota="disabled_dual_boot"), 0o644),
    ("home/.ming-ota/ab-transaction.json", "{}", 0o600),
    ("home/.ming-first-run/answer", "D "+"e"*32+"\n", 0o600),
    ("home/ming/Documents/notes.txt", "preserve", 0o600),
    ("home/ming/.profile", "changed", 0o644),
    ("home/ming/.profile", "fixture\n", 0o600),
    ("home/other/notes.txt", "preserve", 0o600)])
def test_modified_or_upgraded_state_refused(ready, path, value, mode):
    put(ready.ROOT/path, value, mode)
    with pytest.raises(ValueError):
        ready.eligible(ready.ROOT, STATUS)
    ready.command.assert_not_called()


def test_root_identity_rechecked(ready):
    for invalid in [dict(ready=False), dict(active_slot="B"),dict(inactive_slot="A")]:
        with pytest.raises(ValueError):
            ready.eligible(ready.ROOT, dict(STATUS, **invalid))
    proof = ready.ROOT/ready.PENDING
    proof.chmod(0o644)
    with pytest.raises(ValueError):
        ready.eligible(ready.ROOT, STATUS)
    proof.chmod(0o600)
    link = ready.ROOT/"home/ming/doc"
    link.symlink_to(proof)
    with pytest.raises(ValueError):
        ready.eligible(ready.ROOT, STATUS)


@pytest.mark.parametrize("token", ["", "*", "!!", "!$y$"+"x"*72, "unknown"])
def test_unrecognized_or_locked_previous_password_refused(ready, token):
    path = ready.ROOT/"etc/shadow"
    put(path, path.read_text().replace("ming:!:", "ming:"+token+":"), 0o640)
    with pytest.raises(ValueError):
        ready.eligible(ready.ROOT, STATUS)


def test_secret_rejected_before_any_command(owner):
    view = module("view")
    for value in ("", "short", " "*10, "x"*128, "unsafe\nuser", "unsafe\0user", "unsafe\ruser"):
        assert view.validate(value, value)
        with pytest.raises(ValueError):
            owner.secret((value+"\n"+value+"\n").encode())
    assert view.validate("aaaaaaaa", "bbbbbbbb")
    with pytest.raises(ValueError):
        owner.secret(b"aaaaaaaa\nbbbbbbbb\n")
    for value in ("ab123456", "a7"*10, "合成口令验证练习8"):
        assert not view.validate(value, value)
        assert owner.secret((value+"\n"+value+"\n").encode()) == value.encode()
    owner.command.assert_not_called()


@pytest.mark.parametrize("interrupted", ["before", "after", "none"])
def test_one_way_password_commit_and_crash_recovery(ready, interrupted):
    pending, claimed = ready.ROOT/ready.PENDING, ready.ROOT/ready.CLAIMED
    assert pending.is_file() and not claimed.exists()
    ready.local_state = lambda: ready.eligible(ready.ROOT, STATUS)
    ready.ui_reply = Mock(return_value=b"fixture-only-123")
    writes = []
    def simulate(argv, data):
        assert argv == ["/usr/sbin/chpasswd"] and data == b"ming:fixture-only-123\n"
        writes.append(argv)
        target = ready.ROOT/"etc/shadow"
        put(target, target.read_text().replace("ming:!:", "ming:$y$"+"x"*72+":"), 0o640)
        if interrupted == "after":
            raise InterruptedError()
    ready.command = simulate
    if interrupted == "before":
        ready.ui_reply.side_effect = InterruptedError()
        with pytest.raises(InterruptedError):
            ready.claim()
        assert pending.exists() and not writes
        ready.ui_reply.side_effect = None
    if interrupted == "after":
        with pytest.raises(InterruptedError):
            ready.claim()
        assert pending.exists() and len(writes)==1
    ready.claim()
    assert len(writes)==1 and not pending.exists() and claimed.exists()
    assert stat.S_IMODE(claimed.stat().st_mode) == 0o600
    assert all(value not in claimed.read_text() for value in ("fixture-only", "$y$", "password"))
    with pytest.raises(ValueError):
        ready.claim()
    assert len(writes)==1


def test_no_reentry_or_check_then_swap(ready):
    ready.local_state = lambda: ready.eligible(ready.ROOT, STATUS)
    def present(state):
        with pytest.raises(BlockingIOError):
            ready.claim()
        put(ready.ROOT/"home/ming/notes", "not empty")
        return b"fixture-test"
    ready.ui_reply = present
    with pytest.raises(ValueError):
        ready.claim()
    ready.command.assert_not_called()


def test_only_guided_uses_owner_and_service_cannot_autologin():
    recipe = (ISO/"calamares-config").read_text()
    manual = recipe.split("cat >settings.conf <<'EOF'\n")[1].split("\nEOF\n")[0]
    pure = re.search(r"awk '(.*?)' settings.conf > /usr/lib/ming-os/calamares-guided.conf", recipe, re.S)[1]
    guided = subprocess.check_output(["awk", pure], input=manual.encode()).decode()
    assert manual.count("  - users\n")==2 and "  - users\n" not in guided
    assert guided.index("  - partition") < guided.index("  - summary") < guided.index("ming-login-preflight@ming-login")
    assert guided.index("shellprocess@ming-first") < guided.index("shellprocess@ming-owner") < guided.index("  - displaymanager")
    assert guided.count("shellprocess@ming-owner")==1
    service = (SOURCE/"ming-owner-setup.service").read_text()
    for text in ("Before=display-manager.service lightdm.service", "PrivateNetwork=yes", "PrivateTmp=yes",
                 "NoNewPrivileges=yes", "LimitCORE=0", "ConditionKernelCommandLine=!boot=live",
                 "ConditionPathExists=!/home/.ming-ota/ab-transaction.json"):
        assert text in service
    for file in ("owner.py","view.py"):
        ast.parse((SOURCE/file).read_text(), feature_version=(3,6))
    for path in (ISO/"ming-live-install", ISO/"target", ISO/"configure", ISO/"calamares-config",
                 ISO/"package-check", SOURCE/"install"):
        subprocess.run(["bash","-n",str(path)],check=True)


def test_hostname_and_hosts_have_same_public_name_and_safe_mode(owner):
    path = owner.ROOT/"etc/hosts"
    name = owner.ROOT/"etc/hostname"
    put(path, "127.0.0.1 localhost\n", 0o600)
    put(name, "initial\n", 0o600)
    owner.write_hostname(owner.ROOT)
    hostname = owner.hostname_from(owner.ROOT)
    assert re.fullmatch(r"ming-[a-f0-9]{8}", hostname)
    assert path.read_text().splitlines()[1] == "127.0.1.1 "+hostname
    assert name.read_text() == hostname+"\n"
    assert stat.S_IMODE(name.stat().st_mode) == stat.S_IMODE(path.stat().st_mode) == 0o644
    path.rename(owner.ROOT/"prior")
    path.symlink_to(owner.ROOT/"prior")
    with pytest.raises(ValueError):
        owner.write_hostname(owner.ROOT)
    assert name.read_text() == hostname+"\n"
