"""Synthetic lsblk and D-Bus responses. No device access."""
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets"))
import ming_storage_disks as disks
sys.path.pop(0)


def layout(fs="ntfs", part="0x07"):
    return {"blockdevices": [
        {"type": "disk", "path": "/dev/nvme0n1", "tran": "nvme", "pttype": "gpt", "size": 9000,
         "children": [{"path": "/dev/nvme0n1p1", "type": "part", "mountpoints": ["/"], "size": 1200,
                       "maj:min": "259:1", "fstype": "ext4"},
                      {"path": "/dev/nvme0n1p2", "type": "part", "fstype": "ext4", "size": 1200,
                       "maj:min": "259:2", "uuid": "inactive"}]},
        {"type": "disk", "path": "/dev/sda", "tran": "sata", "pttype": "dos", "size": 2000,
         "children": [{"path": "/dev/sda1", "type": "part", "size": 1500, "fstype": fs, "parttype": part,
                       "uuid": "SECRET", "label": "PRIVATE", "maj:min": "8:1"}]},
        {"type": "disk", "path": "/dev/sdb", "tran": "usb", "size": 2300, "rm": True,
         "fstype": "exfat", "uuid": "unknown", "maj:min": "8:16"},
        {"type": "loop", "path": "/dev/loop0"}]}


@pytest.mark.parametrize("fs,part,state", [
    ("ntfs", "0x07", "available"), ("exfat", "0x07", "available"),
    ("vfat", "0xef", "system"), ("BitLocker", "0x07", "encrypted"),
    ("crypto_LUKS", "", "encrypted"), ("", "0x27", "recovery"),
    ("vfat", "de94bba4-06d1-4d40-a16a-bfd50179d6ac", "recovery"),
    ("ntfs", "e75caf8f-f680-4cee-afa3-b001e56efc2d", "pool"),
    ("xfs", "0x83", "blocked"), ("ext4", "0x83", "available"), ("", "", "unknown"),
])
def test_layout(fs, part, state):
    snap = disks.parse(layout(fs, part), lambda _: 6)
    assert [d["partition_table"] for d in snap.disks] == ["gpt", "mbr", "unknown"]
    assert [v["state"] for v in snap.volumes] == ["system", "system", state, "available"]
    assert snap.disks[-1]["removable"] and snap.volumes[2]["can_mount"] == (state == "available")
    assert all(v["reason"] for v in snap.volumes)
    assert not any(x in json.dumps(snap.public()) for x in ("SECRET", "PRIVATE", "uuid", "identity"))
    with pytest.raises(ValueError, match="变化"):
        disks.verify(snap, snap.volumes[2], disks.parse(layout(fs, part), lambda _: 7))


def test_no_device_generation_no_mount():
    assert not disks.parse(layout(), lambda _: None).volumes[2]["can_mount"]


@pytest.mark.parametrize("configured", [True, False])
def test_dbus_refuses_fstab_and_never_retries_rw(monkeypatch, configured):
    first = disks.parse(layout(), lambda _: 8)
    volume = first.volumes[2]
    dev = os.makedev(8, 1)
    props = {"DeviceNumber": dev, "IdUUID": "SECRET", "IdType": "ntfs",
             "Configuration": ["fstab"] if configured else [], "HintIgnore": False}
    calls = []

    class Failure(Exception):
        pass

    def fail(opts, timeout):
        calls.append(opts)
        raise Failure()

    obj = SimpleNamespace(GetAll=lambda *a, **kw: props, Mount=fail)
    dbus = SimpleNamespace(SystemBus=lambda: SimpleNamespace(get_object=lambda *a: obj),
                           Interface=lambda o, _: o, DBusException=Failure)
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "dbus", dbus)
        m.setattr(os, "getuid", lambda: 1000)
        m.setattr(disks, "snapshot", lambda: first)
        m.setattr(Path, "lstat", lambda _: SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=dev))
        with pytest.raises(ValueError, match="系统管理" if configured else "只读挂载"):
            disks.read_only_mount(first, volume)
    assert calls == ([] if configured else [
        {"fstype": "ntfs", "options": "ro,nodev,nosuid,noexec,nosymfollow,norecover"}])


