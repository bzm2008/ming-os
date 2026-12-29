"""Storage placement on synthetic per-test private directories only."""
import dataclasses
import hashlib
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets"))
import ming_storage_routes as r
sys.path.pop(0)

ID = "626b7786-5e87-4c2f-847d-768650b14f22"
ID2 = "47f1c12a-7971-4606-8af1-c5cac0671770"


def target(path, uid=ID, fast=True, available=2048, healthy=None):
    path.mkdir(mode=0o700)
    info = path.stat()
    return r.Target(uid, r.storage.Root(path, info.st_dev, info.st_ino, 8192*r.MIB, available*r.MIB,
                                       fast, True), 11, healthy)


@pytest.fixture
def pool(tmp_path, monkeypatch):
    folder = tmp_path.resolve()
    home = folder / "home"
    home.mkdir(mode=0o700)
    choices = [target(folder/"SSD"), target(folder/"HDD", ID2, False, 5120)]
    monkeypatch.setattr(r, "targets", lambda _: choices)
    monkeypatch.setattr(r.storage, "mounts", lambda: {})
    return home, choices


def test_defaults_approval_ranking_pin_revoke(pool):
    home, choices = pool
    fast, large = choices
    assert r.route(home, "cache") is None and not (home/".config").exists()
    for t in choices:
        r.configure(home, "approve", t)
    assert r.route(home, "cache") == fast
    assert r.route(home, "videos") == large
    assert r.route(home, "downloads", 1000*r.MIB) == large
    assert r.route(home, "videos", 6000*r.MIB) is None
    r.configure(home, "prefer", fast)
    assert r.route(home, "videos") == fast
    choices.remove(fast)
    assert r.route(home, "cache") is None
    assert r.policy(home)["preferred"] == ID
    r.configure(home, "revoke", ID)
    assert r.route(home, "videos") == large
    choices[0] = dataclasses.replace(large, healthy=False)
    assert r.route(home, "downloads") is None
    r.configure(home, "disable")
    assert not r.policy(home)["enabled"]


def test_never_trust_different_inode_or_symlink(pool):
    home, choices = pool
    fast = choices[0]
    r.configure(home, "approve", fast)
    choices[0] = dataclasses.replace(fast, root=dataclasses.replace(fast.root, inode=5))
    assert r.route(home, "downloads") is None
    choices[0] = fast
    folder = fast.root.path / r.FOLDERS["downloads"]
    folder.symlink_to(home)
    with pytest.raises(OSError):
        with r.lease(home, "downloads"):
            pytest.fail()
    assert folder.is_symlink()


def test_migrate_readback_exclusive_and_no_source_damage(pool):
    home, choices = pool
    fast = choices[0]
    r.configure(home, "prefer", fast)
    source = home / "文件.zip"
    source.write_bytes(os.urandom(r.MIB + 17))
    events = []
    saved = r.migrate(home, source, "downloads", fast, lambda done, total: events.append((done, total)))
    assert events[-1][0] == events[-1][1] and saved.read_bytes() == source.read_bytes()
    assert saved.parent == fast.root.path / r.FOLDERS["downloads"]
    record = r.policy(home)["transfer"]
    assert not record["pending"] and record["digest"] == hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        r.migrate(home, source, "downloads", fast, lambda *_: None)
    r.configure(home, "clear")
    assert saved.read_bytes() == source.read_bytes() and not r.policy(home)["transfer"]


@pytest.mark.parametrize("case", ["offline", "replug", "full", "source", "swap", "tamper", "pause"])
def test_interrupted_or_replaced(pool, case):
    home, choices = pool
    fast = choices[0]
    r.configure(home, "approve", fast)
    source = home / "草稿.pdf"
    source.write_bytes(b"x" * (r.MIB + 10))
    folder = fast.root.path / r.FOLDERS["downloads"]

    def interrupt(done, total):
        if done != r.MIB:
            return
        if case == "offline":
            choices.clear()
        elif case == "replug":
            choices[0] = dataclasses.replace(fast, generation=12)
        elif case == "source":
            source.write_bytes(b"y")
        elif case == "swap":
            folder.rename(folder.with_name("旧"))
            folder.symlink_to(home)
        elif case == "full":
            raise OSError(28, "ENOSPC")
        elif case == "pause":
            raise InterruptedError()
        elif case == "tamper":
            source.rename(home / "新")
            source.symlink_to(home / "新")

    with pytest.raises((OSError, ValueError)):
        r.migrate(home, source, "downloads", fast, interrupt)
    assert r.policy(home)["transfer"]["pending"] and source.exists()
    assert not list(folder.glob(".ming-copy-*"))
    if not folder.is_symlink():
        assert not (folder/source.name).exists()
    with pytest.raises(ValueError, match="上次"):
        r.migrate(home, source, "downloads", fast, lambda *_: None)


