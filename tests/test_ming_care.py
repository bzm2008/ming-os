"""Synthetic fixtures only. No installed engine, user processes or security changes."""
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1] / "apps" / "ming-care"
sys.path.insert(0, str(ROOT))
try:
    import clients
    import control
    import metrics
    import storage
finally:
    sys.path.pop(0)


@pytest.fixture
def home(tmp_path):
    place = tmp_path / "测试用户"
    place.mkdir()
    return place


def cached(home, name="a", age=9):
    path = home / ".cache/thumbnails/normal" / (name * 32 + ".png")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"synthetic")
    when = time.time() - age * 86400
    os.utime(path, (when, when))
    return path


def test_preview_is_scoped_aged_and_bounded(home):
    approved = cached(home)
    fresh = cached(home, "b", 1)
    unrecognized = cached(home, "z")
    unrelated = home / "私人文件.png"
    unrelated.write_bytes(b"user")
    symlink = cached(home, "c")
    symlink.unlink()
    symlink.symlink_to(unrelated)
    linked = cached(home, "d")
    os.link(linked, home / "other")
    listed, skipped, more = storage.cache_preview(home)
    assert not more and skipped == 2
    assert [i.path for i in listed] == [str(approved.relative_to(home))]
    assert all(p.exists() for p in (fresh, unrecognized, unrelated, linked, approved))
    cached(home, "e")
    assert storage.cache_preview(home, 1)[2]
    assert not (home / storage.VAULT).exists()


def test_only_selected_move_and_recover_refuses_overwrite(home):
    first = cached(home)
    second = cached(home, "b")
    entry = next(i for i in storage.cache_preview(home)[0] if home / i.path == first)
    key = storage.stage(home, entry)
    assert not first.exists() and second.exists()
    assert storage.stored_items(home) == ([(key, entry)], 0)
    first.write_bytes(b"new content")
    with pytest.raises(storage.CareError, match="同名"):
        storage.recover(home, key, entry)
    assert first.read_bytes() == b"new content"
    first.unlink()
    storage.recover(home, key, entry)
    assert first.read_bytes() == b"synthetic" and storage.stored_items(home) == ([], 0)


def test_cache_purge_is_explicit(home):
    cached(home)
    item = storage.cache_preview(home)[0][0]
    key = storage.stage(home, item)
    with pytest.raises(storage.CareError):
        storage.recover(home, "../bad", item, True)
    storage.recover(home, key, item, True)
    assert storage.stored_items(home) == ([], 0)


def test_mutation_and_symlink_switch_after_preview(home):
    path = cached(home)
    item = storage.cache_preview(home)[0][0]
    path.write_bytes(b"new content")
    with pytest.raises(storage.CareError):
        storage.stage(home, item)
    assert path.read_bytes() == b"new content"
    path = cached(home)
    item = storage.cache_preview(home)[0][0]
    shifted = home / "save"
    path.parent.rename(shifted)
    path.parent.symlink_to(shifted, target_is_directory=True)
    with pytest.raises(OSError):
        storage.stage(home, item)
    assert path.read_bytes() == b"synthetic"


def test_bad_vault_record_cannot_restore_elsewhere(home):
    cached(home)
    item = storage.cache_preview(home)[0][0]
    key = storage.stage(home, item)
    record = home / storage.VAULT / key / "record.json"
    record.write_text(record.read_text().replace(item.path, "../other"))
    assert storage.stored_items(home) == ([], 1)
    with pytest.raises(storage.CareError):
        storage.recover(home, key, item)
    assert not (home.parent / "other").exists()


@pytest.mark.parametrize("bad", [".ssh/item", "../private", "/data", "folder/.config/data", "x\ny"])
def test_quarantine_exclusions(home, bad):
    template = storage.Item(bad, storage.ISOLATED, 0, 0, 1, 0, 0)
    assert not storage.in_scope(template)


class Scanner:
    def __init__(self, rc, output):
        self.returncode = rc
        self.output = output
        self.terminated = False

    def launch(self, args, **kwargs):
        assert args[0] == control.CLAM and args[-1] == "-"
        assert kwargs["stdin"].read() == b"fixture"
        assert all("用户名" not in text for text in args)
        return self

    def communicate(self, timeout):
        return self.output, b""

    def terminate(self):
        self.terminated = True

    def wait(self, timeout):
        return 0


def test_single_file_scan_has_no_side_effect_until_confirmed(home):
    path = home / "用户名 test file.bin"
    path.write_bytes(b"fixture")
    path.chmod(0o755)
    scanner = Scanner(1, b"stdin: Synthetic.Test FOUND\n")
    item, signature = control.scan(home, path.name, threading.Event(), scanner.launch)
    assert signature == "Synthetic.Test" and path.exists()
    key = storage.stage(home, item)
    assert not path.exists()
    with pytest.raises(storage.CareError):
        storage.recover(home, key, item, purge=True)
    storage.recover(home, key, item)
    assert path.read_bytes() == b"fixture" and path.stat().st_mode & 0o777 == 0o600


