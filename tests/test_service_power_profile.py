"""Regression contracts for boot-service and power-profile tuning."""

import os
import pathlib
import subprocess
import shutil
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
BASE = (ROOT / "modules" / "01_base.sh").read_text(encoding="utf-8")
APPS = (ROOT / "modules" / "02_apps.sh").read_text(encoding="utf-8")
BUILD = (ROOT / "build_onion_os.sh").read_text(encoding="utf-8")
OTA = (ROOT / "modules" / "06_ota_update.sh").read_text(encoding="utf-8")


class ServiceProfileContracts(unittest.TestCase):
    def test_service_profile_enqueues_jobs_without_waiting_for_boot_dependencies(self):
        helper = BASE.split("<< 'MINGSERVICEPROFILE'", 1)[1].split("\nMINGSERVICEPROFILE", 1)[0]
        queue = helper.split('queue_service_start() {', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('bounded_systemctl systemctl --no-block start "$@"', queue)
        self.assertIn('timeout --kill-after=1s 2s "$@"', helper)
        # The deferred profile starts services without changing persistent
        # policy or stopping an administrator-started service at login.
        self.assertNotIn('--now', helper)
        self.assertNotIn('systemctl enable', helper)
        self.assertNotIn('systemctl disable', helper)
        for unit in ('cups.socket', 'ModemManager.service', 'serial-getty@ttyS0.service'):
            self.assertIn(f'queue_service_start {unit}', helper)

    def test_background_update_delay_runs_in_timer_instead_of_service_start(self):
        boot_service = OTA.split("<< 'BOOTCHECK'", 1)[1].split("\nBOOTCHECK", 1)[0]
        boot_timer = OTA.split("<< 'BOOTCHECKTIMER'", 1)[1].split("\nBOOTCHECKTIMER", 1)[0]
        self.assertNotIn("ExecStartPre=/bin/sleep", boot_service)
        self.assertIn("TimeoutStartSec=180s", boot_service)
        self.assertIn("OnBootSec=2min", boot_timer)
        self.assertIn("Unit=ming-update-boot-check.service", boot_timer)
        self.assertIn("systemctl enable ming-update-boot-check.timer", OTA)
        self.assertIn("systemctl disable ming-update-boot-check.service", OTA)
        self.assertNotIn("systemctl enable ming-update-boot-check.service", OTA)
        self.assertNotIn("ExecStartPre=/bin/sleep 120", BASE)

    def test_boot_service_profile_does_not_inherit_a_15_second_start_deadline(self):
        manager = BASE.split(
            "cat > /etc/systemd/system.conf.d/ming-timeouts.conf << 'EOF'", 1
        )[1].split("\nEOF", 1)[0]
        unit = BASE.split(
            "cat > /etc/systemd/system/ming-service-profile.service << 'MINGSERVICEPROFILESVC'",
            1,
        )[1].split("\nMINGSERVICEPROFILESVC", 1)[0]

        self.assertNotIn("DefaultTimeoutStartSec=15s", manager)
        self.assertNotIn("TimeoutStartSec=15s", unit)
        self.assertIn("DefaultTimeoutStopSec=10s", manager)

    def test_service_profile_helper_is_deployed_and_hardware_aware(self):
        for marker in (
            "ming-service-profile",
            "MING_KEEP_MODEMMANAGER",
            "/dev/cdc-wdm",
            "/sys/class/net/wwan*",
            "WWAN",
            "status --json",
            "cups.socket",
            "serial-getty@ttyS0.service",
        ):
            self.assertIn(marker, BASE)

    def test_service_profile_unit_is_local_fs_ordered_and_non_network_blocking(self):
        unit = BASE.split(
            "cat > /etc/systemd/system/ming-service-profile.service << 'MINGSERVICEPROFILESVC'",
            1,
        )[1].split("MINGSERVICEPROFILESVC", 1)[0]
        self.assertIn("After=local-fs.target graphical.target", unit)
        self.assertNotIn("Before=display-manager.service", unit)
        self.assertNotIn("network-online.target", unit)
        self.assertNotIn("WantedBy=", unit)
        timer = BASE.split("cat > /etc/systemd/system/ming-service-profile.timer << 'MINGSERVICEPROFILETIMER'", 1)[1].split("\nMINGSERVICEPROFILETIMER", 1)[0]
        self.assertIn("OnActiveSec=", timer)
        self.assertIn("Unit=ming-service-profile.service", timer)
        self.assertIn("WantedBy=timers.target", timer)
        self.assertNotIn("systemctl enable ming-service-profile.service", BASE)
        self.assertIn("ln -sfn ../ming-service-profile.timer", BASE)
        self.assertIn("etc/systemd/system/timers.target.wants/ming-service-profile.timer", BUILD)
        self.assertIn("rootfs_resolved_path(profile_timer_wants)", BUILD)
        # The transient live medium must not run the persistent service policy
        # (the 2026-10-04 VM run reported this unit failed at first boot).
        # Widened to every live marker the repo recognises (adversarial audit C).
        for marker in (
            "ConditionKernelCommandLine=!boot=live",
            "ConditionKernelCommandLine=!live-config",
            "ConditionKernelCommandLine=!ming.installer=1",
            "ConditionPathExists=!/.disk/info",
            "ConditionPathExists=!/run/live/medium",
            "ConditionPathExists=!/lib/live/mount/medium",
            "ConditionKernelCommandLine=!install",
            "ConditionPathExists=!/lib/live/boot/boot.sh",
            "ConditionPathExists=!/run/ming-installer",
        ):
            self.assertIn(marker, unit)

    def test_build_gate_parses_the_shipped_timer_and_rejects_unscheduled_units(self):
        import re

        path = "etc/systemd/system/ming-service-profile.timer"
        shipped = BASE.split("<< 'MINGSERVICEPROFILETIMER'", 1)[1].split(
            "\nMINGSERVICEPROFILETIMER", 1
        )[0]
        function = BUILD.split("def validate_systemd_unit(", 1)[1].split("\nfstab =", 1)[0]
        for timer, expected in (
            (shipped, []),
            (shipped.replace("OnActiveSec=20s", "OnCalendar=daily"), []),
            (shipped.replace("OnActiveSec=20s", "OnStartupSec=10s"), []),
            (shipped.replace("OnActiveSec=20s", "OnUnitInactiveSec=5min"), []),
            (shipped.replace("OnActiveSec=20s", "# OnActiveSec=20s"), ["schedule"]),
            (shipped.replace("OnActiveSec=20s", "OnActiveSec=  "), ["schedule"]),
            (shipped.replace("OnActiveSec=20s", "OnActiveSec=20s\nOnCalendar="), ["schedule"]),
            (shipped.replace("[Timer]\nOnActiveSec=20s", "OnActiveSec=20s\n[Timer]"), ["schedule"]),
            (shipped.replace("[Timer]", "[Service]"), ["complete", "schedule"]),
        ):
            with self.subTest(timer=timer):
                errors = []
                env = {"require_file": lambda _path: timer, "errors": errors, "re": re}
                exec("def validate_systemd_unit(" + function, env)
                env["validate_systemd_unit"](path)
                self.assertEqual(len(errors), len(expected), errors)
                for error, marker in zip(errors, expected):
                    self.assertIn(marker, error)

    def test_service_profile_script_cannot_fail_the_unit_by_its_last_command(self):
        script = BASE.split(
            "cat > /usr/local/sbin/ming-service-profile << 'MINGSERVICEPROFILE'", 1
        )[1].split("\nMINGSERVICEPROFILE", 1)[0]
        apply_branch = script.split("    apply)", 1)[1].split(";;", 1)[0]
        self.assertIn("apply_optional_services", apply_branch)
        # Type=oneshot inherits the script's exit status, so success must be
        # explicit instead of depending on whichever command runs last.
        self.assertIn("exit 0", apply_branch)

    @staticmethod
    def profile_script():
        return BASE.split(
            "cat > /usr/local/sbin/ming-service-profile << 'MINGSERVICEPROFILE'",
            1,
        )[1].split("\nMINGSERVICEPROFILE", 1)[0]

    def run_profile(self, *, wwan=False, keep=False, serial=False, failure="", expected_exit=0):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            trace = root / "trace"
            log = root / "policy.log"
            script = self.profile_script().replace(
                "LOG=/var/log/ming-service-profile.log",
                'LOG="$POLICY_LOG"',
            ).replace("CONFIG=/etc/default/ming-os", 'CONFIG="$POLICY_CONFIG"')
            script = script.replace(
                '\nload_config\ncase "${MODE}"',
                """
wwan_present() { [[ "$TEST_WWAN" == 1 ]]; }
pgrep() { return 1; }

load_config
case "${MODE}" """.rstrip(),
                1,
            )
            if wwan is None:
                script = script.replace('wwan_present() { [[ "$TEST_WWAN" == 1 ]]; }\n', "")
                script = script.replace(
                    "for path in /dev/cdc-wdm* /sys/class/net/wwan* /sys/class/net/*/wwan /sys/class/net/*/device/wwan*;",
                    'for path in "$POLICY_CONFIG".absent.*;',
                )
                for name, body in {
                    "nmcli": "trap '' TERM; while true; do sleep 30; done",
                    "lspci": "echo 'WWAN adapter (QA fixture)'",
                    "lsusb": "exit 1",
                }.items():
                    tool = root / name
                    tool.write_text(f'#!/bin/bash\nprintf "%s\\n" {name} >> "$POLICY_TRACE"\n{body}\n')
                    tool.chmod(0o755)
            fake = root / "systemctl"
            fake.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> "$POLICY_TRACE"
case "$* $TEST_FAILURE" in
    *'start ModemManager.service modem-start') exit 1 ;;
    *'start serial-getty@ttyS0.service serial-start') exit 1 ;;
    *'start cups.socket hung-cups')
        trap '' TERM
        while true; do sleep 30; done
        ;;
