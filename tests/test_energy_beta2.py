"""Isolated power page checks. All devices, commands and profiles are synthetic."""
import importlib.util
import os
from pathlib import Path
import subprocess
import threading
import time
from unittest.mock import Mock

import pytest


SPEC = importlib.util.spec_from_file_location(
    "test_energy_page", Path(__file__).resolve().parents[1] / "assets/ming_energy27.py")
energy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(energy)

THREE = """
  performance:
    CpuDriver: intel_pstate
    Degraded: high-operating-temperature
* balanced:
    PlatformDriver: platform_profile
  power-saver:
    Driver: multiple
"""
TWO = "* balanced:\n  Driver: placeholder\n  power-saver:\n  Driver: placeholder\n"


class Profiles:
    def __init__(self, data=THREE):
        self.data = data
        self.current = "balanced"
        self.calls = []
        self.fail = False
        self.ignore = False

    def __call__(self, *args):
        self.calls.append(args)
        if args == ("list",):
            return 0, self.data, ""
        if args == ("get",):
            return 0, self.current + "\n", ""
        assert len(args) == 2 and args[0] == "set" and args[1] in energy.PROFILES
        if self.fail:
            return 1, "", "GDBus.Error:org.freedesktop.DBus.Error.AccessDenied"
        if not self.ignore:
            self.current = args[1]
        return 0, "", ""


def supply(root, name, kind, **fields):
    node = root / name
    node.mkdir(exist_ok=True)
    fields["type"] = kind
    for key, value in fields.items():
        (node / key).write_text(str(value) + "\n")
    return node


def test_only_available_modes_are_present_and_reads_never_write():
    runner = Profiles(TWO + "  developer:\n    Degraded: yes\n")
    state = energy.read_profiles(runner)
    assert state["active"] == "balanced" and not state["error"]
    assert list(state["options"]) == ["power-saver", "balanced"]
    assert not state["options"]["power-saver"]["reason"]
    assert runner.calls == [("list",), ("get",)]
    assert energy.change_profile("performance", runner)["error"]
    assert not energy.change_profile("balanced", runner)["error"]
    with pytest.raises(ValueError):
        energy.change_profile("balanced --other", runner)
    assert all(call[0] != "set" for call in runner.calls)


def test_inhibition_is_distinct_from_performance_degradation():
    runner = Profiles()
    option = energy.read_profiles(runner)["options"]["performance"]
    assert not option["blocked"] and "温度" in option["reason"]
    runner.data = THREE.replace("Degraded: high-operating-temperature", "Inhibited: lap-detected")
    state = energy.change_profile("performance", runner)
    assert state["options"]["performance"]["blocked"]
    assert "腿" in state["error"] and all(args[0] != "set" for args in runner.calls)
    runner.data = runner.data.replace("Inhibited: lap-detected", "Inhibited: no")
    state = energy.change_profile("performance", runner)
    assert not state["error"] and state["active"] == "performance"
    assert runner.calls[-3:] == [("set", "performance"), ("list",), ("get",)]


def test_no_false_success_on_denial_and_mismatched_readback():
    runner = Profiles()
    runner.fail = True
    state = energy.change_profile("power-saver", runner)
    assert state["active"] == "balanced" and "权限" in state["error"]
    assert runner.calls[-1] == ("get",)
    runner.fail, runner.ignore = False, True
    state = energy.change_profile("power-saver", runner)
    assert state["active"] == "balanced" and "未按预期" in state["error"]
    runner.current = "unknown"
    assert energy.read_profiles(runner)["active"] is None
    assert not energy.read_profiles(lambda *_: (127, "", ""))["options"]
    assert energy.read_profiles(lambda *_: (0, "", ""))["error"]


@pytest.mark.parametrize("exc,code", [(FileNotFoundError(), 127), (PermissionError(), 126),
                                     (subprocess.TimeoutExpired("test", 4), 124)])
def test_missing_tool_and_timeouts_do_not_try_other_commands(monkeypatch, exc, code):
    command = Mock(side_effect=exc)
    monkeypatch.setattr(energy.subprocess, "run", command)
    assert energy.run_profile("list")[0] == code
    command.assert_called_once()
    assert command.call_args.args[0] == ["/usr/bin/powerprofilesctl", "list"]
    assert command.call_args.kwargs["env"]["LC_ALL"] == "C"


def test_multi_battery_health_cycles_and_external_supply(tmp_path):
    supply(tmp_path, "AC", "Mains", online=0)
    supply(tmp_path, "BAT0", "Battery", status="Discharging", energy_full=40000,
           energy_full_design=50000, energy_now=4000, cycle_count=0)
    supply(tmp_path, "BAT1", "Battery", status="Discharging", capacity=5, charge_full=3000,
           charge_full_design=4000, cycle_count=73)
    supply(tmp_path, "mouse", "Battery", scope="Device", capacity=0)
    supply(tmp_path, "absent", "Battery", present=0)
    info = energy.read_supplies(tmp_path)
    a, b = info["batteries"]
    assert (a["percent"], a["health"], a["cycles"]) == (10, 80, 0)
    assert (b["percent"], b["health"], b["cycles"]) == (5, 75, 73)
    assert info["external"] is False and energy.supply_title(info) == "正在使用电池"
    assert "电池 2 电量极低" in energy.low_battery_notice(info)
    supply(tmp_path, "C", "USB_PD", online=1)
    info = energy.read_supplies(tmp_path)
    assert info["external"] and energy.supply_title(info) == "已接通外部电源"
    assert not energy.low_battery_notice(info)


