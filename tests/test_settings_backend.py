import importlib.util
import ast
import json
import pathlib
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND_PATH = ROOT / "assets" / "ming-settings-backend.py"
SETTINGS_PATH = ROOT / "assets" / "ming-settings.py"


def load_backend():
    spec = importlib.util.spec_from_file_location("ming_settings_backend", BACKEND_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeRunner:
    def __init__(self):
        self.values = {}
        self.calls = []
        self.picom_command = ""
        self.default_sink = "alsa_output.pci"
        self.default_source = "alsa_input.pci"
        self.sinks = "0\talsa_output.pci\tmodule\ts16le\tRUNNING"
        self.default_apps = {
            "default-web-browser": "browser.desktop",
            "x-scheme-handler/mailto": "mail.desktop",
            "inode/directory": "files.desktop",
        }
        self.ignore_pkill = False

    def __call__(self, argv, timeout=8):
        self.calls.append(list(argv))
        if argv[0] == "xfconf-query":
            channel = argv[argv.index("-c") + 1]
            prop = argv[argv.index("-p") + 1]
            key = (channel, prop)
            if "-r" in argv:
                self.values.pop(key, None)
                return 0, "", ""
            if "-s" in argv:
                self.values[key] = argv[argv.index("-s") + 1]
                return 0, "", ""
            return 0, str(self.values.get(key, "")), ""
        if argv[:3] == ["pgrep", "-a", "-x"]:
            return ((0, "123 " + self.picom_command, "") if self.picom_command
                    else (1, "", ""))
        if argv[:2] == ["pkill", "-x"]:
            if not self.ignore_pkill:
                self.picom_command = ""
            return 0, "", ""
        if argv[:3] == ["pactl", "list", "short"]:
            if argv[3] == "sinks":
                return 0, self.sinks, ""
            return 0, (
                "0\talsa_input.pci\tmodule\ts16le\tRUNNING\n"
                "1\talsa_output.pci.monitor\tmodule\ts16le\tIDLE"
            ), ""
        if argv[:2] == ["pactl", "get-default-sink"]:
            return 0, self.default_sink, ""
        if argv[:2] == ["pactl", "get-default-source"]:
            return 0, self.default_source, ""
        if argv[:2] == ["pactl", "set-default-sink"]:
            self.default_sink = argv[2]
            return 0, "", ""
        if argv[:2] == ["pactl", "set-default-source"]:
            self.default_source = argv[2]
            return 0, "", ""
        if argv[:3] == ["xdg-settings", "get", "default-web-browser"]:
            return 0, self.default_apps["default-web-browser"], ""
        if argv[:3] == ["xdg-settings", "set", "default-web-browser"]:
            self.default_apps["default-web-browser"] = argv[3]
            return 0, "", ""
        if argv[:3] == ["xdg-mime", "query", "default"]:
            return 0, self.default_apps[argv[3]], ""
        if argv[:2] == ["xdg-mime", "default"]:
            self.default_apps[argv[3]] = argv[2]
            return 0, "", ""
        if argv[:2] == ["gsettings", "get"]:
            return 0, str(self.values.get(tuple(argv[1:3]), "1.0")), ""
        if argv[:2] == ["gsettings", "set"]:
            self.values[tuple(argv[1:3])] = argv[3]
            return 0, "", ""
        return 127, "", "missing"


class SettingsBackendTests(unittest.TestCase):
    def setUp(self):
        self.module = load_backend()
        self.runner = FakeRunner()
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.backend = self.module.SettingsBackend(
            runner=self.runner,
            spawner=self._spawn,
            home=pathlib.Path(self.tempdir.name),
            system_autostart_dirs=(),
            application_dirs=(),
        )

    def _spawn(self, argv):
        self.runner.picom_command = " ".join(argv)
        return object()

    def _settings_payload(self):
        """读回 `~/.config/ming/settings.json` 的原始 JSON（验证嵌套键落盘）。"""
        path = pathlib.Path(self.tempdir.name) / ".config/ming/settings.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_rejects_out_of_range_value_without_running_command(self):
        result = self.backend.set_value("dock_icon_size", 200)
        self.assertFalse(result["ok"])
        self.assertIn("32", result["error"])
        self.assertEqual([], self.runner.calls)

    def test_focus_mode_writes_nested_desktop_settings(self):
        """`focus_mode` 写进 `settings.json` 的嵌套 `desktop.window_focus`。

        这条原先断言的是"用 xfconf 的 bool 属性类型写 /general/click_to_focus" ——
        那正是本次要修的缺陷：`xfconf-query` 随 Xfce 一起移除了，读它必然
        `No such file or directory`，用户在设置里改焦点模式什么都不会发生。
        """
        before = len(self.runner.calls)
        result = self.backend.set_value("focus_mode", "click")
        self.assertTrue(result["ok"])
        self.assertEqual("click", result["value"])
        payload = self._settings_payload()
        self.assertEqual("click", payload["desktop"]["window_focus"])
        # 全程零外部命令调用（xfconf-query / gsettings 都不该被碰）
        self.assertEqual(before, len(self.runner.calls))

    def test_dock_icon_size_writes_nested_dock_settings(self):
        """`dock_icon_size` 写进嵌套 `dock.icon_size`，**不再写 plank 的 keyfile**。

        这条原先断言 `IconSize=64` 出现在 `~/.config/plank/dock1/settings` ——
        Plank 已随换栈移除，那个文件永远不存在，写入必然失败。
        """
        before = len(self.runner.calls)
        result = self.backend.set_value("dock_icon_size", 64)
        self.assertTrue(result["ok"])
        self.assertEqual(64, result["value"])
        self.assertEqual(64, self._settings_payload()["dock"]["icon_size"])
        self.assertFalse((pathlib.Path(self.tempdir.name)
                          / ".config/plank/dock1/settings").exists())
        self.assertEqual(before, len(self.runner.calls))

    def test_xfconf_setting_is_written_and_read_back(self):
        """名字保留（外部可能引用），但语义已改成原生嵌套键往返。"""
        result = self.backend.set_value("focus_mode", "follows")
        self.assertTrue(result["ok"])
        self.assertEqual("follows", result["value"])
        self.assertEqual("follows", self.backend.get_value("focus_mode")["value"])

    def test_all_native_settings_roundtrip_without_external_commands(self):
        """7 个从 xfconf/gsettings/plank 迁过来的键：写 → 读回，全程零外部命令。"""
        cases = [
            ("focus_mode", "follows"),
            ("window_raise_delay", 350),
            ("notification_dnd", True),
            ("notification_history_size", 120),
            ("dock_icon_size", 56),
            ("dock_zoom_percent", 160),
            ("dock_hide_mode", "autohide"),
        ]
        before = len(self.runner.calls)
        for key, value in cases:
            with self.subTest(key=key):
                written = self.backend.set_value(key, value)
                self.assertTrue(written["ok"], written)
                self.assertEqual(value, written["value"])
                self.assertEqual(value, self.backend.get_value(key)["value"])
        self.assertEqual(before, len(self.runner.calls),
                         "原生键不该调用 xfconf-query / gsettings / plank")

    def test_native_settings_fall_back_to_contract_defaults(self):
        """缺失 / 损坏 / 越界 → 回退**契约默认**，且不报错（契约 §0.1）。"""
        defaults = {
            "focus_mode": "click",
            "window_raise_delay": 0,
            "notification_dnd": False,
            "notification_history_size": 200,
            "dock_icon_size": 48,
            "dock_zoom_percent": 140,
            "dock_hide_mode": "intellihide",
        }
        for key, expected in defaults.items():
            with self.subTest(key=key):
                result = self.backend.get_value(key)
                self.assertTrue(result["ok"])
                self.assertEqual(expected, result["value"])

        # 手改成垃圾值 → 仍回退默认，不抛
        self.backend._write_native("dock", "hide_mode", "garbage")
        self.backend._write_native("dock", "icon_size", 9999)
        self.backend._write_native("notifications", "dnd", {"oops": 1})
        for key, expected in (("dock_hide_mode", "intellihide"),
                              ("dock_icon_size", 48),
                              ("notification_dnd", False)):
            with self.subTest(key=key):
                result = self.backend.get_value(key)
                self.assertTrue(result["ok"])
                self.assertEqual(expected, result["value"])

    def test_dock_zoom_percent_range_matches_contract(self):
        """契约 :155 的范围是 110–180（旧 spec 错写成 100–180）。"""
        self.assertTrue(self.backend.set_value("dock_zoom_percent", 110)["ok"])
        self.assertTrue(self.backend.set_value("dock_zoom_percent", 180)["ok"])
        self.assertFalse(self.backend.set_value("dock_zoom_percent", 100)["ok"])
        self.assertFalse(self.backend.set_value("dock_zoom_percent", 181)["ok"])

    def test_removed_specs_are_gone(self):
        """`cursor_size` / `text_scale` 两头都死（backend 已移除 + GUI 零引用），已删。

        它们的能力分别由 `appearance.cursor_size` 与 `care.text_scale` 承担。
        """
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "be_specs", pathlib.Path(__file__).resolve().parents[1]
            / "assets/ming-settings-backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertNotIn("cursor_size", module.SETTING_SPECS)
        self.assertNotIn("text_scale", module.SETTING_SPECS)

    def test_dock_zoom_switch_reads_contract_key(self):
        """契约 `:154` `dock.zoom` —— 总开关。

        没有它用户只能把"放大幅度"拖到 110（仍放大 10%），
        没办法**彻底关掉**悬停放大。
        """
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "be_zoom", pathlib.Path(__file__).resolve().parents[1]
            / "assets/ming-settings-backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        entry = module.SETTING_SPECS.get("dock_zoom")
        self.assertIsNotNone(entry, "SETTING_SPECS 里没有 dock_zoom")
        self.assertEqual("native", entry["backend"])
        self.assertEqual("dock", entry["section"])
        self.assertEqual("zoom", entry["key"])
        self.assertEqual("bool", entry["kind"])
        # 契约 `:154` 默认 true。
        self.assertIs(entry.get("default"), True)

    def test_dock_zoom_roundtrip_and_defaults(self):
        """写 → 读一致；键缺失/垃圾值 → 回退契约默认 true。"""
        self.assertTrue(self.backend.get_value("dock_zoom").get("value"))
        for value in (False, True):
            self.backend.set_value("dock_zoom", value)
            self.assertIs(self.backend.get_value("dock_zoom").get("value"), value,
                          "dock_zoom 写了 %r 却读回别的值" % (value,))

    def test_dock_zoom_percent_range_matches_contract(self):
        """`dock.zoom_max` 的范围必须是契约 `:155` 的 110–180。

        GUI 里那个滑条原来给的是 100–180，而后端按契约拒 <110 ⇒
        用户拖到 100 会拿到"范围 110–180"的错误却看不出为什么。
        """
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "be_zoom2", pathlib.Path(__file__).resolve().parents[1]
            / "assets/ming-settings-backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        entry = module.SETTING_SPECS["dock_zoom_percent"]
        self.assertEqual(110, entry["min"])
        self.assertEqual(180, entry["max"])
        self.assertEqual(140, entry["default"])

    def test_no_spec_points_at_removed_desktop_frameworks(self):
        """没有任何 spec 还指向 xfconf / gsettings / plank（换栈后它们都没了）。"""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "be_specs2", pathlib.Path(__file__).resolve().parents[1]
            / "assets/ming-settings-backend.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        stale = {k: v["backend"] for k, v in module.SETTING_SPECS.items()
                 if v["backend"] in ("xfconf", "gsettings", "plank")}
        self.assertEqual({}, stale, "这些 spec 仍指向已移除的框架：%s" % stale)

    def test_protected_autostart_entry_cannot_be_disabled(self):
        result = self.backend.set_autostart("ming-phone-desktop.desktop", False)
        self.assertFalse(result["ok"])
        self.assertIn("系统必需", result["error"])

    def test_compositor_autostart_is_managed_only_by_compositor_profile(self):
        autostart = pathlib.Path(self.tempdir.name) / ".config/autostart/picom.desktop"
        autostart.parent.mkdir(parents=True)
        autostart.write_text(
            "[Desktop Entry]\nType=Application\nName=Picom\nExec=/usr/local/bin/ming-picom\n",
            encoding="utf-8")
        result = self.backend.set_autostart("picom.desktop", False)
        self.assertFalse(result["ok"])
        self.assertIn("系统必需", result["error"])

    def test_reduced_motion_is_persisted_and_read_back(self):
        result = self.backend.set_value("reduced_motion", True)
        self.assertTrue(result["ok"])
        self.assertIs(True, self.backend.get_value("reduced_motion")["value"])

    def test_software_compositor_profile_restarts_picom_and_persists_autostart(self):
        result = self.backend.set_value("compositor_profile", "software")
        self.assertTrue(result["ok"])
        self.assertIn("picom --config /etc/xdg/picom/picom-fallback.conf", self.runner.picom_command)
        autostart = pathlib.Path(self.tempdir.name) / ".config/autostart/picom.desktop"
        content = autostart.read_text(encoding="utf-8")
        self.assertIn("Exec=picom --config /etc/xdg/picom/picom-fallback.conf", content)
        self.assertIn("X-GNOME-Autostart-enabled=true", content)
        self.assertEqual("software", self.backend.get_value("compositor_profile")["value"])

    def test_disabled_compositor_stops_picom_and_disables_autostart(self):
        self.backend.set_value("compositor_profile", "auto")
        result = self.backend.set_value("compositor_profile", "off")
        self.assertTrue(result["ok"])
        self.assertEqual("", self.runner.picom_command)
        content = (pathlib.Path(self.tempdir.name) / ".config/autostart/picom.desktop").read_text(
            encoding="utf-8")
        self.assertIn("X-GNOME-Autostart-enabled=false", content)
        self.assertEqual("off", self.backend.get_value("compositor_profile")["value"])

    def test_failed_compositor_start_restores_previous_runtime_and_autostart(self):
        self.assertTrue(self.backend.set_value("compositor_profile", "auto")["ok"])
        autostart = pathlib.Path(self.tempdir.name) / ".config/autostart/picom.desktop"
        previous_autostart = autostart.read_bytes()

        def fail_software(argv):
            if any("picom-fallback.conf" in item for item in argv):
                raise OSError("software compositor failed")
            return self._spawn(argv)

        self.backend.spawner = fail_software
        result = self.backend.set_value("compositor_profile", "software")

        self.assertFalse(result["ok"])
        self.assertEqual(previous_autostart, autostart.read_bytes())
        self.assertEqual("/usr/local/bin/ming-picom", self.runner.picom_command)
        self.assertEqual(
            "false", self.runner.values[("xfwm4", "/general/use_compositing")])
        readback = self.backend.get_value("compositor_profile")
        self.assertTrue(readback["ok"])
        self.assertEqual("auto", readback["value"])

    def test_compositor_state_write_failure_rolls_back_new_runtime(self):
        self.assertTrue(self.backend.set_value("compositor_profile", "auto")["ok"])
        original_write = self.backend._write_local

        def fail_write(_data):
            raise OSError("settings disk full")

        self.backend._write_local = fail_write
        result = self.backend.set_value("compositor_profile", "software")
        self.backend._write_local = original_write

        self.assertFalse(result["ok"])
        self.assertEqual("/usr/local/bin/ming-picom", self.runner.picom_command)
        self.assertEqual("auto", self.backend.get_value("compositor_profile")["value"])

    def test_failed_switch_restores_builtin_xfwm_compositor_without_picom(self):
        key = ("xfwm4", "/general/use_compositing")
        self.runner.values[key] = "true"

        def fail_start(_argv):
            raise OSError("picom unavailable")

        self.backend.spawner = fail_start
        result = self.backend.set_value("compositor_profile", "software")

        self.assertFalse(result["ok"])
        self.assertEqual("true", self.runner.values[key])
        self.assertEqual("", self.runner.picom_command)
        self.assertFalse((pathlib.Path(self.tempdir.name) / ".config/autostart/picom.desktop").exists())
        self.assertFalse((pathlib.Path(self.tempdir.name) / ".config/ming-os/settings.json").exists())

    def test_rollback_reports_residual_new_picom_and_does_not_mask_it(self):
        self.assertTrue(self.backend.set_value("compositor_profile", "auto")["ok"])
        original_write = self.backend._write_local
        spawn_calls = []

        def spawn_then_make_pkill_sticky(argv):
            spawn_calls.append(tuple(argv))
            self._spawn(argv)
            if any("picom-fallback.conf" in item for item in argv):
                self.runner.ignore_pkill = True
            return object()

        self.backend.spawner = spawn_then_make_pkill_sticky
        self.backend._write_local = lambda _data: (_ for _ in ()).throw(OSError("disk full"))
        result = self.backend.set_value("compositor_profile", "software")
        self.backend._write_local = original_write

        self.assertFalse(result["ok"])
        self.assertIn("未能停止", result["error"])
        self.assertIn("picom-fallback.conf", self.runner.picom_command)
        self.assertEqual(1, len(spawn_calls), "rollback must not launch old Picom over a residual process")

    def test_rollback_verifies_complete_restored_picom_arguments(self):
        self.assertTrue(self.backend.set_value("compositor_profile", "software")["ok"])
        original_write = self.backend._write_local

        def lossy_restore(argv):
            command = list(argv)
            if any("picom-fallback.conf" in item for item in command):
                command = command[:-1]
            self.runner.picom_command = " ".join(command)
            return object()

        self.backend.spawner = lossy_restore
        self.backend._write_local = lambda _data: (_ for _ in ()).throw(OSError("disk full"))
        result = self.backend.set_value("compositor_profile", "auto")
        self.backend._write_local = original_write

        self.assertFalse(result["ok"])
        self.assertIn("命令", result["error"])

    def test_audio_devices_filter_monitors_and_verify_default_device(self):
        inputs = self.backend.list_audio_devices("input")
        self.assertEqual(["alsa_input.pci"], [item["id"] for item in inputs["items"]])
        result = self.backend.set_audio_device("output", "alsa_output.pci")
        self.assertTrue(result["ok"])
        self.assertEqual("alsa_output.pci", result["value"])

    def test_audio_output_selection_labels_internal_and_hdmi_and_persists_manual_choice(self):
        internal = "alsa_output.pci-0000_00_1b.0.analog-stereo"
        hdmi = "alsa_output.pci-0000_01_00.1.hdmi-stereo"
        self.runner.sinks = "\n".join((
            "0\t%s\tmodule\ts16le\tRUNNING" % internal,
            "1\t%s\tmodule\ts16le\tIDLE" % hdmi,
        ))
        self.runner.default_sink = hdmi

        devices = self.backend.list_audio_devices("output")

        self.assertEqual("主板模拟输出（内置扬声器，例如 ALC887）", devices["items"][0]["label"])
        self.assertEqual("HDMI / 显卡音频", devices["items"][1]["label"])
        self.assertTrue(devices["items"][1]["selected"])
        self.assertTrue(self.backend.set_audio_device("output", internal)["ok"])
        stored = json.loads(self.backend.local_path.read_text(encoding="utf-8"))
        self.assertEqual(internal, stored["audio_output_selection"])

    def test_lid_power_policy_writes_nested_settings_and_reads_back(self):
        """合盖动作写进 settings.json 的嵌套 `power.lid_action`，**不走 xfconf**。

        这条测试原先断言的是"写进 xfconf 的 lid-action-on-ac / -on-battery"
        —— 那正是本次要修的缺陷：`xfconf-query` 随 Xfce 一起移除了，
        而唯一消费这个值的 `ming-powerd` 读的是 `settings["power"]["lid_action"]`。
        **两边永远对不上，用户在设置里改合盖什么都不会发生。**
        """
        before = len(self.runner.calls)
        result = self.backend.set_value("lid_close_action", "suspend")
        self.assertTrue(result["ok"])

        # ① 真的写进了 settings.json 的嵌套结构（powerd 读的就是这里）
        stored = json.loads(self.backend.local_path.read_text(encoding="utf-8"))
        self.assertEqual({"lid_action": "suspend"}, stored.get("power"))

        # ② 全程没有任何 xfconf 调用（换栈后它不存在，调用必失败）
        xfconf_calls = [c for c in self.runner.calls[before:]
                        if c and c[0] == "xfconf-query"]
        self.assertEqual([], xfconf_calls)

        # ③ 读回来一致
        self.assertEqual("suspend", self.backend.get_value("lid_close_action")["value"])

    def test_lid_power_policy_accepts_all_four_contract_actions(self):
        """契约 `:233` 允许四个值 —— 旧 spec 只列了三个，漏了 `shutdown`。"""
        for action in ("nothing", "suspend", "hibernate", "shutdown"):
            with self.subTest(action=action):
                self.assertTrue(
                    self.backend.set_value("lid_close_action", action)["ok"])
                self.assertEqual(
                    action, self.backend.get_value("lid_close_action")["value"])

    def test_lid_power_policy_unknown_stored_value_falls_back_to_default(self):
        """配置被手改坏不该让设置页打不开 —— 回退契约默认 `suspend`。"""
        data = json.loads(self.backend.local_path.read_text(encoding="utf-8")) \
            if self.backend.local_path.exists() else {}
        data.setdefault("power", {})["lid_action"] = "garbage"
        self.backend.local_path.parent.mkdir(parents=True, exist_ok=True)
        self.backend.local_path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual("suspend", self.backend.get_value("lid_close_action")["value"])

    def test_lid_docked_action_round_trips_with_contract_default(self):
        """`power.lid_action_docked`（契约 `:234`）此前完全没有实现。

        默认值是 `nothing`（外接显示器时合盖不动），与 `lid_action` 的
        `suspend` **不同** —— 这条同时验证两个键互不串味。
        """
        # 未写过 → 契约默认 nothing
        self.assertEqual(
            "nothing", self.backend.get_value("lid_close_action_docked")["value"])
        # 写 hibernate → 往返一致
        self.assertTrue(self.backend.set_value("lid_close_action_docked", "hibernate")["ok"])
        stored = json.loads(self.backend.local_path.read_text(encoding="utf-8"))
        self.assertEqual({"lid_action_docked": "hibernate"}, stored.get("power"))
        self.assertEqual(
            "hibernate", self.backend.get_value("lid_close_action_docked")["value"])
        # 两个键互不影响
        self.assertTrue(self.backend.set_value("lid_close_action", "shutdown")["ok"])
        stored = json.loads(self.backend.local_path.read_text(encoding="utf-8"))
        self.assertEqual({"lid_action": "shutdown",
                          "lid_action_docked": "hibernate"}, stored.get("power"))

    def test_lid_action_write_preserves_other_power_keys(self):
        """改合盖动作不能把同一 section 里的 `power.idle_*` 一起抹掉。"""
        data = json.loads(self.backend.local_path.read_text(encoding="utf-8")) \
            if self.backend.local_path.exists() else {}
        data["power"] = {"idle_suspend": 1800, "battery_low_pct": 15}
        self.backend.local_path.parent.mkdir(parents=True, exist_ok=True)
        self.backend.local_path.write_text(json.dumps(data), encoding="utf-8")

        self.assertTrue(self.backend.set_value("lid_close_action", "hibernate")["ok"])

        stored = json.loads(self.backend.local_path.read_text(encoding="utf-8"))
        self.assertEqual({"idle_suspend": 1800, "battery_low_pct": 15,
                          "lid_action": "hibernate"}, stored.get("power"))

    def test_default_browser_candidates_are_allowlisted_and_read_back(self):
        app_dir = pathlib.Path(self.tempdir.name) / "applications"
        app_dir.mkdir()
        (app_dir / "browser.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Browser\nCategories=Network;WebBrowser;\n",
            encoding="utf-8")
        self.backend.application_dirs = (app_dir,)
        listed = self.backend.list_default_apps("browser")
        self.assertEqual(["browser.desktop"], [item["id"] for item in listed["items"]])
        self.assertTrue(self.backend.set_default_app("browser", "browser.desktop")["ok"])
        self.assertFalse(self.backend.set_default_app("browser", "evil.desktop")["ok"])

    def test_hidden_user_application_shadows_same_named_system_candidate(self):
        user_dir = pathlib.Path(self.tempdir.name) / "user-applications"
        system_dir = pathlib.Path(self.tempdir.name) / "system-applications"
        user_dir.mkdir()
        system_dir.mkdir()
        desktop = "[Desktop Entry]\nType=Application\nName=Browser\nCategories=WebBrowser;\n"
        (system_dir / "browser.desktop").write_text(desktop, encoding="utf-8")
        (user_dir / "browser.desktop").write_text(
            desktop + "Hidden=true\n", encoding="utf-8")
        self.backend.application_dirs = (user_dir, system_dir)
        self.assertEqual([], self.backend.list_default_apps("browser")["items"])

    def test_system_autostart_entry_can_be_managed_through_user_override(self):
        system_dir = pathlib.Path(self.tempdir.name) / "etc-autostart"
        system_dir.mkdir()
        (system_dir / "helper.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Helper\nExec=helper\n",
            encoding="utf-8")
        self.backend.system_autostart_dirs = (system_dir,)
        items = self.backend.list_autostart()["items"]
        self.assertEqual("Helper", items[0]["label"])
        result = self.backend.set_autostart("helper.desktop", False)
        self.assertTrue(result["ok"])
        override = pathlib.Path(self.tempdir.name) / ".config/autostart/helper.desktop"
        self.assertIn("Hidden=true", override.read_text(encoding="utf-8"))

    def test_unknown_setting_is_rejected(self):
        result = self.backend.set_value("arbitrary_shell", "rm -rf /")
        self.assertFalse(result["ok"])
        self.assertEqual([], self.runner.calls)


class AdvancedSettingsSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SETTINGS_PATH.read_text(encoding="utf-8")

    def test_advanced_page_uses_typed_backend(self):
        for marker in [
            '"高级设置", self.build_advanced',
            "ming-settings-backend",
            "backend_get",
            "backend_set_async",
            '"focus_mode"',
            '"dock_icon_size"',
            '"dock_zoom_percent"',
            '"dock_hide_mode"',
            '"reduced_motion"',
            '"compositor_profile"',
            '"notification_dnd"',
            '"lid_close_action"',
            '"音频输出"',
            '"音频输入"',
            '"默认应用"',
            '"登录时自动启动"',
        ]:
            self.assertIn(marker, self.source)

    def test_audio_output_row_uses_a_generic_internal_output_description(self):
        self.assertIn("主板模拟输出（内置扬声器，例如 ALC887）", self.source)
        self.assertIn("选择声音从主板模拟输出、HDMI、蓝牙或 USB 输出", self.source)
        self.assertNotIn("主板 ALC887、", self.source)

    def test_pages_are_built_lazily_and_backend_values_load_asynchronously(self):
        self.assertIn("self.page_builders", self.source)
        self.assertIn("self.page_built", self.source)
        self.assertIn("def backend_get_async", self.source)
        self.assertIn("run_capture_async", self.source)

    def test_wifi_scan_and_connect_do_not_run_commands_on_gtk_thread(self):
        scan = self.source[self.source.index("    def on_wifi_scan"):
                           self.source.index("    def on_wifi_connect")]
        connect = self.source[self.source.index("    def on_wifi_connect"):
                              self.source.index("    # ---- 3. 存储")]
        self.assertIn("run_task_async", scan)
        self.assertNotIn("run([", scan)
        self.assertIn("run_capture_async", connect)
        self.assertNotIn("run(cmd", connect)

    def test_generation_state_rejects_stale_and_destroyed_page_results(self):
        tree = ast.parse(self.source)
        nodes = [
            item for item in tree.body
            if isinstance(item, ast.ClassDef) and item.name == "GenerationState"]
        self.assertTrue(nodes, "GenerationState is required")
        node = nodes[0]
        namespace = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), SETTINGS_PATH, "exec"), namespace)
        state = namespace["GenerationState"]()
        first = state.begin()
        second = state.begin()
        self.assertFalse(state.accept(first))
        self.assertTrue(state.accept(second))
        state.invalidate()
        self.assertFalse(state.accept(second))

    def test_hardware_page_build_and_refresh_never_run_probes_on_gtk_thread(self):
        self.assertIn("    def refresh_hardware_status", self.source)
        build = self.source[self.source.index("    def build_hardware"):
                            self.source.index("    def read_broadcom_status")]
        refresh = self.source[self.source.index("    def refresh_hardware_status"):
                              self.source.index("    def read_broadcom_status")]
        self.assertNotIn("run([", build)
        self.assertNotIn("pci_driver_summary(", build)
        self.assertIn("refresh_hardware_status", build)
        self.assertIn("run_task_async", refresh)
        self.assertIn("self.hardware_probe_state.begin()", refresh)
        self.assertIn("self.hardware_probe_state.accept(generation)", refresh)
        self.assertIn("get_root()", refresh)

    def test_hardware_probe_collects_commands_only_in_background_task(self):
        self.assertIn("def hardware_probe_snapshot", self.source)
        probe = self.source[self.source.index("def hardware_probe_snapshot"):
                            self.source.index("PAGE_ALIASES")]
        for marker in ["lscpu", "uname", "pci_driver_summary", "read_broadcom_status_snapshot"]:
            self.assertIn(marker, probe)

    def test_compositor_failure_parses_backend_error_and_reconciles_combo(self):
        combo = self.source[self.source.index("    def backend_combo_row"):
                            self.source.index("    def backend_scale_row")]
        setter = self.source[self.source.index("    def backend_set_async"):
                             self.source.index("    def schedule_backend_value")]
        self.assertIn("run_capture_async", setter)
        self.assertIn('result.get("error")', setter)
        self.assertIn("on_complete", setter)
        self.assertIn('key != "compositor_profile"', combo)
        self.assertIn("backend_get_async", combo)

    def test_compositor_combo_serializes_async_profile_changes(self):
        combo = self.source[self.source.index("    def backend_combo_row"):
                            self.source.index("    def backend_scale_row")]
        changed = combo[combo.index("            def changed"):
                        combo.index("            row.connect")]
        self.assertIn("control.set_sensitive(False)", changed)
        self.assertGreaterEqual(changed.count("control.set_sensitive(True)"), 3)
        self.assertLess(
            changed.index("control.set_sensitive(False)"),
            changed.index("self.backend_set_async"),
        )
        self.assertIn("set_selected", combo)

    def test_broadcom_completion_checks_operation_generation_and_page_root(self):
        action = self.source[self.source.index("    def on_broadcom_action"):
                             self.source.index("    def button_row")]
        self.assertIn("operation_generation", action)
        accept = action.index("self.hardware_probe_state.accept(operation_generation)")
        root = action.index("self.hardware_page.get_root()")
        refresh = action.index("self.refresh_broadcom_status()")
        toast = action.index("self.toast(")
        self.assertLess(accept, refresh)
        self.assertLess(root, refresh)
        self.assertLess(accept, toast)

    def test_advanced_page_does_not_launch_xfce_settings_manager(self):
        self.assertNotIn("xfce4-settings-manager", self.source)


if __name__ == "__main__":
    unittest.main()
