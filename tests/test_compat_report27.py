"""Synthetic command responses only: no host probes, user files or connectivity."""
import io
import json
from pathlib import Path
import runpy
import subprocess

import pytest


BACKEND = runpy.run_path(str(Path(__file__).resolve().parents[1]/"assets/ming-hardware-status.py"))
LEAK = "HOST_alice /home/alice/secret 192.0.2.4 12:34:56:78:90:12 MYSSID-X123"


def synthetic(overrides=None, *, machine=False):
    samples = {
        "lspci": "00:02.0 VGA compatible controller: " + LEAK + "\n\tKernel driver in use: i915",
        "systemd-detect-virt": (0 if machine else 1, "", ""),
        "cat /proc/cmdline": LEAK,
        "glxinfo": "Accelerated: yes\nOpenGL renderer string: " + LEAK,
        "vainfo": "VAProfileH264High : VAEntrypointVLD\n" + LEAK,
        "nmcli": "PRIVATE-ID:wifi:disconnected\nLAN-ID:ethernet:connected",
        "aplay": "**** List of PLAYBACK Hardware Devices ****\ncard 0: " + LEAK + ", device 0: " + LEAK,
        "lscpu": "Architecture: x86_64\nFlags: sse2 avx2 " + LEAK,
        "cat /proc/meminfo": "MemTotal:  2023456 kB",
        "lsblk": "disk\nloop",
        "ls -1 /sys/class/bluetooth": "hci0",
        "rfkill": "bluetooth unblocked blocked",
        "xrandr": "PRIVATE-ID connected primary 1024x768+0+0",
        "ls -1 /sys/class/power_supply": "BAT0",
        "cat /sys/power/state": "freeze mem disk",
        "test": "",
    }
    samples.update(overrides or {})
    commands = []

    def runner(command, timeout):
        assert 0 < timeout <= 2
        commands.append(command)
        key = " ".join(command) if command[0] in ("ls", "cat") else command[0]
        result = samples.get(key, (1, "", LEAK))
        if isinstance(result, Exception):
            raise result
        return result if isinstance(result, tuple) else (0, result, LEAK)

    service = BACKEND["HardwareStatus"](runner=runner, render_access=lambda _: True,
                                        render_nodes=lambda: [Path(__file__)],
                                        xorg_log_reader=lambda: pytest.fail("read a session log"))
    return service, commands


@pytest.mark.parametrize("sample", [
    (0, "", ""), (0, "**** List of PLAYBACK Hardware Devices ****", ""),
    (0, "card 0: HD Audio", ""), (1, "card 0: HDA, device 0: Stereo", LEAK),
    FileNotFoundError(), subprocess.TimeoutExpired(["aplay"], 1),
])
def test_no_speaker_claim_from_headers_or_failures(sample):
    service, _ = synthetic({"aplay": sample})
    assert service.audio_status()["state"] == "unknown"


@pytest.mark.parametrize("status,expect", [
    ("connected", "normal"), ("connected (externally)", "detected"),
    ("disconnected", "detected"), ("unavailable", "limited"), ("unmanaged", "limited"),
    ("connecting", "detected"), ("unknown", "detected"),
])
def test_link_is_not_internet_or_channel_evidence(status, expect):
    service, _ = synthetic({"nmcli": "opaque:wifi:" + status})
    card = service.network_status()
    assert card["state"] == expect
    assert "opaque" not in str(card) and "GHz" not in str(card)


def test_virtual_absence_requires_successful_inventory():
    service, _ = synthetic({"nmcli": "ens3:ethernet:connected", "aplay": (1, "", LEAK),
                            "cat /proc/asound/cards": "--- no soundcards ---",
                            "ls -1 /sys/class/bluetooth": "", "ls -1 /sys/class/power_supply": "",
                            "lspci": "", "glxinfo": "OpenGL renderer string: llvmpipe"}, machine=True)
    cards = service.report()["checks"]
    for name in ("graphics", "network", "audio", "bluetooth", "power"):
        assert cards[name]["state"] == "not_applicable"
    assert cards["rendering"]["state"] == "limited"
    failed, _ = synthetic({"nmcli": (1, "opaque:wifi:connected", LEAK),
                           "ls -1 /sys/class/bluetooth": PermissionError()}, machine=True)
    results = failed.report()["checks"]
    assert results["network"]["state"] == results["bluetooth"]["state"] == "unknown"


def test_detected_unbound_device_is_not_virtual_absence_or_loaded_driver():
    inventory = ("00:01.0 VGA compatible controller: example\n\tKernel modules: i915\n"
                 "00:02.0 Network controller: Wireless adapter\n\tKernel modules: example")
    service, _ = synthetic({"lspci": inventory, "lsmod": "i915 123 0", "nmcli": "lan:ethernet:connected",
                            "glxinfo": "", "vainfo": "VAProfileH264High : VAEntrypointEncSlice"}, machine=True)
    checks = service.report()["checks"]
    assert checks["network"]["state"] == "detected"
    assert checks["graphics"]["state"] == "limited"
    assert checks["rendering"]["state"] == checks["video"]["state"] == "unknown"


