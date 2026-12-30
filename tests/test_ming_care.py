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


def test_incomplete_removal_is_distinct_from_kept_config_and_installation():
    raw = b"removed\trc \nlegacy\trH \nother\tpH \nnew\tiH \n"
    text = metrics.pending_packages(lambda *args, **kw: SimpleNamespace(returncode=0, stdout=raw))
    assert "legacy（卸载中断）" in text and "other（卸载中断）" in text
    assert "new（安装中断）" in text and "removed" not in text


def test_package_audit_names_pending_only_and_keeps_descriptions_private():
    lines = b"ok-app\tii \nheld\thi \nold-config\trc \nbroken\tiiR\ndemo\tiF \nnew-app\tiU \nthird\tiW \n"
    calls = []
    def fake(command, **options):
        calls.append(command)
        assert options["timeout"] <= 10 and not options.get("shell")
        return SimpleNamespace(returncode=0, stdout=lines if command[0].endswith("dpkg-query") else b"SECRET")
    message, _ = metrics.audit(fake)
    assert "4 个待处理" in message and "broken（需要重新安装）" in message and "demo（配置中断）" in message
    assert "new-app（等待配置）" in message and all(v not in message for v in ("old-config","held","third","SECRET"))
    assert [cmd[0] for cmd in calls[:2]] == ["/usr/bin/dpkg", "/usr/bin/dpkg-query"]
    assert not any("--configure" in cmd for cmd in calls)


def test_package_audit_rejects_untrusted_and_unavailable_rows():
    for raw in (b"data<secret>\tiF \n", b"private\tmalformed\n", b"private\trc \n", b"\xff"):
        msg = metrics.pending_packages(lambda *a, **kw: SimpleNamespace(returncode=0, stdout=raw))
        assert "待处理" in msg and "private" not in msg and "secret" not in msg
    def busy(*a, **kw):
        raise subprocess.TimeoutExpired("test", 8)
    assert "待处理" in metrics.pending_packages(busy)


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


class FolderEngine:
    """Treat ordinary fixture strings as synthetic verdicts. Never invoke a scanner."""

    def __init__(self, verdicts=None, on_launch=None):
        self.verdicts = verdicts or {}
        self.on_launch = on_launch
        self.calls = []
        self.descriptors = []

    def launch(self, argv, **kwargs):
        descriptors = kwargs["pass_fds"]
        paths = [f"/proc/self/fd/{fd}" for fd in descriptors]
        assert argv == [control.CLAM, *control.SCAN_OPTIONS, "--follow-file-symlinks=1", *paths]
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stdout"] == subprocess.PIPE
        self.descriptors.extend(descriptors)
        data = [os.read(fd, 128) for fd in descriptors]
        self.calls.append(data)
        lines = []
        for path, value in zip(paths, data):
            verdict = self.verdicts.get(value, "OK")
            if verdict:
                lines.append(f"{path}: {verdict}\n".encode())
        output = b"".join(reversed(lines))
        scanner = Scanner(int(b" FOUND\n" in output), output)
        if self.on_launch:
            self.on_launch(scanner)
        return scanner


def test_folder_scan_one_process_no_moves_and_confirms_individual_items(home):
    folder = home / "下载"
    nested = folder / "含 空格"
    nested.mkdir(parents=True)
    first, second = folder / "--remove", nested / "另一个文件"
    first.write_bytes(b"alpha")
    second.write_bytes(b"beta")
    third = nested / "ordinary"
    third.write_bytes(b"unmarked")
    engine = FolderEngine({b"alpha": "Fixture.A FOUND", b"beta": "Fixture.B FOUND"})
    updates = []
    result = control.scan_folder(home, folder.name, threading.Event(), updates.append, engine.launch)
    assert len(engine.calls) == 1 and set(engine.calls[0]) == {b"alpha", b"beta", b"unmarked"}
    assert result.checked == 3 and not result.skipped and "扫描完成" in result.summary
    assert any(" / 3" in s for s in updates)
    assert {item.path: name for item, name in result.matches} == {
        "下载/--remove": "Fixture.A", "下载/含 空格/另一个文件": "Fixture.B"}
    assert all(p.exists() for p in (first, second, third)) and not (home / storage.VAULT).exists()
    for fd in engine.descriptors:
        with pytest.raises(OSError):
            os.fstat(fd)

    selected = next(item for item, match in result.matches if match == "Fixture.A")
    key = storage.stage(home, selected)
    assert not first.exists() and second.exists() and third.exists()
    first.write_bytes(b"replacement")
    with pytest.raises(storage.CareError, match="同名"):
        storage.recover(home, key, selected)
    assert first.read_bytes() == b"replacement"
    first.unlink()
    storage.recover(home, key, selected)
    assert first.read_bytes() == b"alpha" and second.read_bytes() == b"beta"


