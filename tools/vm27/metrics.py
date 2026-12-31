"""Validate the installed guest's idle counters from the offline /home volume."""
import json


# debugfs opens the filesystem mounted at /home, not the guest root.
SAMPLE_PATH = "/mingtester/.cache/ming-vm-qa/timings.json"


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate metric")
    return result


def numbers(values, count, limit):
    return (isinstance(values, list) and len(values) == count
            and all(type(n) is int and 0 <= n <= limit for n in values))


def report(raw, memory_mib):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 2048:
        raise ValueError("missing or oversized VM idle sample")
    try:
        data = json.loads(raw.decode("ascii"), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise ValueError("invalid VM idle sample") from None
    if (not isinstance(data, dict)
            or set(data) != {"schema", "total_kib", "available_kib", "elapsed_ms", "cpu_delta_ticks"}
            or type(data["schema"]) is not int or data["schema"] != 1):
        raise ValueError("unexpected VM idle sample schema")
    total = data["total_kib"]
    available = data["available_kib"]
    times = data["elapsed_ms"]
    ticks = data["cpu_delta_ticks"]
    # MemTotal excludes memory reserved by the firmware and kernel.
    if (type(memory_mib) is not int or memory_mib not in (2048, 4096)
            or type(total) is not int or not (memory_mib - 512) * 1024 <= total <= memory_mib * 1024
            or not numbers(available, 16, total)):
        raise ValueError("inconsistent VM memory counters")
    if (not numbers(times, 16, 61000)
            or any(not 0 <= actual - due <= 1000
                   for actual, due in zip(times, range(30000, 60001, 2000)))):
        raise ValueError("invalid VM idle sampling window")
    # run.py uses four x86_64 vCPUs, with 100 USER_HZ ticks per second each.
    # Reject truncated/reset counters while allowing for guest scheduling jitter.
    expected = 4 * 100 * (times[-1] - times[0]) / 1000
    if not numbers(ticks, 8, 16000) or not 0.8 * expected <= sum(ticks) <= 1.2 * expected:
        raise ValueError("inconsistent VM CPU counters")
    # Match Ming Care's aggregate CPU metric. Keep iowait visible separately.
    busy = sum(ticks) - ticks[3] - ticks[4]
    used = [total - value for value in available]
    return dict(memory_mib=memory_mib, vcpus=4, sample_count=len(times),
                warmup_ms=times[0], window_ms=times[-1] - times[0],
                memory_mean_mib=round(sum(used) / len(used) / 1024, 3),
                memory_peak_mib=round(max(used) / 1024, 3),
                cpu_busy_pct=round(100 * busy / sum(ticks), 4),
                cpu_iowait_pct=round(100 * ticks[4] / sum(ticks), 4),
                peak_within_800_mib=max(used) <= 800 * 1024,
                busy_within_3_pct=100 * busy <= 3 * sum(ticks),
                counters=data)


def collect(vm, read_home):
    """Use only slot_check's read-only debugfs reader bound to the verified home UUID."""
    if (not getattr(vm, "metrics", False) or vm.proc.poll() != 0
            or vm.disk != vm.work / "disposable.qcow2"
            or not vm.disk.is_file() or vm.disk.is_symlink()):
        raise ValueError("expected a stopped, opted-in disposable VM")
    path = SAMPLE_PATH.replace('/mingtester/', '/ming/') if getattr(vm, 'fresh_owner', False) else SAMPLE_PATH
    result = report(read_home(path), vm.memory)
    with (vm.out / "idle-metrics.json").open("x", encoding="ascii") as output:
        json.dump(result, output, indent=2)
    return result
