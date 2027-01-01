import ast
import importlib.util
import os
import shutil
import subprocess
import json
import pathlib
import re
import tempfile
import textwrap
import threading
import time
import types
import unittest

from ast_compat import source_segment


ROOT = pathlib.Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT / "assets" / "ming-settings.py"
SETTINGS_SOURCE = SETTINGS_PATH.read_text(encoding="utf-8")
SETTINGS_TREE = ast.parse(SETTINGS_SOURCE)


def function_source(name, class_name=None):
    nodes = SETTINGS_TREE.body
    if class_name:
        nodes = next(node.body for node in nodes
                     if isinstance(node, ast.ClassDef) and node.name == class_name)
    node = next((node for node in nodes
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name), None)
    if node is None:
        raise AssertionError("missing function: %s" % name)
    return source_segment(SETTINGS_SOURCE, node)


def executable_function(name, namespace=None, class_name=None):
    namespace = {} if namespace is None else namespace
    exec(textwrap.dedent(function_source(name, class_name)), namespace)
    return namespace[name]


def generation_state_type():
    node = next((node for node in SETTINGS_TREE.body
                 if isinstance(node, ast.ClassDef) and node.name == "GenerationState"), None)
    if node is None:
        raise AssertionError("missing class: GenerationState")
    namespace = {}
    exec(source_segment(SETTINGS_SOURCE, node), namespace)
    return namespace["GenerationState"]


class Recorder:
    def __init__(self, root=None):
        self.root = root
        self.calls = []

    def get_root(self):
        return self.root

    def set_title(self, value):
        self.calls.append(("title", value))

    def set_subtitle(self, value):
        self.calls.append(("subtitle", value))

    def set_sensitive(self, value):
        self.calls.append(("sensitive", value))

    def set_active(self, value):
        self.calls.append(("active", value))

    def set_visible(self, value):
        self.calls.append(("visible", value))

    def set_label(self, value):
        self.calls.append(("label", value))


class Page:
    def __init__(self, root=None):
        self.root = root

    def get_root(self):
        return self.root