def test_folder_scan_skips_links_hidden_and_special_files_without_opening(home):
    folder = home / "folder"
    folder.mkdir()
    external = home / "outside"
    external.write_bytes(b"unselected")
    (folder / "ordinary").write_bytes(b"text")
    (folder / ".hidden").write_bytes(b"hidden")
    hidden = folder / ".secret"
    hidden.mkdir()
    (hidden / "nested").write_bytes(b"nested")
    (folder / "bad\nname").touch()
    (folder / "empty").touch()
    with (folder / "huge").open("wb") as stream:
        stream.truncate(control.LIMIT + 1)
    os.mkfifo(folder / "pipe")
    (folder / "link").symlink_to(external)
    (folder / "cycle").symlink_to(folder, target_is_directory=True)
    os.link(external, folder / "hard")
    engine = FolderEngine()
    result = control.scan_folder(home, folder.name, threading.Event(), launch=engine.launch)
    assert engine.calls == [[b"text"]] and result.checked == 1 and not result.matches
    assert result.skipped.total() == 9 and "部分完成" in result.summary
    assert external.read_bytes() == b"unselected" and not (home / storage.VAULT).exists()


@pytest.mark.parametrize("folder", ["", ".", "..", "a/../b", "/tmp", ".hidden", "x/.hidden", "x\ny", "alias"])
def test_folder_scan_rejects_out_of_scope_root(home, folder):
    (home / "alias").symlink_to(home, target_is_directory=True)
    engine = FolderEngine()
    with pytest.raises((storage.CareError, OSError)):
        control.scan_folder(home, folder, threading.Event(), launch=engine.launch)
    assert not engine.calls


@pytest.mark.parametrize("limit,value,checked", [
    ("MAX_FILES", 3, 3), ("MAX_BYTES", 4, 2), ("MAX_ENTRIES", 1, 1)])
def test_folder_scan_bounds_work_reports_remaining_and_batches(home, monkeypatch, limit, value, checked):
    folder = home / "folder"
    folder.mkdir()
    for i in range(6):
        (folder / str(i)).write_bytes(b"ab")
    monkeypatch.setattr(control, limit, value)
    monkeypatch.setattr(control, "BATCH_SIZE", 2)
    engine = FolderEngine()
    result = control.scan_folder(home, folder.name, threading.Event(), launch=engine.launch)
    assert result.checked == checked and result.limit and "部分完成" in result.summary
    assert len(engine.calls) == (checked + 1) // 2 and len(list(folder.iterdir())) == 6


def test_folder_scan_empty_and_depth_limit(home, monkeypatch):
    folder = home / "folder"
    folder.mkdir()
    engine = FolderEngine()
    result = control.scan_folder(home, folder.name, threading.Event(), launch=engine.launch)
    assert "没有可扫描" in result.summary and not engine.calls
    nested = folder / "nested"
    nested.mkdir()
    (nested / "file").write_bytes(b"nested")
    monkeypatch.setattr(control, "MAX_DEPTH", 0)
    result = control.scan_folder(home, folder.name, threading.Event(), launch=engine.launch)
    assert not engine.calls and not result.checked and result.skipped.total() == 1


def test_folder_scan_revalidates_at_launch_completion_and_confirmation(home):
    folder = home / "folder"
    folder.mkdir()
    a, b, c = (folder / name for name in "abc")
    for file in (a, b, c):
        file.write_bytes(file.name.encode())
    def progress(_):
        a.write_bytes(b"changed before launch")
    engine = FolderEngine({b"c": "Fixture.C FOUND"}, lambda _: b.write_bytes(b"changed during scan"))
    result = control.scan_folder(home, folder.name, threading.Event(), progress, engine.launch)
    assert set(engine.calls[0]) == {b"b", b"c"}
    assert result.checked == 1 and result.skipped.total() == 2 and len(result.matches) == 1
    c.write_bytes(b"changed after scan")
    with pytest.raises(storage.CareError):
        storage.stage(home, result.matches[0][0])
    assert c.read_bytes() == b"changed after scan"


