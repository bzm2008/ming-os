"""No /sys access, real audio commands, display probes or X server required."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]
from levels27_acceptance import SimulatedAudio, hotkeys
from ming_shell import levels27 as levels


class Sound(unittest.TestCase):
    def setUp(self):
        self.fake = SimulatedAudio()

    def test_exact_level_then_mute_roundtrip_and_no_duplicate_write(self):
        for percent in (0, 25, 75):
            before = levels.volume(self.fake)
            for _ in range(2):
                state = levels.write_control("volume", percent, self.fake, before["target"])
                self.assertTrue(state["ok"], state)
                self.assertEqual(percent, state["level"])
        self.assertEqual(3, len(self.fake.writes))
        for expected in (True, False):
            state = levels.write_control("volume", None, self.fake, toggle=True)
            self.assertTrue(state["ok"])
            self.assertEqual(expected, state["muted"])
            self.assertEqual(75, state["level"])

    def test_missing_or_private_output_name_is_not_displayed(self):
        for raw in (None, "", " (null) ", "null", "N/A", "unDEFINED"):
            self.assertEqual("模拟音频", levels.output_name(
                "alsa_output.pci.analog-stereo", "analog-output", raw, {}))
            self.assertEqual("耳机", levels.output_name("alsa_output", "analog-output-headphones", raw, {}))
        self.assertEqual("蓝牙音频", levels.output_name("bluez_output.AA_BB_CC_DD_EE_FF", "",
                                                   "AA:BB:CC:DD:EE:FF", {}))
        self.assertEqual("USB 音频", levels.output_name("usb-audio", "", "usb-audio", {}))
        self.assertEqual("客厅音箱", levels.output_name("s", "", "(null)", {"device.description":"客厅音箱"}))
        self.assertEqual("耳机 · 桌面声卡", levels.output_name("s", "headset", "桌面声卡", {}))

    def test_no_hotkey_guess_with_missing_default_or_auto_null(self):
        run = Mock(return_value=(1, ""))
        self.assertFalse(levels.write_control("volume", None, run, delta=5)["ok"])
        self.assertFalse(any("set-" in str(args) for args in run.call_args_list))
        self.fake.name = "auto_null"
        self.assertFalse(levels.write_control("volume", None, self.fake, toggle=True)["ok"])
        self.assertFalse(self.fake.writes)

    def test_verbose_model_kept_in_plain_text_with_short_active_connector(self):
        import json
        model = "82801FB/FBM/FR/FW/FRW (ICH6 Family) High Definition Audio Controller (Stereo)"
        def run(argv):
            if argv[1] == "get-default-sink":
                return 0, "alsa_output.pci.analog-stereo"
            return 0, json.dumps([dict(index=19, name="alsa_output.pci.analog-stereo", description=model,
                                       active_port={"name": "analog-output-lineout"}, mute=False,
                                       volume={"left": {"value_percent": "42%"}})])
        state = levels.volume(run)
        self.assertEqual(("线路输出", model, 42), (state["label"], state["description"], state["level"]))
        self.assertEqual("耳机", levels.output_name("sink", "analog-output-headphones", model, {}))
        self.assertEqual("HDMI 音频", levels.output_name("hdmi", "hdmi-output-0", model, {}))
        self.assertEqual("扬声器", levels.output_name("built-in", "analog-output-speaker", model, {}))
        self.assertEqual("", levels._device_description("sink", "bluez_output.01_23_45_67_89_ab", {}))
        self.assertEqual("", levels._device_description("sink", "120", {}))
        self.assertEqual("可见 型号", levels._device_description("sink", "可见\u202e\n型号", {}))

    def test_route_only_change_updates_panel_once_without_writing_or_an_osd(self):
        events, adjusted = [], []
        watcher = levels.AudioRoutes(self.fake, report=adjusted.append, route_changed=events.append)
        watcher.observe()
        watcher.observe()
        self.assertFalse(events)
        self.fake.port = "analog-output-headphones"
        watcher.observe()
        watcher.observe()
        self.assertEqual(["耳机"], [state["label"] for state in events])
        self.fake.index += 1
        watcher.observe()
        self.assertEqual(2, len(events))
        self.assertNotEqual(events[0]["target"], events[1]["target"])
        self.assertFalse(self.fake.writes or adjusted)

    def test_guard_lowering_has_one_notification(self):
        events, adjusted = [], []
        watcher = levels.AudioRoutes(self.fake, report=adjusted.append, route_changed=events.append)
        self.fake.level = 93
        watcher.observe()
        self.fake.port = "analog-output-headphones"
        watcher.observe()
        watcher.observe()
        self.assertEqual([35], [r["level"] for r in adjusted])
        self.assertFalse(events)

    def test_stale_drag_cannot_cross_ports_or_server_restart(self):
        original = levels.volume(self.fake)
        for index, port in ((27, "analog-output-headphones"), (93, self.fake.port)):
            self.fake.index, self.fake.port = index, port
            state = levels.write_control("volume", 95, self.fake, original["target"])
            self.assertFalse(state["ok"])
            self.assertIn("切换", state["reason"])
        self.assertEqual([], self.fake.writes)

    def test_mid_write_default_change_never_unmutes_new_device(self):
        self.fake.muted = True

        def switching(argv):
            result = self.fake(argv)
            if argv[1] == "set-sink-volume":
                self.fake.name = "bluez_output.A"
                self.fake.index = 10
                self.fake.level = 20
            return result

        state = levels.write_control("volume", 90, switching)
        self.assertFalse(state["ok"])
        self.assertEqual(20, state["level"])
        self.assertTrue(state["muted"])
        self.assertEqual([["pactl", "set-sink-volume", "27", "90%"]], self.fake.writes)

    def test_inherited_high_speaker_level_reduced_once_and_never_unmutes(self):
        self.fake.level = 95
        self.fake.muted = True
        watch = levels.AudioRoutes(self.fake)
        watch.observe()
        self.fake.port = "analog-output-headphones"
        watch.observe()
        watch.observe()
        self.assertEqual(35, self.fake.level)
        self.assertEqual(1, len(self.fake.writes))
        self.assertTrue(self.fake.muted)
        self.fake.level = 18
        watch.observe()
        self.fake.level = 81
        self.fake.port = "analog-output-speaker"
        watch.observe()
        self.fake.port = "analog-output-headphones"
        watch.observe()
        self.assertEqual(18, self.fake.level)
        self.assertEqual(2, len(self.fake.writes))

    def test_bluetooth_and_hdmi_keep_their_own_level(self):
        watch = levels.AudioRoutes(self.fake)
        for name, value in (("speaker", 85), ("bluez_output.1", 23), ("hdmi", 84)):
            self.fake.name = name
            self.fake.level = value
            watch.observe()
            self.assertEqual(value, self.fake.level)
        self.assertEqual([], self.fake.writes)


class Display(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.light = self.root / "backlight"
        self.light.mkdir()
        self.drm = self.root / "drm"
        self.drm.mkdir()
        self.runner = Mock(side_effect=AssertionError("unrequested command"))

    def add(self, name="panel", maximum=100, raw=40, kind="raw"):
        node = self.light / name
        node.mkdir()
        for filename, value in (("type", kind), ("max_brightness", maximum), ("brightness", raw)):
            (node / filename).write_text(str(value))
        return node

    def connect(self, name="card1-HDMI-A-1", bus=12):
        output = self.drm / name
        output.mkdir()
        (output / "status").write_text("connected")
        (output / "edid").write_bytes(b"mock-edid")
        device = self.root / f"i2c-{bus}"
        device.mkdir()
        (output / "ddc").symlink_to(device)
        return output

    def write(self, value, expected=None):
        return levels.write_control("brightness", value, self.runner, expected, fs_root=self.light)

    def test_hotkeys_step_once_even_when_rename_seen_twice(self):
        self.add()
        hotkeys(self.light, SimulatedAudio())

    def test_no_device_or_disconnected_panel_does_not_guess(self):
        self.assertFalse(self.write(50)["ok"])
        self.add()
        panel = self.connect("card0-eDP-1")
        (panel / "status").write_text("disconnected")
        self.assertFalse(self.write(50)["ok"])
        self.runner.assert_not_called()

    def test_association_beats_lexical_order_kind_and_maximum(self):
        first = self.add("aaa_other", 200, 80)
        connected = self.connect("card1-eDP-1")
        node = self.add("zzz_panel", kind="platform")
        (node / "device").symlink_to(connected)
        before = levels.backlight(self.light)
        self.assertEqual("zzz_panel", before["device"])
        actual = self.write(0, before["target"])
        self.assertTrue(actual["ok"])
        self.assertEqual(5, actual["level"])
        self.assertEqual("80", (first / "brightness").read_text())
        self.assertEqual("5", (node / "brightness").read_text())
        (node / "brightness").unlink()
        self.assertFalse(self.write(90, before["target"])["ok"])
        self.assertEqual("80", (first / "brightness").read_text())

    def test_coarse_hardware_has_a_visible_floor_and_actually_steps(self):
        self.add(maximum=4, raw=2)
        state = levels.write_control("brightness", None, self.runner, fs_root=self.light, delta=-10)
        self.assertEqual(25, state["level"])
        self.assertEqual(25, self.write(1)["level"])
        self.assertEqual(1, self.write(0)["raw"])

    def test_permission_fallback_uses_active_logind_session_and_same_readback(self):
        node = self.add("intel_backlight")
        self.add("acpi_video0", kind="firmware")

        def logind(argv):
            self.assertEqual(["busctl", "--system", "call", "org.freedesktop.login1",
                              "/org/freedesktop/login1/session/auto", "org.freedesktop.login1.Session",
                              "SetBrightness", "ssu", "backlight", "intel_backlight", "60"], argv)
            (node / "brightness").write_text("60")
            return 0, ""

        self.runner.side_effect = logind
        with patch.object(levels.os, "open", side_effect=PermissionError()):
            result = self.write(60)
            self.assertEqual(60, result["level"])
            self.assertEqual("logind", result["backend"])
            self.assertEqual(60, self.write(60)["level"])
        self.runner.assert_called_once()

    def test_logind_denial_does_not_retry_other_backends_or_change_device(self):
        node = self.add("intel_backlight")
        alternative = self.add("acpi_video0", kind="firmware")
        self.runner.side_effect = None
        self.runner.return_value = (1, "Session is not in foreground, refusing.")
        with patch.object(levels.os, "open", side_effect=PermissionError()):
            result = self.write(60)
        self.assertFalse(result["ok"])
        self.assertEqual("logind", result["backend"])
        self.assertEqual(40, result["level"])
        self.assertEqual("40", (node / "brightness").read_text())
        self.assertEqual("40", (alternative / "brightness").read_text())
        self.runner.assert_called_once()

    def test_missing_busctl_only_falls_back_to_same_brightnessctl_target(self):
        node = self.add("intel_backlight")

        def command(argv):
            if argv[0] == "busctl":
                return 127, ""
            self.assertEqual(["brightnessctl", "--class=backlight", "--device=intel_backlight", "set", "61"], argv)
            (node / "brightness").write_text("61")
            return 0, ""

        self.runner.side_effect = command
        with patch.object(levels.os, "open", side_effect=PermissionError()):
            result = self.write(61)
        self.assertTrue(result["ok"])
        self.assertEqual("brightnessctl", result["backend"])
        self.assertEqual(2, self.runner.call_count)

    def test_logind_success_with_unchanged_physical_readback_is_not_reported_successful(self):
        node = self.add("intel_backlight")
        (node / "actual_brightness").write_text("40")

        def command(_argv):
            (node / "brightness").write_text("60")
            return 0, ""

        self.runner.side_effect = command
        with patch.object(levels.os, "open", side_effect=PermissionError()):
            result = self.write(60)
        self.assertFalse(result["ok"])
        self.assertEqual(40, result["level"])
        self.assertEqual(60, result["requested_raw"])
        self.runner.assert_called_once()

    def test_ddc_only_on_request_single_bus_with_hotplug_guard(self):
        output = self.connect()
        self.connect("card1-DP-2", 14)
        with patch.object(levels.subprocess, "run", self.runner):
            port = next(p for p in levels.external_ports(self.drm) if p["bus"] == "12")
        self.runner.assert_not_called()
        self.runner.side_effect = [(0, "VCP 10 C 10 50"), (0, ""), (0, "VCP 10 C 23 50")]
        actual = levels.ddc(port, 46, self.runner, self.drm)
        self.assertEqual(46, actual["level"])
        self.assertEqual(["ddcutil", "--bus", "12", "setvcp", "10", "23"],
                         self.runner.call_args_list[1].args[0])
        (output / "edid").write_bytes(b"different")
        self.assertFalse(levels.ddc(port, 99, self.runner, self.drm)["ok"])
        self.assertEqual(3, self.runner.call_count)

    def test_ddc_unsupported_missing_tool_and_permission_never_write(self):
        self.connect()
        port = levels.external_ports(self.drm)[0]
        for rc, text in ((0, "VCP 10 ERR"), (127, ""), (1, "Permission denied")):
            run = Mock(return_value=(rc, text))
            result = levels.ddc(port, 55, run, self.drm)
            self.assertFalse(result["ok"])
            self.assertIn("实体键", result["reason"])
            run.assert_called_once()

    def test_software_dimming_is_explicit_scoped_reversible_and_clone_safe(self):
        self.connect()
        port = levels.external_ports(self.drm)[0]
        status = "HDMI-1 connected primary 1366x768+0+0\n Brightness: %s\n CRTC: 1\n"
        bright, dark = status % "1.0", status % "0.45"
        self.runner.side_effect = [(0, bright), (0, ""), (0, dark),
                                   (0, dark), (0, ""), (0, bright),
                                   (0, bright + bright.replace("HDMI-1", "eDP-1"))]
        self.assertEqual(45, levels.software(port, 45, self.runner, self.drm)["level"])
        self.assertEqual(100, levels.software(port, 100, self.runner, self.drm)["level"])
        self.assertFalse(levels.software(port, 50, self.runner, self.drm)["ok"])
        self.assertEqual(["xrandr", "--output", "HDMI-1", "--brightness", "1.00"],
                         self.runner.call_args_list[4].args[0])
        self.assertEqual(7, self.runner.call_count)