def test_kernel_ntfs_flags_only_from_known_format(tmp_path):
    info = tmp_path/"sda1"/"volinfo"
    info.parent.mkdir()
    info.write_text("ntfs3.1\n4096\n100\n75\n44\ndirty\nclean\n")
    assert disks._ntfs3_state("/dev/sda1", tmp_path) == (True, False)
    for malformed in ("clean", "ntfs3.1\n4096\n100\n75\n44\nclean\nunknown\n", "dirty"*100):
        info.write_text(malformed)
        assert disks._ntfs3_state("/dev/sda1", tmp_path) is None
    assert disks._ntfs3_state("/dev/../sda1", tmp_path) is None


def test_hibernation_only_reads_header_of_readonly_file(tmp_path, monkeypatch):
    sample = tmp_path/"hiberfil.sys"
    sample.write_bytes(b"HIBR" + b"q" * 4092)
    read = os.read
    requests = []
    monkeypatch.setattr(os, "read", lambda fd, size: requests.append(size) or read(fd, size))
    monkeypatch.setattr(disks, "_mount_id", lambda _: 991)
    with disks._open_root(tmp_path.resolve(), 991) as folder:
        assert not disks._hibernation_header(folder) and requests == []
        monkeypatch.setattr(os, "fstatvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
        assert disks._hibernation_header(folder) and requests == [4]
        sample.write_bytes(b"\0" * 4096)
        assert not disks._hibernation_header(folder) and requests == [4, 4]
        sample.rename(tmp_path/"elsewhere")
        sample.symlink_to(tmp_path/"elsewhere")
        assert not disks._hibernation_header(folder) and requests == [4, 4]


def test_existing_windows_mount_no_writes_only_bounded_preview(tmp_path, monkeypatch):
    folder = tmp_path.resolve()/"old data"
    folder.mkdir()
    (folder/"Documents").mkdir()
    original = folder/"Documents"/"note.txt"
    original.write_bytes(b"test")
    (folder/"shortcut").symlink_to(folder/"Documents")
    mountinfo = tmp_path/"mountinfo"
    encoded = str(folder).replace(" ", r"\040")
    line = f"981 847 8:1 / {encoded} rw,nosuid - ntfs3 /dev/sda1 rw\n"
    mountinfo.write_text(line)
    mounted = disks._mounted_device
    assert mounted("/dev/sda1", str(folder), "ntfs", mountinfo) == (981, "ntfs3", False)
    monkeypatch.setattr(disks, "_mounted_device", lambda *args: mounted(*args, source=mountinfo))
    monkeypatch.setattr(disks, "_mount_id", lambda _: 981)
    monkeypatch.setattr(os, "O_NOATIME", getattr(os, "O_NOATIME", 0), raising=False)
    volume = dict(path="/dev/sda1", state="mounted", filesystem="ntfs", mountpoint=str(folder))
    before = disks.Snapshot([], [volume], {volume["path"]: (323, "8:1")})
    monkeypatch.setattr(disks, "snapshot", lambda: before)
    rows, more = disks.list_preview(before, volume)
    assert {kind for _, kind, _ in rows} == {"directory", "restricted"} and not more
    assert disks.list_preview(before, volume, count=1)[1]
    assert disks.list_preview(before, volume, ("Documents",))[0] == [("note.txt", "file", 4)]
    for name in ("..", "shortcut", "/other"):
        with pytest.raises((OSError, ValueError)):
            disks.list_preview(before, volume, (name,))
    mountinfo.write_text(line + line)
    with pytest.raises(ValueError, match="唯一"):
        disks.list_preview(before, volume)
    assert original.read_bytes() == b"test"