def test_hidden_and_linked_files_are_not_migrated(pool):
    home, choices = pool
    r.configure(home, "approve", choices[0])
    hidden = home / ".key"
    hidden.write_text("fixture")
    link = home / "public"
    link.symlink_to(hidden)
    for path in (hidden, link, Path("/etc/os-release")):
        with pytest.raises((OSError, ValueError)):
            r.migrate(home, path, "downloads", choices[0], lambda *_: None)
    assert not r.policy(home)["transfer"]


def test_lease_stops_when_enabled_but_unavailable(pool):
    home, choices = pool
    with r.lease(home, "videos") as folder:
        assert folder is None
    r.configure(home, "prefer", choices[0])
    with pytest.raises(ValueError, match="授权盘离线"):
        with r.lease(home, "videos", choices[0].root.available):
            pytest.fail("full disk")
    choices.pop(0)
    with pytest.raises(ValueError, match="授权盘离线"):
        with r.lease(home, "pictures"):
            pytest.fail("offline")


def test_mount_and_watermark_rechecked(pool, monkeypatch):
    home, choices = pool
    r.configure(home, "approve", choices[0])
    with r.lease(home, "photos") as folder:
        with pytest.raises(ValueError, match="空间不足"):
            folder.space(1 << 62)
        choices[0] = dataclasses.replace(choices[0], mount_id=97)
        with pytest.raises(ValueError, match="离线"):
            folder.verify(home)


def test_same_device_mount_and_new_pin_rejected(pool, monkeypatch):
    home, choices = pool
    r.configure(home, "prefer", choices[0])
    with r.lease(home, "downloads") as folder:
        r.configure(home, "prefer", choices[1])
        with pytest.raises(ValueError):
            folder.verify(home)
    with r._directory(home) as directory:
        monkeypatch.setattr(r, "_mount_id", lambda fd: fd)
        with pytest.raises(ValueError, match="私有"):
            r._child(directory, "test", True, True)


def test_photo_route_manual_override_and_offline(pool, monkeypatch):
    from unittest.mock import Mock
    home, choices = pool
    source = Path(__file__).resolve().parents[1] / "apps/ming-tools/media.py"
    spec = r.importlib.util.spec_from_file_location("storage_photo", source)
    media = r.importlib.util.module_from_spec(spec)
    spec.loader.exec_module(media)
    r.configure(home, "prefer", choices[0])
    monkeypatch.setattr(Path, "home", lambda: home)
    image = Mock()
    image.save.side_effect = lambda file, format: file.write(b"synthetic published PNG")
    monkeypatch.setattr(media, "render", Mock(return_value=image))
    folder = choices[0].root.path / r.FOLDERS["photos"]
    proposal = (folder, choices[0])
    saved = media.export("photo", None, folder/"image.png", proposal=proposal)
    assert saved.read_bytes() == b"synthetic published PNG"
    with pytest.raises(FileExistsError):
        media.export("photo", None, folder/"image.png", proposal=proposal)
    choices.clear()
    with pytest.raises(ValueError, match="授权盘离线"):
        media.export("photo", None, folder/"second.png", proposal=proposal)
    assert not (folder/"second.png").exists()
    assert media.export("photo", None, home/"manual.png", proposal=proposal).read_bytes() == saved.read_bytes()


def test_segment_budget_and_explicit_fd(pool, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    home, choices = pool
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "apps/ming-recorder"))
    from lib import timeline
    monkeypatch.setattr(Path, "home", lambda: home)
    r.configure(home, "prefer", choices[0])
    run = Mock()
    monkeypatch.setattr(timeline, "run_media", run)
    clip = SimpleNamespace(start=0, duration=12)
    with r.lease(home, "scratch") as scratch:
        timeline.encode_segment("in", clip, "out", ["-c:v", "mpeg4"], False, scratch)
        argv = run.call_args.args[0]
        assert int(argv[argv.index("-fs") + 1]) > 0
        assert run.call_args.kwargs["pass_fds"] == (scratch.directory,)
        r.configure(home, "disable")
        with pytest.raises(ValueError, match="授权"):
            timeline.encode_segment("in", clip, "out", ["-c:v", "mpeg4"], False, scratch)
        assert run.call_count == 1


