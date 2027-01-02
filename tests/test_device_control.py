import importlib.util
import io
import json
import pathlib
import tempfile
import time
import unittest
import base64
from contextlib import redirect_stderr
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
DEVICE_CONTROL = ROOT / "assets" / "ming-device-control.py"
PHONE_DESKTOP = ROOT / "assets" / "ming-phone-desktop.py"
SETTINGS = ROOT / "assets" / "ming-settings.py"


def load_device_control():
    spec = importlib.util.spec_from_file_location("ming_device_control", DEVICE_CONTROL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def c_command(*command):
    return ("env", "LC_ALL=C.UTF-8", *command)


class FakeRunner:
    def __init__(self, responses):
        self.responses = responses
        self.commands = []

    def __call__(self, command, timeout=8):
        command = tuple(command)
        self.commands.append(command)
        response = self.responses.get(command)
        if response is None and command[:2] == ("env", "LC_ALL=C.UTF-8"):
            response = self.responses.get(command[2:])
        if response is None:
            response = (1, "", "not available")
        if isinstance(response, list):
            return response.pop(0)
        return response


class FakeInputRunner(FakeRunner):
    def __init__(self, responses):
        super().__init__(responses)
        self.inputs = []

    def __call__(self, command, input_text, timeout=8):
        self.inputs.append((tuple(command), input_text))
        return super().__call__(command, timeout=timeout)


class BinaryRecordingRunner(FakeRunner):
    """Simulate parecord writing raw PCM to the file supplied in argv."""

    def __call__(self, command, timeout=8):
        command = tuple(command)
        if "parecord" in command:
            self.commands.append(command)
            if command[-1].startswith("--"):
                return 1, "", "missing output file"
            pathlib.Path(command[-1]).write_bytes(b"\x00\xff" * 4096)
            return 124, "", ""
        return super().__call__(command, timeout=timeout)


class WifiClassificationTests(unittest.TestCase):
    DELL_BCM43228 = ("02:00.0 Network controller [0280]: Broadcom BCM43228 [14e4:4359]\n"
                     "\tSubsystem: Dell [1028:0014]\n"
                     "\tKernel driver in use: bcma-pci-bridge\n"
                     "\tKernel modules: bcma")
    @classmethod
    def setUpClass(cls):
        cls.device = load_device_control()

    def classify(self, **overrides):
        snapshot = {
            "wifi_devices": [],
            "pci_output": "",
            "usb_output": "",
            "rfkill_output": "",
            "firmware_output": "",
            "network_error": "",
        }
        snapshot.update(overrides)
        return self.device.classify_wifi(**snapshot)

    MIXED_RFKILL = ("0: phy0: Wireless LAN\n\tSoft blocked: no\n\tHard blocked: yes\n"
                    "1: phy1: Wireless LAN\n\tSoft blocked: no\n\tHard blocked: no")

    def test_internal_block_does_not_hide_independent_usable_usb_interface(self):
        status = self.classify(
            pci_output=self.DELL_BCM43228,
            usb_output="Bus 001 Device 006: ID abcd:1234 USB Wi-Fi Adapter",
            rfkill_output=self.MIXED_RFKILL,
            wifi_devices=[("wlan0", "unavailable"), ("wlx0123", "disconnected")])
        self.assertEqual("ready", status["state"])
        self.assertTrue(status["available"])
        self.assertEqual("none", status["action"])
        self.assertIn("部分", status["detail"])
        self.assertIn("abcd:1234", status["detail"])

    def test_mixed_rfkill_without_any_usable_interface_is_not_all_blocked(self):
        status = self.classify(
            pci_output=self.DELL_BCM43228,
            rfkill_output=self.MIXED_RFKILL,
            wifi_devices=[("wlan0", "unavailable"), ("wlx0123", "unavailable")])
        self.assertFalse(status["available"])
        self.assertNotEqual("rfkill_blocked", status["state"])
        self.assertIn("部分", status["detail"])

    def test_all_explicit_rfkill_entries_still_block(self):
        status = self.classify(
            wifi_devices=[("wlan0", "disconnected"), ("wlx0123", "disconnected")],
            rfkill_output=self.MIXED_RFKILL.replace("Hard blocked: no", "Hard blocked: yes"))
        self.assertFalse(status["available"])
        self.assertEqual("rfkill_blocked", status["state"])

    def test_interface_driver_topology_uses_both_bus_and_device_number(self):
        usb = ("Bus 001 Device 006: ID abcd:1234 USB 802.11n NIC\n"
               "Bus 002 Device 006: ID abcd:2345 USB Wi-Fi Adapter")
        recognized = self.device.DeviceController._wireless_usb(usb)
        status = self.classify(
            usb_output=recognized, usb_inventory_output=usb,
            usb_tree_output=
            "/:  Bus 001.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/4p, 480M\n"
            "    |__ Port 003: Dev 006, If 0, Class=Vendor Specific Class, Driver=[none], 480M\n"
            "/:  Bus 002.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/4p, 480M\n"
            "    |__ Port 004: Dev 006, If 0, Class=Vendor Specific Class, Driver=test_radio, 480M\n"
            "    |__ Port 004: Dev 006, If 1, Class=Vendor Specific Class, Driver=[none], 480M")
        by_id = {record["id"]: record for record in status["usb_diagnostics"]}
        self.assertEqual("wireless_hint", by_id["abcd:1234"]["kind"])
        self.assertEqual([], by_id["abcd:1234"]["drivers"])
        self.assertTrue(by_id["abcd:1234"]["unbound_interface"])
        self.assertEqual(["test_radio"], by_id["abcd:2345"]["drivers"])
        self.assertTrue(by_id["abcd:2345"]["unbound_interface"])
        self.assertEqual("driver_interface_missing", status["state"])
        self.assertFalse(status["available"])

    def test_incomplete_rfkill_probe_never_assumes_an_unblocked_radio(self):
        suffix = "Hard blocked: no"
        self.assertTrue(self.MIXED_RFKILL.endswith(suffix))
        status = self.classify(
            wifi_devices=[("wlan0", "disconnected")],
            rfkill_output=self.MIXED_RFKILL[:-len(suffix)])
        self.assertFalse(status["available"])
        self.assertEqual("rfkill_blocked", status["state"])

    def test_current_b43_bridge_and_usb_candidate_remain_separate(self):
        runner = FakeRunner({
            ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"): (0, "", ""),
            ("lspci", "-nnk"): (0, self.DELL_BCM43228, ""),
            ("lsusb",): (0, "Bus 001 Device 006: ID abcd:1234 USB 802.11 Adapter", ""),
            ("lsusb", "-t"): (0, "/:  Bus 001.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/4p, 480M\n    |__ Port 003: Dev 006, If 0, Class=Vendor Specific Class, Driver=[none], 480M", ""),
            ("/usr/sbin/rfkill", "list", "wifi"): (0, "", ""),
            ("journalctl", "-k", "-b", "--no-pager", "-g",
             "firmware.*(failed|missing|not found)|failed to load.*firmware",
             "-n", "8"): (0, "", ""),
        })
        status = self.device.DeviceController(runner=runner).wifi_status()
        self.assertEqual("driver_interface_missing", status["state"])
        self.assertFalse(status["firmware_missing_confirmed"])
        self.assertEqual("firmware-b43-installer", status["firmware_install_app_id"])
        self.assertIn("abcd:1234", status["detail"])
        self.assertIn("未绑定", status["detail"])
        self.assertIn("不代表", status["detail"])

    def test_suspicious_usb_visible_alongside_b43_without_claiming_wifi(self):
        status = self.classify(pci_output=self.DELL_BCM43228,
                               suspicious_usb_output="Bus 001 Device 006: ID abcd:1234 USB Network Adapter")
        self.assertEqual("driver_interface_missing", status["state"])
        self.assertIn("疑似", status["detail"])
        self.assertIn("abcd:1234", status["detail"])
        self.assertIn("不能确认", status["detail"])

    def test_old_b43_log_does_not_authorize_b43_help_for_usb_only(self):
        status = self.classify(
            usb_output="Bus 001 Device 006: ID abcd:1234 USB Wi-Fi Adapter",
            firmware_output='b43-phy0 ERROR: Firmware file "b43/ucode30_mimo.fw" not found')
        self.assertEqual("driver_missing", status["state"])
        self.assertEqual("none", status["action"])
        self.assertIsNone(status["firmware_install_app_id"])
        self.assertFalse(status["firmware_missing_confirmed"])

    def test_wireless_keyboard_description_does_not_certify_wifi(self):
        usb = self.device.DeviceController._wireless_usb(
            "Bus 001 Device 005: ID abcd:4321 USB Wireless Keyboard")
        self.assertEqual("", usb)

    def test_opaque_usb_enumeration_is_visible_without_claiming_wireless(self):
        runner = FakeRunner({
            ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"): (0, "", ""),
            ("lspci", "-nnk"): (0, self.DELL_BCM43228, ""),
            ("lsusb",): (0, "Bus 001 Device 006: ID abcd:1234 USB Device", ""),
            ("lsusb", "-t"): (0, "", ""),
        })
        status = self.device.DeviceController(runner=runner).wifi_status()
        self.assertIn("abcd:1234", status["detail"])
        self.assertIn("不代表", status["detail"])
        self.assertEqual("driver_interface_missing", status["state"])

    def test_unclassified_usb_is_visible_while_existing_wifi_remains_ready(self):
        status = self.classify(wifi_devices=[("wlan0", "connected")],
                               usb_inventory_output="Bus 001 Device 006: ID abcd:1234 USB Device")
        self.assertEqual("ready", status["state"])
        self.assertIn("abcd:1234", status["detail"])
        self.assertEqual("enumerated_only", status["usb_diagnostics"][0]["kind"])

    def test_failed_nm_probe_does_not_use_stale_connected_output(self):
        runner = FakeRunner({
            ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"): (1, "wlan0:wifi:connected", "timeout"),
            ("lspci", "-nnk"): (0, "", ""), ("lsusb",): (0, "", ""),
        })
        status = self.device.DeviceController(runner=runner).wifi_status()
        self.assertFalse(status["available"])
        self.assertEqual([], status["interfaces"])
        self.assertEqual("diagnostic_unavailable", status["state"])

    def test_nm_wifi_interfaces_resolve_actual_usb_and_bcma_pci_parent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            net = root / "net"
            net.mkdir()
            pci = root / "pci-card"
            pci.mkdir()
            (pci / "subsystem").symlink_to(root / "bus/pci")
            (pci / "vendor").write_text("0x14e4\n")
            (pci / "device").write_text("0x4359\n")
            bcma = pci / "bcma-radio"
            bcma.mkdir()
            (bcma / "subsystem").symlink_to(root / "bus/bcma")
            (bcma / "driver").symlink_to(root / "drivers/b43")
            usb = root / "usb-card"
            usb.mkdir()
            (usb / "subsystem").symlink_to(root / "bus/usb")
            (usb / "idVendor").write_text("abcd\n")
            (usb / "idProduct").write_text("1234\n")
            interface = usb / "usb-radio"
            interface.mkdir()
            (interface / "subsystem").symlink_to(root / "bus/usb")
            (interface / "driver").symlink_to(root / "drivers/test_wifi")
            for name, parent in (("wlan0", bcma), ("wlx1", interface)):
                (net / name).mkdir()
                (net / name / "device").symlink_to(parent)
            runner = FakeRunner({
                ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"):
                    (0, "wlan0:wifi:unavailable\nwlx1:wifi:connected", ""),
                ("lspci", "-nnk"): (0, self.DELL_BCM43228, ""),
                ("lsusb",): (0, "Bus 001 Device 006: ID abcd:1234 USB Device", ""),
            })
            controller = self.device.DeviceController(runner=runner, net_root=net)
            status = controller.wifi_status()
            self.assertEqual("ready", status["state"])
            self.assertEqual([
                dict(name="wlan0", state="unavailable", bus="pci", id="14e4:4359", driver="b43"),
                dict(name="wlx1", state="connected", bus="usb", id="abcd:1234", driver="test_wifi"),
            ], status["interfaces"])
            # Hot-unplug with a stale NM interface must never reuse the old mapping.
            (net / "wlx1" / "device").unlink()
            self.assertEqual("unknown", controller.wifi_status()["interfaces"][1]["bus"])

    def test_aic_storage_mode_is_recognized_not_ready(self):
        for vidpid in ("a69c:5721", "0bda:1a2b", "0cf3:20ff", "0e8d:2870"):
            with self.subTest(vidpid=vidpid):
                status = self.classify(usb_inventory_output=f"Bus 001 Device 006: ID {vidpid} Aic MSC",
                    usb_tree_output="/:  Bus 001.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/4p, 480M\n"
                    "    |__ Port 004: Dev 006, If 0, Class=Mass Storage, Driver=usb-storage, 480M")
                self.assertEqual("usb_storage_mode", status["state"])
                self.assertTrue(status["hardware_detected"])
                self.assertFalse(status["present"])
                self.assertFalse(status["available"])
                self.assertEqual("show_usb_wifi_help", status["action"])
                self.assertTrue(status["usb_diagnostics"][0]["storage_mode"])
                self.assertIn("安装介质模式", status["title"])
                self.assertIn(vidpid, status["detail"])

    def test_dual_mode_usb_does_not_hide_b43_or_break_working_wifi(self):
        storage = "Bus 001 Device 006: ID a69c:5721 aicsemi Aic MSC"
        status = self.classify(pci_output=self.DELL_BCM43228, usb_inventory_output=storage)
        self.assertEqual("show_b43_help", status["action"])
        self.assertIn("a69c:5721", status["detail"])
        self.assertIn("安装介质模式", status["detail"])
        status = self.classify(wifi_devices=[("wlan0", "connected")], usb_inventory_output=storage)
        self.assertTrue(status["available"])
        self.assertEqual("ready", status["state"])

    def test_opaque_multibrand_usb_uses_exact_kernel_aliases_only(self):
        aliases = self.device.wifi_usb_module_aliases(
            "alias usb:v2357p011Ed*dc*dsc*dp*icFFiscFFipFFin* rtw88_8821cu\n"
            "alias usb:v0E8Dp7612d*dc*dsc*dp*ic*isc*ip*in* mt76x2u\n"
            "alias usb:v0A5CpBD29d*dc*dsc*dp*ic*isc*ip*in* brcmfmac\n"
            "alias usb:v0BDAp8152d*dc*dsc*dp*ic*isc*ip*in* r8152\n"
            "alias usb:v0BDAp8150d*dc*dsc*dp*ic*isc*ip*in* rtl8150\n"
            "alias usb:v0A5Cp21E8d*dc*dsc*dp*ic*isc*ip*in* btusb\n"
            "alias usb:v*p*d*dc*dsc*dp*ic08isc*ip*in* rtl8xxxu\n")
        self.assertEqual({"2357:011e": ["rtw88_8821cu"], "0e8d:7612": ["mt76x2u"],
                          "0a5c:bd29": ["brcmfmac"]}, aliases)
        usb = "\n".join(f"Bus 001 Device {i+2:03d}: ID {vidpid} USB Device" for i, vidpid in enumerate(aliases))
        status = self.classify(usb_inventory_output=usb, usb_module_aliases=aliases)
        self.assertTrue(status["hardware_detected"])
        self.assertFalse(status["available"])
        self.assertEqual("driver_missing", status["state"])
        self.assertIn("内核匹配候选", status["detail"])

    def test_generic_storage_even_same_vendor_is_not_a_modeswitch_target(self):
        status = self.classify(usb_inventory_output=
            "Bus 001 Device 005: ID a69c:ffff USB Storage\n"
            "Bus 002 Device 005: ID 1111:1111 USB Mass Storage\n"
            "Bus 003 Device 008: ID 0781:5581 SanDisk Flash Drive")
        self.assertEqual("no_hardware", status["state"])
        self.assertFalse(status["hardware_detected"])
        self.assertTrue(all(not item["storage_mode"] for item in status["usb_diagnostics"]))

    def test_no_wireless_hardware_is_not_reported_as_driver_failure(self):
        status = self.classify()
        self.assertEqual("no_hardware", status["state"])
        self.assertFalse(status["present"])

    def test_detected_hardware_without_interface_is_driver_missing(self):
        status = self.classify(pci_output="02:00.0 Network controller: Intel 7260")
        self.assertEqual("driver_missing", status["state"])

    def test_firmware_error_has_a_distinct_state(self):
        status = self.classify(
            pci_output="02:00.0 Network controller: Intel 7260",
            firmware_output="iwlwifi: failed to load firmware",
        )
        self.assertEqual("firmware_missing", status["state"])

    def test_dell_bcma_binding_is_bridge_only_without_proof_of_missing_firmware(self):
        status = self.classify(pci_output=self.DELL_BCM43228)
        self.assertEqual("driver_interface_missing", status["state"])
        self.assertTrue(status["hardware_detected"])
        self.assertFalse(status["present"])
        self.assertFalse(status["available"])
        self.assertFalse(status["firmware_missing_confirmed"])
        self.assertEqual("show_b43_help", status["action"])
        self.assertEqual("firmware-b43-installer", status["firmware_install_app_id"])
        self.assertIn("firmware-b43-installer", status["detail"])

    def test_dell_b43_firmware_error_is_distinct_from_bridge_detection(self):
        status = self.classify(pci_output=self.DELL_BCM43228,
                               firmware_output='b43-phy0 ERROR: Firmware file "b43/n16initvals30.fw" not found')
        self.assertEqual("firmware_external_required", status["state"])
        self.assertTrue(status["firmware_missing_confirmed"])

    def test_ready_interface_with_historical_b43_error_remains_usable(self):
        status = self.classify(pci_output=self.DELL_BCM43228,
                               wifi_devices=[("wlan0", "disconnected")],
                               firmware_output='b43-phy0 ERROR: Firmware file "b43/ucode30_mimo.fw" not found')
        self.assertEqual("ready", status["state"])
        self.assertEqual("none", status["action"])
        self.assertIsNone(status["firmware_install_app_id"])
        self.assertTrue(status["available"])

    def test_unrelated_bridge_does_not_offer_b43_installer(self):
        status = self.classify(pci_output=self.DELL_BCM43228.replace("14e4:4359", "14e4:9999"))
        self.assertEqual("driver_interface_missing", status["state"])
        self.assertEqual("none", status["action"])
        self.assertIsNone(status["firmware_install_app_id"])

    def test_b43_missing_ucode_is_compatibility_help_not_installable_firmware(self):
        status = self.classify(
            pci_output="02:00.0 Network controller: Broadcom BCM4311",
            firmware_output="b43-phy0 ERROR: Firmware file b43-open/ucode15.fw not found\n"
                            "b43-phy0 ERROR: Firmware file b43/ucode15.fw not found",
        )
        self.assertEqual("firmware_external_required", status["state"])
        self.assertEqual("show_b43_help", status["action"])
        self.assertFalse(status["redistributable_firmware"])
        self.assertIn("不可内置", status["detail"])

    def test_b43_missing_ucode_is_reported_as_compatibility_help_not_auto_fix(self):
        status = self.classify(
            pci_output="02:00.0 Network controller: Broadcom BCM4312",
            firmware_output=(
                'b43-phy0 ERROR: Firmware file "b43-open/ucode15.fw" not found\n'
                'b43-phy0 ERROR: Firmware file "b43/ucode15.fw" not found'
            ),
        )
        self.assertEqual("firmware_external_required", status["state"])
        self.assertEqual("show_b43_help", status["action"])
        self.assertEqual("unredistributable_b43", status["firmware_policy"])
        self.assertFalse(status["redistributable_firmware"])
        self.assertIn("不可内置", status["detail"])

    def test_rfkill_block_wins_over_ready_interface(self):
        status = self.classify(
            wifi_devices=[("wlan0", "disconnected")],
            rfkill_output="Soft blocked: yes\nHard blocked: no",
        )
        self.assertEqual("rfkill_blocked", status["state"])

    def test_resume_waits_for_one_managed_wifi_device(self):
        devices = [("wlan0", "unavailable"), ("wlan1", "unmanaged")]
        waiting = self.classify(wifi_devices=devices)
        self.assertFalse(waiting["available"])
        self.assertTrue(waiting["present"])
        self.assertTrue(self.classify(wifi_devices=devices + [("wlan2", "disconnected")])["available"])

    def test_unblocked_networkmanager_interface_is_ready(self):
        status = self.classify(wifi_devices=[("wlan0", "disconnected")])
        self.assertEqual("ready", status["state"])
        self.assertTrue(status["present"])

    def test_ready_interface_ignores_unrelated_gpu_firmware_error(self):
        status = self.classify(
            wifi_devices=[("wlan0", "disconnected")],
            firmware_output="amdgpu: failed to load firmware",
        )
        self.assertEqual("ready", status["state"])

    def test_tp_link_rtl8821au_usb_adapter_is_wireless_hardware(self):
        usb = self.device.DeviceController._wireless_usb(
            "Bus 001 Device 004: ID 2357:011e TP-Link RTL8821AU USB Adapter")
        status = self.classify(usb_output=usb)
        self.assertIn("RTL8821AU", usb)
        self.assertEqual("driver_missing", status["state"])

    def test_usb_vendor_names_alone_do_not_imply_wireless_hardware(self):
        usb = self.device.DeviceController._wireless_usb(
            "Bus 001 Device 002: ID 0bda:0129 Realtek Semiconductor Corp. Card Reader\n"
            "Bus 001 Device 003: ID 0a5c:21e8 Broadcom Corp. Bluetooth Controller\n"
            "Bus 001 Device 004: ID 0e8d:2008 MediaTek Inc. Android Phone"
        )
        self.assertEqual("", usb)

    def test_unrelated_gpu_firmware_log_is_filtered_out(self):
        filtered = self.device.DeviceController._wireless_firmware(
            "amdgpu: failed to load firmware\n"
            "iwlwifi 0000:02:00.0: failed to load firmware iwlwifi-7260.ucode")
        self.assertNotIn("amdgpu", filtered)
        self.assertIn("iwlwifi", filtered)

    def test_surface_marvell_mwifiex_firmware_error_is_not_hidden_by_wifi_diagnostics(self):
        filtered = self.device.DeviceController._wireless_firmware(
            "mwifiex_pcie 0000:01:00.0: failed to get firmware helper")
        self.assertIn("mwifiex_pcie", filtered)

    def test_probe_uses_absolute_rfkill_path(self):
        runner = FakeRunner({})
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        controller.wifi_status()
        self.assertIn(c_command("/usr/sbin/rfkill", "list", "wifi"), runner.commands)

    def test_failed_hardware_probes_are_diagnostic_unavailable_not_no_hardware(self):
        runner = FakeRunner({
            c_command("lspci", "-nnk"): (1, "", "lspci missing"),
            c_command("lsusb"): (1, "", "lsusb missing"),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        status = controller.wifi_status()
        self.assertEqual("diagnostic_unavailable", status["state"])
        self.assertIn("诊断", status["title"])

    def test_wifi_probes_force_c_locale_for_english_hardware_parsing(self):
        runner = FakeRunner({
            c_command("lspci", "-nnk"): (
                0, "02:00.0 Network controller: Intel 7260", ""),
            c_command("lsusb"): (0, "", ""),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        status = controller.wifi_status()
        self.assertEqual("driver_missing", status["state"])
        self.assertIn(c_command("lspci", "-nnk"), runner.commands)

    def test_suspicious_unknown_usb_network_adapter_needs_diagnosis(self):
        runner = FakeRunner({
            c_command("lspci", "-nnk"): (0, "", ""),
            c_command("lsusb"): (
                0, "Bus 001 Device 004: ID 1234:5678 Acme USB Network Adapter", ""),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        status = controller.wifi_status()
        self.assertEqual("diagnostic_unavailable", status["state"])
        self.assertIn("USB", status["detail"])


class DeviceControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = load_device_control()

    @staticmethod
    def pulse_sink(level, muted=False):
        return (0, json.dumps([{"name": "speaker", "index": 21, "mute": muted,
                                "volume": {"mono": {"value_percent": "%d%%" % level}}}]), "")

    @staticmethod
    def wpctl_record():
        return (0, 'id 11, type PipeWire:Interface:Node\nnode.name = "speaker"\n'
                   'object.serial = "27"\n', "")

    def test_volume_prefers_pactl_and_reads_back_effective_value(self):
        runner = FakeRunner({
            ("pactl", "get-default-sink"): (0, "speaker", ""),
            ("pactl", "--format=json", "list", "sinks"): [
                self.pulse_sink(52), self.pulse_sink(63)],
            ("pactl", "set-sink-volume", "21", "63%"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})
        result = controller.set_volume(63)
        self.assertTrue(result["ok"])
        self.assertEqual("pactl", result["backend"])
        self.assertEqual(63, result["value"])
        self.assertTrue(result["available"])
        self.assertEqual("ready", result["state"])
        self.assertEqual(63, result["requested"])
        self.assertFalse(any("set-sink-mute" in cmd for cmd in runner.commands))

    def test_volume_uses_wpctl_node_and_confirms_unmuted_readback(self):
        runner = FakeRunner({
            ("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"): self.wpctl_record(),
            ("wpctl", "set-volume", "11", "63%"): (0, "", ""),
            ("wpctl", "set-mute", "11", "0"): (0, "", ""),
            ("wpctl", "get-volume", "11"): [
                (0, "Volume: 0.25 [MUTED]", ""), (0, "Volume: 0.63 [MUTED]", ""),
                (0, "Volume: 0.63", "")],
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"wpctl", "pactl", "amixer"})
        result = controller.set_volume(63)
        self.assertTrue(result["ok"])
        self.assertEqual("wpctl", result["backend"])
        self.assertEqual(63, result["value"])
        self.assertEqual([c_command("wpctl", "set-volume", "11", "63%"),
                          c_command("wpctl", "set-mute", "11", "0")],
                         [cmd for cmd in runner.commands if any(s.startswith("set-") for s in cmd)])

    def test_volume_readback_mismatch_is_reported_as_a_failed_write(self):
        runner = FakeRunner({
            ("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"): self.wpctl_record(),
            ("wpctl", "set-volume", "11", "80%"): (0, "", ""),
            ("wpctl", "get-volume", "11"): [(0, "Volume: 0.40", ""), (0, "Volume: 0.50", "")],
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "wpctl")
        result = controller.set_volume(80)
        self.assertFalse(result["ok"])
        self.assertEqual("error", result["state"])
        self.assertEqual("wpctl", result["backend"])
        self.assertEqual(50, result["value"])
        self.assertIn("读回", result["error"])

    def test_wpctl_muted_readback_does_not_write_other_mixers(self):
        runner = FakeRunner({
            ("wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"): self.wpctl_record(),
            ("wpctl", "set-mute", "11", "0"): (0, "", ""),
            ("wpctl", "get-volume", "11"): (0, "Volume: 0.40 [MUTED]", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"wpctl", "pactl", "amixer"})
        result = controller.set_volume(40)
        self.assertFalse(result["ok"])
        self.assertEqual("wpctl", result["backend"])
        self.assertIn("静音", result["error"])
        self.assertFalse(any("amixer" in cmd or "set-sink-volume" in cmd for cmd in runner.commands))

    def test_audio_status_keeps_wpctl_when_pactl_diagnostics_are_unavailable(self):
        runner = FakeRunner({
            ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): (0, "Volume: 0.52", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"wpctl", "pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("wpctl", status["backend"])
        self.assertEqual(52, status["value"])
        self.assertTrue(status["server_available"])
        self.assertTrue(status["playback_ready"])
        self.assertFalse(status["output_muted"])
        self.assertIn(("pactl", "info"), runner.commands)

    def test_dual_pipewire_backends_keep_pactl_device_diagnostics(self):
        runner = FakeRunner({
            ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): (0, "Volume: 0.52", ""),
            ("pactl", "info"): (0, "Default Sink: sink\nDefault Source: source", ""),
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 52%", ""),
            ("pactl", "list", "short", "sinks"): (0, "1\tsink\tmodule\tRUNNING", ""),
            ("pactl", "list", "short", "sources"): (0, "2\tsource\tmodule\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
            ("pactl", "list", "cards"): (0, "Card #1\nName: alsa_card.pci\nActive Profile: output:analog-stereo+input:analog-stereo", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"wpctl", "pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("pactl", status["backend"])
        self.assertEqual("pactl", status["control_backend"])
        self.assertTrue(status["physical_input_present"])
        self.assertEqual("source", status["default_source"])

    def test_ready_wpctl_survives_a_connected_but_broken_pactl_compatibility_layer(self):
        runner = FakeRunner({
            ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): (0, "Volume: 0.52", ""),
            ("pactl", "info"): (0, "Default Sink: \nDefault Source: ", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"wpctl", "pactl"})

        status = controller.audio_status()

        self.assertEqual("wpctl", status["backend"])
        self.assertTrue(status["playback_ready"])
        self.assertEqual(52, status["value"])

    def test_wpctl_only_muted_playback_can_be_repaired_and_read_back(self):
        runner = FakeRunner({
            ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): [
                (0, "Volume: 0.40 [MUTED]", ""),
                (0, "Volume: 0.40", ""),
            ],
            ("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "wpctl")

        result = controller.audio_repair_playback()

        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual("unmuted_pipewire_output", result["action"])

    def test_audio_status_falls_back_from_unavailable_wpctl_to_pactl_then_alsa(self):
        runner = FakeRunner({
            ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): (1, "", "not connected"),
            ("pactl", "info"): (1, "", "Connection refused"),
            ("amixer", "sget", "Master"): (0, "Front Left: Playback 26 [40%] [on]", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"wpctl", "pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("amixer", status["backend"])
        self.assertEqual(40, status["value"])
        self.assertTrue(status["playback_ready"])
        self.assertEqual([
            ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"),
            ("pactl", "info"),
            ("amixer", "sget", "Master"),
        ], runner.commands)

    def test_volume_unmutes_the_current_sink_only_after_volume_readback(self):
        runner = FakeRunner({
            ("pactl", "get-default-sink"): (0, "speaker", ""),
            ("pactl", "--format=json", "list", "sinks"): [
                self.pulse_sink(95, True), self.pulse_sink(63, True), self.pulse_sink(63)],
            ("pactl", "set-sink-volume", "21", "63%"): (0, "", ""),
            ("pactl", "set-sink-mute", "21", "0"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "pactl")
        result = controller.set_volume(63)
        self.assertTrue(result["ok"])
        self.assertEqual(c_command("pactl", "set-sink-volume", "21", "63%"), runner.commands[2])
        self.assertEqual(c_command("pactl", "set-sink-mute", "21", "0"), runner.commands[5])
        self.assertEqual(c_command("pactl", "--format=json", "list", "sinks"), runner.commands[-1])

    def test_volume_without_usable_backend_is_explicitly_unavailable(self):
        controller = self.device.DeviceController(
            runner=FakeRunner({}), executable=lambda _name: False)

        result = controller.set_volume(63)

        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual("unavailable", result["state"])
        self.assertEqual("", result["backend"])
        self.assertIsNone(result["value"])
        self.assertEqual(63, result["requested"])

    def test_volume_never_writes_master_when_default_identity_unknown(self):
        runner = FakeRunner({
            ("pactl", "get-default-sink"): (1, "", "no server"),
            ("amixer", "sset", "Master", "40%"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})
        result = controller.set_volume(40)
        self.assertFalse(result["ok"])
        self.assertFalse(any("amixer" in command for command in runner.commands))

    def test_audio_status_reports_call_ready_input_and_duplex_profile(self):
        runner = FakeRunner({
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "info"): (
                0,
                "Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo\n"
                "Default Source: alsa_input.pci-0000_00_1f.3.analog-stereo",
                "",
            ),
            ("pactl", "list", "short", "sources"): (
                0, "42\talsa_input.pci-0000_00_1f.3.analog-stereo\tmodule-alsa-card.c\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
            ("pactl", "list", "cards"): (
                0,
                "Card #42\nName: alsa_card.pci-0000_00_1f.3\nProfiles:\n"
                "\toutput:analog-stereo+input:analog-stereo: Analog Stereo Duplex (available: yes)\n"
                "Active Profile: output:analog-stereo+input:analog-stereo\n",
                "",
            ),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        status = controller.audio_status()

        self.assertTrue(status["available"])
        self.assertTrue(status["call_ready"])
        self.assertEqual("alsa_input.pci-0000_00_1f.3.analog-stereo", status["default_source"])
        self.assertTrue(status["physical_input_present"])
        self.assertTrue(status["duplex_profile_active"])
        self.assertFalse(status["input_muted"])
        self.assertFalse(status["output_muted"])

    def test_pactl_card_parser_accepts_real_indented_card_fields(self):
        cards = self.device.DeviceController._pactl_cards(
            "Card #42\n"
            "\tName: alsa_card.pci-0000_00_1f.3\n"
            "\tProfiles:\n"
            "\t\toutput:analog-stereo+input:analog-stereo: Analog Stereo Duplex (available: yes)\n"
            "\tActive Profile: output:analog-stereo+input:analog-stereo\n"
        )

        self.assertEqual("alsa_card.pci-0000_00_1f.3", cards[0]["name"])
        self.assertEqual(
            "output:analog-stereo+input:analog-stereo", cards[0]["active_profile"])
        self.assertEqual(
            [{"name": "output:analog-stereo+input:analog-stereo", "available": True}],
            cards[0]["profiles"],
        )

    def test_audio_status_falls_back_to_alsa_when_pulseaudio_is_unavailable(self):
        runner = FakeRunner({
            ("pactl", "info"): (1, "", "Connection failure: Connection refused"),
            ("amixer", "sget", "Master"): (0, "Front Left: Playback 40 [50%] [on]", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("ready", status["state"])
        self.assertTrue(status["server_available"])
        self.assertTrue(status["playback_ready"])
        self.assertEqual("amixer", status["backend"])
        self.assertIn(("amixer", "sget", "Master"), runner.commands)

    def test_audio_status_identifies_a_stopped_pipewire_session_without_other_backends(self):
        runner = FakeRunner({
            ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): (1, "", "PipeWire not connected"),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "wpctl")

        status = controller.audio_status()

        self.assertEqual("wpctl", status["backend"])
        self.assertEqual("no_server", status["state"])
        self.assertFalse(status["server_available"])
        self.assertIn("PipeWire", status["error"])

    def test_audio_status_reports_missing_default_sink(self):
        runner = FakeRunner({
            ("pactl", "info"): (0, "Default Sink: \nDefault Source: source", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("no_default_sink", status["state"])
        self.assertTrue(status["server_available"])
        self.assertFalse(status["default_sink_present"])
        self.assertFalse(status["playback_ready"])

    def test_audio_status_lists_repairable_sinks_when_default_sink_is_missing(self):
        runner = FakeRunner({
            ("pactl", "info"): (0, "Default Sink: \nDefault Source: source", ""),
            ("pactl", "list", "short", "sinks"): (
                0,
                "0\talsa_output.pci-0000_00_1f.3.analog-stereo\tmodule-alsa-card.c\ts16le\tIDLE\n"
                "1\talsa_output.pci-0000_01_00.1.hdmi-stereo\tmodule-alsa-card.c\ts16le\tIDLE",
                "",
            ),
            ("pactl", "list", "cards"): (
                0,
                "Card #1\n"
                "\tName: alsa_card.pci-0000_00_1f.3\n"
                "\tProfiles:\n"
                "\t\toutput:analog-stereo: Analog Stereo Output (available: yes)\n"
                "\tActive Profile: off\n",
                "",
            ),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("no_default_sink", status["state"])
        self.assertEqual(
            ["internal", "hdmi"], [item["kind"] for item in status["playback_devices"]])
        self.assertEqual("off", status["cards"][0]["active_profile"])

    def test_audio_repair_playback_recovers_pactl_sink_when_default_sink_is_blank(self):
        internal = "alsa_output.pci-0000_00_1f.3.analog-stereo"
        runner = FakeRunner({
            ("pactl", "info"): [
                (0, "Default Sink: \nDefault Source: source", ""),
                (0, "Default Sink: %s\nDefault Source: source" % internal, ""),
            ],
            ("pactl", "list", "short", "sinks"): [
                (0, "0\t%s\tmodule-alsa-card.c\ts16le\tIDLE" % internal, ""),
                (0, "0\t%s\tmodule-alsa-card.c\ts16le\tRUNNING" % internal, ""),
            ],
            ("pactl", "list", "cards"): [
                (0, "Card #1\nName: alsa_card.pci-0000_00_1f.3\nActive Profile: output:analog-stereo\n", ""),
                (0, "Card #1\nName: alsa_card.pci-0000_00_1f.3\nActive Profile: output:analog-stereo\n", ""),
            ],
            ("pactl", "set-default-sink", internal): (0, "", ""),
            ("pactl", "set-sink-mute", internal, "0"): (0, "", ""),
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "list", "short", "sources"): (0, "1\tsource\tmodule\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "pactl")

        result = controller.audio_repair_playback()

        self.assertTrue(result["ok"])
        self.assertEqual("selected_internal_output", result["action"])
        self.assertEqual(internal, result["status"]["default_sink"])
        self.assertIn(("pactl", "set-default-sink", internal), runner.commands)
        self.assertIn(("pactl", "set-sink-mute", internal, "0"), runner.commands)

    def test_audio_status_reports_muted_output_as_not_ready(self):
        runner = FakeRunner({
            ("pactl", "info"): (0, "Default Sink: sink\nDefault Source: source", ""),
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "list", "short", "sources"): (0, "1\tsource\tmodule\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: yes", ""),
            ("pactl", "list", "cards"): (
                0, "Card #1\nName: alsa_card.pci\nActive Profile: output:analog-stereo\n", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("muted", status["state"])
        self.assertTrue(status["default_sink_present"])
        self.assertTrue(status["playback_profile_valid"])
        self.assertFalse(status["playback_ready"])

    def test_audio_status_reports_invalid_active_playback_profile(self):
        runner = FakeRunner({
            ("pactl", "info"): (
                0, "Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo\nDefault Source: source", ""),
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "list", "short", "sources"): (0, "1\tsource\tmodule\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
            ("pactl", "list", "cards"): (
                0, "Card #1\n\tName: alsa_card.pci-0000_00_1f.3\n\tActive Profile: off\n", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        status = controller.audio_status()

        self.assertEqual("invalid_profile", status["state"])
        self.assertFalse(status["playback_profile_valid"])
        self.assertFalse(status["playback_ready"])

    def test_audio_status_exposes_selectable_playback_devices(self):
        runner = FakeRunner({
            ("pactl", "info"): (
                0, "Default Sink: bluez_output.00_11_22.a2dp-sink\nDefault Source: source", ""),
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "list", "short", "sinks"): (
                0,
                "0\talsa_output.pci-0000_00_1f.3.analog-stereo\tmodule-alsa-card.c\ts16le\tSUSPENDED\n"
                "1\talsa_output.pci-0000_01_00.1.hdmi-stereo\tmodule-alsa-card.c\ts16le\tIDLE\n"
                "2\tbluez_output.00_11_22.a2dp-sink\tmodule-bluez5-device.c\ts16le\tRUNNING\n"
                "3\talsa_output.usb-Plantronics.analog-stereo\tmodule-alsa-card.c\ts16le\tIDLE",
                "",
            ),
            ("pactl", "list", "short", "sources"): (0, "1\tsource\tmodule\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
            ("pactl", "list", "cards"): (0, "Card #1\nName: bluez_card.00_11_22\nActive Profile: a2dp-sink\n", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        devices = controller.audio_status()["playback_devices"]

        self.assertEqual(
            ["internal", "hdmi", "bluetooth", "usb"], [item["kind"] for item in devices])
        self.assertEqual("bluez_output.00_11_22.a2dp-sink", devices[2]["id"])
        self.assertTrue(devices[2]["active"])
        self.assertTrue(all(item["available"] for item in devices))

    def test_audio_status_does_not_treat_an_unavailable_default_hdmi_sink_as_playback_ready(self):
        runner = FakeRunner({
            ("pactl", "info"): (
                0, "Default Sink: alsa_output.pci-0000_01_00.1.hdmi-stereo\nDefault Source: source", ""),
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "list", "short", "sinks"): (
                0, "0\talsa_output.pci-0000_01_00.1.hdmi-stereo\tmodule\ts16le\tUNAVAILABLE\n"
                "1\talsa_output.pci-0000_00_1f.3.analog-stereo\tmodule\ts16le\tIDLE", ""),
            ("pactl", "list", "short", "sources"): (0, "1\tsource\tmodule\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
            ("pactl", "list", "cards"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        status = controller.audio_status()

        self.assertFalse(status["playback_ready"])
        default = next(item for item in status["playback_devices"] if item["active"])
        self.assertFalse(default["available"])

    def test_audio_repair_playback_preserves_valid_user_selected_external_output(self):
        runner = FakeRunner({})
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "pactl")
        controller.audio_status = lambda: {
            "backend": "pactl", "server_available": True,
            "playback_ready": True, "default_sink_present": True,
            "default_sink": "bluez_output.00_11_22.a2dp-sink",
            "playback_devices": [{
                "id": "bluez_output.00_11_22.a2dp-sink", "kind": "bluetooth",
                "available": True, "active": True,
            }],
        }

        result = controller.audio_repair_playback()

        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])
        self.assertEqual("preserved_selected_output", result["action"])
        self.assertFalse(any(command[:2] == ("pactl", "set-default-sink") for command in runner.commands))

    def test_audio_repair_playback_restores_an_invalid_profile_on_the_active_sink(self):
        sink = "alsa_output.pci-0000_00_1f.3.analog-stereo"
        card = "alsa_card.pci-0000_00_1f.3"
        before = {
            "backend": "pactl", "server_available": True,
            "playback_ready": False, "default_sink_present": True,
            "playback_profile_valid": False, "output_muted": False,
            "default_sink": sink, "playback_devices": [{
                "id": sink, "kind": "internal", "available": True, "active": True,
            }],
            "cards": [{
                "name": card, "active_profile": "off",
                "profiles": [{"name": "output:analog-stereo", "available": True}],
            }],
        }
        after = dict(before, playback_ready=True, playback_profile_valid=True)
        statuses = [before, after]
        runner = FakeRunner({
            ("pactl", "set-card-profile", card, "output:analog-stereo"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "pactl")
        controller.audio_status = lambda: statuses.pop(0)

        result = controller.audio_repair_playback()

        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual("repaired_active_profile", result["action"])
        self.assertIn(
            ("pactl", "set-card-profile", card, "output:analog-stereo"), runner.commands)

    def test_selecting_an_active_output_repairs_its_invalid_profile(self):
        sink = "alsa_output.pci-0000_00_1f.3.analog-stereo"
        card = "alsa_card.pci-0000_00_1f.3"
        before = {
            "backend": "pactl", "server_available": True,
            "playback_ready": False, "default_sink_present": True,
            "playback_profile_valid": False, "output_muted": False,
            "default_sink": sink, "playback_devices": [{
                "id": sink, "kind": "internal", "available": True, "active": True,
            }],
            "cards": [{
                "name": card, "active_profile": "off",
                "profiles": [{"name": "output:analog-stereo", "available": True}],
            }],
        }
        after = dict(before, playback_ready=True, playback_profile_valid=True)
        statuses = [before, before, after]
        runner = FakeRunner({
            ("pactl", "set-card-profile", card, "output:analog-stereo"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "pactl")
        controller.audio_status = lambda: statuses.pop(0)

        result = controller.audio_select_output(sink)

        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual("repaired_active_output", result["action"])
        self.assertIn(
            ("pactl", "set-card-profile", card, "output:analog-stereo"), runner.commands)

    def test_audio_repair_playback_selects_internal_analog_only_when_no_output_is_valid(self):
        before = {
            "backend": "pactl", "server_available": True,
            "playback_ready": False, "default_sink_present": False,
            "default_sink": "", "playback_devices": [
                {"id": "alsa_output.pci-0000_01_00.1.hdmi-stereo", "kind": "hdmi", "available": True, "active": False},
                {"id": "alsa_output.pci-0000_00_1f.3.analog-stereo", "kind": "internal", "available": True, "active": False},
                {"id": "bluez_output.00_11_22.a2dp-sink", "kind": "bluetooth", "available": True, "active": False},
            ],
        }
        after = dict(before, playback_ready=True, default_sink_present=True,
                     default_sink="alsa_output.pci-0000_00_1f.3.analog-stereo")
        statuses = [before, after]
        runner = FakeRunner({
            ("pactl", "set-default-sink", "alsa_output.pci-0000_00_1f.3.analog-stereo"): (0, "", ""),
            ("pactl", "set-sink-mute", "alsa_output.pci-0000_00_1f.3.analog-stereo", "0"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "pactl")
        controller.audio_status = lambda: statuses.pop(0)

        result = controller.audio_repair_playback()

        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual("selected_internal_output", result["action"])
        self.assertIn(
            ("pactl", "set-default-sink", "alsa_output.pci-0000_00_1f.3.analog-stereo"),
            runner.commands,
        )
        self.assertNotIn(
            ("pactl", "set-default-sink", "alsa_output.pci-0000_01_00.1.hdmi-stereo"),
            runner.commands,
        )

    def test_audio_repair_playback_restores_valid_persisted_user_output_before_internal(self):
        before = {
            "backend": "pactl", "server_available": True,
            "playback_ready": False, "default_sink_present": False,
            "default_sink": "", "playback_devices": [
                {"id": "alsa_output.pci-0000_01_00.1.hdmi-stereo", "kind": "hdmi", "available": True, "active": False},
                {"id": "alsa_output.pci-0000_00_1f.3.analog-stereo", "kind": "internal", "available": True, "active": False},
            ],
        }
        after = dict(before, playback_ready=True, default_sink_present=True,
                     default_sink="alsa_output.pci-0000_01_00.1.hdmi-stereo")
        statuses = [before, after]
        runner = FakeRunner({
            ("pactl", "set-default-sink", "alsa_output.pci-0000_01_00.1.hdmi-stereo"): (0, "", ""),
            ("pactl", "set-sink-mute", "alsa_output.pci-0000_01_00.1.hdmi-stereo", "0"): (0, "", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            settings_path = pathlib.Path(directory, "settings.json")
            settings_path.write_text(json.dumps({
                "audio_output_selection": "alsa_output.pci-0000_01_00.1.hdmi-stereo"}),
                encoding="utf-8")
            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "pactl",
                settings_path=settings_path)
            controller.audio_status = lambda: statuses.pop(0)

            result = controller.audio_repair_playback()

        self.assertTrue(result["ok"])
        self.assertEqual("restored_saved_output", result["action"])
        self.assertIn(
            ("pactl", "set-default-sink", "alsa_output.pci-0000_01_00.1.hdmi-stereo"),
            runner.commands,
        )
        self.assertNotIn(
            ("pactl", "set-default-sink", "alsa_output.pci-0000_00_1f.3.analog-stereo"),
            runner.commands,
        )

    def test_audio_select_output_uses_a_reported_available_sink_and_reads_back(self):
        before = {
            "backend": "pactl", "server_available": True,
            "default_sink": "alsa_output.pci-0000_00_1f.3.analog-stereo",
            "playback_devices": [
                {"id": "alsa_output.pci-0000_00_1f.3.analog-stereo", "kind": "internal", "available": True, "active": True},
                {"id": "alsa_output.pci-0000_01_00.1.hdmi-stereo", "kind": "hdmi", "available": True, "active": False},
            ],
        }
        after = dict(before, default_sink="alsa_output.pci-0000_01_00.1.hdmi-stereo",
                     playback_devices=[
                         dict(before["playback_devices"][0], active=False),
                         dict(before["playback_devices"][1], active=True),
                     ])
        statuses = [before, after]
        runner = FakeRunner({
            ("pactl", "set-default-sink", "alsa_output.pci-0000_01_00.1.hdmi-stereo"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "pactl")
        controller.audio_status = lambda: statuses.pop(0)

        result = controller.audio_select_output("alsa_output.pci-0000_01_00.1.hdmi-stereo")

        self.assertTrue(result["ok"])
        self.assertEqual("alsa_output.pci-0000_01_00.1.hdmi-stereo", result["selected"])
        self.assertIn(
            ("pactl", "set-default-sink", "alsa_output.pci-0000_01_00.1.hdmi-stereo"),
            runner.commands,
        )

    def test_audio_select_output_cli_uses_structured_device_identifier(self):
        class Selector:
            def __init__(self):
                self.selected = ""

            def audio_select_output(self, output_id):
                self.selected = output_id
                return {"ok": True, "selected": output_id}

        selector = Selector()
        output = io.StringIO()

        rc = self.device.main(
            ["audio-select-output", "--id", "alsa_output.pci.internal"],
            controller=selector, stdout=output)

        self.assertEqual(0, rc)
        self.assertEqual("alsa_output.pci.internal", selector.selected)
        self.assertEqual("alsa_output.pci.internal", json.loads(output.getvalue())["selected"])

    def test_call_audio_repair_selects_internal_duplex_only_when_input_is_missing(self):
        card_before = (
            "Card #42\nName: alsa_card.pci-0000_00_1f.3\nProfiles:\n"
            "\toutput:analog-stereo+input:analog-stereo: Analog Stereo Duplex (available: yes)\n"
            "Active Profile: output:analog-stereo\n"
        )
        card_after = card_before.replace(
            "Active Profile: output:analog-stereo",
            "Active Profile: output:analog-stereo+input:analog-stereo")
        source = "42\talsa_input.pci-0000_00_1f.3.analog-stereo\tmodule-alsa-card.c\tRUNNING"
        runner = FakeRunner({
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): [(0, "Volume: 50%", "")] * 2,
            ("pactl", "info"): [
                (0, "Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo\nDefault Source:", ""),
                (0, "Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo\nDefault Source: alsa_input.pci-0000_00_1f.3.analog-stereo", ""),
            ],
            ("pactl", "list", "short", "sources"): [(0, "", ""), (0, source, ""), (0, source, "")],
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): [(0, "Mute: no", "")] * 2,
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): [(0, "Mute: no", "")] * 2,
            ("pactl", "list", "cards"): [(0, card_before, ""), (0, card_after, "")],
            ("pactl", "set-card-profile", "alsa_card.pci-0000_00_1f.3",
             "output:analog-stereo+input:analog-stereo"): (0, "", ""),
            ("pactl", "set-default-source", "alsa_input.pci-0000_00_1f.3.analog-stereo"): (0, "", ""),
            ("pactl", "set-source-mute", "@DEFAULT_SOURCE@", "0"): (0, "", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        result = controller.audio_repair_call()

        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual("set_duplex_profile", result["action"])
        self.assertIn(
            ("pactl", "set-card-profile", "alsa_card.pci-0000_00_1f.3",
             "output:analog-stereo+input:analog-stereo"), runner.commands)
        self.assertIn(
            ("pactl", "set-default-source", "alsa_input.pci-0000_00_1f.3.analog-stereo"),
            runner.commands)

    def test_call_audio_repair_preserves_existing_external_input(self):
        runner = FakeRunner({
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "info"): (
                0, "Default Sink: bluez_output.00_11_22\nDefault Source: alsa_input.usb-Plantronics", ""),
            ("pactl", "list", "short", "sources"): (
                0, "42\talsa_input.usb-Plantronics\tmodule-alsa-card.c\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
            ("pactl", "list", "cards"): (0, "Card #1\nName: bluez_card.00_11_22\nActive Profile: a2dp-sink\n", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})

        result = controller.audio_repair_call()

        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])
        self.assertEqual("preserved_existing_input", result["action"])
        self.assertFalse(any(command[:2] == ("pactl", "set-card-profile") for command in runner.commands))

    def test_microphone_test_accepts_three_second_pulseaudio_capture(self):
        info = (
            "Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo\n"
            "Default Source: alsa_input.pci-0000_00_1f.3.analog-stereo")
        source = "42\talsa_input.pci-0000_00_1f.3.analog-stereo\tmodule-alsa-card.c\tRUNNING"
        cards = (
            "Card #42\nName: alsa_card.pci-0000_00_1f.3\nProfiles:\n"
            "\toutput:analog-stereo+input:analog-stereo: Analog Stereo Duplex (available: yes)\n"
            "Active Profile: output:analog-stereo+input:analog-stereo\n")
        record_command = (
            "timeout", "3", "parecord", "--raw", "--format=s16le", "--rate=16000",
            "--channels=1", "--device=@DEFAULT_SOURCE@")
        runner = BinaryRecordingRunner({
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): [(0, "Volume: 50%", "")] * 2,
            ("pactl", "info"): [(0, info, "")] * 2,
            ("pactl", "list", "short", "sources"): [(0, source, "")] * 2,
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): [(0, "Mute: no", "")] * 2,
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): [(0, "Mute: no", "")] * 2,
            ("pactl", "list", "cards"): [(0, cards, "")] * 2,
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer", "parecord"})

        result = controller.audio_test_input()

        self.assertTrue(result["ok"])
        self.assertEqual(3, result["seconds"])
        self.assertGreaterEqual(result["bytes"], 4096)
        record_commands = [command for command in runner.commands if "parecord" in command]
        self.assertEqual(1, len(record_commands))
        self.assertEqual(record_command, record_commands[0][:-1])

    def test_audio_status_cli_emits_json_for_settings(self):
        runner = FakeRunner({
            ("pactl", "get-sink-volume", "@DEFAULT_SINK@"): (0, "Volume: 50%", ""),
            ("pactl", "info"): (0, "Default Sink: sink\nDefault Source: source", ""),
            ("pactl", "list", "short", "sources"): (0, "1\tsource\tmodule\tRUNNING", ""),
            ("pactl", "get-source-mute", "@DEFAULT_SOURCE@"): (0, "Mute: no", ""),
            ("pactl", "get-sink-mute", "@DEFAULT_SINK@"): (0, "Mute: no", ""),
            ("pactl", "list", "cards"): (0, "Card #1\nName: alsa_card.pci\nActive Profile: output:analog-stereo+input:analog-stereo", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name in {"pactl", "amixer"})
        output = io.StringIO()

        rc = self.device.main(["audio-status", "--json"], controller=controller, stdout=output)

        self.assertEqual(0, rc)
        payload = json.loads(output.getvalue())
        self.assertIn("call_ready", payload)
        self.assertEqual("pactl", payload["backend"])

    def test_brightness_without_sysfs_device_is_explicitly_unavailable(self):
        runner = FakeRunner({})
        with tempfile.TemporaryDirectory() as directory:
            controller = self.device.DeviceController(
                runner=runner,
                executable=lambda _name: True,
                backlight_root=pathlib.Path(directory),
            )
            result = controller.set_brightness(50)
        self.assertFalse(result["ok"])
        self.assertEqual("xrandr-software", result["backend"])
        self.assertIn(
            ("/usr/local/bin/ming-display-control", "software-set", "50", "--json"),
            runner.commands)

    def test_brightness_rejects_zero_before_running_a_command(self):
        runner = FakeRunner({})
        with tempfile.TemporaryDirectory() as directory:
            pathlib.Path(directory, "intel_backlight").mkdir()
            controller = self.device.DeviceController(
                runner=runner,
                executable=lambda name: name == "brightnessctl",
                backlight_root=pathlib.Path(directory),
            )
            result = controller.set_brightness(0)
        self.assertFalse(result["ok"])
        self.assertIn("between 1 and 100", result["error"])
        self.assertEqual([], runner.commands)

    def _brightness_case(self, request=72, limit=1000, actual=None, failure=None):
        with tempfile.TemporaryDirectory() as directory:
            panel = pathlib.Path(directory, "intel_backlight")
            panel.mkdir()
            (panel / "max_brightness").write_text(str(limit))
            (panel / "brightness").write_text(str(round(.61 * limit)))
            if actual is not None:
                (panel / "actual_brightness").write_text(str(actual))

            def runner(argv, timeout=0):
                self.assertEqual(c_command("brightnessctl", "--class=backlight",
                                           "--device=intel_backlight", "set", "720"), tuple(argv))
                if failure == "unplug":
                    (panel / "brightness").unlink()
                return 1, "", "Permission denied"

            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "brightnessctl",
                backlight_root=pathlib.Path(directory))
            if failure:
                with mock.patch("os.open", side_effect=PermissionError()):
                    return controller.set_brightness(request)
            return controller.set_brightness(request)

    def test_brightness_is_read_back_after_setting(self):
        result = self._brightness_case()
        self.assertTrue(result["ok"])
        self.assertEqual(72, result["value"])
        self.assertTrue(result["available"])
        self.assertEqual("ready", result["state"])
        self.assertEqual("sysfs", result["backend"])
        self.assertEqual(72, result["requested"])

    def test_brightness_readback_mismatch_reports_error_and_actual_value(self):
        result = self._brightness_case(actual=1000)
        self.assertFalse(result["ok"])
        self.assertTrue(result["available"])
        self.assertEqual("error", result["state"])
        self.assertEqual(100, result["value"])
        self.assertEqual(72, result["requested"])
        self.assertIn("72%", result["error"])
        self.assertIn("100%", result["error"])

    def test_hardware_brightness_write_failure_returns_actual_value_for_ui_rollback(self):
        result = self._brightness_case(failure="permission")
        self.assertFalse(result["ok"])
        self.assertTrue(result["available"])
        self.assertEqual("error", result["state"])
        self.assertEqual(72, result["requested"])
        self.assertEqual(61, result["value"])
        self.assertIn("权限", result["error"])
        self.assertEqual("brightnessctl", result["backend"])

    def test_hardware_brightness_write_and_read_failure_is_not_available(self):
        result = self._brightness_case(failure="unplug")
        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertIsNone(result["value"])
        self.assertEqual("error", result["state"])

    def test_brightness_readback_accepts_a_single_hardware_quantization_step(self):
        result = self._brightness_case(limit=15)
        self.assertTrue(result["ok"])
        self.assertTrue(result["available"])
        self.assertEqual("ready", result["state"])
        self.assertEqual(73, result["value"])
        self.assertEqual(72, result["requested"])

    def test_brightness_readback_rejects_a_nonmatching_coarse_hardware_step(self):
        result = self._brightness_case(request=50, actual=2, limit=2)
        self.assertFalse(result["ok"])
        self.assertEqual("error", result["state"])
        self.assertEqual(100, result["value"])

    def test_brightness_invalid_readback_is_unavailable_instead_of_a_fake_percentage(self):
        result = self._brightness_case(actual=1200)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["value"])
        self.assertFalse(result["available"])
        self.assertEqual("unavailable", result["state"])
        self.assertEqual(72, result["requested"])
        self.assertEqual(
            {"ok", "available", "state", "backend", "requested", "value", "error"},
            set(result),
        )

    def test_brightness_without_hardware_is_explicitly_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = self.device.DeviceController(
                runner=FakeRunner({}),
                executable=lambda _name: True,
                backlight_root=pathlib.Path(directory),
            )

            result = controller.set_brightness(50)

        self.assertFalse(result["ok"])
        self.assertFalse(result["available"])
        self.assertEqual("unavailable", result["state"])
        self.assertEqual("xrandr-software", result["backend"])
        self.assertIsNone(result["value"])
        self.assertEqual(50, result["requested"])

    def test_brightness_uses_reversible_x11_fallback_without_physical_backlight(self):
        runner = FakeRunner({
            ("/usr/local/bin/ming-display-control", "software-set", "45", "--json"): (
                0, json.dumps({
                    "ok": True, "available": True, "state": "ready",
                    "backend": "xrandr-software", "requested": 45, "value": 45,
                    "outputs": ["HDMI-1", "DP-1"], "error": "",
                }), ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            controller = self.device.DeviceController(
                runner=runner,
                executable=lambda name: name == "/usr/local/bin/ming-display-control",
                backlight_root=pathlib.Path(directory) / "backlight",
            )
            result = controller.set_brightness(45)

        self.assertTrue(result["ok"])
        self.assertEqual("xrandr-software", result["backend"])
        self.assertEqual(45, result["value"])
        self.assertEqual(["HDMI-1", "DP-1"], result["outputs"])

    def test_software_brightness_rolls_back_previously_changed_outputs_on_failure(self):
        runner = FakeRunner({
            ("/usr/local/bin/ming-display-control", "software-set", "45", "--json"): (
                2, json.dumps({
                    "ok": False, "available": False, "state": "error",
                    "backend": "xrandr-software", "requested": 45, "value": 80,
                    "outputs": ["HDMI-1", "DP-1"], "error": "DP-1 设置失败，已恢复",
                }), ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            controller = self.device.DeviceController(
                runner=runner,
                executable=lambda name: name == "/usr/local/bin/ming-display-control",
                backlight_root=pathlib.Path(directory) / "backlight",
            )
            result = controller.set_brightness(45)

        self.assertFalse(result["ok"])
        self.assertEqual("error", result["state"])
        self.assertEqual(80, result["value"])
        self.assertFalse(any(command[0] == "xrandr" for command in runner.commands))

    def test_software_brightness_state_is_restored_in_a_later_x11_session(self):
        initial_runner = FakeRunner({
            ("/usr/local/bin/ming-display-control", "software-set", "45", "--json"): (
                0, json.dumps({
                    "ok": True, "available": True, "state": "ready",
                    "backend": "xrandr-software", "value": 45, "error": "",
                }), ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            initial = self.device.DeviceController(
                runner=initial_runner,
                executable=lambda name: name == "/usr/local/bin/ming-display-control",
                backlight_root=pathlib.Path(directory) / "backlight",
            )
            self.assertTrue(initial.set_brightness(45)["ok"])

            restore_runner = FakeRunner({
                ("/usr/local/bin/ming-display-control", "software-reapply", "--json"): (
                    0, json.dumps({
                        "ok": True, "available": True, "state": "ready",
                        "backend": "xrandr-software", "value": 45, "error": "",
                    }), ""),
            })
            restored = self.device.DeviceController(
                runner=restore_runner,
                executable=lambda name: name == "/usr/local/bin/ming-display-control",
                backlight_root=pathlib.Path(directory) / "backlight",
            ).restore_software_brightness()

        self.assertTrue(restored["ok"])
        self.assertIn(
            ("/usr/local/bin/ming-display-control", "software-reapply", "--json"),
            restore_runner.commands)

    def test_status_json_cli_has_stable_sections(self):
        output = io.StringIO()
        controller = self.device.DeviceController(runner=FakeRunner({}), executable=lambda _name: False)
        rc = self.device.main(["status", "--json"], controller=controller, stdout=output)
        payload = json.loads(output.getvalue())
        self.assertEqual(0, rc)
        self.assertEqual({"audio", "brightness", "wifi", "ethernet", "bluetooth", "battery"}, set(payload))

    def test_battery_prefers_display_device_over_bluetooth_peripheral(self):
        devices = (
            "/org/freedesktop/UPower/devices/headset_dev_AA_BB\n"
            "/org/freedesktop/UPower/devices/battery_BAT0\n"
            "/org/freedesktop/UPower/devices/DisplayDevice"
        )
        runner = FakeRunner({
            ("upower", "-e"): (0, devices, ""),
            ("upower", "-i", "/org/freedesktop/UPower/devices/DisplayDevice"):
                (0, "percentage: 81%", ""),
        })
        controller = self.device.DeviceController(
            runner=runner, executable=lambda name: name == "upower")
        status = controller.battery_status()
        self.assertTrue(status["available"])
        self.assertEqual(81, status["value"])
        self.assertNotIn(
            ("upower", "-i", "/org/freedesktop/UPower/devices/headset_dev_AA_BB"),
            runner.commands,
        )

    def test_battery_marks_portable_host_from_power_profile_for_widget(self):
        devices = "/org/freedesktop/UPower/devices/DisplayDevice"
        runner = FakeRunner({
            ("upower", "-e"): (0, devices, ""),
            ("upower", "-i", "/org/freedesktop/UPower/devices/DisplayDevice"):
                (0, "percentage: 81%", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            profile_path = pathlib.Path(directory) / "power-profile"
            profile_path.write_text("battery=true\nlaptop=true\nportable=true\n", encoding="utf-8")
            with mock.patch.object(
                    self.device, "POWER_PROFILE_PATH", profile_path, create=True):
                controller = self.device.DeviceController(
                    runner=runner, executable=lambda name: name == "upower")
                status = controller.battery_status()

        self.assertTrue(status["available"])
        self.assertTrue(status.get("portable"))

    def test_battery_does_not_mark_desktop_display_device_as_portable(self):
        devices = "/org/freedesktop/UPower/devices/DisplayDevice"
        runner = FakeRunner({
            ("upower", "-e"): (0, devices, ""),
            ("upower", "-i", "/org/freedesktop/UPower/devices/DisplayDevice"):
                (0, "percentage: 81%", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            profile_path = pathlib.Path(directory) / "power-profile"
            profile_path.write_text("battery=false\nlaptop=false\nportable=false\n", encoding="utf-8")
            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "upower",
                power_profile_path=profile_path)
            status = controller.battery_status()

        self.assertTrue(status["available"])
        self.assertFalse(status["portable"])

    def test_battery_uses_native_bat_as_early_boot_portable_fallback(self):
        native_battery = "/org/freedesktop/UPower/devices/battery_BAT0"
        runner = FakeRunner({
            ("upower", "-e"): (0, native_battery, ""),
            ("upower", "-i", native_battery): (0, "percentage: 63%", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "upower",
                power_profile_path=pathlib.Path(directory) / "not-yet-written")
            status = controller.battery_status()

        self.assertTrue(status["available"])
        self.assertTrue(status["portable"])


class WifiCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = load_device_control()

    def test_scan_keeps_same_ssid_on_two_bssids_and_bands(self):
        scan_command = (
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        runner = FakeRunner({
            scan_command: (
                0,
                "*:AA\\:AA\\:AA\\:AA\\:AA\\:01:Cafe:1:2412 MHz:80:WPA2:wlan0\n"
                ":BB\\:BB\\:BB\\:BB\\:BB\\:02:Cafe:36:5180 MHz:70:WPA2:wlan1",
                "",
            ),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        output = io.StringIO()
        try:
            rc = self.device.main(["wifi-scan", "--json"], controller=controller, stdout=output)
        except SystemExit as exc:
            rc = exc.code
        self.assertEqual(0, rc)
        result = json.loads(output.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(2, len(result["networks"]))
        self.assertEqual(["2.4GHz", "5GHz"], [item["band"] for item in result["networks"]])
        self.assertEqual(["AA:AA:AA:AA:AA:01", "BB:BB:BB:BB:BB:02"],
                         [item["bssid"] for item in result["networks"]])

    def test_scan_assigns_an_opaque_network_id_and_preserves_chinese_ssid_bytes(self):
        scan_command = (
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        runner = FakeRunner({
            scan_command: (0, ":AA\\:BB\\:CC\\:DD\\:EE\\:FF:家庭网络:1:2412 MHz:80:WPA2:wlan0", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            cache_path = pathlib.Path(directory) / "wifi-scan.json"
            controller = self.device.DeviceController(
                runner=runner, executable=lambda _name: True,
                wifi_scan_cache_path=cache_path)
            result = controller.wifi_scan()
            network = result["networks"][0]

            self.assertRegex(network["network_id"], r"^[a-f0-9]{32}$")
            self.assertEqual("utf-8", network["encoding"])
            self.assertEqual("家庭网络".encode("utf-8"),
                             base64.b64decode(network["ssid_bytes_b64"]))
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(network["network_id"], cache["networks"][0]["network_id"])

    def test_network_id_connect_uses_cached_chinese_ssid_without_reconstructing_it_from_ui(self):
        scan_command = (
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        readback_command = c_command(
            "nmcli", "-t", "-f", "IN-USE,BSSID,SSID,DEVICE",
            "device", "wifi", "list", "ifname", "wlan0", "--rescan", "no")
        connect_command = c_command(
            "nmcli", "--ask", "--wait", "30", "device", "wifi", "connect", "家庭网络",
            "bssid", "AA:BB:CC:DD:EE:FF", "ifname", "wlan0",
        )
        with tempfile.TemporaryDirectory() as directory:
            cache_path = pathlib.Path(directory) / "wifi-scan.json"
            scanner = self.device.DeviceController(
                runner=FakeRunner({
                    scan_command: (0, ":AA\\:BB\\:CC\\:DD\\:EE\\:FF:家庭网络:1:2412 MHz:80:WPA2:wlan0", ""),
                }), executable=lambda _name: True, wifi_scan_cache_path=cache_path)
            network_id = scanner.wifi_scan()["networks"][0]["network_id"]
            input_runner = FakeInputRunner({connect_command: (0, "Device activated", "")})
            controller = self.device.DeviceController(
                runner=FakeRunner({readback_command: (0, r"*:AA\:BB\:CC\:DD\:EE\:FF:家庭网络:wlan0", "")} ),
                input_runner=input_runner, executable=lambda _name: True,
                wifi_scan_cache_path=cache_path)
            output = io.StringIO()
            rc = self.device.main(
                ["wifi-connect", "--network-id", network_id, "--ifname", "wlan0", "--password-stdin"],
                controller=controller, stdout=output, stdin=io.StringIO("secret\n"))

        self.assertEqual(0, rc)
        result = json.loads(output.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual("connected", result["state"])
        self.assertEqual("wlan0", result["ifname"])
        self.assertEqual([(connect_command, "secret\n")], input_runner.inputs)
        self.assertNotIn("secret", output.getvalue())

    def test_network_id_connect_allows_driver_scan_without_bssid(self):
        readback_command = c_command(
            "nmcli", "-t", "-f", "IN-USE,BSSID,SSID,DEVICE",
            "device", "wifi", "list", "ifname", "wlan0", "--rescan", "no")
        connect_command = c_command(
            "nmcli", "--ask", "--wait", "30", "device", "wifi", "connect", "Hidden AP",
            "ifname", "wlan0",
        )
        with tempfile.TemporaryDirectory() as directory:
            cache_path = pathlib.Path(directory) / "wifi-scan.json"
            network_id = self.device.DeviceController._wifi_network_id(
                b"Hidden AP", "", "wlan0")
            cache_path.write_text(json.dumps({
                "schema": 1, "generated_at": int(time.time()),
                "networks": [{
                    "network_id": network_id, "ssid_bytes_b64": base64.b64encode(
                        b"Hidden AP").decode("ascii"),
                    "encoding": "utf-8", "bssid": "", "ifname": "wlan0",
                }],
            }), encoding="utf-8")
            input_runner = FakeInputRunner({connect_command: (0, "Device activated", "")})
            controller = self.device.DeviceController(
                runner=FakeRunner({
                    readback_command: (0, r"*:AA\:BB\:CC\:DD\:EE\:FF:Hidden AP:wlan0", ""),
                }),
                input_runner=input_runner, executable=lambda _name: True,
                wifi_scan_cache_path=cache_path)
            result = controller.wifi_connect_network_id(network_id, "wlan0", password="secret")

        self.assertTrue(result["ok"])
        self.assertEqual([(connect_command, "secret\n")], input_runner.inputs)

    def test_network_id_connect_refreshes_stale_cache_before_connecting(self):
        scan_command = (
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        readback_command = c_command(
            "nmcli", "-t", "-f", "IN-USE,BSSID,SSID,DEVICE",
            "device", "wifi", "list", "ifname", "wlan0", "--rescan", "no")
        connect_command = c_command(
            "nmcli", "--ask", "--wait", "30", "device", "wifi", "connect", "Office",
            "bssid", "AA:BB:CC:DD:EE:FF", "ifname", "wlan0",
        )
        with tempfile.TemporaryDirectory() as directory:
            cache_path = pathlib.Path(directory) / "wifi-scan.json"
            network_id = self.device.DeviceController._wifi_network_id(
                b"Office", "AA:BB:CC:DD:EE:FF", "wlan0")
            cache_path.write_text(json.dumps({
                "schema": 1, "generated_at": 0,
                "networks": [{
                    "network_id": network_id, "ssid_bytes_b64": "T2ZmaWNl",
                    "encoding": "utf-8", "bssid": "AA:BB:CC:DD:EE:FF", "ifname": "wlan0",
                }],
            }), encoding="utf-8")
            input_runner = FakeInputRunner({connect_command: (0, "Device activated", "")})
            controller = self.device.DeviceController(
                runner=FakeRunner({
                    scan_command: (0, ":AA\\:BB\\:CC\\:DD\\:EE\\:FF:Office:1:2412 MHz:75:WPA2:wlan0", ""),
                    readback_command: (0, r"*:AA\:BB\:CC\:DD\:EE\:FF:Office:wlan0", ""),
                }),
                input_runner=input_runner, executable=lambda _name: True,
                wifi_scan_cache_path=cache_path)
            result = controller.wifi_connect_network_id(network_id, "wlan0", password="secret")

        self.assertTrue(result["ok"])
        self.assertEqual("connected", result["state"])
        self.assertEqual([(connect_command, "secret\n")], input_runner.inputs)

    def test_wifi_wrong_access_point_is_not_success_and_retry_verifies_new_ap(self):
        scan = ("nmcli", "-t", "-f", "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
                "dev", "wifi", "list")
        readback = ("nmcli", "-t", "-f", "IN-USE,BSSID,SSID,DEVICE", "device", "wifi",
                    "list", "ifname", "wlan0", "--rescan", "no")
        connect = ("nmcli", "--ask", "--wait", "30", "device", "wifi", "connect",
                   "Cafe:测试", "bssid", "AA:BB:CC:DD:EE:FF", "ifname", "wlan0")
        runner = FakeRunner({
            scan: (0, r":AA\:BB\:CC\:DD\:EE\:FF:Cafe\:测试:1:2412 MHz:80:WPA2:wlan0", ""),
            readback: [(0, r"*:AA\:BB\:CC\:DD\:EE\:01:Cafe\:测试:wlan0", ""),
                       (0, r"*:AA\:BB\:CC\:DD\:EE\:FF:Cafe\:测试:wlan0", "")],
        })
        inputs = FakeInputRunner({connect: [(4, "", "Secrets were required"),
                                            (0, "activated", ""), (0, "activated", "")]})
        with tempfile.TemporaryDirectory() as directory:
            control = self.device.DeviceController(
                runner=runner, input_runner=inputs,
                wifi_scan_cache_path=pathlib.Path(directory) / "scan.json")
            network_id = control.wifi_scan()["networks"][0]["network_id"]
            results = [control.wifi_connect_network_id(network_id, "wlan0", password=value)
                       for value in ("test-wrong", "test-retry", "test-retry")]
        self.assertEqual([result["reason_code"] for result in results],
                         ["E_WIFI_AUTH_REQUIRED", "E_WIFI_READBACK_PENDING", "OK"])
        self.assertTrue(results[0]["retryable"])
        self.assertNotIn("test-retry", repr((results, inputs.commands)))
        self.assertEqual([value for _, value in inputs.inputs],
                         ["test-wrong\n", "test-retry\n", "test-retry\n"])

    def test_saved_wifi_forget_uses_only_selected_uuid_and_checks_removal(self):
        first = "00000001-1111-1111-1111-111111111111"
        second = "00000002-1111-1111-1111-111111111111"
        query = ("nmcli", "-t", "-f", "UUID,TYPE,DEVICE,AUTOCONNECT,NAME,STATE",
                 "connection", "show")
        delete = ("nmcli", "--wait", "30", "connection", "delete", "uuid", second)
        keep = first + r":802-11-wireless:wlan0:yes:Cafe\:测试:activated"
        rows = "\n".join([keep, second + r":wifi::no:Cafe\:测试:",
                          "00000003-1111-1111-1111-111111111111:ethernet:eth0:yes:Office"])
        runner = FakeRunner({query: [(0, rows, ""), (0, rows, ""), (0, keep, ""),
                                     (0, keep, "")], delete: (0, "", "")})
        controller = self.device.DeviceController(runner=runner)
        profiles = controller.saved_wifi_profiles()
        self.assertEqual(["Cafe:测试", "Cafe:测试"], [p["name"] for p in profiles])
        self.assertTrue(profiles[0]["active"])
        self.assertFalse(profiles[1]["auto"])
        self.assertEqual("", controller.change_wifi_profile(profiles[1], "forget"))
        self.assertTrue(controller.change_wifi_profile(profiles[1], "forget"))
        self.assertEqual(1, runner.commands.count(c_command(*delete)))

    def test_saved_wifi_reconnect_and_autoconnect_require_readback(self):
        uuid = "00000001-1111-1111-1111-111111111111"
        query = ("nmcli", "-t", "-f", "UUID,TYPE,DEVICE,AUTOCONNECT,NAME,STATE",
                 "connection", "show")
        inactive = (0, uuid + ":wifi::no:Test:", "")
        active = (0, uuid + ":wifi:wlan0:no:Test:activated", "")
        prefix = ("nmcli", "--wait", "30", "connection")
        runner = FakeRunner({
            query: [inactive, inactive, active, active, active, active],
            ("nmcli", "radio", "wifi"): (0, "enabled", ""),
            prefix + ("up", "uuid", uuid): (0, "", ""),
            prefix + ("modify", "uuid", uuid, "connection.autoconnect", "yes"): (0, "", ""),
        })
        control = self.device.DeviceController(runner=runner)
        profile = control.saved_wifi_profiles()[0]
        self.assertEqual("", control.change_wifi_profile(profile, "connect"))
        profile = control.saved_wifi_profiles()[0]
        self.assertIn("尚未确认", control.change_wifi_profile(profile, "auto"))

    def test_saved_wifi_reconnect_never_enables_wifi_or_confuses_activating_with_active(self):
        uuid = "00000001-1111-1111-1111-111111111111"
        query = ("nmcli", "-t", "-f", "UUID,TYPE,DEVICE,AUTOCONNECT,NAME,STATE", "connection", "show")
        inactive = (0, uuid + ":wifi::yes:Test:", "")
        pending = (0, uuid + ":wifi:wlan0:yes:Test:activating", "")
        connect = ("nmcli", "--wait", "30", "connection", "up", "uuid", uuid)
        for radio in ("disabled", "", "enabled"):
            with self.subTest(radio=radio):
                runner = FakeRunner({
                    ("nmcli", "radio", "wifi"): (0, radio, ""),
                    connect: (0, "", ""), query: [inactive, inactive, pending]})
                control = self.device.DeviceController(runner=runner)
                profile = control.saved_wifi_profiles()[0]
                self.assertTrue(control.change_wifi_profile(profile, "connect"))
                expected = [c_command(*query)] * 2 + [c_command("nmcli", "radio", "wifi")]
                if radio == "enabled":
                    expected.extend([c_command(*connect), c_command(*query)])
                self.assertEqual(expected, runner.commands)

    def test_lossy_ssid_scan_is_not_labeled_utf8_or_allowed_to_connect(self):
        scan_command = (
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        runner = FakeRunner({
            scan_command: (0, ":AA\\:BB\\:CC\\:DD\\:EE\\:01:\ufffd网络:1:2412 MHz:50:WPA2:wlan0", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            cache_path = pathlib.Path(directory) / "wifi-scan.json"
            controller = self.device.DeviceController(
                runner=runner, executable=lambda _name: True,
                wifi_scan_cache_path=cache_path)
            network = controller.wifi_scan()["networks"][0]
            self.assertNotEqual("utf-8", network["encoding"])
            result = controller.wifi_connect_network_id(network["network_id"], "wlan0")

        self.assertFalse(result["ok"])
        self.assertEqual("E_WIFI_SSID_ENCODING", result["reason_code"])


class EthernetCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = load_device_control()

    def test_ethernet_online_keeps_ip_and_dns_with_real_nmcli_fields(self):
        # NetworkManager rejects WIRED-PROPERTIES.SPEED as an invalid field;
        # the whole detail command fails, although routing and internet work.
        status = c_command("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                           "device", "status")
        invalid = c_command(
            "nmcli", "-t", "-f",
            "GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,WIRED-PROPERTIES.CARRIER,"
            "WIRED-PROPERTIES.SPEED,IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,IP6.GATEWAY,IP6.DNS",
            "device", "show", "enp1s0")
        valid = c_command(
            "nmcli", "-t", "-f",
            "GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,WIRED-PROPERTIES.CARRIER,"
            "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,IP6.GATEWAY,IP6.DNS",
            "device", "show", "enp1s0")
        route = c_command("ip", "-4", "route", "get", "1.1.1.1", "oif", "enp1s0")
        probe = ("curl", "--interface", "enp1s0", "--connect-timeout", "2",
                 "--max-time", "5", "--silent", "--show-error", "--output",
                 "/dev/null", "--write-out", "%{http_code}",
                 "https://connectivitycheck.gstatic.com/generate_204")
        runner = FakeRunner({
            status: (0, "enp1s0:ethernet:connected:Wired connection", ""),
            invalid: (2, "", "Error: invalid field 'WIRED-PROPERTIES.SPEED'"),
            valid: (0, "WIRED-PROPERTIES.CARRIER:on\nIP4.ADDRESS[1]:192.168.1.8/24\n"
                       "IP4.GATEWAY:192.168.1.1\nIP4.DNS[1]:192.168.1.1\n"
                       "IP4.DNS[2]:1.1.1.1", ""),
            route: (0, "1.1.1.1 via 192.168.1.1 dev enp1s0 src 192.168.1.8", ""),
            probe: (0, "204", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            sysfs = pathlib.Path(directory) / "net"
            interface = sysfs / "enp1s0"
            interface.mkdir(parents=True)
            (interface / "carrier").write_text("1\n", encoding="utf-8")
            (interface / "speed").write_text("100\n", encoding="utf-8")
            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "curl", net_root=sysfs)
            result = controller.ethernet_status()["devices"][0]
        self.assertEqual("online", result["internet"]["state"])
        self.assertEqual(["192.168.1.8/24"], result["ipv4"]["addresses"])
        self.assertEqual(["192.168.1.1", "1.1.1.1"], result["ipv4"]["dns"])
        self.assertEqual(100, result["speed_mbps"])
        self.assertTrue(result["detail_read_ok"])

    def test_ethernet_detail_failure_is_not_misrepresented_as_empty_success(self):
        status = c_command("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                           "device", "status")
        valid = c_command(
            "nmcli", "-t", "-f",
            "GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,WIRED-PROPERTIES.CARRIER,"
            "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,IP6.GATEWAY,IP6.DNS",
            "device", "show", "enp1s0")
        route = c_command("ip", "-4", "route", "get", "1.1.1.1", "oif", "enp1s0")
        runner = FakeRunner({
            status: (0, "enp1s0:ethernet:connected:Wired connection", ""),
            valid: (1, "IP4.ADDRESS[1]:192.168.1.8/24", "temporary error"),
            route: (0, "1.1.1.1 via 192.168.1.1 dev enp1s0 src 192.168.1.8", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            sysfs = pathlib.Path(directory) / "net"
            (sysfs / "enp1s0").mkdir(parents=True)
            (sysfs / "enp1s0" / "carrier").write_text("1\n", encoding="utf-8")
            controller = self.device.DeviceController(
                runner=runner, executable=lambda _name: False, net_root=sysfs)
            result = controller.ethernet_status(probe_internet=False)["devices"][0]
        self.assertFalse(result["detail_read_ok"])
        self.assertEqual([], result["ipv4"]["addresses"])
        self.assertEqual([], result["ipv4"]["dns"])
        self.assertTrue(result["internet"]["network_manager"]["route_confirmed"])

    def test_ethernet_connectivity_probe_is_bound_to_the_requested_interface(self):
        status_command = c_command(
            "nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status")
        detail_command = c_command(
            "nmcli", "-t", "-f",
            "GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,WIRED-PROPERTIES.CARRIER,"
            "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,IP6.GATEWAY,IP6.DNS",
            "device", "show", "enp0s25")
        route_command = c_command("ip", "-4", "route", "get", "1.1.1.1", "oif", "enp0s25")
        probe_command = (
            "curl", "--interface", "enp0s25", "--connect-timeout", "2", "--max-time", "5",
            "--silent", "--show-error", "--output", "/dev/null", "--write-out", "%{http_code}",
            "https://connectivitycheck.gstatic.com/generate_204",
        )
        runner = FakeRunner({
            status_command: (0, "enp0s25:ethernet:connected:Wired connection 1\\nwlan0:wifi:connected:家庭网络", ""),
            detail_command: (0, "GENERAL.DEVICE:enp0s25\\nGENERAL.STATE:100 (connected)\\n"
                                "GENERAL.CONNECTION:Wired connection 1\\nWIRED-PROPERTIES.CARRIER:on\\n"
                                "IP4.ADDRESS[1]:192.168.1.8/24\\n"
                                "IP4.GATEWAY:192.168.1.1\\nIP4.DNS[1]:192.168.1.1", ""),
            route_command: (0, "1.1.1.1 via 192.168.1.1 dev enp0s25 src 192.168.1.8", ""),
            probe_command: (0, "204", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            sysfs = pathlib.Path(directory) / "net"
            (sysfs / "enp0s25").mkdir(parents=True)
            (sysfs / "enp0s25" / "carrier").write_text("1\\n", encoding="utf-8")
            (sysfs / "enp0s25" / "speed").write_text("1000\\n", encoding="utf-8")
            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "curl", net_root=sysfs)
            result = controller.ethernet_status()

        ethernet = result["devices"][0]
        self.assertEqual("enp0s25", ethernet["ifname"])
        self.assertEqual("online", ethernet["internet"]["state"])
        self.assertEqual("enp0s25", ethernet["internet"]["interface"])
        self.assertIn(probe_command, runner.commands)
        self.assertNotIn(("curl", "--interface", "wlan0"), runner.commands)

    def test_ethernet_uses_a_second_endpoint_when_the_first_is_unreachable(self):
        status_command = c_command(
            "nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status")
        detail_command = c_command(
            "nmcli", "-t", "-f",
            "GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,WIRED-PROPERTIES.CARRIER,"
            "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,IP6.GATEWAY,IP6.DNS",
            "device", "show", "enp0s25")
        route_command = c_command("ip", "-4", "route", "get", "1.1.1.1", "oif", "enp0s25")

        def probe(url):
            return (
                "curl", "--interface", "enp0s25", "--connect-timeout", "2", "--max-time", "5",
                "--silent", "--show-error", "--output", "/dev/null", "--write-out", "%{http_code}",
                url,
            )

        first = probe("https://connectivitycheck.gstatic.com/generate_204")
        second = probe("https://cp.cloudflare.com/generate_204")
        runner = FakeRunner({
            status_command: (0, "enp0s25:ethernet:connected:Wired connection 1", ""),
            detail_command: (0, "GENERAL.DEVICE:enp0s25\nGENERAL.STATE:100 (connected)\n"
                                "WIRED-PROPERTIES.CARRIER:on\nIP4.ADDRESS[1]:192.168.1.8/24\n"
                                "IP4.GATEWAY:192.168.1.1\nIP4.DNS[1]:192.168.1.1", ""),
            route_command: (0, "1.1.1.1 via 192.168.1.1 dev enp0s25 src 192.168.1.8", ""),
            first: (7, "", "connection failed"),
            second: (0, "204", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            sysfs = pathlib.Path(directory) / "net"
            (sysfs / "enp0s25").mkdir(parents=True)
            (sysfs / "enp0s25" / "carrier").write_text("1\n", encoding="utf-8")
            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "curl", net_root=sysfs)
            result = controller.ethernet_status()

        internet = result["devices"][0]["internet"]
        self.assertEqual("online", internet["state"])
        self.assertTrue(internet["network_manager"]["dns_confirmed"])
        self.assertIn(first, runner.commands)
        self.assertIn(second, runner.commands)

    def test_ethernet_repair_reconnects_only_the_requested_interface(self):
        status_command = c_command(
            "nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status")
        reconnect_command = c_command("nmcli", "device", "connect", "enp0s25")
        runner = FakeRunner({
            status_command: (0, "enp0s25:ethernet:disconnected:--", ""),
            reconnect_command: (0, "Device successfully activated", ""),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: False)
        result = controller.ethernet_repair("enp0s25")

        self.assertTrue(result["ok"])
        self.assertEqual("enp0s25", result["ifname"])
        self.assertIn(reconnect_command, runner.commands)
        self.assertFalse(any("networking" in command or "NetworkManager" in command
                             for command in runner.commands))

    def test_top_level_status_does_not_run_periodic_internet_probe(self):
        status_command = c_command(
            "nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status")
        detail_command = c_command(
            "nmcli", "-t", "-f",
            "GENERAL.DEVICE,GENERAL.STATE,GENERAL.CONNECTION,WIRED-PROPERTIES.CARRIER,"
            "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,IP6.GATEWAY,IP6.DNS",
            "device", "show", "enp0s25")
        route_command = c_command("ip", "-4", "route", "get", "1.1.1.1", "oif", "enp0s25")
        runner = FakeRunner({
            status_command: (0, "enp0s25:ethernet:connected:Wired connection 1", ""),
            detail_command: (0, "GENERAL.DEVICE:enp0s25\nGENERAL.STATE:100 (connected)\n"
                                "WIRED-PROPERTIES.CARRIER:on\nIP4.ADDRESS[1]:192.168.1.8/24\n"
                                "IP4.GATEWAY:192.168.1.1", ""),
            route_command: (0, "1.1.1.1 via 192.168.1.1 dev enp0s25 src 192.168.1.8", ""),
        })
        with tempfile.TemporaryDirectory() as directory:
            sysfs = pathlib.Path(directory) / "net"
            (sysfs / "enp0s25").mkdir(parents=True)
            controller = self.device.DeviceController(
                runner=runner, executable=lambda name: name == "curl", net_root=sysfs)
            result = controller.status()

        self.assertIn("ethernet", result)
        self.assertEqual("E_ETHERNET_ROUTE_CONFIRMED",
                         result["ethernet"]["devices"][0]["internet"]["reason_code"])
        self.assertFalse(any(command and command[0] == "curl" for command in runner.commands))


class WifiCliLegacyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = load_device_control()

    def test_connect_uses_selected_bssid_and_interface_without_public_password(self):
        command = (
            "nmcli", "--wait", "30", "device", "wifi", "connect", "Office", "bssid",
            "AA:BB:CC:DD:EE:FF", "ifname", "wlan1",
        )
        runner = FakeRunner({command: (0, "Device 'wlan1' successfully activated", "")})
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        output = io.StringIO()
        rc = self.device.main([
            "wifi-connect", "--ssid", "Office", "--bssid", "AA:BB:CC:DD:EE:FF",
            "--ifname", "wlan1",
        ], controller=controller, stdout=output)
        self.assertEqual(0, rc)
        result = json.loads(output.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual("AA:BB:CC:DD:EE:FF", result["bssid"])
        self.assertEqual("wlan1", result["ifname"])
        self.assertEqual([command], runner.commands)
        self.assertNotIn("password", output.getvalue().lower())

    def test_password_option_is_rejected_without_echoing_the_secret(self):
        password = "correct horse battery staple"
        runner = FakeRunner({})
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        output = io.StringIO()
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            rc = self.device.main([
                "wifi-connect", "--ssid", "Office", "--bssid", "AA:BB:CC:DD:EE:FF",
                "--ifname", "wlan1", "--password", password,
            ], controller=controller, stdout=output)
        self.assertEqual(2, rc)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        self.assertNotIn(password, output.getvalue())
        self.assertNotIn(password, stderr.getvalue())
        self.assertEqual([], runner.commands)

    def test_password_stdin_uses_nmcli_ask_without_secret_in_argv_or_json(self):
        command = (
            "nmcli", "--ask", "--wait", "30", "device", "wifi", "connect", "Office",
            "bssid", "AA:BB:CC:DD:EE:FF", "ifname", "wlan0",
        )
        input_runner = FakeInputRunner({command: (0, "Device activated", "")})
        controller = self.device.DeviceController(
            runner=FakeRunner({}), input_runner=input_runner,
            executable=lambda _name: True)
        output = io.StringIO()
        secret = "correct horse battery staple"

        rc = self.device.main(
            ["wifi-connect", "--ssid", "Office", "--bssid", "AA:BB:CC:DD:EE:FF",
             "--ifname", "wlan0", "--password-stdin"],
            controller=controller, stdout=output, stdin=io.StringIO(secret + "\n"))

        self.assertEqual(0, rc)
        self.assertEqual([(command, secret + "\n")], input_runner.inputs)
        self.assertNotIn(secret, repr(input_runner.commands))
        self.assertNotIn(secret, output.getvalue())

    def test_scan_orders_active_then_signal_then_bssid_deterministically(self):
        command = (
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        runner = FakeRunner({
            command: (
                0,
                ":CC\\:CC\\:CC\\:CC\\:CC\\:03:Guest:1:2412 MHz:40:WPA2:wlan0\n"
                ":BB\\:BB\\:BB\\:BB\\:BB\\:02:Guest:36:5180 MHz:80:WPA2:wlan1\n"
                "*:CC\\:CC\\:CC\\:CC\\:CC\\:04:Guest:149:5745 MHz:10:WPA2:wlan2\n"
                ":AA\\:AA\\:AA\\:AA\\:AA\\:01:Guest:11:2462 MHz:80:WPA2:wlan0",
                "",
            ),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        result = controller.wifi_scan()
        self.assertEqual(
            [
                "CC:CC:CC:CC:CC:04",
                "AA:AA:AA:AA:AA:01",
                "BB:BB:BB:BB:BB:02",
                "CC:CC:CC:CC:CC:03",
            ],
            [network["bssid"] for network in result["networks"]],
        )

    def test_connect_failure_emits_json_and_exit_code_two(self):
        command = (
            "nmcli", "--wait", "30", "device", "wifi", "connect", "Office", "bssid",
            "AA:BB:CC:DD:EE:FF", "ifname", "wlan1",
        )
        password = "correct horse battery staple"
        runner = FakeRunner({
            command: (10, "", "password %s was rejected" % password),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        output = io.StringIO()
        rc = self.device.main([
            "wifi-connect", "--ssid", "Office", "--bssid", "AA:BB:CC:DD:EE:FF",
            "--ifname", "wlan1",
        ], controller=controller, stdout=output)
        self.assertEqual(2, rc)
        payload = json.loads(output.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("NetworkManager", payload["error"])
        self.assertNotIn(password, output.getvalue())
        self.assertFalse(any(password in argument for command in runner.commands for argument in command))

    def test_connect_rejects_unsafe_targets_without_running_nmcli(self):
        targets = [
            ("-hidden", "AA:BB:CC:DD:EE:FF", "wlan0"),
            ("x" * 33, "AA:BB:CC:DD:EE:FF", "wlan0"),
            ("Office", "not-a-bssid", "wlan0"),
            ("Office", "AA:BB:CC:DD:EE:FF", "wlan0;rm"),
        ]
        for ssid, bssid, ifname in targets:
            with self.subTest(ssid=ssid, bssid=bssid, ifname=ifname):
                runner = FakeRunner({})
                controller = self.device.DeviceController(
                    runner=runner, executable=lambda _name: True)
                result = controller.wifi_connect(ssid, bssid, ifname)
                self.assertFalse(result["ok"])
                self.assertEqual([], runner.commands)

    def test_invalid_connect_target_emits_json_and_exit_code_two(self):
        runner = FakeRunner({})
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        output = io.StringIO()
        rc = self.device.main([
            "wifi-connect", "--ssid", "Office", "--bssid", "invalid", "--ifname", "wlan0",
        ], controller=controller, stdout=output)
        self.assertEqual(2, rc)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        self.assertEqual([], runner.commands)

    def test_empty_scan_reports_hardware_diagnostic_state(self):
        scan = c_command(
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        runner = FakeRunner({
            scan: (0, "", ""),
            c_command("lspci", "-nnk"): (1, "", "lspci missing"),
            c_command("lsusb"): (1, "", "lsusb missing"),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        result = controller.wifi_scan()
        self.assertFalse(result["ok"])
        self.assertIn("state", result)
        self.assertEqual("diagnostic_unavailable", result["state"])
        self.assertEqual([], result["networks"])

    def test_empty_scan_reports_no_hardware_state_after_successful_probes(self):
        scan = c_command(
            "nmcli", "-t", "-f",
            "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY,DEVICE",
            "dev", "wifi", "list",
        )
        runner = FakeRunner({
            scan: (0, "", ""),
            c_command("nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"):
                (0, "", ""),
            c_command("lspci", "-nnk"): (0, "", ""),
            c_command("lsusb"): (0, "", ""),
        })
        controller = self.device.DeviceController(runner=runner, executable=lambda _name: True)
        result = controller.wifi_scan()
        self.assertFalse(result["ok"])
        self.assertIn("state", result)
        self.assertEqual("no_hardware", result["state"])


class BluetoothStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = load_device_control()

    def controller_for(self, responses):
        return self.device.DeviceController(
            runner=FakeRunner(responses), executable=lambda _name: True)

    @staticmethod
    def bluetooth_usb():
        return "Bus 001 Device 003: ID 0a5c:21e8 Broadcom Corp. Bluetooth Controller"

    def test_service_stopped_is_distinct_from_missing_hardware(self):
        stopped = self.controller_for({
            ("lsusb",): (0, self.bluetooth_usb(), ""),
            ("lsmod",): (0, "btusb 65536 0", ""),
            ("systemctl", "is-active", "bluetooth.service"): (3, "inactive", ""),
            ("systemctl", "is-enabled", "bluetooth.service"): (1, "disabled", ""),
        })
        stopped_status = stopped.bluetooth_status()
        self.assertIn("state", stopped_status)
        self.assertEqual("service_stopped", stopped_status["state"])
        self.assertFalse(any("bluetoothctl" in cmd for cmd in stopped.runner.commands))

        absent = self.controller_for({
            c_command("lspci", "-nnk"): (0, "", ""),
            c_command("lsusb"): (0, "", ""),
        })
        absent_status = absent.bluetooth_status()
        self.assertIn("state", absent_status)
        self.assertEqual("no_hardware", absent_status["state"])

    def test_unidentified_intel_usb_with_btusb_is_diagnostic_not_no_hardware(self):
        controller = self.controller_for({
            ("lspci", "-nnk"): (0, "", ""),
            ("lsusb",): (0, "Bus 001 Device 004: ID 8087:0aaa Intel Corp.", ""),
            ("lsmod",): (0, "btusb 65536 0", ""),
        })

        status = controller.bluetooth_status()

        self.assertEqual("diagnostic_unavailable", status["state"])
        self.assertEqual("retry_diagnostic", status["action"])
        self.assertNotEqual("no_hardware", status["state"])

    def test_failed_bluetooth_hardware_probe_is_diagnostic_unavailable(self):
        controller = self.controller_for({
            c_command("lspci", "-nnk"): (1, "", "lspci missing"),
            c_command("lsusb"): (0, "", ""),
        })
        status = controller.bluetooth_status()
        self.assertEqual("diagnostic_unavailable", status["state"])
        self.assertIn("诊断", status["title"])

    def test_rfkill_block_wins_for_detected_bluetooth_hardware(self):
        controller = self.controller_for({
            ("lsusb",): (0, self.bluetooth_usb(), ""),
            ("lsmod",): (0, "btusb 65536 0", ""),
            ("/usr/sbin/rfkill", "list", "bluetooth"): (
                0, "0: hci0: Bluetooth\n\tSoft blocked: yes\n\tHard blocked: no", ""),
            ("systemctl", "is-active", "bluetooth.service"): (0, "active", ""),
            ("systemctl", "is-enabled", "bluetooth.service"): (0, "enabled", ""),
            ("bluetoothctl", "list"): (0, "Controller AA:BB:CC:DD:EE:FF Built-in", ""),
            ("bluetoothctl", "show"): (0, "Controller AA:BB:CC:DD:EE:FF\n\tPowered: yes", ""),
        })
        status = controller.bluetooth_status()
        self.assertIn("state", status)
        self.assertEqual("rfkill_blocked", status["state"])
        self.assertTrue(status["rfkill"]["soft_blocked"])

    def test_bluetooth_mixed_rfkill_and_multiple_controllers_keep_default_status(self):
        control = self.controller_for({
            ("lsusb",): (0, self.bluetooth_usb(), ""),
            ("lsusb", "-t"): (0, "/: Bus 001.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/4p, 480M\n"
                                 "  |__ Port 003: Dev 003, If 0, Class=Wireless, Driver=btusb, 12M", ""),
            ("lsmod",): (0, "btusb 65536 0", ""),
            ("/usr/sbin/rfkill", "list", "bluetooth"):
                (0, "0: hci0: Bluetooth\n Soft blocked: yes\n Hard blocked: no\n"
                    "1: hci1: Bluetooth\n Soft blocked: no\n Hard blocked: no", ""),
            ("systemctl", "is-active", "bluetooth.service"): (0, "active", ""),
            ("bluetoothctl", "list"): (0, "Controller AA:BB:CC:DD:EE:FF Built-in\n"
                                          "Controller AA:BB:CC:DD:EE:00 External", ""),
            ("bluetoothctl", "show"): (0, "Controller AA:BB:CC:DD:EE:00\n Powered: yes", ""),
        })
        status = control.bluetooth_status()
        self.assertEqual("ready", status["state"])
        self.assertTrue(status["rfkill"]["partially_blocked"])
        self.assertEqual(2, status["controller"]["count"])
        self.assertEqual("AA:BB:CC:DD:EE:00", status["controller"]["id"])
        self.assertEqual(["btusb"], status["usb_diagnostics"][0]["drivers"])
        self.assertIn("多个控制器", status["detail"])
        self.assertTrue(control.reconnect_bluetooth("01:02:03:04:05:06", status["controller"]["id"]))
        self.assertFalse(any("connect" in cmd for cmd in control.runner.commands))

    def test_unknown_usb_bluetooth_driver_is_evidence_without_controller_success(self):
        control = self.controller_for({
            ("lspci", "-nnk"): (0, "", ""),
            ("lsusb",): (0, "Bus 001 Device 003: ID abcd:1234 USB Device", ""),
            ("lsusb", "-t"): (0, "/: Bus 001.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/4p, 480M\n"
                                 "  |__ Port 003: Dev 003, If 0, Class=Wireless, Driver=btusb, 12M", ""),
        })
        status = control.bluetooth_status()
        self.assertEqual("diagnostic_unavailable", status["state"])
        self.assertEqual("abcd:1234", status["suspected_hardware"][0]["id"])
        self.assertFalse(status["available"])
        self.assertIn("btusb", status["detail"])
        self.assertFalse(any("bluetoothctl" in cmd for cmd in control.runner.commands))

    def test_firmware_missing_is_distinct_from_driver_missing(self):
        hardware = ("lsusb",)
        firmware = self.controller_for({
            hardware: (0, self.bluetooth_usb(), ""),
            ("lsmod",): (0, "btusb 65536 0", ""),
            ("journalctl", "-k", "-b", "--no-pager", "-g",
             "firmware.*(failed|missing|not found)|failed to load.*firmware", "-n", "16"):
                (0, "Bluetooth: hci0: failed to load firmware", ""),
        })
        driver = self.controller_for({hardware: (0, self.bluetooth_usb(), "")})
        firmware_status = firmware.bluetooth_status()
        driver_status = driver.bluetooth_status()
        self.assertIn("state", firmware_status)
        self.assertIn("state", driver_status)
        self.assertEqual("firmware_missing", firmware_status["state"])
        self.assertEqual("install_firmware", firmware_status["action"])
        self.assertEqual("driver_missing", driver_status["state"])

    def test_controller_off_when_service_is_active_but_not_powered(self):
        controller = self.controller_for({
            ("lsusb",): (0, self.bluetooth_usb(), ""),
            ("lsmod",): (0, "btusb 65536 0", ""),
            ("systemctl", "is-active", "bluetooth.service"): (0, "active", ""),
            ("systemctl", "is-enabled", "bluetooth.service"): (0, "enabled", ""),
            ("bluetoothctl", "list"): (0, "Controller AA:BB:CC:DD:EE:FF Built-in", ""),
            ("bluetoothctl", "show"): (0, "Controller AA:BB:CC:DD:EE:FF\n\tPowered: no", ""),
        })
        status = controller.bluetooth_status()
        self.assertEqual("controller_off", status["state"])
        self.assertEqual("power_on", status["action"])
        self.assertTrue(status["controller"]["present"])
        self.assertFalse(status["controller"]["powered"])

    def test_ready_when_service_and_controller_are_powered(self):
        controller = self.controller_for({
            ("lsusb",): (0, self.bluetooth_usb(), ""),
            ("lsmod",): (0, "btusb 65536 0", ""),
            ("systemctl", "is-active", "bluetooth.service"): (0, "active", ""),
            ("systemctl", "is-enabled", "bluetooth.service"): (0, "enabled", ""),
            ("bluetoothctl", "list"): (0, "Controller AA:BB:CC:DD:EE:FF Built-in", ""),
            ("bluetoothctl", "show"): (0, "Controller AA:BB:CC:DD:EE:FF\n\tPowered: yes", ""),
        })
        status = controller.bluetooth_status()
        self.assertEqual("ready", status["state"])
        self.assertEqual("none", status["action"])
        self.assertTrue(status["controller"]["powered"])

    def test_resume_absent_or_transient_controller_is_not_a_power_off(self):
        for show in ((1, "Controller AA:BB:CC:DD:EE:FF\n Powered: no", "timeout"),
                     (0, "No default controller available", "")):
            control = self.controller_for({
                ("lsusb",): (0, self.bluetooth_usb(), ""),
                ("lsmod",): (0, "btusb 65536 0", ""),
                ("systemctl", "is-active", "bluetooth.service"): (0, "active", ""),
                ("bluetoothctl", "list"): (0, "Controller AA:BB:CC:DD:EE:FF Built-in", ""),
                ("bluetoothctl", "show"): show})
            self.assertEqual("diagnostic_unavailable", control.bluetooth_status()["state"])

    def test_paired_list_excludes_unknown_peers_and_does_not_start_discovery(self):
        control = self.controller_for({
            ("bluetoothctl", "devices", "Paired"): (0, "Device 01:02:03:04:05:06 My <Headset>", ""),
            ("bluetoothctl", "devices", "Connected"): (0, "Device 02:02:03:04:05:07 Other", "")})
        self.assertEqual([dict(address="01:02:03:04:05:06", name="My <Headset>", connected=False)],
                         control.paired_bluetooth_devices())
        self.assertEqual(2, len(control.runner.commands))

    def test_bluetooth_reconnect_checks_adapter_pair_block_and_connection_readback(self):
        address, adapter = "01:02:03:04:05:06", "AA:BB:CC:DD:EE:FF"
        info = ("bluetoothctl", "info", address)
        connect = ("bluetoothctl", "connect", address)
        disconnected = "Device %s (public)\n Paired: yes\n Blocked: no\n Connected: no" % address
        connected = disconnected.replace("Connected: no", "Connected: yes")
        for state, before, after, success in (
                ("controller_off", disconnected, None, False),
                ("ready", disconnected.replace("Paired: yes", "Paired: no"), None, False),
                ("ready", disconnected.replace("Blocked: no", "Blocked: yes"), None, False),
                ("ready", connected, None, True),
                ("ready", disconnected, disconnected, False),
                ("ready", disconnected, connected, True)):
            with self.subTest(state=state, before=before, after=after):
                control = self.controller_for({
                    info: [(0, before, ""), (0, after, "")], connect: (0, "", "")})
                control.bluetooth_status = lambda: {"state": state, "controller": {"id": adapter}}
                self.assertEqual(success, control.reconnect_bluetooth(address, adapter) == "")
                expected = [c_command(*info)] if state == "ready" else []
                if after:
                    expected.extend([c_command(*connect), c_command(*info)])
                self.assertEqual(expected, control.runner.commands)

    def test_rich_bluetooth_status_is_embedded_in_top_level_status(self):
        controller = self.controller_for({})
        status = controller.status()
        bluetooth = status["bluetooth"]
        self.assertTrue({
            "state", "hardware", "modules", "firmware_evidence", "rfkill", "service",
            "controller", "action", "title", "detail",
        }.issubset(bluetooth))
        self.assertTrue({"present", "powered"}.issubset(bluetooth["controller"]))
        self.assertTrue({"active", "enabled"}.issubset(bluetooth["service"]))
        self.assertTrue({"soft_blocked", "hard_blocked"}.issubset(bluetooth["rfkill"]))


class DesktopWidgetContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.phone = PHONE_DESKTOP.read_text(encoding="utf-8")
        cls.settings = SETTINGS.read_text(encoding="utf-8")

    def test_phone_desktop_uses_desktop_layer_without_fullscreen_state(self):
        window = self.phone[self.phone.index("class PhoneDesktop"):]
        self.assertIn("Gdk.WindowTypeHint.DESKTOP", window)
        self.assertIn("self.set_keep_below(True)", window)
        self.assertIn("self.resize(screen_w, screen_h)", window)
        self.assertNotIn("self.fullscreen()", window)

    def test_settings_reuses_device_control_wifi_state(self):
        helper = self.settings[self.settings.index("def wifi_diagnostic_snapshot"):
                               self.settings.index("class MingSettings")]
        self.assertIn("load_device_control", self.settings)
        self.assertIn('snapshot["wifi"]', helper)
        self.assertIn('"state"', helper)

    def test_wifi_refresh_and_scan_reject_stale_or_destroyed_results(self):
        self.assertIn("self.wifi_probe_state = GenerationState()", self.settings)
        refresh = self.settings[self.settings.index("    def on_wifi_status_refresh"):
                                self.settings.index("    def on_bt_toggle")]
        scan = self.settings[self.settings.index("    def on_wifi_scan"):
                             self.settings.index("    def on_wifi_connect")]
        for block in (refresh, scan):
            self.assertIn("generation = self.wifi_probe_state.begin()", block)
            self.assertIn("self.wifi_probe_state.accept(generation)", block)
            self.assertIn("self.network_page.get_root() is not self", block)


if __name__ == "__main__":
    unittest.main()
