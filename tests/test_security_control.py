import importlib.util
import json
import pathlib
import tempfile
import unittest
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_asset():
    path = ROOT / "assets" / "ming-security-control.py"
    if not path.is_file():
        raise AssertionError("missing runtime asset: ming-security-control.py")
    spec = importlib.util.spec_from_file_location("ming_security_control_contract", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SecurityControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_asset()

    def test_policy_is_only_read_from_the_expected_input_hook(self):
        original = dict(family="inet", table="ming_filter", name="input",
                        type="filter", hook="input", policy="drop")
        def inspect(items):
            def runner(command):
                self.assertEqual(command, ["nft", "-j", "list", "chain", "inet", "ming_filter", "input"])
                return 0, json.dumps({"nftables": [{"metainfo": {}}] + [{"chain": c} for c in items]}), ""
            return self.api.probe_input_policy(runner, True)
        self.assertEqual(inspect([original]), ("drop", "inspected"))
        self.assertEqual(inspect([dict(original, policy="accept")]), ("accept", "inspected"))
        for attr, value in (("type", "nat"), ("policy", "maybe"), ("hook", "forward"),
                            ("table", "other"), ("family", "ip"), ("name", "output")):
            with self.subTest(attr=attr):
                self.assertEqual(inspect([dict(original, **{attr: value})]), ("unknown", "unavailable"))
        for values in ([], [original, original], [None]):
            self.assertEqual(inspect(values), ("unknown", "unavailable"))

    def test_policy_unavailable_is_distinct_from_absent(self):
        def probe(rc, output):
            def runner(cmd):
                self.assertEqual(cmd, ["nft", "-j", "list", "tables"])
                return rc, output, "test-only private exception"
            return self.api.probe_input_policy(runner, False)
        listing = '{"nftables":[{"table":{"family":"inet","name":"different_table"}}]}'
        self.assertEqual(probe(0, listing), ("unknown", "absent"))
        for rc, body in ((1, listing), (0, "invalid"), (0, "{}"), (0, '{"nftables":[null]}'),
                         (0, listing.replace("different_table", "ming_filter"))):
            self.assertEqual(probe(rc, body), ("unknown", "unavailable"))

    def test_forward_drop_does_not_confirm_input_protection(self):
        def runner(cmd):
            if cmd == ["nft", "list", "table", "inet", "ming_filter"]:
                return 0, "chain forward { policy drop; } chain input { policy accept; }", ""
            if cmd[:4] == ["nft", "-j", "list", "chain"]:
                return 0, json.dumps({"nftables":[{"chain":dict(family="inet", table="ming_filter", name="input",
                                                                  type="filter", hook="input", policy="accept")}]}), ""
            if cmd == ["systemctl", "is-active", "nftables.service"]:
                return 0, "active", ""
            return 1, "", ""
        firewall = self.api.build_status(probes=self.api.runtime_probes(runner))["firewall"]
        self.assertEqual(firewall["policy"], "accept")
        self.assertTrue(firewall["rules_loaded"])
        self.assertFalse(firewall["effective"])

    def test_firewall_only_manages_ming_owned_table(self):
        rules = self.api.firewall_rules(self.api.DEFAULT_STATE)
        self.assertNotIn("destroy table inet ming_filter", rules)
        self.assertIn("table inet ming_filter", rules)
        self.assertNotIn("flush ruleset", rules)

    def test_firewall_can_create_owned_table_when_it_does_not_exist(self):
        calls = []

        def runner(command, input_text=None):
            calls.append((command, input_text))
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return 1, "", "table is absent"
            if command == ["nft", "list", "tables"]:
                return 0, "table inet another_product", ""
            return 0, "", ""

        candidate = self.api.firewall_rules(self.api.DEFAULT_STATE)
        result = self.api.apply_firewall_atomic(candidate, runner=runner)
        self.assertTrue(result["ok"])
        self.assertEqual(candidate, calls[-1][1])

    def test_firewall_snapshot_error_is_not_treated_as_an_empty_ruleset(self):
        def runner(command, input_text=None):
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return 1, "", "netlink permission denied"
            if command == ["nft", "list", "tables"]:
                return 1, "", "netlink permission denied"
            self.fail("must not apply rules without establishing prior state")

        result = self.api.apply_firewall_atomic(
            self.api.firewall_rules(self.api.DEFAULT_STATE), runner=runner)
        self.assertFalse(result["ok"])
        self.assertIn("permission denied", result["error"])

    def test_firewall_commit_failure_restores_exact_owned_snapshot(self):
        calls = []

        def runner(command, input_text=None):
            calls.append((command, input_text))
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return 0, "table inet old {}", ""
            if command[:3] == ["nft", "-c", "-f"]:
                return 0, "", ""
            if command[:2] == ["nft", "-f"] and len(calls) == 3:
                return 1, "", "commit failed"
            return 0, "", ""

        result = self.api.apply_firewall_atomic("table inet ming {}", runner=runner)
        self.assertFalse(result["ok"])
        self.assertTrue(result["rolled_back"])
        self.assertEqual(
            "destroy table inet ming_filter\ntable inet ming {}", calls[1][1])
        self.assertEqual("destroy table inet ming_filter\ntable inet old {}", calls[-1][1])

    def test_ssh_status_requires_service_config_listener_and_firewall(self):
        status = self.api.build_status(
            state=dict(self.api.DEFAULT_STATE, ssh=True),
            probes={"ssh_installed": True, "ssh_enabled": True, "ssh_active": True,
                    "ssh_firewall_allowed": True, "nftables_enabled": True,
                    "nftables_active": True, "nft_rules_loaded": True,
                    "nft_policy": "drop", "effective_profile": "public",
                    "updates_enabled": True, "updates_active": True},
        )
        self.assertEqual(
            {"installed": True, "enabled": True, "active": True,
             "firewall_allowed": True}, status["ssh"])

    def test_security_updates_write_and_readback(self):
        def runner(command, input_text=None):
            if command == ["systemctl", "is-enabled", "apt-daily-upgrade.timer"]:
                return 0, "enabled", ""
            if command == ["systemctl", "is-active", "apt-daily-upgrade.timer"]:
                return 0, "active", ""
            return 0, "", ""

        with tempfile.TemporaryDirectory() as tempdir:
            root = pathlib.Path(tempdir)
            result = self.api.mutate(
                "security-updates", "on", path=root / "state.json",
                apt_path=root / "20auto-upgrades", runner=runner)
            self.assertTrue(result["ok"])
            self.assertIn('APT::Periodic::Enable "1";',
                          (root / "20auto-upgrades").read_text(encoding="utf-8"))

    def test_firewall_readback_mismatch_rolls_back_and_fails(self):
        def runner(command, input_text=None):
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return 0, "chain input { policy accept; }", ""
            if command[:3] == ["nft", "-c", "-f"] or command[:2] == ["nft", "-f"]:
                return 0, "", ""
            if command == ["systemctl", "is-enabled", "nftables.service"]:
                return 0, "enabled", ""
            if command == ["systemctl", "is-active", "nftables.service"]:
                return 0, "active", ""
            return 1, "", "missing"

        with tempfile.TemporaryDirectory() as tempdir:
            root = pathlib.Path(tempdir)
            result = self.api.mutate(
                "firewall", "on", path=root / "state.json",
                rules_path=root / "nftables.conf",
                apt_path=root / "20auto-upgrades",
                runner=runner)
        self.assertFalse(result["ok"])
        self.assertTrue(result["rolled_back"])
        self.assertIn("readback mismatch", result["error"])

    def test_firewall_policy_effective_even_if_generic_service_inactive(self):
        observed = self.api.build_status(
            state=dict(self.api.DEFAULT_STATE),
            probes={"nftables_active": False, "nft_rules_loaded": True,
                    "nft_policy": "drop", "input_probe": "inspected",
                    "ming_firewall_enabled": True})
        self.assertTrue(observed["firewall"]["effective"])
        self.assertTrue(observed["firewall"]["persistent"])
        self.assertTrue(self.api.desired_matches("firewall", True, observed))
        disabled = self.api.build_status(
            state=dict(self.api.DEFAULT_STATE, firewall=False),
            probes={"nft_rules_loaded": True, "nft_policy": "accept",
                    "input_probe": "inspected", "ming_firewall_enabled": True})
        self.assertTrue(self.api.desired_matches("firewall", False, disabled))

    def test_firewall_mutation_succeeds_with_verified_kernel_and_inactive_generic_service(self):
        calls = []
        installed = False
        def runner(command, input_text=None):
            nonlocal installed
            calls.append((command, input_text))
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return (0, "table inet ming_filter {}", "") if installed else (1, "", "absent")
            if command == ["nft", "list", "tables"]:
                return 0, "table inet foreign", ""
            if command == ["nft", "-f", "-"]:
                installed = True
            if command[:4] == ["nft", "-j", "list", "chain"]:
                return 0, json.dumps({"nftables":[{"chain":{
                    "family":"inet", "table":"ming_filter", "name":"input",
                    "type":"filter", "hook":"input", "policy":"drop"}}]}), ""
            if command[:2] == ["systemctl", "is-active"]:
                return 3, "inactive", ""
            return 0, "", ""
        with tempfile.TemporaryDirectory() as tempdir:
            root = pathlib.Path(tempdir)
            other = root/"nftables.conf"
            other.write_text("table inet foreign {}")
            result = self.api.mutate("firewall", "on", path=root/"state.json",
                rules_path=root/"ming.nft", apt_path=root/"apt.conf", runner=runner)
            self.assertTrue(result["ok"])
            self.assertTrue(result["firewall"]["effective"])
            self.assertFalse(result["firewall"]["persistent"])
            self.assertEqual(other.read_text(), "table inet foreign {}")
            self.assertTrue((root/"ming.nft").exists())
        self.assertTrue(installed)
        self.assertFalse(any(command[:2] in (["systemctl","start"],["systemctl","stop"],
                             ["systemctl","enable"]) for command, _ in calls))

    def test_failed_initial_firewall_readback_removes_only_newly_created_table(self):
        calls = []
        present = False
        def runner(command, input_text=None):
            nonlocal present
            calls.append((command, input_text))
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return (0, "table inet ming_filter {}", "") if present else (1, "", "absent")
            if command == ["nft", "list", "tables"]:
                return 0, "table inet foreign", ""
            if command == ["nft", "-f", "-"]:
                present = "delete table inet ming_filter" not in input_text
                return 0, "", ""
            if command == ["nft", "-c", "-f", "-"]:
                return 0, "", ""
            return 1, "", "unavailable"
        with tempfile.TemporaryDirectory() as tempdir:
            root = pathlib.Path(tempdir)
            result = self.api.mutate("firewall", "on", path=root/"state.json",
                rules_path=root/"ming.nft", apt_path=root/"apt.conf", runner=runner)
            self.assertFalse(result["ok"])
            self.assertTrue(result["rolled_back"])
            self.assertFalse(present)
            self.assertFalse((root/"state.json").exists())
            self.assertFalse((root/"ming.nft").exists())
        writes = [body for command, body in calls if command == ["nft", "-f", "-"]]
        self.assertEqual(writes[-1], "delete table inet ming_filter\n")
        self.assertNotIn("flush ruleset", "\n".join(writes))
        self.assertFalse(any(command[:2] in (["systemctl", "start"], ["systemctl", "stop"])
                             for command, body in calls))

    def test_boot_restore_uses_scoped_table_and_no_service_changes(self):
        calls = []
        present = False
        def runner(command, input_text=None):
            nonlocal present
            calls.append((command, input_text))
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return (0, "table inet ming_filter {}", "") if present else (1, "", "absent")
            if command == ["nft", "list", "tables"]:
                return 0, "table inet foreign", ""
            if command == ["nft", "-f", "-"]:
                present = True
            if command[:4] == ["nft", "-j", "list", "chain"]:
                return 0, json.dumps({"nftables":[{"chain":{
                    "family":"inet", "table":"ming_filter", "name":"input",
                    "type":"filter", "hook":"input", "policy":"drop"}}]}), ""
            if command == ["systemctl", "is-enabled", "ming-owned-firewall.service"]:
                return 0, "enabled", ""
            return 0, "", ""
        with tempfile.TemporaryDirectory() as tempdir:
            result = self.api.restore_firewall_at_boot(path=pathlib.Path(tempdir)/"state.json", runner=runner)
        self.assertTrue(result["ok"])
        self.assertTrue(present)
        self.assertFalse(any("flush ruleset" in body for _,body in calls if body))
        self.assertFalse(any(command[:2] in (["systemctl","start"], ["systemctl","stop"])
                             for command,_ in calls))

    def test_ssh_readback_requires_service_and_firewall_layers(self):
        observed = self.api.build_status(
            state=dict(self.api.DEFAULT_STATE, ssh=True),
            probes={"ssh_enabled": True, "ssh_active": False,
                    "ssh_firewall_allowed": True})
        self.assertFalse(self.api.desired_matches("ssh", True, observed))

    def test_ssh_enable_generates_validates_and_reads_back_machine_keys(self):
        calls = []

        def runner(command, input_text=None):
            calls.append(command)
            if command == ["ssh-keygen", "-A"]:
                return 0, "", ""
            if command[:2] == ["find", "/etc/ssh"]:
                return 0, (
                    "ssh_host_ed25519_key\tf\troot\troot\t600\n"
                    "ssh_host_rsa_key\tf\troot\troot\t600"
                ), ""
            if command == ["sshd", "-t"]:
                return 0, "", ""
            if command == ["systemctl", "enable", "--now", "ssh.service"]:
                return 0, "", ""
            if command == ["systemctl", "is-enabled", "ssh.service"]:
                return 0, "enabled", ""
            if command == ["systemctl", "is-active", "ssh.service"]:
                return 0, "active", ""
            return 1, "", "unexpected command: %r" % (command,)

        real_path = pathlib.Path
        with tempfile.TemporaryDirectory() as tempdir:
            dropin = real_path(tempdir) / "60-ming-security.conf"

            def path_factory(value):
                if str(value) == "/etc/ssh/sshd_config.d/60-ming-security.conf":
                    return dropin
                return real_path(value)

            with mock.patch.object(self.api.pathlib, "Path", side_effect=path_factory):
                ok, error = self.api.configure_sshd(True, runner=runner)

        self.assertTrue(ok, error)
        self.assertEqual([
            ["ssh-keygen", "-A"],
            ["find", "/etc/ssh", "-maxdepth", "1", "-name",
             "ssh_host_*_key", "-printf", "%f\t%y\t%u\t%g\t%m\n"],
            ["sshd", "-t"],
            ["systemctl", "enable", "--now", "ssh.service"],
            ["systemctl", "is-enabled", "ssh.service"],
            ["systemctl", "is-active", "ssh.service"],
        ], calls)

    def test_ssh_enable_rejects_unsafe_host_key_and_leaves_service_disabled(self):
        calls = []

        def runner(command, input_text=None):
            calls.append(command)
            if command == ["ssh-keygen", "-A"]:
                return 0, "", ""
            if command[:2] == ["find", "/etc/ssh"]:
                return 0, "ssh_host_ed25519_key\tl\troot\troot\t777", ""
            if command == ["systemctl", "disable", "--now", "ssh.service"]:
                return 0, "", ""
            if command == ["systemctl", "enable", "--now", "ssh.service"]:
                return 0, "", ""
            return 1, "", "unexpected command: %r" % (command,)

        real_path = pathlib.Path
        with tempfile.TemporaryDirectory() as tempdir:
            dropin = real_path(tempdir) / "60-ming-security.conf"

            def path_factory(value):
                if str(value) == "/etc/ssh/sshd_config.d/60-ming-security.conf":
                    return dropin
                return real_path(value)

            with mock.patch.object(self.api.pathlib, "Path", side_effect=path_factory):
                ok, error = self.api.configure_sshd(True, runner=runner)

        self.assertFalse(ok)
        self.assertIn("unsafe SSH host key", error)
        self.assertNotIn(["systemctl", "enable", "--now", "ssh.service"], calls)
        self.assertIn(["systemctl", "disable", "--now", "ssh.service"], calls)

    def test_ssh_key_generation_failure_never_enables_service(self):
        calls = []

        def runner(command, input_text=None):
            calls.append(command)
            if command == ["ssh-keygen", "-A"]:
                return 1, "", "key generation failed"
            if command == ["systemctl", "disable", "--now", "ssh.service"]:
                return 0, "", ""
            if command == ["systemctl", "enable", "--now", "ssh.service"]:
                return 0, "", ""
            return 1, "", "unexpected command: %r" % (command,)

        real_path = pathlib.Path
        with tempfile.TemporaryDirectory() as tempdir:
            dropin = real_path(tempdir) / "60-ming-security.conf"

            def path_factory(value):
                if str(value) == "/etc/ssh/sshd_config.d/60-ming-security.conf":
                    return dropin
                return real_path(value)

            with mock.patch.object(self.api.pathlib, "Path", side_effect=path_factory):
                ok, error = self.api.configure_sshd(True, runner=runner)

        self.assertFalse(ok)
        self.assertIn("key generation failed", error)
        self.assertEqual([
            ["ssh-keygen", "-A"],
            ["systemctl", "disable", "--now", "ssh.service"],
        ], calls)

    def test_ssh_prepare_failure_does_not_open_firewall(self):
        calls = []

        def runner(command, input_text=None):
            calls.append(command)
            if command == ["nft", "list", "table", "inet", "ming_filter"]:
                return 0, "table inet ming_filter {}", ""
            if command[:3] == ["nft", "-c", "-f"]:
                return 0, "", ""
            if command[:2] == ["nft", "-f"]:
                return 0, "", ""
            return 1, "", "unexpected command: %r" % (command,)

        with tempfile.TemporaryDirectory() as tempdir:
            root = pathlib.Path(tempdir)
            with mock.patch.object(
                    self.api, "configure_sshd", return_value=(False, "key generation failed")):
                result = self.api.mutate(
                    "ssh", "on", path=root / "state.json",
                    rules_path=root / "nftables.conf",
                    apt_path=root / "20auto-upgrades", runner=runner)

        self.assertFalse(result["ok"])
        self.assertFalse(any(command[:2] == ["nft", "-f"] for command in calls))


class SecurityDeploymentContracts(unittest.TestCase):
    def test_factory_firewall_config_only_owns_ming_table(self):
        source = (ROOT / "config" / "security" / "nftables.conf").read_text(
            encoding="utf-8")
        self.assertIn("table inet ming_filter", source)
        self.assertNotIn("flush ruleset", source)
        self.assertNotIn("destroy table inet ming_filter", source)

    def test_security_module_deploys_control_and_polkit_policy(self):
        source = (ROOT / "modules" / "05_security_tools.sh").read_text(encoding="utf-8")
        for marker in (
            "ming-security-control.py",
            "/usr/local/sbin/ming-security-control",
            "org.ming.security.control.policy",
            "py_compile",
        ):
            self.assertIn(marker, source)

    def test_factory_install_does_not_replace_global_nftables_config(self):
        source = (ROOT / "modules" / "05_security_tools.sh").read_text(encoding="utf-8")
        self.assertNotIn("/etc/nftables.conf", source)
        self.assertIn("/etc/ming-security/firewall.nft", source)
        self.assertIn("systemctl enable ming-owned-firewall.service", source)
        configure = (ROOT / "tools" / "iso27" / "configure").read_text(encoding="utf-8")
        self.assertIn("systemctl enable ming-owned-firewall.service", configure)

    def test_main_build_runs_security_module_before_ota_and_settings(self):
        build = (ROOT / "build_onion_os.sh").read_text(encoding="utf-8")
        security = build.index('"05_security_tools.sh"')
        ota = build.index('"06_ota_update.sh"')
        settings = build.index('"08_settings_hub.sh"')
        self.assertLess(security, ota)
        self.assertLess(security, settings)

    def test_settings_uses_security_control_for_mutations(self):
        settings = (ROOT / "assets" / "ming-settings.py").read_text(encoding="utf-8")
        self.assertIn('["pkexec", "/usr/local/sbin/ming-security-control"', settings)
        self.assertIn('["/usr/local/sbin/ming-security-control", "status", "--json"]', settings)

    def test_rootfs_gate_requires_security_control_and_policy(self):
        build = (ROOT / "build_onion_os.sh").read_text(encoding="utf-8")
        self.assertIn('"usr/local/sbin/ming-security-control"', build)
        self.assertIn('"usr/share/polkit-1/actions/org.ming.security.control.policy"', build)
        self.assertIn(
            'validate_generated_executable("usr/local/sbin/ming-security-control", "python")',
            build)
