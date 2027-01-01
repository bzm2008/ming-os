"""Offline regression tests for the actual Settings ethernet entry and CLI.

Only an injected subprocess runner, temporary sysfs and the extracted Settings
callbacks are used. These tests do not connect to NetworkManager, D-Bus or the
internet and do not represent physical network adapter acceptance.
"""
import io
import json
import pathlib
import tempfile
import types
import unittest

from test_device_control import FakeRunner, c_command, load_device_control
from test_settings_radio_audio import Recorder, Page, executable_function, generation_state_type


class Ethernet2702Tests(unittest.TestCase):
    def test_cli_local_ipv6_address_and_dns_without_internet_probe(self):
        device = load_device_control()
        status = c_command("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status")
        detail = c_command("nmcli", "-t", "-f",
                           "GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,WIRED-PROPERTIES.CARRIER,"
                           "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,IP6.GATEWAY,IP6.DNS",
                           "device", "show", "enp1s0")
        route4 = c_command("ip", "-4", "route", "get", "1.1.1.1", "oif", "enp1s0")
        route6 = c_command("ip", "-6", "route", "get", "2606:4700:4700::1111", "oif", "enp1s0")
        runner = FakeRunner({
            status: (0, "enp1s0:ethernet:connected:Wired", ""),
            detail: (0, "WIRED-PROPERTIES.CARRIER:on\n"
                        "IP6.ADDRESS[1]:2001\\:db8\\:\\:27/64\n"
                        "IP6.GATEWAY:fe80\\:\\:1\nIP6.DNS[1]:2001\\:db8\\:\\:53", ""),
            route4: (2, "", "network unreachable"),
            route6: (0, "2606:4700:4700::1111 via fe80::1 dev enp1s0 src 2001:db8::27", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            port = root / "enp1s0"
            port.mkdir()
            (port / "carrier").write_text("1\n")
            controller = device.DeviceController(runner=runner, executable=lambda _: True, net_root=root)
            output = io.StringIO()
            self.assertEqual(device.main(["ethernet-status", "--json", "--no-internet-probe"],
                                         controller=controller, stdout=output), 0)
        result = json.loads(output.getvalue())["devices"][0]
        self.assertEqual(result["ipv6"]["addresses"], ["2001:db8::27/64"])
        self.assertEqual(result["ipv6"]["dns"], ["2001:db8::53"])
        self.assertEqual(result["ipv6"]["gateway"], "fe80::1")
        self.assertEqual(result["internet"]["reason_code"], "E_ETHERNET_ROUTE_CONFIRMED")
        self.assertEqual(result["internet"]["state"], "pending")
        self.assertEqual(runner.commands, [status, detail, route4, route6])

    def test_settings_snapshot_no_probe_by_default_and_failed_explicit_probe_retries_local(self):
        calls = []
        response = {"ok": True, "devices": [{"ifname": "enp1s0"}]}

        def run(command, timeout):
            calls.append(command)
            if "--no-internet-probe" not in command:
                return 124, "", "timeout"
            return 0, json.dumps(response), ""

        snapshot = executable_function("ethernet_status_snapshot", {
            "device_control_cli_command": lambda *args: list(args), "run": run, "json": json})
        self.assertEqual(snapshot(), response)
        fallback = snapshot(True)
        self.assertEqual(fallback["devices"], response["devices"])
        self.assertIn("超时", fallback["internet_probe_error"])
        self.assertEqual(calls, [["ethernet-status", "--json", "--no-internet-probe"],
                                 ["ethernet-status", "--json"],
                                 ["ethernet-status", "--json", "--no-internet-probe"]])

    def test_settings_prefers_online_interface_distinguishes_absence_and_local_only(self):
        class Row(Recorder):
            def __init__(self, title, subtitle):
                super().__init__()
                self.title, self.subtitle = title, subtitle
            def set_use_markup(self, _enabled):
                pass
            def add_suffix(self, _button):
                pass

        class Button:
            def __init__(self, **_kwargs):
                pass
            def set_valign(self, *_args):
                pass
            def connect(self, *_args):
                pass

        queue = []
        refresh = executable_function("refresh_ethernet_status", {
            "run_task_async": lambda _task, done: queue.append(done),
            "Adw": types.SimpleNamespace(ActionRow=Row),
            "Gtk": types.SimpleNamespace(Button=Button, Align=types.SimpleNamespace(CENTER=0)),
        }, "MingSettings")
        window = types.SimpleNamespace(network_page=Page(), ethernet_probe_state=generation_state_type()(),
            ethernet_busy=False, radio_sleeping=False, radio_dirty={"ethernet": False},
            ethernet_status_row=Recorder(), ethernet_rows=[],
            ethernet_detail_grp=types.SimpleNamespace(add=lambda _: None, remove=lambda _: None),
            on_ethernet_repair=lambda *_: None)
        window.network_page.root = window

        offline = {"ifname": "eth0", "state": "disconnected", "carrier": False,
                   "internet": {"state": "offline", "reason_text": "无网线"}}
        route = {"ifname": "eth1", "state": "connected", "carrier": True,
                 "ipv6": {"addresses": ["2001:db8::27/64"], "dns": ["2001:db8::53"], "gateway": "fe80::1"},
                 "internet": {"state": "pending", "reason_code": "E_ETHERNET_ROUTE_CONFIRMED",
                              "reason_text": "已配置路由，未验证网络",
                              "network_manager": {"route_confirmed": True}}}

        refresh(window)
        queue.pop(0)({"ok": True, "devices": [offline, route]}, None)
        self.assertIn(("title", "有线网络已配置路由"), window.ethernet_status_row.calls)
        self.assertIn("IP：2001:db8::27/64 · DNS：2001:db8::53", window.ethernet_rows[1].subtitle)
        self.assertNotIn(("title", "有线网络已联网"), window.ethernet_status_row.calls)

        self.assertNotIn("未知Mbps", window.ethernet_rows[0].subtitle)
        self.assertIn("网线：未连接", window.ethernet_rows[0].subtitle)
        route["ipv6"]["gateway"] = ""
        refresh(window)
        queue.pop(0)({"ok": True, "devices": [route]}, None)
        self.assertIn(("title", "有线网络已连接，互联网待验证"), window.ethernet_status_row.calls)

        route["internet"] = {"state": "online", "reason_text": "探测已通过"}
        refresh(window, probe_internet=True)
        queue.pop(0)({"ok": True, "devices": [offline, route]}, None)
        self.assertEqual(window.ethernet_status_row.calls[-2], ("title", "有线网络已联网"))
        refresh(window)
        queue.pop(0)({"ok": False, "devices": [], "reason_text": "服务不可用"}, None)
        self.assertEqual(window.ethernet_status_row.calls[-2], ("title", "有线网络检测失败"))
        refresh(window)
        queue.pop(0)({"ok": True, "devices": []}, None)
        self.assertEqual(window.ethernet_status_row.calls[-2], ("title", "未检测到有线网络"))

    def test_ethernet_hotplug_refresh_deferred_until_visible_and_idle(self):
        poll = executable_function("poll_ethernet_hotplug", class_name="MingSettings")
        view = types.SimpleNamespace(mapped=False)
        view.get_mapped = lambda: view.mapped
        probes = []
        window = types.SimpleNamespace(network_page=Page(), ethernet_hotplug_view=view,
            ethernet_busy=False, radio_dirty={"ethernet": True})
        window.network_page.root = window
        def refresh():
            probes.append("refresh")
            window.radio_dirty["ethernet"] = False
        window.refresh_ethernet_status = refresh
        poll(window)
        view.mapped = True
        window.ethernet_busy = True
        poll(window)
        self.assertEqual(probes, [])
        self.assertTrue(window.radio_dirty["ethernet"])
        window.ethernet_busy = False
        poll(window)
        poll(window)
        self.assertEqual(probes, ["refresh"])