def test_scan_detects_changed_file_and_errors(home):
    path = home / "readable"
    path.write_bytes(b"fixture")
    item, match = control.scan(home, path.name, threading.Event(), Scanner(0, b"stdin: OK\n").launch)
    assert not match
    path.write_bytes(b"changed")
    with pytest.raises(storage.CareError):
        storage.stage(home, item)
    path.write_bytes(b"fixture")
    for rc, message in [(2, b"error"), (0, b""), (1, b"stdin: Heuristics.Encrypted.Zip FOUND\n")]:
        with pytest.raises(storage.CareError):
            control.scan(home, path.name, threading.Event(), Scanner(rc, message).launch)
    assert path.read_bytes() == b"fixture"


def test_cancel_stops_only_our_fake_scanner(home):
    path = home / "sample"
    path.write_bytes(b"fixture")
    scanner = Scanner(0, b"")
    stop = threading.Event()
    def timeout(timeout):
        stop.set()
        raise subprocess.TimeoutExpired("fake", timeout)
    scanner.communicate = timeout
    with pytest.raises(storage.CareError, match="取消"):
        control.scan(home, path.name, stop, scanner.launch)
    assert scanner.terminated and path.exists()


def test_signature_header_and_fixed_update_command(home, monkeypatch):
    assert not control.signatures(home)
    (home / "daily.cvd").write_bytes(b"ClamAV-VDB:sample:421:500:1:placeholder:placeholder:1735700000:builder")
    assert control.signatures(home)[0] == 421
    calls = []
    def fake(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(control.subprocess, "run", fake)
    with pytest.raises(storage.CareError):
        control.update_signatures()
    assert calls == [("/usr/bin/pkexec", "/usr/bin/freshclam", "--stdout", "--quiet")]


@pytest.mark.parametrize("existing", ["", "Hidden=false\n"])
def test_startup_is_reversible_and_exclusions_are_read_only(home, tmp_path, existing):
    system = tmp_path / "system"
    system.mkdir()
    folder = home / ".config/autostart"
    folder.mkdir(parents=True)
    content = ("[Desktop Entry]\nType=Application\nName=测试\nExec=/bin/false\n" + existing).encode()
    file = folder / "example.desktop"
    file.write_bytes(content)
    (system / "os.desktop").write_bytes(content)
    (folder / "ming-shell.desktop").write_bytes(content)
    (folder / "excluded.desktop").write_bytes(content + b"OnlyShowIn=GNOME;\n")
    entries, skipped = control.startups(home, system)
    assert len(entries) == 4 and not skipped
    assert [i.name for i in entries if i.editable] == ["example.desktop"]
    control.toggle_startup(home, entries[0])
    current = control.startups(home, system)[0][0]
    assert not current.enabled and current.editable
    with pytest.raises(storage.CareError):
        control.toggle_startup(home, entries[0])
    control.toggle_startup(home, current)
    assert file.read_bytes() == content
    for item in entries[1:]:
        with pytest.raises(storage.CareError):
            control.toggle_startup(home, item)
    assert (system / "os.desktop").read_bytes() == content


def test_mode_storage_never_follows_symlink(home):
    assert not control.performance(home)
    assert control.performance(home, True) and control.performance(home)
    assert not control.performance(home, False)
    target = home / ".config/ming-care/light"
    target.unlink()
    external = home / "private"
    external.write_bytes(b"0")
    target.symlink_to(external)
    with pytest.raises(OSError):
        control.performance(home, True)
    assert external.read_bytes() == b"0"


def test_resources_rate_and_changed_pid(home):
    proc = home / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "333").mkdir()
    (proc / "meminfo").write_text("MemTotal: 2048 kB\nMemAvailable: 512 kB\n")
    def write(cpu, counter, started, tick):
        (proc / "stat").write_text(f"cpu  {cpu} 0 0 {cpu} 0 0 0 0\n")
        (proc / "net/dev").write_text(f"eth0: {counter} 0 0 0 0 0 0 0 {counter}\n")
        fields = ["S"] + ["0"] * 21
        fields[11], fields[19], fields[21] = map(str, (tick, started, 3))
        (proc / "333/stat").write_text("333 (fake ) task) " + " ".join(fields))
        return metrics.sample(home, True, proc)
    older = replace(write(100, 100, 1, 20), timestamp=1)
    newer = replace(write(150, 200, 1, 30), timestamp=3)
    assert metrics.load(older, newer) == (50, 50, 50, {333: 10})
    task = newer.processes[333]
    assert task.name == "fake ) task" and task.status == "休眠"
    assert metrics.load(newer, write(160, 210, 2, 50))[3] == {}
    query = metrics.explanation(newer, 50, task, 10)
    assert "10%" in query and "75%" in query and "fake" not in query and "333" not in query and "/" not in query


