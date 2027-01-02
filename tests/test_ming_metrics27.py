"""Synthetic counters and private scratch paths only, without VM or host probes."""
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


TOOLS = Path(__file__).resolve().parents[1] / "tools"
guest = SimpleNamespace(**runpy.run_path(str(TOOLS / "iso27/metrics27")))
host = SimpleNamespace(**runpy.run_path(str(TOOLS / "vm27/metrics.py")))


def test_requires_opted_in_qa_guest(tmp_path):
    env = dict(HOME="/home/mingtester", XDG_CURRENT_DESKTOP="Ming")
    receipt = tmp_path / "build.json"
    assert not guest.enabled(0, env, tmp_path, receipt)
    assert not guest.enabled(1000, dict(env, HOME="/home/minglive"), tmp_path, receipt)
    assert not guest.enabled(1000, dict(env, XDG_CURRENT_DESKTOP="Other"), tmp_path, receipt)
    (tmp_path / "product_name").write_text("Standard PC\n")
    assert not guest.enabled(1000, env, tmp_path, receipt)
    (tmp_path / "product_name").write_text("MingLabBeta\n")
    (tmp_path / "sys_vendor").write_text("Other\n")
    assert not guest.enabled(1000, env, tmp_path, receipt)
    (tmp_path / "sys_vendor").write_text("QEMU\n")
    for profile, eligible in (("vm-test", True), ("release", False), ("vm-test", 0)):
        receipt.write_text(json.dumps(dict(profile=profile, release_eligible=eligible)))
        assert not guest.enabled(1000, env, tmp_path, receipt)
    receipt.write_text(json.dumps(dict(profile="vm-test", release_eligible=False)))
    assert guest.enabled(1000, env, tmp_path, receipt)


def counters(tmp_path, memory_mib=2048):
    now = 50
    total = (memory_mib - 128) * 1024

    def sleep(seconds):
        nonlocal now
        now += seconds
        used = 800 if now == 90 else 640
        (tmp_path / "meminfo").write_text(
            f"MemTotal: {total} kB\nMemFree: 20 kB\nMemAvailable: {total - used * 1024} kB\n")
        # 360 busy, 11520 idle, 120 iowait. Last two guest columns overlap.
        cpu = "100 2 0 120 3 0 0 0 50 1" if now == 80 else "400 2 60 11640 123 0 0 0 350 2"
        (tmp_path / "stat").write_text(f"cpu  {cpu}\ncpu0 1 2 3 4 5 6 7 8\n")

    return guest.sample(tmp_path, lambda: now, sleep)


@pytest.mark.parametrize("memory_mib", [2048, 4096])
def test_idle_window_end_to_end(tmp_path, memory_mib):
    home = tmp_path / "mingtester"
    home.mkdir()
    data = counters(tmp_path, memory_mib)
    guest.record(home, lambda _: data)
    guest.record(home, lambda _: pytest.fail("duplicate sampling"))
    path = home / ".cache/ming-vm-qa/timings.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    disk = tmp_path / "disposable.qcow2"
    disk.touch()
    vm = SimpleNamespace(metrics=True, proc=Mock(), work=tmp_path, out=tmp_path,
                         disk=disk, memory=memory_mib)
    vm.proc.poll.return_value = 0
    read = Mock(return_value=path.read_bytes())
    result = host.collect(vm, read)
    read.assert_called_once_with("/mingtester/.cache/ming-vm-qa/timings.json")
    assert json.loads((vm.out / "idle-metrics.json").read_bytes()) == result
    assert result["counters"] == data
    assert result["memory_mib"] == memory_mib
    assert result["warmup_ms"] == result["window_ms"] == 30000
    assert result["sample_count"] == 16
    assert result["memory_mean_mib"] == 650
    assert result["memory_peak_mib"] == 800
    assert result["cpu_busy_pct"] == 3 and result["cpu_iowait_pct"] == 1
    assert result["peak_within_800_mib"] and result["busy_within_3_pct"]


def test_over_budget_preserves_measurement(tmp_path):
    data = counters(tmp_path)
    data["available_kib"][5] -= 1
    data["cpu_delta_ticks"][0] += 1
    report = host.report(json.dumps(data).encode(), 2048)
    assert not report["peak_within_800_mib"] and not report["busy_within_3_pct"]


def test_no_symlink_following(tmp_path):
    (tmp_path / ".cache").symlink_to(tmp_path)
    with pytest.raises(OSError):
        guest.record(tmp_path, lambda _: pytest.fail("followed link"))
    assert not (tmp_path / "ming-vm-qa").exists()


@pytest.mark.parametrize("text", [
    "MemTotal: 2048 kB\nMemFree: 1024 kB", "MemTotal: 2048 kB\nMemAvailable: 4096 kB",
    "MemTotal: 2048 kB\nMemAvailable: 1024 MB",
])
def test_missing_or_impossible_memory_is_not_zero_usage(tmp_path, text):
    (tmp_path / "meminfo").write_text(text)
    with pytest.raises(ValueError):
        guest.memory(tmp_path)


@pytest.mark.parametrize("line", [
    "cpu0 1 2 3 4 5 6 7 8", "cpu 1 2 3 4 5 6 7", "cpu 1 2 3 4 5 6 7 -8",
])
def test_requires_all_aggregate_cpu_fields(tmp_path, line):
    (tmp_path / "stat").write_text(line)
    with pytest.raises(ValueError):
        guest.cpu(tmp_path)


def test_guest_scheduling_stall_invalidates_the_window(tmp_path):
    clock = iter([0, 0, 32])
    with pytest.raises(ValueError, match="missed sample"):
        guest.sample(tmp_path, lambda: next(clock), lambda _: None)


def test_guest_rejects_stalled_cpu_counters(tmp_path):
    (tmp_path / "meminfo").write_text("MemTotal: 2048 kB\nMemAvailable: 1024 kB\n")
    (tmp_path / "stat").write_text("cpu 1 2 3 4 5 6 7 8\n")
    clock = iter([0] + [step for step in range(30, 61, 2) for _ in range(2)])
    with pytest.raises(ValueError, match="invalid CPU interval"):
        guest.sample(tmp_path, lambda: next(clock), lambda _: None)


@pytest.mark.parametrize("bad", [
    {"schema": True}, {"unexpected": "extra"}, {"available_kib": [1] * 15},
    {"total_kib": 4096 * 1024}, {"available_kib": [4096 * 1024] * 16},
    {"available_kib": [False] * 16}, {"elapsed_ms": [30000] * 16},
    {"cpu_delta_ticks": [0] * 8}, {"cpu_delta_ticks": [1500] * 7 + [-1]},
    {"cpu_delta_ticks": [1.0] * 8},
])
def test_rejects_malformed_numbers_and_unknown_fields(tmp_path, bad):
    data = counters(tmp_path)
    data.update(bad)
    with pytest.raises(ValueError):
        host.report(json.dumps(data).encode(), 2048)


@pytest.mark.parametrize("bad", [b"", b"{", b" " * 2049, b'{"schema":1,"schema":1}'])
def test_bad_output(bad):
    with pytest.raises(ValueError):
        host.report(bad, 2048)


@pytest.mark.parametrize(("enabled", "exit_code"), [(False, 0), (True, None), (True, 1)])
def test_refuses_non_opted_in_or_running_vm(enabled, exit_code):
    vm = SimpleNamespace(metrics=enabled, proc=Mock())
    vm.proc.poll.return_value = exit_code
    read = Mock()
    with pytest.raises(ValueError):
        host.collect(vm, read)
    read.assert_not_called()