esac
""")
            fake.chmod(0o755)
            env = {
                **os.environ, "PATH": f"{root}:{os.environ['PATH']}", "POLICY_TRACE": str(trace), "POLICY_LOG": str(log),
                "POLICY_CONFIG": str(root / "nonexistent"),
                "MING_KEEP_MODEMMANAGER": str(int(keep)), "MING_DEBUG_SERIAL": str(int(serial)),
                "TEST_WWAN": str(int(bool(wwan))), "TEST_FAILURE": failure,
            }
            result = subprocess.run(
                ["bash", "-s", "apply"], input=script, env=env, text=True,
                capture_output=True, timeout=7,
            )
            self.assertEqual(result.returncode, expected_exit, result.stderr)
            return trace.read_text().splitlines(), log.read_text()

    def test_default_profile_starts_only_the_cups_socket(self):
        operations, _ = self.run_profile()
        self.assertEqual(operations, ["--no-block start cups.socket"])

    def test_wwan_hardware_or_explicit_opt_in_queues_start_without_waiting(self):
        for wwan, keep in ((True, False), (False, True)):
            with self.subTest(wwan=wwan, keep=keep):
                operations, _ = self.run_profile(wwan=wwan, keep=keep, serial=True)
                self.assertEqual(operations, [
                    "--no-block start cups.socket",
                    "--no-block start ModemManager.service",
                    "--no-block start serial-getty@ttyS0.service",
                ])

    def test_term_resistant_network_probe_falls_back_to_pci_then_activates_modem(self):
        operations, _ = self.run_profile(wwan=None)
        self.assertEqual(operations, [
            "--no-block start cups.socket", "nmcli", "lspci",
            "--no-block start ModemManager.service",
        ])

    def test_term_resistant_socket_request_is_killed_and_opt_in_requests_continue(self):
        operations, log = self.run_profile(keep=True, serial=True, failure="hung-cups", expected_exit=1)
        self.assertEqual(operations, [
            "--no-block start cups.socket",
            "--no-block start ModemManager.service",
            "--no-block start serial-getty@ttyS0.service",
        ])
        self.assertIn("systemctl start cups.socket failed (exit 137)", log)
        self.assertIn("optional service profile incomplete", log)
        self.assertNotIn("start requests submitted", log)

    def test_non_timeout_start_request_failures_are_not_hidden(self):
        for failure, unit, flags in (
            ("modem-start", "ModemManager.service", {"keep": True}),
            ("serial-start", "serial-getty@ttyS0.service", {"serial": True}),
        ):
            with self.subTest(failure=failure):
                operations, log = self.run_profile(failure=failure, expected_exit=1, **flags)
                self.assertIn(f"--no-block start {unit}", operations)
                self.assertIn(f"systemctl start {unit} failed (exit 1)", log)
                self.assertNotIn("start requests submitted", log)

    @unittest.skipUnless(shutil.which("systemctl"), "systemctl unavailable")
    def test_offline_bake_restores_cups_also_socket_without_enabling_daemons(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            system = root / "etc/systemd/system"
            system.mkdir(parents=True)
            for name, unit in {
                "cups.service": "[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target\nAlso=cups.socket",
                "cups.socket": "[Socket]\nListenStream=localhost:631\n[Install]\nWantedBy=sockets.target",
                "cups-browsed.service": "[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target",
                "ModemManager.service": "[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target",
                "serial-getty@.service": "[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=getty.target",
            }.items():
                (system / name).write_text(unit + "\n")
            setup = subprocess.run(
                ["systemctl", f"--root={root}", "enable", "cups.service", "cups-browsed.service",
                 "ModemManager.service", "serial-getty@ttyS0.service"],
                text=True, capture_output=True, timeout=3,
            )
            self.assertEqual(setup.returncode, 0, setup.stderr)
            self.assertTrue((system / "sockets.target.wants/cups.socket").is_symlink())
            function = BASE.split("bake_service_profile_links() {", 1)[1].split("\n}\n", 1)[0]
            result = subprocess.run(
                ["bash", "-s", str(root)], input="bake_service_profile_links() {" + function +
                '\n}\nbake_service_profile_links "$1"\n', text=True, capture_output=True, timeout=3,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((system / "sockets.target.wants/cups.socket").is_symlink())
            self.assertIn("Removed", result.stderr)
            self.assertFalse(list((system / "multi-user.target.wants").glob("*.service")))
            self.assertFalse(list((system / "getty.target.wants").glob("*.service")))

    def test_bluetooth_mechanism_is_gated_on_adapter_presence(self):
        """No adapter must mean "skipped", not "failed" (2026-10-04 VM run)."""
        parts = BASE.split(
            "cat > /etc/systemd/system/blueman-mechanism.service.d/10-ming-hardware.conf",
            1,
        )
        self.assertEqual(2, len(parts), "blueman-mechanism hardware guard drop-in is missing")
        body = parts[1].split("\nBLUEMANGUARD", 1)[0]
        self.assertIn("[Unit]", body)
        # Directory-based gating also covers hci1/hci2 (adversarial audit D).
        self.assertIn("ConditionDirectoryNotEmpty=/sys/class/bluetooth", body)
        self.assertNotIn("/sys/class/bluetooth/hci0", body)

    def test_every_live_gated_unit_carries_the_widened_marker_set(self):
        """Audit C: one live marker in the kernel cmdline is not enough."""
        for unit_opener, marker in (
            ("cat > /etc/systemd/system/ming-hardware-preload.service << 'HWPRELOADSVC'", "HWPRELOADSVC"),
            ("cat > /etc/systemd/system/ming-hardware-preload-late.service << 'HWPRELOADLATESVC'", "HWPRELOADLATESVC"),
        ):
            unit = BASE.split(unit_opener, 1)[1].split("\n" + marker, 1)[0]
            for condition in (
                "ConditionKernelCommandLine=!boot=live",
                "ConditionKernelCommandLine=!live-config",
                "ConditionKernelCommandLine=!ming.installer=1",
                "ConditionPathExists=!/.disk/info",
                "ConditionPathExists=!/run/live/medium",
                "ConditionPathExists=!/lib/live/mount/medium",
                "ConditionKernelCommandLine=!install",
                "ConditionPathExists=!/lib/live/boot/boot.sh",
                "ConditionPathExists=!/run/ming-installer",
            ):
                self.assertIn(condition, unit, unit_opener)

    def test_bluetooth_enablement_happens_after_verified_bluez_runtime(self):
        desktop = BASE  # base must keep its own post-package BlueZ guard
        apps = (ROOT / "modules" / "02_apps.sh").read_text(encoding="utf-8")
        xfce = apps.split("install_xfce_desktop() {", 1)[1].split(
            "\n# ======================== VirtualBox", 1
        )[0]
        main = apps.split("main() {", 1)[1].split("\n}", 1)[0]
        self.assertNotIn("systemctl enable bluetooth", xfce)
        self.assertIn("enable_bluetooth_after_runtime", apps)
        self.assertIn("dpkg-query -W -f='${db:Status-Abbrev}' bluez", apps)
        self.assertLess(
            main.index("run_required_step install_required_desktop_runtime"),
            main.index("run_required_step enable_bluetooth_after_runtime"),
        )
        self.assertIn("systemctl enable bluetooth.service", apps)
        self.assertIn("bluez", desktop)

    def test_optional_daemons_are_on_demand_and_not_a_graphical_boot_gate(self):
        for marker in (
            "systemctl --root=", "enable cups.socket", "avahi-daemon.service", "saned.service saned.socket",
        ):
            self.assertIn(marker, BASE)
        self.assertIn("queue_service_start cups.socket", self.profile_script())
        self.assertNotIn("queue_service_start cups.service", self.profile_script())
        self.assertNotIn("ExecStart=/usr/bin/nm-online -s -q -t 60", BASE)
        self.assertNotIn("ExecStart=/usr/bin/nm-online -s -q --timeout=5", BASE)

    def test_rfkill_service_does_not_order_after_its_own_target(self):
        service = BASE.split(
            "cat > /etc/systemd/system/ming-rfkill.service << RFKILLSVC", 1
        )[1].split("RFKILLSVC", 1)[0]
        self.assertIn("After=NetworkManager.service", service)
        self.assertIn("Before=graphical.target", service)
        self.assertNotIn("After=multi-user.target", service)

    def test_device_tune_does_not_block_on_udev_settle(self):
        service = BASE.split(
            "cat > /etc/systemd/system/ming-device-tune.service << DEVICETUNESVC", 1
        )[1].split("DEVICETUNESVC", 1)[0]
        self.assertNotIn("systemd-udev-settle.service", service)
        self.assertNotIn("Wants=systemd-udev-settle.service", service)

    def test_cpu_tuning_waits_for_the_hardware_power_profile(self):
        service = BASE.split(
            "cat > /etc/systemd/system/ming-device-tune.service << DEVICETUNESVC", 1
        )[1].split("DEVICETUNESVC", 1)[0]
        self.assertIn("Wants=ming-power-profile.service", service)
        self.assertIn("After=local-fs.target ming-power-profile.service", service)

    def test_memory_profile_applies_after_system_sysctl_and_oom_does_not_wait_for_udev(self):
        memory = BASE.split(
            "cat > /etc/systemd/system/ming-memory-profile.service << MEMSVC", 1
        )[1].split("MEMSVC", 1)[0]
        oom = BASE.split(
            "cat > /etc/systemd/system/ming-oom-policy.service << 'MINGOOMPOLICYSVC'", 1
        )[1].split("MINGOOMPOLICYSVC", 1)[0]
        self.assertIn("After=local-fs.target systemd-sysctl.service", memory)
        self.assertNotIn("systemd-udev-settle.service", oom)
        self.assertIn("After=local-fs.target", oom)

    def test_runtime_memory_profile_is_the_only_owner_of_dynamic_memory_keys(self):
        static = BASE.split(
            "cat > /etc/sysctl.d/99-ming-performance.conf << 'SYSCTLCONF'", 1
        )[1].split("SYSCTLCONF", 1)[0]
        for key in ("vm.swappiness=", "vm.vfs_cache_pressure=", "vm.page-cluster="):
            self.assertNotIn(key, static)

    def test_store_is_not_installed_or_refreshed_by_a_login_timer(self):
        self.assertNotIn("ming-appstore-ready.service", APPS)
        self.assertNotIn("ming-appstore-ready.timer", APPS)
        self.assertNotIn("OnBootSec=90s", APPS)
        self.assertNotIn("ming-spark-store", APPS)

    def test_modem_manager_is_disabled_by_default_but_has_explicit_opt_in(self):
        network = BASE.split("configure_network() {", 1)[1].split(
            "deploy_time_sync() {", 1
        )[0]
        self.assertNotIn("systemctl enable ModemManager", network)
        profile = BASE.split(
            "cat > /usr/local/sbin/ming-service-profile << 'MINGSERVICEPROFILE'",
            1,
        )[1].split("MINGSERVICEPROFILE", 1)[0]
        self.assertIn("MING_KEEP_MODEMMANAGER", profile)
        self.assertIn("queue_service_start ModemManager.service", profile)
        self.assertNotIn("systemctl --no-reload", profile)

    def test_wwan_detection_probes_are_bounded(self):
        profile = BASE.split(
            "cat > /usr/local/sbin/ming-service-profile << 'MINGSERVICEPROFILE'",
            1,
        )[1].split("MINGSERVICEPROFILE", 1)[0]
        for marker in (
            "timeout --kill-after=1s 2s nmcli",
            "timeout --kill-after=1s 2s lspci",
            "timeout --kill-after=1s 2s lsusb",
        ):
            self.assertIn(marker, profile)

    def test_serial_getty_requires_explicit_debug_opt_in(self):
        self.assertIn("MING_DEBUG_SERIAL", BASE)
        self.assertIn("serial-getty@ttyS0.service", BASE)
        self.assertNotIn("systemctl enable serial-getty@ttyS0.service 2>/dev/null || true", BASE)


class PowerProfileContracts(unittest.TestCase):
    def test_radio_power_tuning_does_not_break_bluetooth_or_wifi(self):
        self.assertNotIn("USB_BLACKLIST_BTUSB=1", BASE)
        self.assertNotIn("options iwlwifi power_save=0", BASE)
        self.assertIn("bt_coex_active=1", BASE)

    def test_tlp_and_thermald_have_one_hardware_aware_owner(self):
        for marker in (
            "ming-power-profile",
            "has_battery",
            "thermald",
            "tlp.service",
            "systemctl enable --now tlp.service",
            "systemctl disable --now tlp.service",
            "intel",
            "chassis_type",
            "laptop-detect",
        ):
            self.assertIn(marker, BASE)

    def test_tlp_autosuspend_excludes_active_radio_audio_and_input_devices(self):
        tlp = BASE.split("cat > /etc/tlp.d/ming-laptop.conf << TLPCONF", 1)[1].split(
            "TLPCONF", 1
        )[0]
        for marker in (
            "USB_AUTOSUSPEND=0",
            "USB_EXCLUDE_BTUSB=1",
            "USB_EXCLUDE_AUDIO=1",
            "USB_EXCLUDE_WWAN=1",
        ):
            self.assertIn(marker, tlp)
        self.assertNotIn("USB_EXCLUDE_WLAN", tlp)
        self.assertNotIn("USB_EXCLUDE_HID", tlp)
        self.assertNotIn("USB_BLACKLIST_BTUSB", tlp)

    def test_volume_automount_mounts_safe_data_partitions_without_fstab_or_formatting(self):
        storage = BASE.split("configure_seamless_storage() {", 1)[1].split(
            "# ======================== Live / 已安装系统共同兜底", 1
        )[0]
        self.assertIn("ming-volume-automount", storage)
        self.assertIn("--monitor", storage)
        helper = storage.split(
            "cat > /usr/local/bin/ming-volume-automount << 'VOLUMEAUTOMOUNT'", 1
        )[1].split("VOLUMEAUTOMOUNT", 1)[0]
        for marker in (
            "--json",
            "lsblk --json",
            "findmnt -R",
            "/media/${MING_TARGET_USER}",
            "ntfs",
            "exfat",
            "vfat",
            "ext4",
            "crypto_LUKS",
            "linux_raid_member",
            "LVM2_member",
            "MING_INSTALL",
            "MING_OTA",
            "not_formatted",
            "already_mounted",
            "live_media_root",
            "expose_existing_mount",
            "/run/live/medium",
            "/lib/live/mount/medium",
        ):
            self.assertIn(marker, helper)
        self.assertNotIn("mkfs", helper)
        self.assertNotIn("mount --bind", helper)
        self.assertNotIn("eval ", helper)
        self.assertIn("systemctl disable --now ming-storage.service", storage)
        self.assertIn("multi-user.target.wants/ming-storage.service", storage)
        self.assertIn("udev/rules.d/99-ming-storage.rules", storage)
        self.assertNotIn("systemctl enable ming-storage.service", storage)
        self.assertNotIn("systemctl enable ming-volume-automount.service", storage)
        self.assertNotIn("99-ming-volume-automount.rules", storage)
        self.assertNotIn("cat > /etc/udev/rules.d/99-ming-storage.rules", storage)
        self.assertNotIn("Before=lightdm.service display-manager.service", storage)

    def test_sysctl_application_ignores_unsupported_keys_and_avoids_legacy_tuning(self):
        for marker in (
            "ming-sysctl-apply",
            r"/proc/sys/${key//./\/}",
            "unsupported sysctl",
            "sysctl -q",
        ):
            self.assertIn(marker, BASE)
        self.assertNotIn("kernel.sched_latency_ns", BASE)
        self.assertNotIn("kernel.sched_min_granularity_ns", BASE)
        self.assertNotIn("kernel.sched_wakeup_granularity_ns", BASE)
        self.assertNotIn("vm.min_free_kbytes=65536", BASE)

    def test_governor_selection_only_writes_supported_governors(self):
        self.assertIn("scaling_available_governors", BASE)
        self.assertIn("governor-only", BASE)
        self.assertNotIn(
            "echo schedutil > /sys/devices/system/cpu/cpu%n/cpufreq/scaling_governor",
            BASE,
        )

    def test_build_gate_checks_service_profile_and_power_contracts(self):
        for marker in (
            "usr/local/sbin/ming-service-profile",
            "ming-service-profile status --json",
            "ming-service-profile.service",
            "ming-power-profile.service",
            "ming-device-tune.service",
            "ming-rfkill.service",
            "After=NetworkManager.service",
            "USB_EXCLUDE_BTUSB=1",
            "ming-storage.service",
            "99-ming-storage.rules",
            "USB_BLACKLIST_BTUSB=1",
            "kernel.sched_latency_ns",
        ):
            self.assertIn(marker, BUILD)


if __name__ == "__main__":
    unittest.main()
