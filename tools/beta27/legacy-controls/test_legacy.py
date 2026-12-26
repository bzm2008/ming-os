"""Run with python3 -B -m unittest discover -s tools/beta27/legacy-controls."""
import ast
import hashlib
from pathlib import Path
import re
import subprocess
import unittest
from unittest.mock import Mock, patch

import adapter
import guest
import old_controls
import rehearse


class Checks(unittest.TestCase):
    def test_identity(self):
        build = dict(version=guest.VERSION, source_commit=guest.COMMIT, iso_sha256=None,
                     build_id="2645-preview1-f2da76cb7785-20261219T120836Z")
        guest.identity(build, guest.VERSION, "A")
        for change, slot in (({}, "B"), ({"version": "26.4.5-preview.2"}, "A"),
                             ({"source_commit": "a"*40}, "A"), ({"build_id": "arbitrary"}, "A")):
            with self.assertRaises(RuntimeError):
                guest.identity({**build, **change}, guest.VERSION, slot)

    def test_reject_non_lab(self):
        with patch.object(guest.Path, "read_text", return_value="QEMU"), patch.object(guest, "run") as run:
            with self.assertRaises(RuntimeError):
                guest.guard()
            run.assert_not_called()

    def test_manual_and_unknown_cannot_activate_service(self):
        clock = Mock(ClockError=RuntimeError)
        for state in ("manual", "unsupported", "dbus_unavailable"):
            clock.snapshot.return_value = {"automatic": False, "state": state}
            self.assertEqual(adapter.handle(clock, ["event"]), 0)
            with self.assertRaises(RuntimeError):
                adapter.handle(clock, ["sync"])
        self.assertEqual(adapter.handle(clock, ["on"]), 2)
        clock.main.assert_not_called()

    def test_events_and_old_settings_contract(self):
        clock = Mock()
        clock.snapshot.return_value = {"automatic": True, "state": "waiting_network"}
        adapter.handle(clock, ["event"])
        clock.main.assert_called_once_with(["event"])
        for state in ("synced", "manual", "unsupported", "checking", "waiting_server", "service_inactive",
                      "waiting_network", "dbus_unavailable"):
            result = adapter.legacy({"state": state, "synchronized": state == "synced"})
            self.assertIn(result["state"], {"synced", "failed", "service_inactive", "waiting_network",
                                            "dbus_unavailable"})
            self.assertEqual(result["synchronized"], state == "synced")

    def test_reject_guest_extra_fields(self):
        g = Mock()
        g.realpath.side_effect = lambda value: value
        g.filesize.return_value = 100
        g.read_file.return_value = b'{"passed":true,"unknown":"invalid"}'
        with self.assertRaises(RuntimeError):
            rehearse.report_from(g)

    def test_service_setup_only_in_overlay(self):
        g = Mock()
        g.realpath.side_effect = lambda value: value
        g.exists.return_value = False
        g.is_symlink.return_value = False
        g.checksum.side_effect = lambda algo, path: guest.PINS.get(path, "sample")
        with patch.object(rehearse, "identity"), patch.object(rehearse, "json"):
            rehearse.stage(g, Path(__file__), "sample")
        writes = dict(call.args for call in g.write.call_args_list)
        self.assertNotIn(guest.HELPER, writes)
        self.assertNotIn(guest.DISPATCH, writes)
        self.assertIn(b"NTP=\nNTP=192.0.2.123\nFallbackNTP=\n", writes[rehearse.LOCAL_TIME])
        self.assertGreater(Path(rehearse.LOCAL_TIME).name, "ming-ntp.conf")
        g.exists.return_value = True
        with patch.object(rehearse, "identity"), patch.object(rehearse, "json"), self.assertRaises(RuntimeError):
            rehearse.stage(g, Path(__file__), "sample")