def test_dell_bcma_bridge_is_not_reported_as_usable_wireless_driver():
    pci = ("02:00.0 Network controller [0280]: Broadcom BCM43228 [14e4:4359]\n"
           "\tSubsystem: Dell [1028:0014]\n\tKernel driver in use: bcma-pci-bridge")
    service, _ = synthetic({"lspci": pci, "nmcli": "lan:ethernet:connected"}, machine=True)
    card = service.report()["checks"]["network"]
    assert card["state"] == "limited"
    assert "总线桥" in card["driver"]
    assert "尚未发现无线接口" in card["evidence"]


def test_well_scoped_results_and_no_raw_data_in_all_three_commands():
    service, commands = synthetic()
    report = service.report()
    cards = report["checks"]
    assert len(cards) == 13 and set(report["software"]) == {"windows"}
    assert cards["audio"]["state"] == cards["graphics"]["state"] == cards["video"]["state"] == "driver"
    assert {k for k, v in cards.items() if v["state"] == "normal"} == {"display", "rendering", "ethernet"}
    assert cards["bluetooth"]["state"] == "limited"
    assert "SSE2" in cards["cpu"]["evidence"]
    assert "不足 3" in cards["memory"]["evidence"]
    assert all(card == report["devices"][key] for key, card in service.status()["devices"].items())
    for action in ("status", "report", "export"):
        stream = io.StringIO()
        assert BACKEND["main"]([action], service, stream) == 0
        text = stream.getvalue()
        assert all(token not in text for token in LEAK.split() + ["PRIVATE-ID", "LAN-ID", "hci0", "BAT0"])
        assert json.loads(text) == (service.status() if action == "status" else report)
    assert all(cmd[0] in {"lspci", "glxinfo", "vainfo", "cat", "ls", "lsblk", "nmcli",
                          "aplay", "xrandr", "lscpu", "rfkill", "test", "systemd-detect-virt"}
               for cmd in commands)
    assert ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"] in commands
    assert not any("scan" in word or "connectivity" in word for cmd in commands for word in cmd)


def test_driver_and_exception_text_cannot_escape_public_output():
    service, _ = synthetic({"lspci": "00:04.0 Display controller: device\n\tKernel driver in use: /home/alice",
                            "vainfo": (1, LEAK, LEAK), "glxinfo": OSError(LEAK),
                            "lscpu": "Architecture: HOST_alice", "lsblk": "network-token"})
    result = service.export()
    assert "alice" not in result and "network-token" not in result
    assert json.loads(result)["checks"]["rendering"]["state"] == "unknown"


def test_probe_budget_and_remote_display_are_fail_closed(monkeypatch):
    service, commands = synthetic()
    service.deadline = 0
    assert service.audio_status()["state"] == "unknown"
    assert not commands
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected real command"))
    monkeypatch.setenv("DISPLAY", "example.invalid:1")
    for tool in ("xrandr", "glxinfo"):
        assert BACKEND["run_command"]([tool])[0] != 0


@pytest.fixture()
def report_reader(monkeypatch):
    """Only the wire adapter runs here. The native harness exercises real GTK."""
    import sys
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace(require_version=lambda *args: None))
    monkeypatch.setitem(sys.modules, "gi.repository",
                        SimpleNamespace(Gdk=None, Gio=None, GLib=None, Gtk=None, Pango=None))
    return runpy.run_path(str(Path(__file__).resolve().parents[1]/"assets/ming_compat_report27.py"))


def test_frontend_accepts_only_known_states_and_displays_no_extraneous_fields(report_reader):
    report = synthetic()[0].report()
    report["checks"]["cpu"]["untrusted"] = LEAK
    report["new_diagnostic"] = LEAK
    sections = report_reader["_rows"](report)
    assert LEAK not in str(sections)
    assert sum(len(group) for _, group in sections) == 14
    report["checks"]["cpu"]["state"] = "success-by-default"
    with pytest.raises(ValueError):
        report_reader["_rows"](report)


@pytest.mark.parametrize("cause", ["cancel", "deadline"])
def test_frontend_cancel_or_timeout_terminates_only_its_local_probe_group(report_reader, monkeypatch, cause):
    import os
    import threading
    import time

    stopped = []
    cancel = threading.Event()
    clock = iter((0.0, 0.1, 15.0))

    class Child:
        pid = 87654

        def __init__(self, command, **options):
            assert command == ["/usr/local/bin/ming-hardware-status", "report", "--json"]
            assert options["start_new_session"] and options["stderr"] == subprocess.DEVNULL

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def communicate(self, timeout):
            if cause == "cancel":
                cancel.set()
            raise subprocess.TimeoutExpired(["probe"], timeout)

    monkeypatch.setattr(subprocess, "Popen", Child)
    monkeypatch.setattr(os, "killpg", lambda pid, _signal: stopped.append(pid))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError):
        report_reader["_read_report"](cancel)
    assert stopped == [Child.pid]