class SettingsRadioAudioContracts(unittest.TestCase):
    def test_display_confirmation_timeout_executes_rollback_once(self):
        commands = []
        refreshed = []

        class Dialog:
            def __init__(self, **_kwargs):
                self.closed = False
                self.response_handler = None

            def add_response(self, *_args):
                pass

            def set_default_response(self, *_args):
                pass

            def set_response_appearance(self, *_args):
                pass

            def set_body(self, *_args):
                pass

            def close(self):
                self.closed = True

            def connect(self, _signal, handler):
                self.response_handler = handler

            def present(self):
                pass

        class FakeAdw:
            MessageDialog = Dialog
            ResponseAppearance = types.SimpleNamespace(SUGGESTED=object())

        class FakeGLib:
            tick = None

            @classmethod
            def timeout_add_seconds(cls, _seconds, callback):
                cls.tick = callback
                return 41

            @staticmethod
            def source_remove(_source_id):
                pass

        def capture(command, timeout, on_done):
            commands.append((tuple(command), timeout))
            on_done(0, json.dumps({"ok": True, "message": "restored"}), "")

        show_confirmation = executable_function("show_display_confirmation", {
            "Adw": FakeAdw,
            "GLib": FakeGLib,
            "DISPLAY_CONTROL_HELPER": "/usr/local/bin/ming-display-control",
            "json": json,
            "run_capture_async": capture,
        }, "MingSettings")
        window = types.SimpleNamespace(toasts=[])
        window.toast = lambda text, severity: window.toasts.append((text, severity))
        window.refresh_display_status = lambda: refreshed.append(True)

        show_confirmation(window, "display-token", 1)
        self.assertFalse(FakeGLib.tick())

        self.assertEqual([
            (("/usr/local/bin/ming-display-control", "rollback", "display-token"), 10)
        ], commands)
        self.assertEqual([True], refreshed)

    def test_wifi_toggle_reads_back_and_restores_switch_on_mismatch(self):
        jobs = []

        def capture(command, timeout, on_done):
            jobs.append((tuple(command), timeout, on_done))

        toggle = executable_function("on_wifi_toggle", {
            "run_capture_async": capture,
        }, "MingSettings")

        class Switch:
            def __init__(self):
                self.active = True

            def set_sensitive(self, sensitive):
                self.sensitive = sensitive

            def get_active(self):
                return self.active

            def set_active(self, value):
                self.active = bool(value)

        switch = Switch()
        window = types.SimpleNamespace(
            loading_wifi_state=False, toasts=[], close_wifi_editor=lambda: None,
            wifi_probe_state=generation_state_type()(), wifi_scan_btn=Recorder(), wifi_toggle_busy=False,
            on_wifi_status_refresh=lambda _button: None)
        window.toast = lambda text, severity="info": window.toasts.append((text, severity))

        toggle(window, switch, None)
        self.assertEqual(
            ("env", "LC_ALL=C", "nmcli", "radio", "wifi", "on"), jobs[0][0])
        jobs.pop(0)[2](0, "", "")
        self.assertEqual(
            ("env", "LC_ALL=C", "nmcli", "radio", "wifi"), jobs[0][0])
        jobs.pop(0)[2](0, "disabled\n", "")

        self.assertFalse(switch.get_active())
        self.assertFalse(window.loading_wifi_state)
        self.assertTrue(window.toasts)
        self.assertEqual("error", window.toasts[-1][1])
        self.assertIn("实际状态", window.toasts[-1][0])

    def test_window_uses_reference_geometry_and_leaves_room_for_taskbar(self):
        geometry = types.SimpleNamespace(width=1440, height=900)
        monitor = types.SimpleNamespace(get_geometry=lambda: geometry)
        monitors = types.SimpleNamespace(get_item=lambda index: monitor, get_n_items=lambda: 1)
        display = types.SimpleNamespace(get_monitors=lambda: monitors)
        gdk = types.SimpleNamespace(Display=types.SimpleNamespace(get_default=lambda: display))
        size = executable_function("responsive_window_size", {"Gdk": gdk})
        self.assertEqual(size(), (1136, 752))
        for width, height in ((1024, 768), (800, 600), (640, 480)):
            geometry.width, geometry.height = width, height
            w, h = size()
            self.assertLess(w, width)
            self.assertLessEqual(h, height - (87 if height >= 680 else 66))

    def test_network_details_are_explicit_and_do_not_cover_the_inline_editor_on_hover(self):
        scan = function_source("on_wifi_scan", "MingSettings")
        self.assertNotIn("row.set_tooltip_text", scan)
        self.assertIn("info.set_popover(details)", scan)
        self.assertIn("Gtk.PositionType.TOP", scan)

    def test_settings_search_matches_wireless_aliases_and_clears_filters(self):
        filter_categories = executable_function("filter_categories", {}, "MingSettings")
        window = types.SimpleNamespace(nav_rows={"网络与蓝牙": Recorder(), "显示与无障碍": Recorder()})
        for query in ("Wi-Fi", "无线", "蓝牙", "wifi"):
            filter_categories(window, types.SimpleNamespace(get_text=lambda: query))
            self.assertEqual(window.nav_rows["网络与蓝牙"].calls[-1], ("visible", True))
            self.assertEqual(window.nav_rows["显示与无障碍"].calls[-1], ("visible", False))
        filter_categories(window, types.SimpleNamespace(get_text=lambda: ""))
        self.assertTrue(all(row.calls[-1] == ("visible", True) for row in window.nav_rows.values()))

    def test_settings_typography_uses_noto_and_static_spacing_without_effects(self):
        install_css = function_source("install_css", "MingSettings")

        self.assertIn('font-family: "Noto Sans CJK SC", sans-serif;', install_css)
        self.assertIn("font-weight: 400;", install_css)
        self.assertIn("font-weight: 600;", install_css)
        self.assertIn("padding: 8px;", install_css)
        self.assertNotIn("animation:", install_css)

    def test_interface_scaling_keeps_the_explicit_noto_font_source(self):
        scale = function_source("apply_interface_scale", "MingSettings")

        self.assertIn('"Noto Sans CJK SC %d" % size', scale)
        self.assertIn('"Noto Sans CJK SC Medium %d" % size', scale)
        self.assertNotIn('"Sans %d" % size', scale)
        self.assertNotIn('"Sans Bold %d" % size', scale)

    def test_wifi_scan_uses_structured_controller_records_without_ssid_deduplication(self):
        scan = function_source("wifi_scan_snapshot")
        network_ui = function_source("on_wifi_scan", "MingSettings")

        self.assertIn("controller.wifi_scan()", scan)
        self.assertNotIn('"nmcli"', scan)
        self.assertIn('network["bssid"]', network_ui)
        self.assertIn('network["band"]', network_ui)
        self.assertIn('network["channel"]', network_ui)
        self.assertIn('network["security"]', network_ui)
        self.assertNotIn("seen", scan)

    def test_wifi_connection_uses_scan_network_id_and_sends_password_only_via_stdin(self):
        connect = function_source("on_wifi_connect", "MingSettings")
        command = function_source("wifi_connect_command")
        stdin_runner = function_source("run_capture_stdin_async")

        self.assertIn("Gtk.PasswordEntry", connect)
        self.assertIn("run_capture_stdin_async", connect)
        self.assertIn('network["network_id"]', connect)
        self.assertIn("正在连接...", connect)
        self.assertIn('"--network-id"', command)
        self.assertIn('"--password-stdin"', command)
        self.assertIn("ifname", command)
        self.assertNotIn('"--ssid"', command)
        self.assertNotIn('"--bssid"', command)
        self.assertIn("process.communicate(input_text", stdin_runner)
        self.assertNotIn("password", command.replace("--password-stdin", ""))

    def test_wifi_password_dialog_has_a_keyboard_default_and_enter_action(self):
        source = function_source("on_wifi_connect", "MingSettings")

        self.assertIn('dlg.set_default_response("ok")', source)
        self.assertIn('entry.connect("activate", lambda _entry: dlg.response("ok"))', source)

    def test_wifi_repair_calls_installed_helper_without_root_gui_environment(self):
        repair = function_source("on_wifi_repair", "MingSettings")
        self.assertIn('["pkexec", "/usr/local/bin/ming-network-repair", "--use-wpa"]', repair)
        self.assertNotIn("self.pkexec_cmd", repair)
        self.assertNotIn("nmtui", function_source("open_network_manager", "MingSettings"))

    def test_normal_wifi_page_exposes_one_click_repair_without_sending_users_to_nmtui(self):
        source = function_source("build_network", "MingSettings")

        self.assertIn('self.wifi_repair_btn = Gtk.Button(label="修复无线网络")', source)
        self.assertIn("self.on_wifi_repair", source)

    def test_wifi_status_surfaces_b43_compatibility_help_not_fake_repair(self):
        refresh = function_source("on_wifi_status_refresh", "MingSettings")
        page = function_source("build_network", "MingSettings")

        self.assertIn("firmware_external_required", refresh)
        self.assertIn("show_b43_help", refresh)
        self.assertIn("不可内置", page)
        self.assertNotIn("firmware-b43-installer", page)

    def test_wifi_b43_compatibility_help_is_visible_and_not_labeled_repairable(self):
        refresh = function_source("on_wifi_status_refresh", "MingSettings")
        hardware = function_source("build_hardware", "MingSettings")

        self.assertIn("firmware_policy", refresh)
        self.assertIn("unredistributable_b43", refresh)
        self.assertIn("兼容说明", refresh)
        self.assertIn("b43", hardware)
        self.assertIn("不可内置", hardware)

    def test_b43_help_requires_supported_device_and_explicit_current_dialog_response(self):
        launched = []
        dialogs = []

        class Dialog:
            def __init__(self, **kwargs):
                self.body = kwargs["body"]
                self.responses = set()
                self.on_response = None
                dialogs.append(self)

            def add_response(self, response, _title):
                self.responses.add(response)

            def set_default_response(self, response):
                self.default = response

            def set_close_response(self, response):
                self.close = response

            def connect(self, _signal, callback):
                self.on_response = callback

            def present(self):
                pass

        show = executable_function("show_b43_firmware_help", {
            "Adw": types.SimpleNamespace(MessageDialog=Dialog)}, "MingSettings")
        window = types.SimpleNamespace(
            wifi_diagnostic={"action": "show_b43_help", "detail": "BCMA bridge",
                             "firmware_install_app_id": "firmware-b43-installer"},
            launch_first_available=lambda commands, _failure: launched.extend(commands))
        show(window)
        dialog = dialogs[-1]
        self.assertEqual("cancel", dialog.default)
        self.assertEqual("cancel", dialog.close)
        self.assertIn("contrib", dialog.body)
        self.assertIn("SHA512", dialog.body)
        self.assertIn("联网", dialog.body)
        self.assertEqual([], launched)
        dialog.on_response(dialog, "cancel")
        self.assertEqual([], launched)
        dialog.on_response(dialog, "store")
        self.assertEqual([["ming-store", "--search", "firmware-b43-installer"]], launched)

        show(window)
        stale = dialogs[-1]
        window.wifi_diagnostic = {"action": "none", "firmware_install_app_id": None}
        stale.on_response(stale, "store")
        self.assertEqual(1, len(launched))

        window.wifi_diagnostic = {"action": "show_b43_help", "firmware_install_app_id": "untrusted-app"}
        show(window)
        self.assertEqual({"cancel"}, dialogs[-1].responses)
        self.assertIsNone(dialogs[-1].on_response)

    def test_network_page_exposes_ethernet_status_and_single_interface_repair(self):
        page = function_source("build_network", "MingSettings")
        snapshot = function_source("ethernet_status_snapshot")
        refresh = function_source("refresh_ethernet_status", "MingSettings")
        repair = function_source("on_ethernet_repair", "MingSettings")

        self.assertIn("有线网络", page)
        self.assertIn("refresh_ethernet_status", page)
        self.assertIn('device_control_cli_command("ethernet-status", "--json")', snapshot)
        self.assertIn("ethernet_status_snapshot", refresh)
        self.assertIn('"ethernet-repair"', repair)
        self.assertIn('"--ifname"', repair)

    def test_bluetooth_uses_structured_status_and_only_repairs_allowed_states(self):
        refresh = function_source("refresh_bluetooth_status", "MingSettings")
        repair = function_source("on_bluetooth_repair", "MingSettings")

        self.assertIn("bluetooth_status_snapshot", refresh)
        self.assertIn("bluetooth_repair_allowed(status)", refresh)
        self.assertIn('["/usr/local/bin/ming-radio-repair", "bluetooth"]', repair)
        self.assertNotIn('["pkexec", "ming-radio-repair", "bluetooth"]', repair)
        self.assertIn("refresh_bluetooth_status()", repair)

    def test_audio_actions_use_the_device_controller_and_present_readable_result(self):
        advanced = function_source("build_advanced", "MingSettings")
        status = function_source("refresh_call_audio_status", "MingSettings")
        repair = function_source("on_audio_repair_call", "MingSettings")
        test_input = function_source("on_audio_test_input", "MingSettings")

        self.assertIn("修复通话音频", advanced)
        self.assertIn("三秒麦克风测试", advanced)
        self.assertIn("audio_status_snapshot", status)
        self.assertIn("audio_repair_call_snapshot", repair)
        self.assertIn("audio_test_input_snapshot", test_input)
        self.assertIn("3 秒", test_input)

    def test_hardware_page_consumes_structured_cards_and_keeps_raw_evidence_export_only(self):
        snapshot = function_source("hardware_status_snapshot")
        refresh = function_source("refresh_hardware_status", "MingSettings")
        page = function_source("build_hardware", "MingSettings")
        export = function_source("export_hardware_diagnostics", "MingSettings")

        self.assertIn('"ming-hardware-status", "status", "--json"', snapshot)
        self.assertIn('snapshot["devices"]', refresh)
        self.assertIn("硬件状态", page)
        self.assertIn("导出脱敏摘要", page)
        self.assertIn("复制脱敏摘要", page)
        self.assertIn("get_clipboard().set(content)", export)
        self.assertNotIn("pci_driver_summary", refresh)

    def test_hardware_page_exposes_input_method_repair(self):
        page = function_source("build_hardware", "MingSettings")

        self.assertIn("修复输入法", page)
        self.assertIn("ming-input-repair", page)
        self.assertIn("--user", page)

    def test_broadcom_driver_action_uses_the_ming_authorization_bridge(self):
        action = function_source("on_broadcom_action", "MingSettings")
        self.assertIn('"/usr/local/bin/ming-authorized-action", "broadcom", action', action)
        self.assertNotIn('self.pkexec_cmd("/usr/local/sbin/ming-broadcom-driver"', action)
        self.assertIn("run_capture_async(cmd", action)
        self.assertIn("operation_error", action)

    def test_feedback_uses_high_contrast_specific_headings_instead_of_generic_hint(self):
        toast = function_source("toast", "MingSettings")

        self.assertNotIn('heading="提示"', toast)
        self.assertIn("操作结果", toast)
        self.assertIn("操作失败", toast)
        self.assertIn("summarize_feedback_text", toast)
        self.assertIn("write_feedback_detail_log", toast)
        self.assertIn("详情已写入", toast)
        self.assertIn("ming-feedback-dialog", SETTINGS_SOURCE)
        self.assertIn("#FFFFFF", SETTINGS_SOURCE)

    def test_audio_repair_failure_shows_summary_not_raw_json_blob(self):
        repair = function_source("on_audio_repair_playback", "MingSettings")

        self.assertIn("audio_failure_summary", SETTINGS_SOURCE)
        self.assertIn("audio_failure_summary(", repair)
        self.assertNotIn('self.toast("声音播放未恢复：%s" % (reason', repair)

    def test_appearance_readback_failure_preserves_last_confirmed_controls(self):
        class StyleManager:
            def __init__(self):
                self.calls = []

            def set_color_scheme(self, value):
                self.calls.append(value)

        class Control:
            def __init__(self):
                self.selected = None

            def set_selected(self, value):
                self.selected = value

        for result in ((1, "", "read failed"), (0, "not-json", ""),
                       (0, "[]", ""), (0, "{}", "")):
            with self.subTest(result=result):
                jobs, toasts = [], []
                refresh = executable_function("refresh_appearance_status", {
                    "json": json,
                    "Adw": types.SimpleNamespace(ColorScheme=types.SimpleNamespace(
                        DEFAULT=0, FORCE_DARK=1, FORCE_LIGHT=2)),
                    "APPEARANCE_THEMES": ["system", "light", "dark"],
                    "APPEARANCE_FONT_SIZES": [10, 11, 12, 14, 16],
                    "APPEARANCE_WALLPAPERS": ["default"],
                    "run_capture_async": lambda _command, timeout, on_done: jobs.append(on_done),
                }, "MingSettings")
                controls = [Control(), Control()]
                window = types.SimpleNamespace(
                    appearance_controls=controls, appearance_loading=True,
                    style_manager=StyleManager(),
                    appearance_command=lambda *_args: ("appearance", "status"),
                    apply_settings_theme=lambda _theme: None,
                    toast=lambda *args: toasts.append(args),
                )
                refresh(window)
                jobs[0](*result)
                self.assertFalse(window.appearance_loading)
                self.assertEqual([], window.style_manager.calls)
                self.assertEqual([None, None], [control.selected for control in controls])
                self.assertTrue(toasts)

    def test_wifi_hotplug_fingerprint_changes_for_usb_without_network_interface(self):
        fingerprint = executable_function("wifi_hardware_fingerprint", {"Path": pathlib.Path})
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            usb, net = root / "usb", root / "net"
            usb.mkdir()
            net.mkdir()
            before = fingerprint(usb, net)
            adapter = usb / "1-3.2"
            adapter.mkdir()
            (adapter / "devnum").write_text("6\n")
            after = fingerprint(usb, net)
            self.assertNotEqual(before, after)
            self.assertEqual(after, fingerprint(usb, net))
            (adapter / "devnum").write_text("7\n")
            self.assertNotEqual(after, fingerprint(usb, net))
            previous = fingerprint(usb, net)
            (adapter / "driver").symlink_to(root / "test_driver")
            self.assertNotEqual(previous, fingerprint(usb, net))
            previous = fingerprint(usb, net)
            (net / "wlx1234").mkdir()
            self.assertNotEqual(previous, fingerprint(usb, net))
            self.assertIsNone(fingerprint(root / "missing", net))

    def test_wifi_hotplug_refreshes_only_visible_idle_page_and_retries_deferred_change(self):
        probes = []
        current = [("initial",)]
        poll = executable_function("poll_wifi_hotplug", {
            "wifi_hardware_fingerprint": lambda: current[0],
        }, "MingSettings")
        state = generation_state_type()
        view = types.SimpleNamespace(mapped=False)
        view.get_mapped = lambda: view.mapped
        window = types.SimpleNamespace(
            wifi_hotplug_fingerprint=current[0], radio_session=state(),
            radio_dirty={"wifi": False},
            network_page=Page(), wifi_hotplug_view=view, wifi_editor=None,
            wifi_connect_busy=False, wifi_toggle_busy=False,
            on_wifi_status_refresh=lambda _: probes.append("refresh"))
        window.network_page.root = window
        current[0] = ("plugged",)
        self.assertTrue(poll(window))
        self.assertEqual([], probes)
        view.mapped = True
        window.wifi_editor = object()
        self.assertTrue(poll(window))
        self.assertEqual([], probes)
        window.wifi_editor = None
        self.assertTrue(poll(window))
        self.assertEqual(["refresh"], probes)
        self.assertTrue(poll(window))
        self.assertEqual(["refresh"], probes)
        current[0] = ("unplugged",)
        window.wifi_connect_busy = True
        self.assertTrue(poll(window))
        window.wifi_connect_busy = False
        self.assertTrue(poll(window))
        self.assertEqual(["refresh", "refresh"], probes)
        current[0] = None
        self.assertTrue(poll(window))
        self.assertEqual(["refresh", "refresh"], probes)
        window.radio_session.invalidate()
        self.assertFalse(poll(window))

    def test_bluetooth_fingerprint_notices_kernel_controller_add_remove(self):
        wifi = executable_function("wifi_hardware_fingerprint", {"Path": pathlib.Path})
        fingerprint = executable_function("bluetooth_hardware_fingerprint", {
            "Path": pathlib.Path, "wifi_hardware_fingerprint": wifi})
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            usb, hci = root / "usb", root / "bluetooth"
            usb.mkdir()
            before = fingerprint(usb, hci)
            self.assertIsNotNone(before)
            hci.mkdir()
            self.assertEqual(before, fingerprint(usb, hci))
            (hci / "hci0").mkdir()
            self.assertNotEqual(before, fingerprint(usb, hci))
            (hci / "hci0").rmdir()
            self.assertEqual(before, fingerprint(usb, hci))
            self.assertIsNone(fingerprint(root / "absent", hci))

    def test_radio_service_events_defer_and_coalesce_until_visible_idle(self):
        probes = []
        radio_events = executable_function("on_radio_bus_change", class_name="MingSettings")
        wifi_poll = executable_function("poll_wifi_hotplug", {
            "wifi_hardware_fingerprint": lambda: ("unchanged",),
        }, "MingSettings")
        bt_poll = executable_function("poll_bluetooth_hotplug", {
            "bluetooth_hardware_fingerprint": lambda: ("unchanged",),
        }, "MingSettings")
        poll_both = executable_function("poll_radio_hotplug", class_name="MingSettings")
        state = generation_state_type()
        wifi_view = types.SimpleNamespace(mapped=True)
        wifi_view.get_mapped = lambda: wifi_view.mapped
        bt_view = types.SimpleNamespace(mapped=False)
        bt_view.get_mapped = lambda: bt_view.mapped
        window = types.SimpleNamespace(
            radio_session=state(), radio_sleeping=False,
            radio_dirty={"wifi": False, "bluetooth": False, "ethernet": False}, network_page=Page(),
            wifi_hotplug_view=wifi_view, bluetooth_hotplug_view=bt_view,
            wifi_editor=object(), wifi_connect_busy=False, wifi_toggle_busy=False,
            bt_busy=False, wifi_hotplug_fingerprint=("unchanged",),
            bluetooth_hotplug_fingerprint=("unchanged",),
            on_wifi_status_refresh=lambda _: probes.append("wifi"),
            refresh_bluetooth_status=lambda: probes.append("bluetooth"))
        window.network_page.root = window
        window.poll_wifi_hotplug = lambda: wifi_poll(window)
        window.poll_bluetooth_hotplug = lambda: bt_poll(window)
        window.poll_ethernet_hotplug = lambda: None

        def emit(path, signal, payload):
            radio_events(window, None, None, path, None, signal,
                         types.SimpleNamespace(unpack=lambda: payload))

        emit("/org/freedesktop/NetworkManager/Devices/1", "StateChanged", (30, 20, 0))
        emit("/org/bluez/hci0/dev_01", "PropertiesChanged", ("org.bluez.Device1", {"RSSI": -40}, []))
        self.assertFalse(window.radio_dirty["bluetooth"])
        emit("/org/bluez/hci0/dev_01", "PropertiesChanged", ("org.bluez.Device1", {"Connected": True}, []))
        emit("/org/bluez/hci0", "PropertiesChanged", ("org.bluez.Adapter1", {}, ["Powered"]))
        poll_both(window)
        self.assertEqual([], probes)
        self.assertEqual({"wifi": True, "bluetooth": True, "ethernet": True}, window.radio_dirty)
        window.wifi_editor = None
        bt_view.mapped = True
        window.radio_sleeping = True
        poll_both(window)
        self.assertEqual([], probes)
        window.radio_sleeping = False
        poll_both(window)
        poll_both(window)
        self.assertEqual(["wifi", "bluetooth"], probes)
        emit("/org/freedesktop/DBus", "NameOwnerChanged", ("org.bluez", ":1.12", ""))
        window.bt_busy = True
        poll_both(window)
        self.assertEqual(["wifi", "bluetooth"], probes)
        window.bt_busy = False
        poll_both(window)
        self.assertEqual(["wifi", "bluetooth", "bluetooth"], probes)
        window.radio_session.invalidate()
        self.assertFalse(poll_both(window))

    def test_bluetooth_hot_unplug_refreshes_even_without_service_event(self):
        current = [("initial",)]
        probes = []
        poll = executable_function("poll_bluetooth_hotplug", {
            "bluetooth_hardware_fingerprint": lambda: current[0],
        }, "MingSettings")
        window = types.SimpleNamespace(network_page=Page(), bt_busy=False,
                                       bluetooth_hotplug_view=types.SimpleNamespace(get_mapped=lambda: True),
                                       bluetooth_hotplug_fingerprint=current[0],
                                       radio_dirty={"bluetooth": False},
                                       refresh_bluetooth_status=lambda: probes.append("refresh"))
        window.network_page.root = window
        current[0] = ("adapter-added",)
        poll(window)
        self.assertEqual(["refresh"], probes)
        current[0] = None
        poll(window)
        self.assertEqual(["refresh"], probes)
        current[0] = ("initial",)
        window.bt_busy = True
        poll(window)
        self.assertEqual(["refresh"], probes)
        window.bt_busy = False
        poll(window)
        self.assertEqual(["refresh", "refresh"], probes)

    def test_wifi_missing_backend_is_not_no_hardware(self):
        snapshot = executable_function("wifi_diagnostic_snapshot", {
            "load_device_control": lambda: None,
        })()
        self.assertEqual("diagnostic_unavailable", snapshot["state"])
        self.assertFalse(snapshot["available"])

    def test_backend_partial_rfkill_snapshot_keeps_settings_scan_enabled(self):
        from test_device_control import load_device_control, WifiClassificationTests
        backend = load_device_control()
        snapshot = backend.classify_wifi(
            wifi_devices=[("wlan0", "unavailable"), ("wlx1234", "disconnected")],
            pci_output=WifiClassificationTests.DELL_BCM43228,
            usb_output="Bus 001 Device 006: ID abcd:1234 USB Wi-Fi Adapter",
            rfkill_output=WifiClassificationTests.MIXED_RFKILL,
            firmware_output='b43-phy0 Firmware file "b43/ucode30_mimo.fw" not found')
        snapshot["radio"] = "enabled"
        jobs, scans = [], []
        refresh = executable_function("on_wifi_status_refresh", {
            "run_task_async": lambda _task, done: jobs.append(done),
            "wifi_diagnostic_snapshot": lambda: snapshot,
        }, "MingSettings")
        window = types.SimpleNamespace(
            wifi_probe_state=generation_state_type()(), wifi_toggle_busy=False,
            wifi_diagnostic_row=Recorder(), wifi_switch=Recorder(),
            wifi_scan_btn=Recorder(), wifi_repair_btn=Recorder(), wifi_rows=Recorder(),
            wifi_editor=None, wifi_connect_busy=False, network_page=Page(),
            on_wifi_scan=lambda _: scans.append("scan"))
        window.network_page.root = window
        refresh(window, None)
        jobs[0](snapshot, None)
        self.assertEqual(["scan"], scans)
        self.assertEqual("none", window.wifi_diagnostic["action"])
        self.assertIn(("sensitive", True), window.wifi_scan_btn.calls)
        self.assertIn(("active", True), window.wifi_switch.calls)
        self.assertIn("abcd:1234", window.wifi_diagnostic["detail"])

    def test_wifi_refresh_rejects_malformed_snapshot_without_crashing(self):
        generation_state = generation_state_type()
        jobs = []
        refresh = executable_function("on_wifi_status_refresh", {
            "run_task_async": lambda _task, done: jobs.append(done),
            "wifi_diagnostic_snapshot": lambda: None,
            "Adw": types.SimpleNamespace(ActionRow=lambda: types.SimpleNamespace(
                set_use_markup=lambda _enabled: None, set_title=lambda _text: None,
                set_subtitle=lambda _text: None)),
        }, "MingSettings")
        window = types.SimpleNamespace(
            wifi_probe_state=generation_state(), wifi_toggle_busy=False,
            wifi_diagnostic_row=Recorder(),
            wifi_switch=Recorder(),
            wifi_scan_btn=Recorder(),
            wifi_repair_btn=Recorder(), wifi_rows=Recorder(),
            wifi_editor=None, wifi_connect_busy=False,
            clear_wifi_rows=lambda: None,
            wifi_diagnostic={},
            wifi_list_state_row=None,
            network_page=Page(),
        )
        window.network_page.root = window
        window.wifi_rows.append = lambda _row: None

        refresh(window, None)
        try:
            jobs[0](["not", "a", "mapping"], None)
        except (AttributeError, KeyError, TypeError) as exc:
            self.fail("invalid Wi-Fi readback crashed the UI callback: %s" % exc)

        self.assertIn(("title", "无线网络检测失败"), window.wifi_diagnostic_row.calls)
        self.assertIn(("sensitive", False), window.wifi_switch.calls)
        # A network daemon may remember the global radio preference after
        # a removable adapter has gone away. Never claim an active network.
        for radio in ("enabled", "disabled", None):
            window.wifi_switch.calls.clear()
            refresh(window, None)
            jobs[-1]({"title": "未检测到无线网卡", "detail": "请连接设备",
                      "present": False, "available": True, "radio": radio}, None)
            self.assertIn(("active", False), window.wifi_switch.calls)
            self.assertIn(("sensitive", False), window.wifi_switch.calls)
            self.assertIn(("subtitle", "未检测到无线网卡"), window.wifi_switch.calls)
            self.assertNotIn(("active", True), window.wifi_switch.calls)
            self.assertEqual(("sensitive", False), window.wifi_scan_btn.calls[-1])

    def test_input_method_readback_ignores_callback_after_page_close(self):
        callbacks = []
        refresh = executable_function("refresh_input_method_status", {
            "json": json,
            "INPUT_CONTROL_PATH": "/usr/local/sbin/ming-input-control",
            "run_capture_async": lambda _command, timeout, on_done: callbacks.append(on_done),
        }, "MingSettings")
        window = types.SimpleNamespace(
            input_method_probe_state=generation_state_type()(),
            input_method_status_row=Recorder(),
            advanced_page=Page(),
        )
        window.advanced_page.root = window

        refresh(window)
        window.advanced_page.root = None
        callbacks[0](0, json.dumps({
            "framework": {"available": True},
            "current_engine": "rime",
            "rime": {"available": True},
        }), "")

        self.assertEqual([], window.input_method_status_row.calls)