def test_transfer_rechecks_before_publication(pool, monkeypatch):
    import io
    home, choices = pool
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "apps/ming-share"))
    import ming_share
    session = ming_share.Session()
    session.approve(session.pair("127.0.0.1", session.invite)["code"])
    key = session.offer("readme.txt", 1)
    r.configure(home, "approve", choices[0])
    with r.lease(home, "downloads", 1) as folder:
        path = folder.path / "readme.txt"
        session.accept(key, path, directory=folder.directory, verify_location=folder.validate_transfer)

    def read(size):
        r.configure(home, "disable")
        return io.BytesIO(b"a").read(size)
    with pytest.raises(ming_share.ShareError, match="授权位置"):
        session.upload(key, 1, read)
    assert not path.exists() and not list(path.parent.iterdir())


def test_private_subfolder_rejects_replaced_alias(pool):
    home, choices = pool
    r.configure(home, "approve", choices[0])
    with r.lease(home, "cache") as folder:
        with folder.child(home, "app") as child:
            assert os.fstat(child.directory).st_ino == child.path.stat().st_ino
            child.path.rename(folder.path / "moved")
            child.path.symlink_to(home)
            with pytest.raises(OSError):
                child.verify(home)
        with pytest.raises(OSError):
            with folder.child(home, "app"):
                pytest.fail("followed symbolic link")


@pytest.mark.parametrize("fault", ["absent", "tamper", "alias", "shared", "mode"])
def test_marker_detects_reused_directory_and_never_repairs_without_consent(pool, fault):
    home, choices = pool
    target = choices[0]
    marker = target.root.path / r.MARKER
    assert not marker.exists()
    r.configure(home, "prefer", target)
    original = marker.read_bytes()
    assert len(original) == 64 and marker.stat().st_mode & 0o077 == 0
    assert r.authorized(r.policy(home), target)
    if fault == "absent":
        marker.unlink()
    if fault == "tamper":
        marker.write_bytes(b"0"*64)
    if fault == "alias":
        marker.rename(home / "duplicate")
        marker.symlink_to(home / "duplicate")
    if fault == "shared":
        os.link(marker, home / "duplicate")
    if fault == "mode":
        marker.chmod(0o644)
    assert r.route(home, "cache") is None
    with pytest.raises(ValueError, match="身份"):
        r.configure(home, "prefer", target)
    with pytest.raises(ValueError, match="授权盘"):
        with r.lease(home, "cache"):
            pytest.fail()
    assert not (target.root.path / r.FOLDERS["cache"]).exists()
    if fault == "absent":
        assert not marker.exists()
        r.configure(home, "approve", target)
        assert marker.read_bytes() != original and r.route(home, "cache") == target
    if fault == "alias":
        with pytest.raises(OSError):
            r.configure(home, "approve", target)
        assert (home / "duplicate").read_bytes() == original


def test_inode_only_policy_readable_but_cannot_regrant_until_user_approves(pool):
    import json
    home, choices = pool
    target = choices[0]
    config = home/".config/ming-os"/r.POLICY
    config.parent.mkdir(parents=True)
    legacy = dict(version=1, enabled=True, approved={ID: target.root.inode}, preferred=ID, transfer=None)
    config.write_text(json.dumps(legacy))
    config.chmod(0o600)
    assert r.policy(home)["preferred"] == ID
    assert r.route(home, "photos") is None
    assert json.loads(config.read_text()) == legacy
    assert not (target.root.path/r.MARKER).exists()
    r.configure(home, "approve", target)
    assert r.route(home, "photos") == target
    r.storage._write_preferences(home, {ID: target.root.path.name})
    r.leave(home, ID, target.root.path.name)
    assert not r.policy(home)["approved"] and not r.policy(home)["bindings"]
    assert (target.root.path/r.MARKER).exists()
    assert r.route(home, "photos") is None
