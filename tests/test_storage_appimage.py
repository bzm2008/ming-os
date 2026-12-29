"""Only synthetic Type-2 structures. No execution, mounts or real home."""
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest
import test_firefox_app_chain as contracts

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "assets"))
import ming_appimage_storage as backend
sys.path.pop(0)
routes = backend.routes
ID = "626b7786-5e87-4c2f-847d-768650b14f22"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "home"
    home.mkdir(mode=0o700)
    root = tmp_path.resolve() / "disk"
    root.mkdir(mode=0o700)
    uid = root.stat()
    disk = routes.storage.Root(root, uid.st_dev, uid.st_ino, 4096*routes.MIB, 2048*routes.MIB, True, True)
    devices = [routes.Target(ID, disk, 19, None)]
    monkeypatch.setattr(routes, "targets", lambda _: devices)
    monkeypatch.setattr(backend, "executable", lambda fd: True)
    routes.configure(home, "prefer", devices[0])
    module = contracts.load_module("appimage_on_disk", contracts.APPIMAGE_PATH)
    manager = module.AppImageInstaller(home=home, uid_getter=lambda: 1000, architecture="amd64")
    store = backend.Managed(manager, module.AppImageError)
    monkeypatch.setattr(manager, "_storage", lambda: store)
    sources = []
    for index in range(3):
        path = tmp_path.resolve() / ("sample%d.AppImage" % index)
        contracts.AppImageInstallerContracts.structural_type2(module, path)
        with path.open("r+b") as stream:
            stream.seek(-1, os.SEEK_END)
            stream.write(bytes([index]))
        sources.append(path)
    return manager, devices, sources


def install(manager, source, app_id=None):
    preview = manager.inspect(source, app_id)
    assert preview["ok"], preview
    return manager.install(source, preview["sha256"], app_id, preview["placement"])


def test_placement_confirmation_update_rollback_and_removal(lab):
    manager, devices, sources = lab
    preview = manager.inspect(sources[0])
    assert preview["storage_kind"] == "internal" and not preview["publisher_verified"]
    assert not Path(preview["install_directory"]).exists()
    assert manager.install(sources[0], preview["sha256"])["state"] == "confirmation_required"
    initial = install(manager, sources[0])
    assert initial["ok"], initial
    app = initial["app_id"]
    first = Path(initial["installed_file"])
    assert first.is_relative_to(devices[0].root.path) and first.stat().st_mode & 0o777 == 0o500
    assert first.read_bytes() == sources[0].read_bytes()
    assert not list(manager.managed_dir.rglob("*.AppImage"))
    private = first.parent / "preferences"
    private.write_bytes(b"keep")
    assert install(manager, sources[0])["state"] == "already_installed"
    second = install(manager, sources[1], app)
    assert second["ok"] and second["previous_sha256"] == initial["sha256"]
    assert manager.rollback(app, "0"*64)["state"] == "confirmation_required"
    assert manager.rollback(app, initial["sha256"])["installed_file"] == str(first)
    assert manager.rollback(app, second["sha256"])["installed_file"] == second["installed_file"]
    third = install(manager, sources[2], app)
    assert third["ok"] and not first.exists()
    assert manager.list_installed()["apps"][0]["sha256"] == third["sha256"]
    routes.configure(manager.home, "disable")
    assert manager.remove(app)["ok"]
    assert private.read_bytes() == b"keep" and not list(first.parent.glob("*.AppImage"))
    assert not Path(initial["desktop_file"]).exists()
    assert all(source.exists() for source in sources)


@pytest.mark.parametrize("case", ["missing", "generation", "low", "noexec", "changed_marker", "disabled"])
def test_plan_does_not_cross_device_or_fallback(lab, monkeypatch, case):
    manager, devices, sources = lab
    item = manager.inspect(sources[0])
    disk = devices[0]
    if case == "missing":
        devices.clear()
    elif case == "generation":
        devices[0] = replace(disk, generation=27)
    elif case == "low":
        devices[0] = replace(disk, root=replace(disk.root, available=127*routes.MIB))
    elif case == "noexec":
        monkeypatch.setattr(backend, "executable", lambda _: False)
    elif case == "changed_marker":
        (disk.root.path / routes.MARKER).unlink()
    else:
        routes.configure(manager.home, "disable")
    assert not manager.install(sources[0], item["sha256"], placement=item["placement"])["ok"]
    assert not list(manager.home.rglob("*.AppImage")) and not list(disk.root.path.rglob("*.AppImage"))


def test_reconnect_and_descriptor_execution(lab, monkeypatch):
    manager, devices, sources = lab
    initial = install(manager, sources[0])
    app = initial["app_id"]
    target = Path(initial["installed_file"])
    original = devices.pop()
    record = manager._app_dir(app) / "metadata.json"
    raw = record.read_bytes()
    assert b"mount_id" not in raw and b"generation" not in raw
    calls = []

    def stop(fd, argv, env):
        calls.append((os.fstat(fd).st_ino, argv))
        raise OSError("simulated stop")

    monkeypatch.setattr(os, "execve", stop)
    monkeypatch.setattr(os, "supports_fd", set(os.supports_fd) | {stop})
    monkeypatch.setattr(manager, "fuse_ready", lambda: True)
    with patch("platform.system", return_value="Linux"):
        assert not manager.run(app)["ok"]
        assert not manager.remove(app)["ok"]
        assert not manager.inspect(sources[1], app)["ok"]
        assert calls == [] and record.read_bytes() == raw
        new = original.root.path.with_name("new")
        original.root.path.rename(new)
        original.root.path.mkdir()
        devices.append(replace(original, generation=123, root=replace(original.root, path=new)))
        target = new / target.relative_to(original.root.path)
        assert not manager.run(app, ["a b"])["ok"]
        assert calls == [(target.stat().st_ino, [str(target), "a b"])]
        target.chmod(0o700)
        target.write_bytes(sources[1].read_bytes())
        target.chmod(0o500)
        assert manager.run(app)["state"] == "integrity_failed"
        assert len(calls) == 1 and not manager.remove(app)["ok"]


def test_interrupted_update_and_resume_removal(lab):
    manager, devices, sources = lab
    initial = install(manager, sources[0])
    app = initial["app_id"]
    with patch.object(manager, "_atomic_write", side_effect=OSError("full")):
        assert not install(manager, sources[1], app)["ok"]
    assert manager.list_installed()["apps"][0]["sha256"] == initial["sha256"]
    assert install(manager, sources[1], app)["ok"]
    with patch.object(manager._storage(), "_clean", side_effect=OSError("offline")):
        assert not manager.remove(app)["ok"]
    assert manager.list_installed()["apps"][0]["state"] == "removal_pending"
    assert manager.remove(app)["ok"] and not manager.list_installed()["apps"]


@pytest.mark.parametrize("attack", ["folder", "program", "record"])
def test_no_untrusted_alias_or_record(lab, attack):
    manager, devices, sources = lab
    initial = install(manager, sources[0])
    app = initial["app_id"]
    target = Path(initial["installed_file"])
    if attack == "record":
        path = manager._app_dir(app) / "metadata.json"
        data = json.loads(path.read_text())
        data["volume"]["uuid"] = "../"
        path.write_text(json.dumps(data))
    else:
        old = target.parent if attack == "folder" else target
        alternate = old.with_name("different")
        old.rename(alternate)
        old.symlink_to(alternate)
    assert not manager.list_installed()["apps"][0]["ok"]
    assert not manager.remove(app)["ok"]
    assert target.read_bytes() == sources[0].read_bytes()