def test_folder_scan_does_not_claim_uncertain_results(home):
    folder = home / "folder"
    folder.mkdir()
    for name in ("encrypted", "limits", "missing", "ambiguous", "normal"):
        (folder / name).write_bytes(name.encode())
    engine = FolderEngine({b"encrypted": "Heuristics.Encrypted.Zip FOUND",
                           b"limits": "Heuristics.Limits.Exceeded FOUND",
                           b"missing": "", b"ambiguous": "unknown status"})
    result = control.scan_folder(home, folder.name, threading.Event(), launch=engine.launch)
    assert result.checked == 1 and not result.matches and result.skipped.total() == 4
    assert "部分完成" in result.summary and "扫描完成" not in result.summary


@pytest.mark.parametrize("code,output", [(2, b""), (0, b"stdin: OK\n"), (1, b"")])
def test_folder_scan_bad_engine_response_stops_before_next_batch(home, monkeypatch, code, output):
    folder = home / "folder"
    folder.mkdir()
    for name in "abc":
        (folder / name).write_bytes(b"ordinary")
    monkeypatch.setattr(control, "BATCH_SIZE", 2)
    def broken(scanner):
        scanner.returncode = code
        scanner.output = output
    engine = FolderEngine(on_launch=broken)
    result = control.scan_folder(home, folder.name, threading.Event(), launch=engine.launch)
    assert len(engine.calls) == 1 and result.interruption and not result.checked and not result.matches
    assert "扫描完成" not in result.summary


def test_folder_scan_cancel_during_batch_keeps_verified_results_only(home, monkeypatch):
    folder = home / "folder"
    folder.mkdir()
    for name in "abcde":
        (folder / name).write_bytes(b"fixture")
    monkeypatch.setattr(control, "BATCH_SIZE", 2)
    stop = threading.Event()
    launched = []
    def launch(scanner):
        launched.append(scanner)
        if len(launched) == 2:
            def timeout(timeout):
                stop.set()
                raise subprocess.TimeoutExpired("fake", timeout)
            scanner.communicate = timeout
    engine = FolderEngine({b"fixture": "Fixture.Match FOUND"}, launch)
    result = control.scan_folder(home, folder.name, stop, launch=engine.launch)
    assert len(launched) == 2 and launched[-1].terminated and not launched[0].terminated
    assert "已取消" in result.summary and result.checked == len(result.matches) == 2
    assert result.pending == 3 and "未完成 3 个" in result.summary
    assert len(list(folder.iterdir())) == 5 and not (home / storage.VAULT).exists()
    result = control.scan_folder(home, folder.name, stop, launch=engine.launch)
    assert "已取消" in result.summary and not result.checked and len(launched) == 2


def test_folder_progress_counts_once_and_times_out_without_a_clean_verdict(home, monkeypatch):
    folder = home / "folder"
    folder.mkdir()
    for name in "abc":
        (folder / name).write_bytes(b"fixture")
    updates, processes = [], []
    clock = iter((0, 1, 2, 245))
    monkeypatch.setattr(control, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    def launch(scanner):
        processes.append(scanner)
        def timeout(timeout):
            partial = scanner.output.splitlines(keepends=True)[0]
            raise subprocess.TimeoutExpired("fake", timeout, output=partial)
        scanner.communicate = timeout

    engine = FolderEngine(on_launch=launch)
    result = control.scan_folder(home, folder.name, threading.Event(), updates.append, engine.launch)
    assert processes[0].terminated and "超时" in result.summary
    assert result.pending == 3 and not result.checked
    assert sum("1 / 3" in message for message in updates) == 1


def test_folder_cancellation_during_walk_starts_no_engine(home):
    folder = home / "folder"
    folder.mkdir()
    for number in range(150):
        (folder / f"item-{number}").write_bytes(b"plain text")
    engine = FolderEngine()
    stop = threading.Event()
    result = control.scan_folder(home, folder.name, stop, lambda _: stop.set(), engine.launch)
    assert not engine.calls and "已取消" in result.summary and result.pending < 150


def test_folder_launch_failure_keeps_all_sources_and_closes_descriptors(home):
    folder = home / "folder"
    folder.mkdir()
    path = folder / "fixture"
    path.write_bytes(b"text")
    seen = []

    def missing(argv, **kwargs):
        seen.extend(kwargs["pass_fds"])
        raise FileNotFoundError

    result = control.scan_folder(home, folder.name, threading.Event(), launch=missing)
    assert result.pending == 1 and result.interruption and path.read_bytes() == b"text"
    assert not (home / storage.VAULT).exists()
    with pytest.raises(OSError):
        os.fstat(seen[0])