class Historical(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def historical(path):
            return subprocess.check_output(["git", "show", guest.COMMIT + ":" + path], cwd=rehearse.ROOT,
                                           stderr=subprocess.DEVNULL).decode()

        try:
            base = historical("modules/01_base.sh")
        except subprocess.CalledProcessError:
            raise unittest.SkipTest("old object absent from shallow checkout")
        cls.files = {target: historical("assets/" + Path(target).name + ".py")
                     for target in (guest.DEVICE, guest.SETTINGS, guest.TASKBAR)}
        for target, tag in ((guest.HELPER, "MINGTIMESYNC"), (guest.DISPATCH, "MINGTIMEDISPATCH")):
            cls.files[target] = base.split("'" + tag + "'\n")[1].split("\n" + tag + "\n")[0] + "\n"
        for path, data in cls.files.items():
            guest.check(hashlib.sha256(data.encode()).hexdigest() == guest.PINS[path])

    def test_old_desktop_links(self):
        findings = old_controls.analyse(*(self.files[p] for p in (guest.SETTINGS, guest.TASKBAR, guest.DEVICE)))
        self.assertTrue(findings["sound_link_without_alias"] and findings["display_link_registered"])
        self.assertTrue(findings["device_writers_present"])
        self.assertFalse(findings["settings_calls_volume"] or findings["settings_calls_brightness"])

    def test_legacy_timed_out_despite_success_code(self):
        # Inspect the real function. The fake PATH, synthetic loop counter and
        # function stubs guarantee no external command, clock, network or lock.
        helper = self.files[guest.HELPER]
        body = helper[helper.index("    if ! nm-online"):helper.index("\n}\n\ncase ")]
        body = body.replace("SECONDS", "ticks")
        script = """PATH=
ticks=0
nm-online() { return 0; }
timeout() { echo "$*"; }
read_timedatectl() { echo no; }
sleep() { ticks=$((ticks + $1)); }
log() { echo "$*"; }
sync_test() {
""" + body + "\n}\nsync_test\n"
        # macOS Bash 3 does not support the case conversion operator.
        output = subprocess.check_output(["/bin/bash", "--noprofile", "--norc", "-c",
                                          script.replace("synchronized,,", "synchronized")],
                                         timeout=3, env={}, universal_newlines=True)
        self.assertIn("timedatectl set-ntp true", output)
        self.assertIn("still waiting after 45 seconds", output)

    def test_legacy_device_reproduction(self):
        # Compile just these historical methods with no live DeviceController,
        # subprocess, sysfs or X11 access. All hardware responses are synthetic.
        methods = {"_wpctl_volume", "_read_volume", "_control_result", "set_volume", "set_brightness",
                   "_physical_brightness_status"}
        old = ast.parse(self.files[guest.DEVICE])
        functions = [node for node in old.body if isinstance(node, ast.FunctionDef) and node.name in {
            "brightnessctl_levels", "brightnessctl_readback_matches_request", "parse_percent", "clamp_percent",
            "volume_readback_matches_request"}]
        device = next(node for node in old.body if isinstance(node, ast.ClassDef) and node.name == "DeviceController")
        device.body = [node for node in device.body if isinstance(node, ast.FunctionDef) and node.name in methods]
        namespace = {"re": re}
        exec(compile(ast.Module(body=functions+[device], type_ignores=[]), "legacy-test", "exec"), namespace)
        backend = namespace["DeviceController"]()
        backend._can_run = lambda name: True
        backend._has_backlight = lambda: True
        calls = []

        def fake(command):
            calls.append(command)
            if command[0] == "brightnessctl":
                return 0, "intel_backlight,backlight,11,73%,15", ""
            if command[0] == "wpctl" and command[1] == "set-mute":
                return 1, "", "output changed"
            return 0, "level 70%", ""
        backend._run = fake
        # 70% of 15 rounds to 11. The old final-percent-only parser rejects this layout.
        self.assertFalse(backend.set_brightness(70)["ok"])
        self.assertTrue(backend.set_volume(70)["ok"])
        self.assertIn(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "70%"], calls)
        self.assertIn(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "70%"], calls)


if __name__ == "__main__":
    unittest.main()