def test_wm_close_requires_same_owner_identity_and_supported_protocol():
    task = metrics.Process(93032115, 81, "synthetic", os.getuid(), "R", 120, 3)
    window = clients.Client(100, task.pid, "test", False, True)
    calls = []
    dispatch = lambda w: calls.append(w) or True
    for item, current in ((window, replace(task, start=99)), (window, None),
                          (window, replace(task, uid=os.getuid()+1)), (replace(window, closable=False), task)):
        with pytest.raises(storage.CareError):
            clients.request_close(item, task, lambda _: current, dispatch)
    assert not calls
    clients.request_close(window, task, lambda _: task, dispatch)
    assert calls == [window]
    assert clients.desktop_file(replace(window, app="../../danger")) is None


def test_offline_diagnostics_distinguish_unknown_from_fault(home):
    assert "无法判定" in metrics.disk_status({})
    result = metrics.disk_status({"d": {"org.freedesktop.UDisks2.Drive.Ata": {
        "SmartEnabled": True, "SmartUpdated": 42, "SmartFailing": True}}})
    assert "先备份" in result
    assert "未检测" in metrics.network(home, home)
    assert all("未发现" in detail for _, detail in metrics.devices(home))
    def missing(*a, **kw):
        raise FileNotFoundError
    assert all("无法" in item for item in metrics.audit(missing))
    def broken(argv, **kw):
        return SimpleNamespace(returncode=0, stdout=(b"pending" if "dpkg" in argv[0] else
            b'{"firewall":{"effective":false,"configured":false},"security_updates":{"effective":false}}'))
    packages, security = metrics.audit(broken)
    assert "待处理" in packages and "关闭" in security


def test_hung_flag_and_closability_are_read_from_the_current_window(monkeypatch):
    from contextlib import nullcontext
    props = {"WM_PROTOCOLS": [42], "_MING_WM_HUNG": [1], "_NET_WM_PID": [93031228]}
    window = SimpleNamespace(xid=1099, wm_class="Synthetic", wm_instance="sample")
    sends = []
    lib = SimpleNamespace(XOpenDisplay=lambda _: 1, XCloseDisplay=lambda _: None)
    dock = SimpleNamespace(
        read_windows=lambda *_: [window],
        get_property=lambda *args: (None, None, props.get(args[-1], [])),
        _intern=lambda *_: 42,
        send_close_window=lambda x, **kwargs: sends.append(x) or True,
    )
    model = SimpleNamespace(is_dockable=lambda _: True)
    x11 = SimpleNamespace(_XErrorTrap=lambda *_: nullcontext())
    monkeypatch.setattr(clients, "shell", lambda: (lib, dock, model, x11))
    item = clients.windows()[0]
    assert item.hung and item.closable and item.app == "Synthetic"
    props["_MING_WM_HUNG"] = []
    assert not clients.windows(item) and not sends
    changed = clients.windows()[0]
    assert not changed.hung and clients.windows(changed) and sends == [1099]
    props["WM_PROTOCOLS"] = []
    unsupported = clients.windows()[0]
    assert not unsupported.closable and not clients.windows(unsupported) and sends == [1099]


def test_recovery_confines_original_parent_and_vault_permissions(home):
    path = cached(home)
    item = storage.cache_preview(home)[0][0]
    key = storage.stage(home, item)
    vault = home / storage.VAULT
    vault.chmod(0o755)
    with pytest.raises(storage.CareError):
        storage.recover(home, key, item)
    vault.chmod(0o700)
    moved = home / "somewhere"
    path.parent.rename(moved)
    path.parent.symlink_to(moved, target_is_directory=True)
    with pytest.raises(OSError):
        storage.recover(home, key, item)
    assert not path.exists()
    assert storage.stored_items(home) == ([(key, item)], 0)


def test_net_status_and_driver_inventory_do_not_open_connections(home):
    driver = home / "driver/test-net"
    driver.mkdir(parents=True)
    device = home / "class/net/test0/device"
    device.mkdir(parents=True)
    (device / "driver").symlink_to(driver)
    (device.parent / "operstate").write_text("up\n")
    (home / "proc/net").mkdir(parents=True)
    (home / "proc/net/route").write_text("test0 00000000 00000000 0003\n")
    assert "有 IPv4 默认路由" in metrics.network(home / "class", home / "proc")
    assert "test-net" in dict(metrics.devices(home / "class"))["网卡"]


def test_scan_does_not_report_a_stale_clean_result(home):
    path = home / "sample"
    path.write_bytes(b"fixture")
    scanner = Scanner(0, b"stdin: OK\n")
    def communicate(timeout):
        path.write_bytes(b"different contents")
        return scanner.output, b""
    scanner.communicate = communicate
    with pytest.raises(storage.CareError, match="已变化"):
        control.scan(home, path.name, threading.Event(), scanner.launch)


def test_rename_failure_leaves_source_and_no_phantom_records(home, monkeypatch):
    path = cached(home)
    item = storage.cache_preview(home)[0][0]
    def failure(*args, **kwargs):
        raise PermissionError
    monkeypatch.setattr(storage.os, "rename", failure)
    with pytest.raises(PermissionError):
        storage.stage(home, item)
    assert path.read_bytes() == b"synthetic"
    assert storage.stored_items(home) == ([], 0)
