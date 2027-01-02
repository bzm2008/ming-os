import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
AB_PATH = ROOT / "assets/ming-ota-ab.py"
spec = importlib.util.spec_from_file_location("ab", AB_PATH)
ab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ab)
MOUNTS = {"root": "aaaa1111", "home": "aaaa2222", "boot": "aaaa3333"}
BOOT = "31fe7311-abde-0000-1111-bbbbbbbb0001"
LAYOUT = {"schema": 1, "layout": "ming-ab-v1",
          "slots": {"A": {"uuid": MOUNTS["root"], "device": "/dev/sda2", "grub_entry": "Ming OS slot A"},
                    "B": {"uuid": "aaaa4444", "device": "/dev/sda3", "grub_entry": "Ming OS slot B"}},
          "home": {"uuid": MOUNTS["home"], "device": "/dev/sda4"},
          "boot": {"uuid": MOUNTS["boot"], "device": "/dev/sda1"}}


class PublicStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.private = root / "private"
        self.private.mkdir(mode=0o755)
        self.layout = self.private / "slots.json"
        self.layout.write_text(json.dumps(LAYOUT))
        self.layout.chmod(0o600)
        self.public = root / "public"
        self.public.mkdir(mode=0o755)
        self.summary = self.public / "status.json"

    def publish(self):
        return ab._publish_status(self.layout, self.summary, owner_uid=os.getuid(), owner_gid=os.getgid())

    def read(self):
        return ab._read_public_status(self.layout, self.summary, owner_uid=os.getuid(), owner_gid=os.getgid())

    def mount_context(self, mounts=MOUNTS, boot=BOOT):
        return patch.multiple(ab, _public_mounts=lambda: mounts.copy(), current_boot_id=lambda: boot)

    def test_summary_exposes_only_readiness_slots_mount_ids_not_layout(self):
        with self.mount_context():
            self.publish()
            self.assertEqual(0o600, self.layout.stat().st_mode & 0o777)
            self.assertEqual(0o644, self.summary.stat().st_mode & 0o777)
            self.assertEqual({"ready": True, "strategy": "ab_slot", "active_slot": "A", "inactive_slot": "B"}, self.read())
            self.assertNotIn("/dev/", self.summary.read_text())
            self.assertNotIn("grub_entry", self.summary.read_text())
            # Reading presentation must not read the protected content: no _load_regular.
            with patch.object(ab, "_load_regular", side_effect=PermissionError("protected")):
                self.assertTrue(self.read()["ready"])

    def test_missing_stale_symlink_writable_status_and_changed_mount_fail_closed(self):
        with self.mount_context():
            with self.assertRaises(ab.ContractError):
                self.read()
            self.publish()
            self.summary.chmod(0o666)
            with self.assertRaises(ab.ContractError):
                self.read()
            self.summary.chmod(0o644)
            self.summary.unlink()
            self.summary.symlink_to(self.layout)
            with self.assertRaises(ab.ContractError):
                self.read()
            self.summary.unlink()
            self.publish()
        for changed in (dict(MOUNTS, root="ffff1111"), dict(MOUNTS, home="ffff2222"), dict(MOUNTS, boot="ffff3333")):
            with self.mount_context(changed):
                with self.assertRaises(ab.ContractError):
                    self.read()
        with self.mount_context(boot="different"):
            with self.assertRaises(ab.ContractError):
                self.read()
        with self.mount_context():
            self.layout.write_text(json.dumps(dict(LAYOUT, layout="invalid")))
            with self.assertRaises(ab.ContractError):
                self.read()
            with self.assertRaises(ab.ContractError):
                self.publish()
            self.assertFalse(self.summary.exists())

    def test_root_validation_refuses_nonab_and_mismatched_mount(self):
        with self.mount_context(dict(MOUNTS, root="ffff4444")):
            with self.assertRaises(ab.ContractError):
                self.publish()
        self.assertFalse(self.summary.exists())
        self.layout.unlink()
        with self.mount_context():
            with self.assertRaises((ab.ContractError, OSError)):
                self.publish()
        self.assertFalse(self.summary.exists())

    def test_summary_rejects_corrupt_payload_and_world_writable_directory(self):
        with self.mount_context():
            self.publish()
            status = json.loads(self.summary.read_text())
            status["active_slot"] = "X"
            self.summary.write_text(json.dumps(status))
            with self.assertRaises(ab.ContractError):
                self.read()
            self.publish()
            self.public.chmod(0o777)
            with self.assertRaises(ab.ContractError):
                self.read()

    def test_private_layout_permission_and_symlink_changes_refuse_projection(self):
        with self.mount_context():
            self.publish()
            self.layout.chmod(0o644)
            with self.assertRaises(ab.ContractError):
                self.read()
            self.layout.chmod(0o600)
            self.publish()
            original = self.layout.with_suffix(".old")
            self.layout.rename(original)
            self.layout.symlink_to(original)
            with self.assertRaises(ab.ContractError):
                self.read()
            self.layout.unlink()
            with self.assertRaises(ab.ContractError):
                self.read()

    def test_cli_public_status_does_not_accept_a_caller_selected_layout_or_allow_publish(self):
        request = [sys.executable, "-B", str(AB_PATH), "--layout", str(self.layout)]
        for subcommand in ("public-status", "publish-status"):
            result = subprocess.run(request + [subcommand], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            self.assertEqual(2, result.returncode)
            self.assertIn("fixed", result.stderr)
        if os.geteuid() != 0:
            result = subprocess.run([sys.executable, "-B", str(AB_PATH), "publish-status"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            self.assertEqual(2, result.returncode)
            self.assertIn("fixed root", result.stderr)

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "requires Bash and jq")
    def test_real_generated_presentation_shell_distinguishes_ab_and_nonab(self):
        module = (ROOT / "modules/06_ota_update.sh").read_text()
        fragment = module.split("home_preservation_status_json() {", 1)[1].split(
            "\nfetch_authoritative_major_manifest()", 1)[0]
        fragment = "home_preservation_status_json() {" + fragment
        for expected, ready, fallback, result in (
            ("true", "true", "false", "ab_slot"),
            ("true", "false", "true", "ab_unverified"),
            ("false", "false", "true", "separate_home"),
            ("false", "false", "false", "backup_required"),
        ):
            script = f"""
ota_ab_presentation_status_json() {{ {ready} && printf '%s\\n' '{{"ready":true,"strategy":"ab_slot"}}'; }}
ota_ab_layout_expected() {{ {expected}; }}
home_is_independent_device() {{ {fallback}; }}
ota_backup_destination() {{ return 1; }}
findmnt() {{ echo /dev/fake; }}
""" + fragment + "\nhome_preservation_status_json major\n"
            actual = json.loads(subprocess.check_output(["bash", "-c", script], universal_newlines=True))
            self.assertEqual(result, actual["strategy"])
            self.assertEqual(result in ("ab_slot", "separate_home"), actual["ready"])
        # Existing dual-boot override stays explicit and remains outside the
        # presentation witness, after home_preservation_status_json.
        self.assertIn('strategy: "disabled_dual_boot"', module)
        self.assertIn('&& dual_boot_major_ota_blocked; then', module)
        # Root staging never reads the public witness and refuses fallback if
        # a managed layout exists but is invalid.
        root_apply = module.split("major_install_with_home_backup() {", 1)[1].split(
            "\n    local manifest sfile version", 1)[0]
        self.assertIn("if ota_ab_status_json", root_apply)
        self.assertNotIn("public-status", root_apply)
        self.assertIn("if ota_ab_layout_expected; then", root_apply)
        self.assertIn("return 1", root_apply)
        self.assertIn("systemctl enable ming-ota-ab-public-status.service", module)
        self.assertIn("ExecStart=/usr/local/sbin/ming-ota-ab publish-status", module)

    def test_settings_uses_check_not_backup_prompt_for_unverified_ab(self):
        path = ROOT / "assets/ming-settings.py"
        method = next(n for n in ast.walk(ast.parse(path.read_text()))
                      if isinstance(n, ast.FunctionDef) and n.name == "apply_update_status")
        ns = {"re": re}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), ns)
        view = Mock()
        status = {"action": "apply", "available": True, "ready": True, "update_type": "major",
                  "manifest_path": "/fixture/update.json", "manifest_sha256": "a" * 64}
        for strategy, button in (("ab_unverified", "重新检查"), ("backup_required", "连接备份盘后重新检查")):
            ns["apply_update_status"](view, dict(status, home_preservation={"ready": False, "strategy": strategy, "message": strategy}))
            self.assertEqual("check", view.update_action_state)
            self.assertEqual("", view.update_manifest_sha256)
            view.update_action_button.set_label.assert_called_with(button)
        ns["apply_update_status"](view, dict(status, home_preservation={"ready": True, "strategy": "ab_slot"}))
        self.assertEqual("apply", view.update_action_state)
        view.update_action_button.set_label.assert_called_with("立即更新")

if __name__ == "__main__":
    unittest.main()