class SettingsAsyncBehaviorTests(unittest.TestCase):
    @staticmethod
    def _wifi_connect_fixture(*, dialog_error=None, present_error=None,
                              async_error=None, password_error=None, security="WPA2"):
        dialogs = []
        entries = []
        events = []
        jobs = []

        class Dialog:
            def __init__(self, **_kwargs):
                if dialog_error:
                    raise RuntimeError(dialog_error)
                self.response_handler = None
                self.presented = False
                self.default_response = None
                dialogs.append(self)

            def set_extra_child(self, _child):
                pass

            def add_response(self, *_args):
                pass

            def set_response_appearance(self, *_args):
                pass

            def set_default_response(self, response):
                self.default_response = response

            def connect(self, _signal, handler):
                self.response_handler = handler

            def present(self):
                if present_error:
                    raise RuntimeError(present_error)
                self.presented = True

        class PasswordEntry:
            def __init__(self, **_kwargs):
                if password_error:
                    raise RuntimeError(password_error)
                self.text = "super-secret"
                self.activate_handler = None
                entries.append(self)

            def set_show_peek_icon(self, visible):
                self.peek = visible

            def set_property(self, key, text):
                if key != "placeholder-text":
                    raise AttributeError(key)
                self.placeholder = text

            def grab_focus(self):
                self.focused = True

            def get_text(self):
                return self.text

            def set_text(self, text):
                self.text = text

            def connect(self, signal, handler):
                if signal == "activate":
                    self.activate_handler = handler

        class FakeAdw:
            MessageDialog = Dialog
            ResponseAppearance = types.SimpleNamespace(SUGGESTED=object())

        FakeGtk = types.SimpleNamespace(PasswordEntry=PasswordEntry)

        def capture(command, timeout, on_done):
            if async_error:
                raise RuntimeError(async_error)
            jobs.append((tuple(command), timeout, on_done))

        def capture_stdin(command, input_text, timeout, on_done):
            if async_error:
                raise RuntimeError(async_error)
            jobs.append((tuple(command), input_text, timeout, on_done))

        connect = executable_function("on_wifi_connect", {
            "Adw": FakeAdw,
            "Gtk": FakeGtk,
            "WifiPasswordEditor": None,  # explicitly exercise the compatibility dialog
            "json": json,
            "wifi_connect_command": lambda network_id, ifname, with_secret=False: [
                "wifi-connect", network_id, ifname,
                "--password-stdin" if with_secret else "--no-password"],
            "run_capture_async": capture,
            "run_capture_stdin_async": capture_stdin,
            "write_wifi_connect_event": lambda *args, **kwargs: events.append((args, kwargs)),
        }, "MingSettings")
        GenerationState = generation_state_type()
        button = Recorder()
        window = types.SimpleNamespace(
            wifi_connect_state=GenerationState(), toasts=[], wifi_connect_dialog=None,
            wifi_editor=None, wifi_connect_busy=False)
        window.toast = lambda text, severity="info": window.toasts.append((text, severity))
        window.apply_wifi_connect_result = lambda *_args: None
        network = {
            "network_id": "a" * 32,
            "ssid": "Office",
            "bssid": "AA:BB:CC:DD:EE:FF",
            "ifname": "wlan0",
            "security": security,
        }
        return connect, window, button, network, dialogs, entries, events, jobs

    def test_wifi_inline_submission_is_bound_to_scan_id_and_retry_survives_late_scan(self):
        connect, window, button, network, dialogs, entries, events, jobs = self._wifi_connect_fixture()
        scans = []
        errors = []

        def inline(button, entry, submit, cancel):
            entry.connect("activate", submit)
            return types.SimpleNamespace(
                button=button, entry=entry, cancel=cancel, row=object(),
                header=types.SimpleNamespace(get_index=lambda: 0, add_css_class=lambda _name: None,
                                             remove_css_class=lambda _name: None),
                set_busy=lambda busy: None, show_error=errors.append)

        window.wifi_rows = types.SimpleNamespace(insert=lambda row, index: None, remove=lambda row: None)
        window.network_page = Page(window)
        window.wifi_toggle_busy = False
        window.wifi_probe_state = generation_state_type()()
        window.wifi_scan_btn = Recorder()
        window.wifi_diagnostic = {}
        window.close_wifi_editor = types.MethodType(
            executable_function("close_wifi_editor", {}, "MingSettings"), window)
        button.grab_focus = lambda: True
        namespace = connect.__globals__
        namespace.update(WifiPasswordEditor=inline, re=re, wifi_scan_snapshot=object(),
                         run_task_async=lambda task, done: scans.append(done))
        window.on_wifi_scan = types.MethodType(
            executable_function("on_wifi_scan", namespace, "MingSettings"), window)
        window.apply_wifi_connect_result = types.MethodType(
            executable_function("apply_wifi_connect_result", namespace, "MingSettings"), window)
        window.on_wifi_scan(None)
        connect(window, button, network)
        self.assertFalse(dialogs)
        entry = entries[0]
        scans.pop()({"ok": True, "networks": []}, None)
        self.assertIs(window.wifi_editor.entry, entry)
        self.assertEqual("super-secret", entry.text)
        entry.activate_handler(entry)
        entry.activate_handler(entry)
        self.assertEqual(1, len(jobs))
        command, secret, _, done = jobs.pop()
        self.assertEqual("super-secret\n", secret)
        self.assertEqual("", entry.text)
        self.assertIn(network["network_id"], command)
        self.assertNotIn("super-secret", repr(command))
        done(1, json.dumps({"ok": False, "reason_text": "认证失败"}), "super-secret")
        self.assertIn("认证失败", errors)
        entry.set_text("retry")
        entry.activate_handler(entry)
        jobs.pop()[-1](0, json.dumps(dict(network, ok=True, state="connected")), "")
        self.assertIsNone(window.wifi_editor)
        self.assertEqual(1, len(scans))
        self.assertNotIn("super-secret", repr((events, window.toasts)))

    def test_wifi_connect_missing_scan_fields_is_visible_and_logged(self):
        connect, window, button, network, _dialogs, _entries, events, jobs = \
            self._wifi_connect_fixture()
        del network["network_id"]

        connect(window, button, network)

        self.assertIn(("sensitive", True), button.calls)
        self.assertIn(("label", "连接"), button.calls)
        self.assertTrue(window.toasts)
        self.assertEqual("error", window.toasts[-1][1])
        self.assertTrue(events)
        self.assertEqual([], jobs)

    def test_wifi_connect_dialog_construction_and_present_failures_are_not_silent(self):
        for option in ({"dialog_error": "dialog unavailable"},
                       {"password_error": "password entry unavailable"},
                       {"present_error": "display unavailable"}):
            with self.subTest(option=option):
                connect, window, button, network, _dialogs, _entries, events, jobs = \
                    self._wifi_connect_fixture(**option)

                connect(window, button, network)

                self.assertIn(("sensitive", True), button.calls)
                self.assertTrue(window.toasts)
                self.assertEqual("error", window.toasts[-1][1])
                self.assertTrue(events)
                self.assertEqual([], jobs)

    def test_encrypted_wifi_presents_password_dialog_and_launch_failure_restores_button(self):
        connect, window, button, network, dialogs, entries, events, jobs = \
            self._wifi_connect_fixture(async_error="thread unavailable")

        connect(window, button, network)
        self.assertTrue(dialogs[0].presented)
        self.assertEqual(2, len(entries))  # failed row, then fresh dialog entry
        self.assertEqual("请输入无线网络密码", entries[-1].placeholder)
        self.assertTrue(entries[-1].peek)
        dialogs[0].response_handler(dialogs[0], "ok")

        self.assertEqual("", entries[-1].text)
        self.assertIn(("sensitive", True), button.calls)
        self.assertIn(("label", "连接"), button.calls)
        self.assertTrue(window.toasts)
        self.assertTrue(events)
        self.assertNotIn("super-secret", repr(events))
        self.assertEqual([], jobs)

    def test_open_wifi_connects_without_constructing_a_password_dialog(self):
        connect, window, button, network, dialogs, entries, events, jobs = \
            self._wifi_connect_fixture(security="--")

        connect(window, button, network)

        self.assertEqual([], dialogs)
        self.assertEqual([], entries)
        self.assertEqual(1, len(jobs))
        self.assertEqual("--no-password", jobs[0][0][-1])
        self.assertIn(("sensitive", False), button.calls)
        self.assertTrue(events)

    def test_wifi_connect_jsonl_log_is_structured_and_omits_ssid_and_password(self):
        with tempfile.TemporaryDirectory() as directory:
            log_path = pathlib.Path(directory) / "wifi-connect.jsonl"
            write_event = executable_function("write_wifi_connect_event", {
                "WIFI_CONNECT_LOG": str(log_path),
                "json": json,
                "os": __import__("os"),
                "re": re,
                "time": time,
            })
            write_event(
                "ui_failure",
                {"network_id": "a" * 32, "ssid": "Private Name", "bssid": "AA:BB:CC:DD:EE:FF",
                 "ifname": "wlan0", "security": "WPA2", "password": "super-secret"},
                "E_WIFI_DIALOG", "dialog unavailable")

            payload = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual("ui_failure", payload["event"])
            self.assertEqual("E_WIFI_DIALOG", payload["reason_code"])
            self.assertNotIn("ssid", payload)
            self.assertNotIn("password", payload)
            self.assertNotIn("super-secret", log_path.read_text(encoding="utf-8"))

    def test_concurrent_device_control_load_waits_for_one_completed_module(self):
        entered = threading.Event()
        release = threading.Event()

        class FakeLoader:
            calls = 0

            def exec_module(self, module):
                type(self).calls += 1
                entered.set()
                release.wait(1)
                module.ready = True

        loader = FakeLoader()
        spec = types.SimpleNamespace(loader=loader)
        namespace = {
            "_DEVICE_CONTROL_MODULE": None,
            "_DEVICE_CONTROL_LOADED": False,
            "_DEVICE_CONTROL_LOADING": False,
            "_DEVICE_CONTROL_CONDITION": threading.Condition(),
            "DEVICE_CONTROL_PATHS": ["/fake/device-control.py"],
            "os": types.SimpleNamespace(path=types.SimpleNamespace(exists=lambda _path: True)),
            "importlib": types.SimpleNamespace(util=types.SimpleNamespace(
                spec_from_file_location=lambda _name, _path: spec,
                module_from_spec=lambda _spec: types.SimpleNamespace(),
            )),
        }
        load = executable_function("load_device_control", namespace)
        results = []
        first = threading.Thread(target=lambda: results.append(load()))
        second = threading.Thread(target=lambda: results.append(load()))
        first.start()
        self.assertTrue(entered.wait(1))
        second.start()
        time.sleep(0.05)
        self.assertTrue(second.is_alive(), "second caller must wait for the in-flight import")
        release.set()
        first.join(1)
        second.join(1)

        self.assertEqual(1, loader.calls)
        self.assertEqual(2, len(results))
        self.assertTrue(all(result is results[0] and result.ready for result in results))

    def test_hardware_probe_collects_broadcom_off_the_gtk_callback(self):
        calls = []

        def fake_run(command, timeout):
            calls.append(("hardware", tuple(command), timeout))
            return 0, '{"devices": {"graphics": {}, "audio": {}, "network": {}}}', ""

        def fake_broadcom():
            calls.append(("broadcom",))
            return {"action": "none", "detected": False}

        snapshot = executable_function(
            "hardware_status_snapshot", {"run": fake_run, "json": __import__("json"),
                                         "read_broadcom_status_snapshot": fake_broadcom})()

        self.assertTrue(snapshot["ok"])
        self.assertIn("broadcom", snapshot)
        self.assertEqual({"action": "none", "detected": False}, snapshot["broadcom"])
        self.assertEqual("broadcom", calls[-1][0])

    def test_hardware_renderer_consumes_probe_broadcom_without_reading_on_callback(self):
        GenerationState = generation_state_type()
        queued = []

        def enqueue(task, on_done):
            queued.append((task, on_done))

        def unexpected_broadcom_read():
            raise AssertionError("Broadcom status must be read by the worker probe, not the GTK callback")

        refresh = executable_function("refresh_hardware_status", {
            "run_task_async": enqueue,
            "hardware_status_snapshot": lambda: None,
            "read_broadcom_status_snapshot": unexpected_broadcom_read,
        }, "MingSettings")

        window = types.SimpleNamespace()
        window.hardware_probe_state = GenerationState()
        window.hardware_refresh_button = Recorder()
        window.hardware_page = Page(window)
        window.hardware_summary_row = Recorder()
        window.hardware_graphics_row = Recorder()
        window.hardware_audio_row = Recorder()
        window.hardware_network_row = Recorder()
        window.applied_broadcom = []
        window.apply_broadcom_status = window.applied_broadcom.append

        refresh(window)
        queued[0][1]({
            "ok": True,
            "devices": {"graphics": {}, "audio": {}, "network": {}},
            "broadcom": {"action": "none", "detected": False},
        }, None)

        self.assertEqual([{"action": "none", "detected": False}], window.applied_broadcom)

    def test_resume_invalidates_old_callbacks_and_only_schedules_bounded_reads(self):
        timers, probes = [], []
        state = generation_state_type()
        signal = executable_function("on_radio_sleep", {
            "GLib": types.SimpleNamespace(timeout_add_seconds=lambda delay, cb: timers.append((delay, cb)))
        }, "MingSettings")
        window = types.SimpleNamespace(
            radio_session=state(), network_page=Page(), wifi_probe_state=state(),
            wifi_connect_state=state(), bluetooth_probe_state=state(),
            ethernet_probe_state=state(), ethernet_busy=False, ethernet_rows=[],
            radio_dirty={"ethernet": False}, ethernet_status_row=Recorder(),
            poll_ethernet_hotplug=lambda: probes.append("ethernet"),
            wifi_switch=Recorder(), wifi_scan_btn=Recorder(), bt_switch=Recorder(),
            bt_status_row=Recorder(), bt_detail_row=Recorder(), bt_repair_row=Recorder(),
            bt_repair_button=Recorder(), wifi_repair_btn=Recorder(), wifi_editor=None,
            close_wifi_editor=lambda: None, clear_wifi_rows=lambda: None,
            wifi_connect_dialog=None, saved_wifi_window=None, wifi_diagnostic_row=Recorder(),
            bt_peers=types.SimpleNamespace(get_first_child=lambda: None),
            on_wifi_status_refresh=lambda _: probes.append("wifi"),
            refresh_bluetooth_status=lambda: probes.append("bluetooth"))
        window.network_page.root = window
        old = [(item, item.begin()) for item in (
            window.wifi_probe_state, window.wifi_connect_state, window.bluetooth_probe_state,
            window.ethernet_probe_state)]

        def emit(sleeping):
            signal(window, None, None, None, None, None,
                   types.SimpleNamespace(unpack=lambda: (sleeping,)))

        cancelled = []
        window.wifi_connect_dialog = types.SimpleNamespace(response=cancelled.append)
        window.saved_wifi_window = types.SimpleNamespace(close=lambda: cancelled.append("closed"))
        emit(True)
        self.assertEqual(["cancel", "closed"], cancelled)
        self.assertEqual([], timers)
        self.assertTrue(all(not item.accept(token) for item, token in old))
        emit(False)
        self.assertEqual([1, 9], [delay for delay, _ in timers])
        self.assertFalse(timers[0][1]())
        self.assertEqual(["wifi", "bluetooth", "ethernet"], probes)
        window.bt_busy = window.wifi_connect_busy = True
        self.assertFalse(timers[1][1]())
        emit(False)
        emit(True)
        self.assertFalse(timers[-1][1]())
        emit(False)
        window.radio_session.invalidate()
        self.assertFalse(timers[-1][1]())
        self.assertEqual(["wifi", "bluetooth", "ethernet", "ethernet"], probes)

    def test_failed_bluetooth_power_command_still_refreshes_and_stale_result_is_ignored(self):
        jobs, refreshes, toasts = [], [], []
        toggle = executable_function("on_bt_toggle", {
            "run_capture_async": lambda command, timeout, on_done: jobs.append(on_done)
        }, "MingSettings")
        window = types.SimpleNamespace(
            bluetooth_probe_state=generation_state_type()(), network_page=Page(),
            loading_bt_state=False, bt_busy=False, bt_peers=Recorder(),
            toast=lambda *args: toasts.append(args),
            refresh_bluetooth_status=lambda **kw: refreshes.append(kw))
        window.network_page.root = window
        switch = Recorder()
        switch.get_active = lambda: True
        toggle(window, switch, None)
        jobs.pop()(1, "", "timeout")
        self.assertFalse(window.bt_busy)
        self.assertEqual([{"expected_power": None}], refreshes)
        self.assertEqual(1, len(toasts))
        toggle(window, switch, None)
        window.bluetooth_probe_state.begin()
        jobs.pop()(0, "", "")
        self.assertEqual(1, len(refreshes))

    def test_bluetooth_repair_refuses_hard_rfkill_after_current_state_recheck(self):
        queued, commands = [], []
        GenerationState = generation_state_type()
        repair_allowed = executable_function("bluetooth_repair_allowed")
        self.assertTrue(repair_allowed({"state": "service_stopped", "rfkill": {}}))
        self.assertTrue(repair_allowed({
            "state": "rfkill_blocked",
            "rfkill": {"soft_blocked": True, "hard_blocked": False},
        }))
        self.assertFalse(repair_allowed({
            "state": "rfkill_blocked",
            "rfkill": {"soft_blocked": False, "hard_blocked": True},
        }))
        self.assertFalse(repair_allowed({"state": "controller_off", "rfkill": {}}))

        def enqueue(task, on_done):
            queued.append((task, on_done))

        def capture(command, timeout, on_done):
            commands.append((command, timeout, on_done))

        repair = executable_function("on_bluetooth_repair", {
            "run_task_async": enqueue,
            "run_capture_async": capture,
            "bluetooth_status_snapshot": lambda: None,
            "bluetooth_repair_allowed": repair_allowed,
        }, "MingSettings")
        window = types.SimpleNamespace(
            bluetooth_probe_state=GenerationState(), network_page=Page(),
            bt_busy=False, refresh_bluetooth_status=lambda: None, bt_repair_button=Recorder(), toasts=[])
        window.network_page.root = window
        window.toast = lambda text, severity: window.toasts.append((text, severity))

        repair(window, None)
        self.assertEqual(1, len(queued))
        queued[0][1]({
            "state": "rfkill_blocked",
            "title": "蓝牙已被硬件开关阻止",
            "rfkill": {"soft_blocked": False, "hard_blocked": True},
        }, None)

        self.assertEqual([], commands)
        self.assertTrue(any(severity == "warning" for _text, severity in window.toasts))

    def test_stale_bluetooth_and_audio_callbacks_do_not_mutate_rows(self):
        GenerationState = generation_state_type()
        bluetooth_jobs, audio_jobs = [], []
        refresh_bluetooth = executable_function("refresh_bluetooth_status", {
            "run_task_async": lambda task, done: bluetooth_jobs.append((task, done)),
            "bluetooth_status_snapshot": lambda: None,
        }, "MingSettings")
        refresh_audio = executable_function("refresh_call_audio_status", {
            "run_task_async": lambda task, done: audio_jobs.append((task, done)),
            "audio_status_snapshot": lambda: None,
        }, "MingSettings")
        window = types.SimpleNamespace(
            bluetooth_probe_state=GenerationState(), audio_probe_state=GenerationState(),
            bt_busy=False, bt_peers=types.SimpleNamespace(get_first_child=lambda: None, set_sensitive=lambda _: None),
            network_page=Page(), bt_status_row=Recorder(), bt_detail_row=Recorder(),
            bt_switch=Recorder(), bt_repair_row=Recorder(), loading_bt_state=False,
            call_audio_status_row=Recorder(), audio_repair_button=Recorder(), audio_test_button=Recorder(),
        )
        window.network_page.root = window
        window.call_audio_status_row.root = window
        window.advanced_page = Page(window)

        refresh_bluetooth(window)
        refresh_bluetooth(window)
        refresh_audio(window)
        refresh_audio(window)
        for recorder in (window.bt_status_row, window.bt_detail_row, window.bt_switch,
                         window.bt_repair_row, window.call_audio_status_row,
                         window.audio_repair_button, window.audio_test_button):
            recorder.calls.clear()

        bluetooth_jobs[0][1]({"state": "ready", "title": "蓝牙可用", "detail": "ok",
                               "hardware": [], "modules": [], "service": {"active": True},
                               "rfkill": {}, "controller": {"powered": True}}, None)
        audio_jobs[0][1]({"available": True, "call_ready": True,
                          "physical_input_present": True, "input_muted": False,
                          "duplex_profile_active": True}, None)

        self.assertEqual([], window.bt_status_row.calls)
        self.assertEqual([], window.call_audio_status_row.calls)

    def test_wifi_connect_result_ignores_stale_or_closed_page(self):
        GenerationState = generation_state_type()
        apply_result = executable_function("apply_wifi_connect_result", {}, "MingSettings")
        window = types.SimpleNamespace(
            wifi_connect_state=GenerationState(), network_page=Page(), toasts=[])
        window.network_page.root = window
        window.toast = lambda text, severity: window.toasts.append((text, severity))

        generation = window.wifi_connect_state.begin()
        window.wifi_connect_state.begin()
        apply_result(window, generation, "Cafe", "00:11:22:33:44:55", {"ok": True}, "")
        generation = window.wifi_connect_state.begin()
        window.network_page.root = None
        apply_result(window, generation, "Cafe", "00:11:22:33:44:55", {"ok": True}, "")

        self.assertEqual([], window.toasts)


@unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"),
                     "requires PyGObject and an X11 display, e.g. xvfb-run")
class WifiNativeGtkTests(unittest.TestCase):
    def test_wifi_inline_editor_with_real_gtk_and_mock_controller(self):
        spec = importlib.util.spec_from_file_location("ming_settings_wifi_test", SETTINGS_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.Adw.init()
        if not hasattr(module.Adw, "NavigationSplitView"):
            self.skipTest("requires libadwaita 1.4+")
        app = module.Adw.Application(application_id="os.ming.Tests.Wireless", flags=module.Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        scans, jobs, events, messages = [], [], [], []
        networks = [
            {"network_id": char * 32, "ssid": name, "bssid": "02:00:00:00:00:0" + char,
             "signal": strength, "security": security, "channel": 36, "band": "5 GHz",
             "ifname": "wlan0", "active": False}
            for char, name, strength, security in (
                ("1", "Ming Home", 95, "WPA2"), ("2", "书房_5G", 82, "WPA3"),
                ("3", "Garden WiFi", 64, "WPA2"), ("4", "访客网络", 48, "--"))
        ]
        diagnostic = {"state": "ready", "present": True, "available": True,
                      "radio": "enabled", "title": "无线网络可用", "detail": "wlan0"}

        def dispatch(task, done):
            if task is module.wifi_diagnostic_snapshot:
                done(diagnostic.copy(), None)
            elif task is module.wifi_scan_snapshot:
                scans.append(done)
            else:
                self.fail("Unexpected probe")

        def pump():
            loop = module.GLib.MainLoop()
            module.GLib.timeout_add(350, loop.quit)
            loop.run()

        # No subprocesses or real radios. Exercise the production page builder,
        # row activation and widget signals, including a late scan completion.
        module.run_task_async = dispatch
        module.run_capture_async = lambda *a, **kw: self.fail("Unexpected command")
        module.run_capture_stdin_async = lambda command, text, timeout, on_done: jobs.append(
            (command, text, on_done))
        module.write_wifi_connect_event = lambda *args: events.append(args)
        module.write_feedback_detail_log = lambda text: messages.append(text)
        module.MingSettings.refresh_ethernet_status = lambda _self: False
        module.MingSettings.refresh_bluetooth_status = lambda _self: False
        module.MingSettings.refresh_time_sync_status = lambda _self: False
        module.MingSettings.toast = lambda _self, text, *args: messages.append(text)
        window = module.MingSettings(app, "network")
        self.addCleanup(window.destroy)
        window.present()
        pump()
        self.assertEqual(len(scans), 1, messages)
        scans.pop()({"ok": True, "networks": networks}, None)
        window.wifi_scan_btn.emit("clicked")
        row = window.wifi_rows.get_row_at_index(0)
        row.activate()
        pump()
        editor = window.wifi_editor
        self.assertIsNotNone(editor, (events, messages))
        self.assertIsInstance(editor.entry, module.Gtk.PasswordEntry)
        self.assertTrue(editor.entry.get_mapped())
        self.assertTrue(editor.entry.get_show_peek_icon())
        self.assertEqual("请输入无线网络密码", editor.entry.get_property("placeholder-text"))
        self.assertIs(window.wifi_rows.get_row_at_index(1), editor.row)
        self.assertFalse(row.get_has_tooltip())
        self.assertGreater(editor.entry.get_width(), 0)
        self.assertEqual(window.content_title.get_text(), "网络与蓝牙")
        evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
        if evidence and shutil.which("import"):
            directory = pathlib.Path(evidence)
            directory.mkdir(parents=True, exist_ok=True)
            subprocess.run(["import", "-window", "root", str(directory / "settings-wifi.png")],
                           check=True, timeout=10)
        editor.entry.set_text("test-only")
        scans.pop()({"ok": True, "networks": []}, None)
        self.assertIs(editor, window.wifi_editor)
        self.assertEqual("test-only", editor.entry.get_text())
        editor.cancel_button.emit("clicked")
        self.assertIsNone(window.wifi_editor)
        self.assertEqual("", editor.entry.get_text())
        self.assertEqual([], jobs)

        row.get_activatable_widget().emit("clicked")
        editor = window.wifi_editor
        editor.entry.emit("activate")
        self.assertTrue(editor.message.get_visible())
        self.assertEqual([], jobs)
        editor.entry.set_text("test-only")
        editor.entry.emit("activate")
        editor.submit_button.emit("clicked")
        self.assertEqual(1, len(jobs))
        command, text, callback = jobs.pop()
        self.assertEqual("test-only\n", text)
        self.assertIn("--password-stdin", command)
        self.assertIn(networks[0]["network_id"], command)
        self.assertNotIn("test-only", repr(command))
        self.assertEqual("", editor.entry.get_text())
        callback(1, json.dumps({"ok": False, "reason_code": "E_WIFI_AUTH_REQUIRED",
                                "reason_text": "密码错误，请重试。"}), "test-only")
        self.assertIs(editor, window.wifi_editor)
        self.assertTrue(editor.row.get_sensitive())
        self.assertIn("密码错误", editor.message.get_text())
        self.assertEqual("重试", editor.submit_button.get_label())
        editor.entry.set_text("retry-only")
        editor.submit_button.emit("clicked")
        self.assertEqual(1, len(jobs))
        jobs.pop()[2](0, json.dumps(dict(networks[0], ok=True, state="connected")), "")
        self.assertIsNone(window.wifi_editor)
        self.assertEqual(1, len(scans))
        self.assertNotIn("test-only", repr((events, messages)))
        self.assertNotIn("retry-only", repr((events, messages)))

        # The saved-profile dialog must never call NetworkManager on cancellation.
        profiles = [dict(name="Ming <Home>", uuid="00000001-1111-1111-1111-111111111111",
                         active=True, auto=True)]
        changes = []

        def change(profile, action):
            changes.append((profile["uuid"], action))
            profiles.remove(profile)
            return ""

        controller = types.SimpleNamespace(
            saved_wifi_profiles=lambda: profiles.copy(), change_wifi_profile=change)
        module.load_device_control = lambda: types.SimpleNamespace(DeviceController=lambda: controller)
        module.run_task_async = lambda task, done: (dispatch(task, done)
            if task in (module.wifi_scan_snapshot, module.wifi_diagnostic_snapshot) else done(task(), None))

        def child_window(parent):
            return next(item for item in module.Gtk.Window.list_toplevels()
                        if item.get_transient_for() is parent and item.get_visible())

        def descendants(widget):
            child = widget.get_first_child()
            while child:
                yield child
                yield from descendants(child)
                child = child.get_next_sibling()

        self.assertTrue(window.open_network_manager())
        saved = child_window(window)
        self.addCleanup(saved.destroy)
        forget = next(item for item in descendants(saved)
                      if isinstance(item, module.Gtk.Button) and item.get_label() == "忘记")
        forget.emit("clicked")
        confirm = child_window(saved)
        self.assertEqual("cancel", confirm.get_default_response())
        confirm.response("cancel")
        pump()
        self.assertEqual([], changes)
        forget.emit("clicked")
        child_window(saved).response("forget")
        pump()
        self.assertEqual([("00000001-1111-1111-1111-111111111111", "forget")], changes)
        self.assertEqual([], profiles)



if __name__ == "__main__":
    unittest.main()