def test_missing_or_incompatible_telemetry_is_not_zero(tmp_path):
    assert energy.read_supplies(tmp_path / "missing")["error"]
    assert energy.read_supplies(tmp_path) == dict(batteries=[], external=None, error="")
    supply(tmp_path, "BAT0", "Battery", status="Not charging", capacity="101",
           charge_full=400, energy_full_design=50000, cycle_count=-1)
    info = energy.read_supplies(tmp_path)
    item, = info["batteries"]
    assert item["percent"] is None and item["health"] is None and item["cycles"] is None
    assert item["status"] == "未在充电"
    assert "未提供" in energy.battery_details(item) and not energy.low_battery_notice(info)
    supply(tmp_path, "BAT0", "Battery", capacity_level="Low")
    assert "偏低" in energy.low_battery_notice(energy.read_supplies(tmp_path))
    supply(tmp_path, "BAT0", "Battery", status="Charging", capacity=5)
    assert not energy.low_battery_notice(energy.read_supplies(tmp_path))


@pytest.mark.parametrize("level,warning", [(0, "极低"), (5, "极低"), (6, "偏低"),
                                           (15, "偏低"), (16, ""), (100, "")])
def test_low_battery_boundaries(tmp_path, level, warning):
    supply(tmp_path, "BAT0", "Battery", status="Discharging", capacity=level)
    info = energy.read_supplies(tmp_path)
    assert info["batteries"][0]["percent"] == level
    notice = energy.low_battery_notice(info)
    if warning:
        assert warning in notice
    else:
        assert not notice


def test_background_probe_does_not_dispatch_when_page_is_hidden(tmp_path):
    page = energy.EnergyPage.__new__(energy.EnergyPage)
    page.generation, page.timer, page.busy = 0, 1, False
    page.runner, page.root = Profiles(), tmp_path
    page._sensitivity = Mock()
    page._show_modes = Mock()
    notified = threading.Event()
    page.GLib = Mock(PRIORITY_DEFAULT=0)
    page.GLib.idle_add.side_effect = lambda *_args, **_kwargs: notified.set()
    page._start()
    assert notified.wait(3)
    assert page.runner.calls == [("list",), ("get",)]
    page._unmap()
    call = page.GLib.idle_add.call_args
    assert call.kwargs == {"priority": 0}
    call.args[0](*call.args[1:])
    page._show_modes.assert_not_called()
    page._start()
    assert len(page.runner.calls) == 2


@pytest.mark.skipif(os.getenv("MING_SETTINGS_GTK_SMOKE") != "1" or not os.getenv("DISPLAY"),
                    reason="only run under an isolated GTK display")
def test_page_on_small_display_uses_only_synthetic_endpoints(tmp_path, monkeypatch):
    for key in ("HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk, GLib
    Adw.init()
    runner = Profiles(TWO)
    root = tmp_path / "power_supply"
    root.mkdir()
    supply(root, "BAT0", "Battery", status="Discharging", capacity=14, cycle_count=200,
           energy_full=41000, energy_full_design=45000)
    supply(root, "BAT1", "Battery", status="Full", capacity=100)
    window = Gtk.Window(default_width=426, default_height=550)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
    window.set_child(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))
    page = energy.EnergyPage(window, box, runner=runner, root=root)

    def wait(condition):
        until = time.monotonic() + 5
        while not condition() and time.monotonic() < until:
            GLib.MainContext.default().iteration(False)
            time.sleep(.004)
        assert condition()

    try:
        assert not runner.calls
        window.present()
        wait(lambda: page.active == "balanced" and bool(page.battery_rows[0].get_width()))
        assert len(page.battery_rows) == 2 and page.low.get_revealed()
        assert set(page.mode_rows) == {"balanced", "power-saver"}
        assert runner.calls == [("list",), ("get",)]
        for _, button in page.mode_rows.values():
            ok, rect = button.compute_bounds(window)
            assert ok and 0 <= rect.get_x() < rect.get_x() + rect.get_width() <= window.get_width()
        page.mode_rows["power-saver"][1].emit("clicked")
        wait(lambda: page.active == "power-saver")
        assert runner.calls.count(("set", "power-saver")) == 1
        supply(root, "BAT0", "Battery", present=0)
        supply(root, "BAT1", "Battery", present=0)
        page.refresh.emit("clicked")
        wait(lambda: not page.busy)
        assert not page.batteries.get_visible() and not page.low.get_revealed()
        assert "未检测到" in page.summary.get_text()
        assert runner.calls.count(("set", "power-saver")) == 1
        window.set_visible(False)
        wait(lambda: page.timer is None)
    finally:
        window.destroy()
