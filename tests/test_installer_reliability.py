import importlib.util
import json
import os
import pathlib
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass


ROOT = pathlib.Path(__file__).resolve().parents[1]
VERIFY_PATH = ROOT / "assets" / "ming-installer-verify.py"
BASE_MODULE = ROOT / "modules" / "01_base.sh"
DESKTOP_MODULE = ROOT / "modules" / "03_desktop.sh"
BUILD = ROOT / "build_onion_os.sh"


def load_verifier():
    if not VERIFY_PATH.is_file():
        raise AssertionError(
            "Ming installer must ship assets/ming-installer-verify.py for "
            "target receipt verification"
        )
    spec = importlib.util.spec_from_file_location("ming_installer_verify", VERIFY_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def write(root, relative, content="", executable=False):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if executable:
        path.chmod(path.stat().st_mode | 0o111)
    return path


def create_installed_root(root, uuid="790ec0ef-1111-2222-3333-444444444444"):
    write(root, "etc/fstab", f"UUID={uuid} / ext4 defaults 0 1\n")
    write(
        root,
        "etc/passwd",
        "root:x:0:0:root:/root:/bin/bash\n"
        "user:x:1000:1000:Ming OS User:/home/user:/bin/bash\n",
    )
    write(
        root,
        "etc/group",
        "root:x:0:\nuser:x:1000:\nsudo:x:27:user\n",
    )
    write(
        root,
        "etc/sudoers",
        "root ALL=(ALL:ALL) ALL\n%sudo ALL=(ALL:ALL) ALL\n",
    )
    write(root, "etc/systemd/system/default.target", "/lib/systemd/system/graphical.target\n")
    write(root, "etc/systemd/system/display-manager.service", "/lib/systemd/system/lightdm.service\n")
    write(
        root,
        "etc/lightdm/lightdm.conf.d/60-ming-autologin.conf",
        "[Seat:*]\nautologin-session=xfce\n",
    )
    for relative in (
        "usr/sbin/lightdm",
        "usr/bin/sudo",
        "usr/bin/pkexec",
        "usr/bin/startxfce4",
        "usr/bin/xfce4-session",
        "usr/bin/xfwm4",
        "usr/local/bin/ming-phone-desktop",
        "usr/local/bin/ming-session-healthcheck",
    ):
        write(root, relative, "#!/bin/sh\nexit 0\n", executable=True)
    write(root, "usr/share/xsessions/xfce.desktop", "[Desktop Entry]\nName=Xfce\n")
    write(
        root,
        "home/user/.config/autostart/ming-session-healthcheck.desktop",
        "[Desktop Entry]\nExec=/usr/local/bin/ming-session-healthcheck --session\n",
    )
    write(
        root,
        "etc/grub.d/09_ming_os",
        "#!/bin/sh\nmenuentry 'Ming OS' {\n"
        f"    linux /vmlinuz root=UUID={uuid} ro\n"
        "}\n",
        executable=True,
    )
    write(
        root,
        "boot/grub/grub.cfg",
        f"linux /vmlinuz root=UUID={uuid} ro\n",
    )


def target_mount_info(target, uuid="790ec0ef-1111-2222-3333-444444444444"):
    canonical = str(target.resolve())
    return {
        "target": canonical,
        "canonical_target": canonical,
        "source": "/dev/mock-ming-root",
        "canonical_source": "/dev/mock-ming-root",
        "fstype": "ext4",
        "uuid": uuid,
        "is_block": True,
    }


def receipt_stat(mode=0o600, uid=0):
    return lambda _value: types.SimpleNamespace(st_mode=stat.S_IFREG | mode, st_uid=uid)


def write_receipt(receipt, target, *, nonce=None, attempt_nonce=None, create_attempt=True):
    nonce = nonce or "receipt-attempt-" + ("a" * 40)
    attempt_nonce = attempt_nonce or nonce
    mount = target_mount_info(target)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    if create_attempt:
        receipt.with_name("target-receipt-attempt.json").write_text(
            json.dumps(
                {
                    "schema": "ming-installer-target-receipt-attempt/v1",
                    "version": 1,
                    "nonce": nonce,
                }
            ),
            encoding="utf-8",
        )
    receipt.write_text(
        json.dumps(
            {
                "schema": "ming-installer-target-receipt/v1",
                "version": 1,
                "attempt_nonce": attempt_nonce,
                **{key: mount[key] for key in (
                    "target", "canonical_target", "source", "canonical_source", "fstype", "uuid"
                )},
            }
        ),
        encoding="utf-8",
    )
    return mount


def write_blank_ab_install_contract(root, uuid, slot_b_uuid):
    boot_uuid = "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"
    home_uuid = "cccccccc-4444-5555-6666-dddddddddddd"
    write(
        root,
        "etc/ming-update/install-mode.json",
        json.dumps({
            "schema": "ming-install-mode/v1",
            "version": 1,
            "mode": "blank_ab",
            "major_ota": "ab_slot",
            "message": "空白盘自动安装会创建完整 A/B 系统槽，支持 major OTA 和自动回滚。",
        }),
    )
    write(
        root,
        "etc/fstab",
        f"UUID={uuid} / ext4 defaults 0 1\n"
        f"UUID={boot_uuid} /boot ext4 defaults 0 2\n"
        f"UUID={home_uuid} /home ext4 defaults 0 2\n"
        "UUID=A1B2-C3D4 /boot/efi vfat umask=0077 0 1\n",
    )
    write(
        root,
        "etc/ming-update/slots.json",
        json.dumps({
            "schema": 1,
            "layout": "ming-ab-v1",
            "slots": {
                "A": {"uuid": uuid},
                "B": {"uuid": slot_b_uuid},
            },
            "boot": {"uuid": boot_uuid},
            "home": {"uuid": home_uuid},
        }),
    )
    write(root, "boot/efi/EFI/BOOT/BOOTX64.EFI", "efi")
    for slot in ("A", "B"):
        write(root, f"boot/ming-slots/{slot}/vmlinuz", "kernel")
        write(root, f"boot/ming-slots/{slot}/initrd.img", "initrd")
    write(
        root,
        "etc/grub.d/09_ming_os",
        "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
        f" linux /ming-slots/A/vmlinuz root=UUID={uuid} ro\n"
        "}\nmenuentry 'Ming OS slot B' {\n"
        f" linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
        "}\n",
        executable=True,
    )


def write_final_blank_ab_grub(root, uuid, slot_b_uuid, extra=""):
    write(
        root,
        "boot/grub/grub.cfg",
        "menuentry 'Ming OS' {\n"
        f" linux /ming-slots/A/vmlinuz root=UUID={uuid} ro quiet\n"
        " initrd /ming-slots/A/initrd.img\n"
        "}\n"
        "submenu 'Ming OS 高级启动' {\n"
        " menuentry 'Ming OS slot A' {\n"
        f"  linux /ming-slots/A/vmlinuz root=UUID={uuid} ro\n"
        "  initrd /ming-slots/A/initrd.img\n"
        " }\n"
        " menuentry 'Ming OS slot B' {\n"
        f"  linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
        "  initrd /ming-slots/B/initrd.img\n"
        " }\n"
        "}\n"
        f"{extra}",
    )


def write_legacy_mbr_ab_install_contract(root, uuid, slot_b_uuid):
    boot_uuid = "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"
    home_uuid = "cccccccc-4444-5555-6666-dddddddddddd"
    write(
        root,
        "etc/ming-update/install-mode.json",
        json.dumps({
            "schema": "ming-install-mode/v1",
            "version": 1,
            "mode": "legacy_mbr",
            "major_ota": "ab_slot",
            "message": "传统 BIOS / MBR A/B 安装，支持大版本 OTA 和自动回滚。",
        }),
    )
    write(
        root,
        "etc/fstab",
        f"UUID={uuid} / ext4 defaults 0 1\n"
        f"UUID={boot_uuid} /boot ext4 defaults 0 2\n"
        f"UUID={home_uuid} /home ext4 defaults 0 2\n",
    )
    write(
        root,
        "etc/ming-update/slots.json",
        json.dumps({
            "schema": 1,
            "layout": "ming-ab-v1",
            "slots": {"A": {"uuid": uuid}, "B": {"uuid": slot_b_uuid}},
            "boot": {"uuid": boot_uuid},
            "home": {"uuid": home_uuid},
        }),
    )
    for slot in ("A", "B"):
        write(root, f"boot/ming-slots/{slot}/vmlinuz", "kernel")
        write(root, f"boot/ming-slots/{slot}/initrd.img", "initrd")
    write(
        root,
        "etc/grub.d/09_ming_os",
        "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
        f" linux /ming-slots/A/vmlinuz root=UUID={uuid} ro\n"
        "}\nmenuentry 'Ming OS slot B' {\n"
        f" linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
        "}\n",
        executable=True,
    )


def legacy_mbr_storage_info(
    *, partition_table="dos", partition_type="0x83", root_partition_number=2,
    has_esp=False, has_bios_boot=False,
):
    return {
        "available": True,
        "disk": "/dev/mock-disk",
        "partition_table": partition_table,
        "root_partition_number": root_partition_number,
        "root_partition_type": partition_type,
        "partitions": [
            {"number": number, "parttype": partition_type}
            for number in range(1, 5)
        ],
        "esp_present": has_esp,
        "bios_boot_present": has_bios_boot,
    }


def shell_executable():
    git_bash = pathlib.Path("C:/Program Files/Git/bin/bash.exe")
    return str(git_bash) if git_bash.is_file() else shutil.which("bash")


class InstallerReceiptContracts(unittest.TestCase):
    def test_legacy_mbr_installed_gate_accepts_ms_dos_ab_layout(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_legacy_mbr_ab_install_contract(target, uuid, slot_b_uuid)

            result = verifier.verify_installed(
                target,
                expected_root_uuid=uuid,
                root_source="/dev/mock-root-a",
                storage_info_provider=lambda _source: legacy_mbr_storage_info(),
            )

        self.assertTrue(result["ok"], result)
        self.assertEqual("legacy_mbr", result["install_mode"])
        self.assertEqual("ab_slot", result["major_ota"])

    def test_legacy_mbr_installed_gate_rejects_gpt_storage(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_legacy_mbr_ab_install_contract(
                target, uuid, "2eab8945-5555-6666-7777-888888888888"
            )

            result = verifier.verify_installed(
                target,
                expected_root_uuid=uuid,
                root_source="/dev/mock-root-a",
                storage_info_provider=lambda _source: legacy_mbr_storage_info(partition_table="gpt"),
            )

        self.assertFalse(result["ok"], result)
        self.assertTrue(any("msdos partition table" in error for error in result["errors"]))

    def test_legacy_mbr_installed_gate_rejects_non_linux_partition_type(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_legacy_mbr_ab_install_contract(
                target, uuid, "2eab8945-5555-6666-7777-888888888888"
            )

            result = verifier.verify_installed(
                target,
                expected_root_uuid=uuid,
                root_source="/dev/mock-root-a",
                storage_info_provider=lambda _source: legacy_mbr_storage_info(partition_type="0x07"),
            )

        self.assertFalse(result["ok"], result)
        self.assertTrue(any("0x83" in error for error in result["errors"]))

    def test_legacy_mbr_installed_gate_rejects_efi_or_bios_boot_partitions(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_legacy_mbr_ab_install_contract(
                target, uuid, "2eab8945-5555-6666-7777-888888888888"
            )

            result = verifier.verify_installed(
                target,
                expected_root_uuid=uuid,
                root_source="/dev/mock-root-a",
                storage_info_provider=lambda _source: legacy_mbr_storage_info(
                    has_esp=True, has_bios_boot=True
                ),
            )

        self.assertFalse(result["ok"], result)
        self.assertTrue(any("EFI System Partition" in error for error in result["errors"]))
        self.assertTrue(any("BIOS Boot Partition" in error for error in result["errors"]))

    def test_legacy_mbr_installed_gate_rejects_missing_slot_payload(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_legacy_mbr_ab_install_contract(
                target, uuid, "2eab8945-5555-6666-7777-888888888888"
            )
            (target / "boot/ming-slots/B/initrd.img").unlink()

            result = verifier.verify_installed(
                target,
                expected_root_uuid=uuid,
                root_source="/dev/mock-root-a",
                storage_info_provider=lambda _source: legacy_mbr_storage_info(),
            )

        self.assertFalse(result["ok"], result)
        self.assertTrue(any("slot B initrd.img" in error for error in result["errors"]))

    def test_installed_gate_requires_a_real_window_manager_binary(self):
        """Reverse verification: hiding usr/bin/xfwm4 must make the gate fail."""
        verifier = load_verifier()
        self.assertIn("usr/bin/xfwm4", verifier.REQUIRED_DESKTOP_EXECUTABLES)
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            accepted = verifier.verify_installed(target, expected_root_uuid=uuid)
            (target / "usr/bin/xfwm4").unlink()
            rejected = verifier.verify_installed(target, expected_root_uuid=uuid)
        self.assertFalse(
            any("usr/bin/xfwm4" in item for item in accepted["errors"]), accepted["errors"]
        )
        self.assertTrue(
            any(
                "Installed desktop executable is missing: usr/bin/xfwm4" in item
                for item in rejected["errors"]
            ),
            rejected["errors"],
        )

    def test_installed_gate_measures_the_dpkg_package_state(self):
        """A readable database without xfwm4 is refused; missing database is tolerated."""
        verifier = load_verifier()
        self.assertIn("xfwm4", verifier.REQUIRED_INSTALLED_PACKAGES)
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write(target, "var/lib/dpkg/status", "Package: bash\nStatus: install ok installed\n")
            missing = verifier.verify_installed(target, expected_root_uuid=uuid)
            write(target, "var/lib/dpkg/status", "Package: xfwm4\nStatus: install ok installed\n")
            present = verifier.verify_installed(target, expected_root_uuid=uuid)
            (target / "var/lib/dpkg/status").unlink()
            unreadable = verifier.verify_installed(target, expected_root_uuid=uuid)
        self.assertTrue(
            any("does not have package installed: xfwm4" in item for item in missing["errors"]),
            missing["errors"],
        )
        self.assertFalse(
            any("does not have package installed" in item for item in present["errors"]),
            present["errors"],
        )
        self.assertFalse(
            any("does not have package installed" in item for item in unreadable["errors"]),
            unreadable["errors"],
        )

    def test_legacy_mbr_final_boot_gate_accepts_bios_ab_grub(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_legacy_mbr_ab_install_contract(target, uuid, slot_b_uuid)
            write_final_blank_ab_grub(target, uuid, slot_b_uuid)

            result = verifier.verify_installed(
                target,
                expected_root_uuid=uuid,
                final_boot=True,
                root_source="/dev/mock-root-a",
                storage_info_provider=lambda _source: legacy_mbr_storage_info(),
            )

        self.assertTrue(result["ok"], result)

    def test_installed_admin_gate_reads_only_boundary_checked_files(self):
        verifier = load_verifier()
        for relative in (
            "etc/passwd",
            "etc/group",
            "etc/sudoers",
            "usr/bin/sudo",
            "usr/bin/pkexec",
        ):
            self.assertIn(relative, verifier.TARGET_BOUNDARY_FILES)

    def test_installed_gate_rejects_primary_user_outside_sudo_group(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target)
            write(
                target,
                "etc/group",
                "root:x:0:\nuser:x:1000:\nsudo:x:27:\n",
            )

            result = verifier.verify_installed(target)

        self.assertFalse(result["ok"], result)
        self.assertTrue(
            any("primary user must belong to sudo" in item for item in result["errors"]),
            result,
        )

    def test_receipt_bound_installed_gate_rejects_missing_ab_layout(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            create_installed_root(target)
            receipt = root / "run/ming-installer/target-receipt.json"
            expected = write_receipt(receipt, target)

            result = verifier.verify_installed_from_receipt(
                receipt,
                mount_info_provider=lambda _path: expected,
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("ming-ab-v1 layout" in item for item in result["errors"]))

    def test_begin_target_receipt_attempt_replaces_stale_receipt_with_private_nonce(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            receipt = pathlib.Path(directory) / "run/ming-installer/target-receipt.json"
            receipt.parent.mkdir(parents=True)
            receipt.write_text("{}", encoding="utf-8")
            original_ensure = verifier._ensure_receipt_directory
            verifier._ensure_receipt_directory = lambda _path: None
            try:
                attempt = verifier.begin_target_receipt_attempt(
                    receipt_path=receipt,
                    nonce_factory=lambda _size: "fresh-attempt-" + ("b" * 40),
                    lstat_func=receipt_stat(),
                )
            finally:
                verifier._ensure_receipt_directory = original_ensure

            attempt_path = receipt.with_name("target-receipt-attempt.json")
            self.assertFalse(receipt.exists())
            self.assertEqual(attempt, json.loads(attempt_path.read_text(encoding="utf-8")))
            if os.name != "nt":
                self.assertEqual(0o600, stat.S_IMODE(attempt_path.stat().st_mode))

    def test_capture_and_read_bind_exact_globalstorage_target(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            target.mkdir()
            receipt = root / "run/ming-installer/target-receipt.json"
            attempt = receipt.with_name("target-receipt-attempt.json")
            attempt.parent.mkdir(parents=True)
            nonce = "capture-attempt-" + ("c" * 40)
            attempt.write_text(
                json.dumps(
                    {
                        "schema": "ming-installer-target-receipt-attempt/v1",
                        "version": 1,
                        "nonce": nonce,
                    }
                ),
                encoding="utf-8",
            )
            expected = target_mount_info(target)
            original_ensure = verifier._ensure_receipt_directory
            verifier._ensure_receipt_directory = lambda _path: None
            try:
                captured = verifier.capture_target_receipt(
                    target,
                    receipt_path=receipt,
                    mount_info_provider=lambda path: expected,
                    lstat_func=receipt_stat(),
                    fstat_func=receipt_stat(),
                )
            finally:
                verifier._ensure_receipt_directory = original_ensure

            readback = verifier.read_target_receipt(
                receipt,
                mount_info_provider=lambda path: expected,
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )

        self.assertEqual(nonce, captured["attempt_nonce"])
        self.assertEqual(str(target.resolve()), readback["target"])
        self.assertEqual(expected["uuid"], readback["uuid"])

    def test_reader_rejects_unsafe_stale_or_changed_receipts(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            target.mkdir()
            receipt = root / "run/ming-installer/target-receipt.json"
            expected = write_receipt(receipt, target)
            cases = (
                ("group-readable", receipt_stat(mode=0o640), None, expected),
                ("non-root-owner", receipt_stat(uid=1000), None, expected),
                ("path-traversal", receipt_stat(), {"target": str(target / "../escaped")}, expected),
                ("source-mismatch", receipt_stat(), None, {**expected, "source": "/dev/other"}),
                ("uuid-mismatch", receipt_stat(), None, {**expected, "uuid": "different-uuid"}),
            )
            for name, lstat_func, override, current in cases:
                with self.subTest(name=name):
                    write_receipt(receipt, target)
                    if override:
                        payload = json.loads(receipt.read_text(encoding="utf-8"))
                        payload.update(override)
                        receipt.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(verifier.TargetReceiptError):
                        verifier.read_target_receipt(
                            receipt,
                            mount_info_provider=lambda _path, value=current: value,
                            lstat_func=lstat_func,
                            fstat_func=receipt_stat(),
                        )

            write_receipt(
                receipt,
                target,
                nonce="current-attempt-" + ("d" * 40),
                attempt_nonce="stale-attempt-" + ("e" * 40),
            )
            with self.assertRaisesRegex(verifier.TargetReceiptError, "previous mount attempt"):
                verifier.read_target_receipt(
                    receipt,
                    mount_info_provider=lambda _path: expected,
                    lstat_func=receipt_stat(),
                    fstat_func=receipt_stat(),
                )

            write_receipt(receipt, target, create_attempt=False)
            _unlink_if_exists(receipt.with_name("target-receipt-attempt.json"))
            with self.assertRaisesRegex(verifier.TargetReceiptError, "target receipt attempt"):
                verifier.read_target_receipt(
                    receipt,
                    mount_info_provider=lambda _path: expected,
                    lstat_func=receipt_stat(),
                    fstat_func=receipt_stat(),
                )

    def test_receipt_directory_os_errors_are_normalized_to_target_receipt_error(self):
        verifier = load_verifier()
        receipt = pathlib.Path("/run/ming-installer/target-receipt.json")
        private_dir = types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)
        broad_dir = types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)

        with self.subTest(operation="mkdir"), mock.patch.object(
            verifier.Path, "mkdir", side_effect=OSError("mkdir failed")
        ):
            with self.assertRaisesRegex(verifier.TargetReceiptError, "receipt directory"):
                verifier._ensure_receipt_directory(receipt)

        with self.subTest(operation="first-lstat"), mock.patch.object(
            verifier.Path, "mkdir"
        ), mock.patch.object(verifier.os, "lstat", side_effect=OSError("lstat failed")):
            with self.assertRaisesRegex(verifier.TargetReceiptError, "receipt directory"):
                verifier._ensure_receipt_directory(receipt)

        with self.subTest(operation="chmod"), mock.patch.object(
            verifier.Path, "mkdir"
        ), mock.patch.object(verifier.os, "lstat", return_value=broad_dir), mock.patch.object(
            verifier.os, "chmod", side_effect=OSError("chmod failed")
        ):
            with self.assertRaisesRegex(verifier.TargetReceiptError, "receipt directory"):
                verifier._ensure_receipt_directory(receipt)

        with self.subTest(operation="second-lstat"), mock.patch.object(
            verifier.Path, "mkdir"
        ), mock.patch.object(
            verifier.os, "lstat", side_effect=(broad_dir, OSError("second lstat failed"))
        ), mock.patch.object(verifier.os, "chmod"):
            with self.assertRaisesRegex(verifier.TargetReceiptError, "receipt directory"):
                verifier._ensure_receipt_directory(receipt)

        self.assertEqual(0o700, stat.S_IMODE(private_dir.st_mode))

    def test_receipt_bound_installed_gate_rejects_fstab_and_grub_uuid_drift(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            create_installed_root(target)
            receipt = root / "run/ming-installer/target-receipt.json"
            expected = write_receipt(receipt, target)

            write(target, "etc/fstab", "UUID=stale-root / ext4 defaults 0 1\n")
            result = verifier.verify_installed_from_receipt(
                receipt,
                mount_info_provider=lambda _path: expected,
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )
            self.assertFalse(result["ok"])
            self.assertTrue(any("authoritative root UUID" in item for item in result["errors"]))

            write(target, "etc/fstab", f"UUID={expected['uuid']} / ext4 defaults 0 1\n")
            write(
                target,
                "etc/grub.d/09_ming_os",
                "linux /vmlinuz root=UUID=__MING_ROOT_UUID__ ro\n",
                executable=True,
            )
            result = verifier.verify_installed_from_receipt(
                receipt,
                mount_info_provider=lambda _path: expected,
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )
            self.assertFalse(result["ok"])
        self.assertTrue(any("GRUB template" in item for item in result["errors"]))

    def test_receipt_bound_installed_gate_accepts_ota_slot_kernel_stanza(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            create_installed_root(target)
            receipt = root / "run/ming-installer/target-receipt.json"
            expected = write_receipt(receipt, target)
            slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
            boot_uuid = "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"
            home_uuid = "cccccccc-4444-5555-6666-dddddddddddd"
            write(
                target,
                "etc/ming-update/install-mode.json",
                json.dumps({
                    "schema": "ming-install-mode/v1",
                    "version": 1,
                    "mode": "blank_ab",
                    "major_ota": "ab_slot",
                    "message": "空白盘自动安装会创建完整 A/B 系统槽，支持 major OTA 和自动回滚。",
                }),
            )
            write(
                target,
                "etc/fstab",
                f"UUID={expected['uuid']} / ext4 defaults 0 1\n"
                f"UUID={boot_uuid} /boot ext4 defaults 0 2\n"
                f"UUID={home_uuid} /home ext4 defaults 0 2\n"
                "UUID=A1B2-C3D4 /boot/efi vfat umask=0077 0 1\n",
            )
            write(target, "boot/efi/EFI/BOOT/BOOTX64.EFI", "efi")
            for slot in ("A", "B"):
                write(target, f"boot/ming-slots/{slot}/vmlinuz", "kernel")
                write(target, f"boot/ming-slots/{slot}/initrd.img", "initrd")
            write(
                target,
                "etc/ming-update/slots.json",
                json.dumps(
                    {
                        "schema": 1,
                        "layout": "ming-ab-v1",
                        "slots": {
                            "A": {"uuid": expected["uuid"]},
                            "B": {"uuid": slot_b_uuid},
                        },
                        "boot": {"uuid": boot_uuid},
                        "home": {"uuid": home_uuid},
                    }
                ),
            )
            write(
                target,
                "etc/grub.d/09_ming_os",
                "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
                f"    linux /ming-slots/A/vmlinuz root=UUID={expected['uuid']} ro\n"
                "}\nmenuentry 'Ming OS slot B' {\n"
                f"    linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
                "}\n",
                executable=True,
            )

            result = verifier.verify_installed_from_receipt(
                receipt,
                mount_info_provider=lambda _path: expected,
                storage_info_provider=lambda _source: {
                    "partition_table": "gpt",
                    "bios_boot_present": True,
                },
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )

        self.assertTrue(result["ok"], result["errors"])

    def test_receipt_bound_installed_gate_rejects_missing_install_mode_receipt(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            create_installed_root(target)
            receipt = root / "run/ming-installer/target-receipt.json"
            expected = write_receipt(receipt, target)
            slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
            write(
                target,
                "etc/fstab",
                f"UUID={expected['uuid']} / ext4 defaults 0 1\n"
                "UUID=boot /boot ext4 defaults 0 2\n"
                "UUID=home /home ext4 defaults 0 2\n"
                "UUID=esp /boot/efi vfat umask=0077 0 1\n",
            )
            write(
                target,
                "etc/ming-update/slots.json",
                json.dumps({
                    "schema": 1,
                    "layout": "ming-ab-v1",
                    "slots": {
                        "A": {"uuid": expected["uuid"]},
                        "B": {"uuid": slot_b_uuid},
                    },
                }),
            )
            write(target, "boot/efi/EFI/BOOT/BOOTX64.EFI", "efi")
            for slot in ("A", "B"):
                write(target, f"boot/ming-slots/{slot}/vmlinuz", "kernel")
                write(target, f"boot/ming-slots/{slot}/initrd.img", "initrd")
            write(
                target,
                "etc/grub.d/09_ming_os",
                "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
                f" linux /ming-slots/A/vmlinuz root=UUID={expected['uuid']} ro\n"
                "}\nmenuentry 'Ming OS slot B' {\n"
                f" linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
                "}\n",
                executable=True,
            )

            result = verifier.verify_installed_from_receipt(
                receipt,
                mount_info_provider=lambda _path: expected,
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )

        self.assertFalse(result["ok"], result)
        self.assertTrue(
            any("install mode" in item.lower() for item in result["errors"]),
            result["errors"],
        )

    def test_explicit_blank_ab_gate_requires_esp_mounts_and_slot_payloads(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        boot_uuid = "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"
        home_uuid = "cccccccc-4444-5555-6666-dddddddddddd"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write(
                target,
                "etc/ming-update/install-mode.json",
                json.dumps({
                    "schema": "ming-install-mode/v1",
                    "version": 1,
                    "mode": "blank_ab",
                    "major_ota": "ab_slot",
                    "message": "空白盘自动安装会创建完整 A/B 系统槽，支持 major OTA 和自动回滚。",
                }),
            )
            write(
                target,
                "etc/fstab",
                f"UUID={uuid} / ext4 defaults 0 1\n"
                f"UUID={boot_uuid} /boot ext4 defaults 0 2\n"
                f"UUID={home_uuid} /home ext4 defaults 0 2\n"
                "UUID=A1B2-C3D4 /boot/efi vfat umask=0077 0 1\n",
            )
            write(
                target,
                "etc/ming-update/slots.json",
                json.dumps({
                    "schema": 1,
                    "layout": "ming-ab-v1",
                    "slots": {
                        "A": {"uuid": uuid},
                        "B": {"uuid": slot_b_uuid},
                    },
                    "boot": {"uuid": boot_uuid},
                    "home": {"uuid": home_uuid},
                }),
            )
            write(target, "boot/efi/EFI/BOOT/BOOTX64.EFI", "efi")
            for slot, slot_uuid in (("A", uuid), ("B", slot_b_uuid)):
                write(target, f"boot/ming-slots/{slot}/vmlinuz", "kernel")
                write(target, f"boot/ming-slots/{slot}/initrd.img", "initrd")
            write(
                target,
                "etc/grub.d/09_ming_os",
                "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
                f" linux /ming-slots/A/vmlinuz root=UUID={uuid} ro\n"
                "}\nmenuentry 'Ming OS slot B' {\n"
                f" linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
                "}\n",
                executable=True,
            )

            accepted = verifier.verify_installed(target, expected_root_uuid=uuid)
            self.assertTrue(accepted["ok"], accepted)

            (target / "boot/ming-slots/B/initrd.img").unlink()
            rejected = verifier.verify_installed(target, expected_root_uuid=uuid)
            self.assertFalse(rejected["ok"], rejected)
            self.assertTrue(
                any("slot B initrd.img payload" in item for item in rejected["errors"]),
                rejected["errors"],
            )

    def test_receipt_blank_ab_bios_gpt_requires_bios_boot_partition(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "target"
            create_installed_root(target, uuid)
            write_blank_ab_install_contract(target, uuid, slot_b_uuid)
            receipt = root / "run/ming-installer/target-receipt.json"
            write_receipt(receipt, target)

            accepted = verifier.verify_installed_from_receipt(
                receipt,
                attempt_path=receipt.with_name("target-receipt-attempt.json"),
                mount_info_provider=lambda _target: target_mount_info(target, uuid),
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
                firmware_efi=False,
                storage_info_provider=lambda _source: {
                    "partition_table": "gpt",
                    "bios_boot_present": True,
                },
            )
            rejected = verifier.verify_installed_from_receipt(
                receipt,
                attempt_path=receipt.with_name("target-receipt-attempt.json"),
                mount_info_provider=lambda _target: target_mount_info(target, uuid),
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
                firmware_efi=False,
                storage_info_provider=lambda _source: {
                    "partition_table": "gpt",
                    "bios_boot_present": False,
                },
            )

        self.assertTrue(accepted["ok"], accepted)
        self.assertFalse(rejected["ok"], rejected)
        self.assertTrue(any("BIOS Boot" in error for error in rejected["errors"]), rejected)

    def test_receipt_blank_ab_rejects_label_only_bios_boot_partition(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "target"
            create_installed_root(target, uuid)
            write_blank_ab_install_contract(target, uuid, slot_b_uuid)
            receipt = root / "run/ming-installer/target-receipt.json"
            write_receipt(receipt, target)

            result = verifier.verify_installed_from_receipt(
                receipt,
                attempt_path=receipt.with_name("target-receipt-attempt.json"),
                mount_info_provider=lambda _target: target_mount_info(target, uuid),
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
                firmware_efi=False,
                storage_info_provider=lambda _source: {
                    "partition_table": "gpt",
                    "bios_boot_present": True,
                    "bios_boot_parttype": "0fc63daf-8483-4772-8e79-3d69d8477de4",
                    "bios_boot_label": "MING-BIOSBOOT",
                },
            )

        self.assertFalse(result["ok"], result)
        self.assertTrue(any("BIOS Boot" in error for error in result["errors"]), result)

    def test_blank_ab_gate_rejects_boot_and_home_fstab_uuid_drift(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_blank_ab_install_contract(target, uuid, slot_b_uuid)
            accepted = verifier.verify_installed(target, expected_root_uuid=uuid)
            (target / "etc/fstab").write_text(
                f"UUID={uuid} / ext4 defaults 0 1\n"
                "UUID=wrong-boot /boot ext4 defaults 0 2\n"
                "UUID=wrong-home /home ext4 defaults 0 2\n"
                "UUID=A1B2-C3D4 /boot/efi vfat umask=0077 0 1\n",
                encoding="utf-8",
            )
            rejected = verifier.verify_installed(target, expected_root_uuid=uuid)

        self.assertTrue(accepted["ok"], accepted)
        self.assertFalse(rejected["ok"], rejected)
        self.assertTrue(any("/boot source UUID" in error for error in rejected["errors"]), rejected)
        self.assertTrue(any("/home source UUID" in error for error in rejected["errors"]), rejected)

    def test_blank_ab_gate_rejects_duplicate_boot_home_or_esp_fstab_entries(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_blank_ab_install_contract(target, uuid, slot_b_uuid)
            original = (target / "etc/fstab").read_text(encoding="utf-8")
            (target / "etc/fstab").write_text(
                original
                + "UUID=aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb /boot ext4 defaults 0 2\n"
                + "UUID=cccccccc-4444-5555-6666-dddddddddddd /home ext4 defaults 0 2\n"
                + "UUID=A1B2-C3D4 /boot/efi vfat umask=0077 0 1\n",
                encoding="utf-8",
            )
            result = verifier.verify_installed(target, expected_root_uuid=uuid)

        self.assertFalse(result["ok"], result)
        self.assertTrue(any("duplicate" in error.lower() for error in result["errors"]), result)

    def test_receipt_bound_installed_gate_rejects_ota_slot_b_uuid_drift(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            create_installed_root(target)
            receipt = root / "run/ming-installer/target-receipt.json"
            expected = write_receipt(receipt, target)
            slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
            write(
                target,
                "etc/ming-update/slots.json",
                json.dumps(
                    {
                        "schema": 1,
                        "layout": "ming-ab-v1",
                        "slots": {
                            "A": {"uuid": expected["uuid"]},
                            "B": {"uuid": slot_b_uuid},
                        },
                    }
                ),
            )
            write(
                target,
                "etc/grub.d/09_ming_os",
                "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
                f"    linux /ming-slots/A/vmlinuz root=UUID={expected['uuid']} ro\n"
                "}\nmenuentry 'Ming OS slot B' {\n"
                "    linux /ming-slots/B/vmlinuz root=UUID=stale-slot-b ro\n"
                "}\n",
                executable=True,
            )

            result = verifier.verify_installed_from_receipt(
                receipt,
                mount_info_provider=lambda _path: expected,
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("slot B root UUID" in item for item in result["errors"]))

    def test_receipt_bound_installed_gate_rejects_non_uuid_slot_b_value(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "calamares-root-authoritative"
            create_installed_root(target)
            receipt = root / "run/ming-installer/target-receipt.json"
            expected = write_receipt(receipt, target)
            invalid_slot_b = "not-a-real-filesystem-uuid"
            write(
                target,
                "etc/ming-update/slots.json",
                json.dumps(
                    {
                        "schema": 1,
                        "layout": "ming-ab-v1",
                        "slots": {
                            "A": {"uuid": expected["uuid"]},
                            "B": {"uuid": invalid_slot_b},
                        },
                    }
                ),
            )
            write(
                target,
                "etc/grub.d/09_ming_os",
                "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
                f"    linux /ming-slots/A/vmlinuz root=UUID={expected['uuid']} ro\n"
                "}\nmenuentry 'Ming OS slot B' {\n"
                f"    linux /ming-slots/B/vmlinuz root=UUID={invalid_slot_b} ro\n"
                "}\n",
                executable=True,
            )

            result = verifier.verify_installed_from_receipt(
                receipt,
                mount_info_provider=lambda _path: expected,
                lstat_func=receipt_stat(),
                fstat_func=receipt_stat(),
            )

        self.assertFalse(result["ok"])
        self.assertTrue(any("ming-ab-v1 layout" in item for item in result["errors"]))

    def test_receipt_bound_installed_gate_rejects_invalid_ab_layout_contracts(self):
        verifier = load_verifier()
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        cases = {
            "wrong-layout": (
                {"schema": 1, "layout": "legacy", "slots": {}},
                None,
                "layout",
            ),
            "slot-a-drift": (
                {
                    "schema": 1,
                    "layout": "ming-ab-v1",
                    "slots": {"A": {"uuid": "stale-slot-a"}, "B": {"uuid": slot_b_uuid}},
                },
                None,
                "slot A root UUID",
            ),
            "duplicate-slot-uuid": (
                None,
                "same-as-a",
                "distinct",
            ),
            "unresolved-placeholder": (
                None,
                "placeholder",
                "placeholder",
            ),
            "duplicate-root-argument": (
                None,
                "duplicate-root",
                "exactly one root UUID",
            ),
        }
        for name, (slots_override, template_mode, expected_error) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                target = root / "calamares-root-authoritative"
                create_installed_root(target)
                receipt = root / "run/ming-installer/target-receipt.json"
                expected = write_receipt(receipt, target)
                slots = slots_override or {
                    "schema": 1,
                    "layout": "ming-ab-v1",
                    "slots": {
                        "A": {"uuid": expected["uuid"]},
                        "B": {
                            "uuid": expected["uuid"]
                            if template_mode == "same-as-a"
                            else slot_b_uuid
                        },
                    },
                }
                write(target, "etc/ming-update/slots.json", json.dumps(slots))
                extra = ""
                if template_mode == "duplicate-root":
                    extra = " root=UUID=stale-root"
                template = (
                    "#!/bin/sh\nmenuentry 'Ming OS slot A' {\n"
                    f"    linux /ming-slots/A/vmlinuz root=UUID={expected['uuid']}{extra} ro\n"
                    "}\nmenuentry 'Ming OS slot B' {\n"
                    f"    linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
                    "}\n"
                )
                if template_mode == "placeholder":
                    template = template.replace("ro\n", "__MING_BOOT_UUID__ ro\n", 1)
                write(target, "etc/grub.d/09_ming_os", template, executable=True)

                result = verifier.verify_installed_from_receipt(
                    receipt,
                    mount_info_provider=lambda _path: expected,
                    lstat_func=receipt_stat(),
                    fstat_func=receipt_stat(),
                )

                self.assertFalse(result["ok"])
                self.assertTrue(
                    any(expected_error in item for item in result["errors"]),
                    result["errors"],
                )

    @unittest.skipIf(os.name == "nt", "real symlink/FIFO boundary coverage runs on POSIX")
    def test_installed_gate_rejects_target_boundary_escape_paths(self):
        verifier = load_verifier()
        cases = ["absolute-etc-symlink", "relative-etc-symlink"]
        if hasattr(os, "mkfifo"):
            cases.append("fstab-fifo")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                target = root / "target"
                create_installed_root(target)
                outside = root / "outside"
                outside.mkdir()
                if case == "absolute-etc-symlink":
                    shutil.rmtree(target / "etc")
                    os.symlink(str(outside), target / "etc", target_is_directory=True)
                elif case == "relative-etc-symlink":
                    shutil.rmtree(target / "etc")
                    os.symlink("../outside", target / "etc", target_is_directory=True)
                else:
                    (target / "etc/fstab").unlink()
                    os.mkfifo(target / "etc/fstab")

                result = verifier.verify_installed(target)

                self.assertFalse(result["ok"], result)
                self.assertTrue(
                    any("unsafe target path" in error.lower() for error in result["errors"]),
                    result["errors"],
                )

    @unittest.skipIf(os.name == "nt", "real symlink boundary coverage runs on POSIX")
    def test_identity_fstab_rewrite_rejects_symlink_escape_without_modifying_outside_file(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "target"
            create_installed_root(target)
            outside = root / "outside"
            outside.mkdir()
            sentinel = outside / "fstab"
            sentinel.write_text("DO-NOT-TOUCH\n", encoding="utf-8")
            shutil.rmtree(target / "etc")
            os.symlink(str(outside), target / "etc", target_is_directory=True)

            with self.assertRaises(verifier.TargetReceiptError):
                verifier.ensure_target_root_fstab(
                    target,
                    "790ec0ef-1111-2222-3333-444444444444",
                    "ext4",
                )

            self.assertEqual("DO-NOT-TOUCH\n", sentinel.read_text(encoding="utf-8"))

    def test_preboot_allows_only_missing_generated_grub_config(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target)
            grub = target / "boot/grub/grub.cfg"
            grub.unlink()
            with self.assertRaisesRegex(verifier.TargetReceiptError, "missing.*grub.cfg"):
                verifier.validate_target_boundary(target)
            before = verifier.verify_installed(target)
            self.assertTrue(before["ok"], before)
            after = verifier.verify_installed(target, final_boot=True)
            self.assertFalse(after["ok"], after)
            self.assertTrue(any("missing" in error and "grub.cfg" in error for error in after["errors"]))
            verifier.ensure_target_root_fstab(target, "790ec0ef-1111-2222-3333-444444444444", "ext4")
            self.assertFalse(grub.exists())
            grub.parent.rmdir()
            with self.assertRaisesRegex(verifier.TargetReceiptError, "missing.*boot/grub"):
                verifier.validate_target_boundary(target, allow_unwritten_grub=True)

    @unittest.skipIf(os.name == "nt", "real symlink/FIFO coverage runs on POSIX")
    def test_preboot_does_not_accept_existing_unsafe_grub_path(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            target = root / "target"
            create_installed_root(target)
            grub = target / "boot/grub/grub.cfg"
            grub.unlink()
            # A dangling symlink must be rejected, not mistaken for absence.
            grub.symlink_to(root / "does-not-exist")
            with self.assertRaisesRegex(verifier.TargetReceiptError, "symlink.*grub.cfg"):
                verifier.validate_target_boundary(target, allow_unwritten_grub=True)
            grub.unlink()
            if hasattr(os, "mkfifo"):
                os.mkfifo(grub)
                with self.assertRaisesRegex(verifier.TargetReceiptError, "not a regular file.*grub.cfg"):
                    verifier.validate_target_boundary(target, allow_unwritten_grub=True)

    def test_target_boundary_metadata_rejects_fifo_without_opening_it(self):
        verifier = load_verifier()
        fifo_stat = types.SimpleNamespace(st_mode=stat.S_IFIFO | 0o600)

        with self.assertRaisesRegex(verifier.TargetReceiptError, "unsafe target path"):
            verifier._validate_target_entry_metadata("etc/fstab", fifo_stat, expect_directory=False)

    def test_all_generated_settings_use_receipt_order_and_gate(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        settings_blocks = (
            base.split("cat > /etc/calamares/settings.conf << 'CALAMARESSETTINGS'", 1)[1]
            .split("CALAMARESSETTINGS", 1)[0],
            desktop.split("cat > /etc/calamares/settings.conf <<'SETTINGS'", 1)[1]
            .split("SETTINGS", 1)[0],
            desktop.split("cat > /etc/calamares/settings.conf << 'STATICCALASETTINGS'", 1)[1]
            .split("STATICCALASETTINGS", 1)[0],
        )
        ordered = (
            "partition",
            "shellprocess@ming-installer-target-receipt-reset",
            "mount",
            "ming-installer-target-receipt@ming-installer-target-receipt",
            "unpackfs",
            "shellprocess@ming-identity",
            "shellprocess@ming-installed-desktop-gate",
            "shellprocess@ming-bootloader",
        )
        for settings in settings_blocks:
            positions = [settings.index(value) for value in ordered]
            self.assertEqual(sorted(positions), positions)

    def test_mount_conf_does_not_bind_live_run_before_unpackfs(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        mount_conf = base.split("cat > /etc/calamares/modules/mount.conf << 'MOUNTCONF'", 1)[1].split(
            "MOUNTCONF", 1
        )[0]
        self.assertIn("/proc", mount_conf)
        self.assertIn("/sys", mount_conf)
        self.assertIn("/dev", mount_conf)
        self.assertNotIn("mountPoint: /run", mount_conf)
        self.assertNotIn("device: /run", mount_conf)

    def test_generated_receipt_job_executes_globalstorage_success_and_error_contracts(self):
        desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        job_source = desktop.split(
            "cat > \"${receipt_module}/main.py\" << 'TARGETRECEIPTPY'\n", 1
        )[1].split("\nTARGETRECEIPTPY", 1)[0]
        root_mount_point = "/run/calamares/root-authoritative"
        with tempfile.TemporaryDirectory() as directory:
            module_dir = pathlib.Path(directory)
            capture_log = module_dir / "capture.log"
            verifier_stub = write(
                module_dir,
                "ming-installer-verify",
                "import os\n"
                "import pathlib\n"
                "class TargetReceiptError(RuntimeError):\n"
                "    pass\n"
                "def capture_target_receipt(value):\n"
                "    pathlib.Path(os.environ['CAPTURE_LOG']).write_text(value, encoding='utf-8')\n"
                "    if os.environ.get('STUB_FAIL') == '1':\n"
                "        raise TargetReceiptError('stub target rejected')\n",
            )
            write(
                module_dir,
                "libcalamares.py",
                "import os\n"
                "class Storage:\n"
                "    def value(self, key):\n"
                "        if key != 'rootMountPoint':\n"
                "            raise AssertionError(key)\n"
                "        return os.environ['ROOT_MOUNT_POINT']\n"
                "globalstorage = Storage()\n",
            )
            job_path = write(
                module_dir,
                "main.py",
                job_source.replace(
                    'pathlib.Path("/usr/local/sbin/ming-installer-verify")',
                    f'pathlib.Path({str(verifier_stub)!r})',
                ),
            )
            probe = "\n".join(
                (
                    "import importlib.util, pathlib, sys",
                    "path = pathlib.Path(sys.argv[1])",
                    "sys.path.insert(0, str(path.parent))",
                    "spec = importlib.util.spec_from_file_location('receipt_job_probe', path)",
                    "module = importlib.util.module_from_spec(spec)",
                    "spec.loader.exec_module(module)",
                    "print(repr(module.run()))",
                )
            )
            environment = {
                **os.environ,
                "CAPTURE_LOG": str(capture_log),
                "ROOT_MOUNT_POINT": root_mount_point,
            }
            success = subprocess.run(
                [sys.executable, "-c", probe, str(job_path)],
                env=environment,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
                timeout=15,
            )
            failure = subprocess.run(
                [sys.executable, "-c", probe, str(job_path)],
                env={**environment, "STUB_FAIL": "1"},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
                timeout=15,
            )

            self.assertEqual(0, success.returncode, success.stderr)
            self.assertEqual("None", success.stdout.strip())
            self.assertEqual(0, failure.returncode, failure.stderr)
            self.assertEqual(
                "('Ming installer target receipt failed', 'stub target rejected')",
                failure.stdout.strip(),
            )
            self.assertEqual(root_mount_point, capture_log.read_text(encoding="utf-8"))

    def test_generated_receipt_job_imports_real_verifier_in_isolated_python(self):
        # Calamares imports the verifier by absolute path, not as a script.
        # Its directory is not added to sys.path by SourceFileLoader.
        import textwrap

        desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        job = desktop.split("<< 'TARGETRECEIPTPY'\n", 1)[1].split("\nTARGETRECEIPTPY", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            verifier = root / "ming-installer-verify"
            shutil.copyfile(VERIFY_PATH, verifier)
            shutil.copyfile(ROOT / "assets" / "ming_argparse.py", root / "ming_argparse.py")
            path = write(
                root,
                "main.py",
                job.replace('pathlib.Path("/usr/local/sbin/ming-installer-verify")',
                            f'pathlib.Path({str(verifier)!r})'),
            )
            probe = textwrap.dedent("""
                import importlib.util, pathlib, sys, types
                path = pathlib.Path(sys.argv[1])
                assert str(path.parent) not in sys.path
                # Stub only Calamares' host API; execute the real verifier.
                def invalid_target(key):
                    assert key == "rootMountPoint"
                    return "not-an-absolute-mount"
                sys.modules["libcalamares"] = types.SimpleNamespace(
                    globalstorage=types.SimpleNamespace(value=invalid_target))
                spec = importlib.util.spec_from_file_location("receipt_job", path)
                job = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(job)
                result = job.run()
                assert result[0] == "Ming installer target receipt failed", result
                assert "rootMountPoint" in result[1], result
                assert "ming_argparse" not in sys.modules
            """)
            result = subprocess.run(
                [sys.executable, "-I", "-c", probe, str(path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=15,
            )
            self.assertEqual(0, result.returncode, result.stderr)

    def test_identity_and_bootloader_only_trust_receipt(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        identity = base.split("cat > /usr/local/sbin/ming-fix-installed-identity", 1)[1].split(
            "\nMINGIDENTITY", 1
        )[0]
        bootloader = base.split("cat > /usr/local/sbin/ming-install-bootloader", 1)[1].split(
            "\nMINGBOOTLOADER", 1
        )[0]
        self.assertIn("ming-installer-verify receipt --field target", identity)
        self.assertIn("ming-installer-verify receipt --field uuid", identity)
        self.assertNotIn("calamares-root-*", identity)
        self.assertNotIn("candidate in", identity)
        self.assertIn("ming-installer-verify installed --receipt", bootloader)
        self.assertIn("ming-installer-verify receipt --field source", bootloader)
        self.assertNotIn("calamares-root-*", bootloader)

    def test_bootloader_runs_final_installed_verifier_after_grub_generation(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        bootloader = base.split("cat > /usr/local/sbin/ming-install-bootloader", 1)[1].split(
            "\nMINGBOOTLOADER", 1
        )[0]
        final_gate = "ming-installer-verify installed --receipt --final-boot"
        self.assertIn(final_gate, bootloader)
        self.assertLess(bootloader.index("grub-script-check"), bootloader.index(final_gate))

    def test_final_boot_gate_rejects_live_arguments_missing_slots_and_duplicate_root(self):
        verifier = load_verifier()
        uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            create_installed_root(target, uuid)
            write_blank_ab_install_contract(target, uuid, slot_b_uuid)
            write_final_blank_ab_grub(target, uuid, slot_b_uuid)
            accepted = verifier.verify_installed(
                target, expected_root_uuid=uuid, final_boot=True
            )
            self.assertTrue(accepted["ok"], accepted)

            write_final_blank_ab_grub(
                target,
                uuid,
                slot_b_uuid,
                extra=(
                    "menuentry 'bad live entry' {\n"
                    f" linux /ming-slots/A/vmlinuz root=UUID={uuid} boot=live ro\n"
                    "}\n"
                ),
            )
            live_args = verifier.verify_installed(
                target, expected_root_uuid=uuid, final_boot=True
            )
            self.assertFalse(live_args["ok"], live_args)
            self.assertTrue(any("Live installer" in item for item in live_args["errors"]))

            write(
                target,
                "boot/grub/grub.cfg",
                "menuentry 'Ming OS' {\n"
                f" linux /ming-slots/A/vmlinuz root=UUID={uuid} ro\n"
                " initrd /ming-slots/A/initrd.img\n"
                "}\n"
                "submenu 'Ming OS 高级启动' {\n"
                " menuentry 'Ming OS slot A' {\n"
                f"  linux /ming-slots/A/vmlinuz root=UUID={uuid} ro\n"
                " }\n"
                "}\n",
            )
            missing_b = verifier.verify_installed(
                target, expected_root_uuid=uuid, final_boot=True
            )
            self.assertFalse(missing_b["ok"], missing_b)
            self.assertTrue(any("A/B slot" in item for item in missing_b["errors"]))

            write_final_blank_ab_grub(
                target,
                uuid,
                slot_b_uuid,
                extra=(
                    "menuentry 'duplicate root' {\n"
                    f" linux /ming-slots/A/vmlinuz root=UUID={uuid} root=UUID={slot_b_uuid} ro\n"
                    "}\n"
                ),
            )
            duplicate_root = verifier.verify_installed(
                target, expected_root_uuid=uuid, final_boot=True
            )
            self.assertFalse(duplicate_root["ok"], duplicate_root)
            self.assertTrue(
                any("exactly one root=UUID" in item for item in duplicate_root["errors"])
            )

    def test_identity_fstab_rewrite_is_atomic_and_preserves_non_root_entries(self):
        verifier = load_verifier()
        base = BASE_MODULE.read_text(encoding="utf-8")
        identity = base.split("cat > /usr/local/sbin/ming-fix-installed-identity", 1)[1].split(
            "\nMINGIDENTITY", 1
        )[0]
        self.assertIn("ming-installer-verify boundary --target", identity)
        self.assertIn("ming-installer-verify fstab --target", identity)
        original = (
            "# retained comment\n"
            "UUID=790ec0ef-1111-2222-3333-444444444444 / ext4 defaults 0 1\n"
            "UUID=stale / ext4 defaults 0 1\n"
            "UUID=home /home ext4 defaults 0 2\n"
            "UUID=efi /boot/efi vfat umask=0077 0 1\n"
            "/srv/data /mnt/data none bind 0 0\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "target"
            write(target, "etc/fstab", original)
            create_installed_root(target)
            write(target, "etc/fstab", original)
            verifier.ensure_target_root_fstab(
                target,
                "790ec0ef-1111-2222-3333-444444444444",
                "ext4",
            )
            rewritten = (target / "etc/fstab").read_text(encoding="utf-8")

        self.assertIn("# retained comment", rewritten)
        self.assertIn("UUID=home /home", rewritten)
        self.assertIn("UUID=efi /boot/efi", rewritten)
        self.assertIn("/srv/data /mnt/data", rewritten)
        self.assertNotIn("UUID=stale /", rewritten)
        self.assertEqual(1, sum(line.split()[1:2] == ["/"] for line in rewritten.splitlines()))

    def test_final_grub_rejects_any_ming_stanza_with_a_wrong_root_uuid(self):
        shell = shell_executable()
        self.assertIsNotNone(shell)
        base = BASE_MODULE.read_text(encoding="utf-8")
        bootloader = base.split("cat > /usr/local/sbin/ming-install-bootloader", 1)[1].split(
            "\nMINGBOOTLOADER", 1
        )[0]
        helper_start = bootloader.index("validate_final_grub_root_uuid()")
        helper = bootloader[
            helper_start : bootloader.index(
                '\nif [ ! -s "${root}/boot/grub/grub.cfg"', helper_start
            )
        ]
        expected_uuid = "790ec0ef-1111-2222-3333-444444444444"
        slot_b_uuid = "2eab8945-5555-6666-7777-888888888888"

        def validate(grub_cfg):
            script = "\n".join(
                (
                    "set -uo pipefail",
                    f"root_uuid={shlex.quote(expected_uuid)}",
                    f"slot_b_uuid={shlex.quote(slot_b_uuid)}",
                    helper,
                    f"validate_final_grub_root_uuid {shlex.quote(grub_cfg.as_posix())}",
                )
            )
            return subprocess.run(
                [shell, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=15
            )

        with tempfile.TemporaryDirectory() as directory:
            grub_cfg = pathlib.Path(directory) / "grub.cfg"
            valid_lines = (
                f"linux /ming-slots/A/vmlinuz root=UUID={expected_uuid} ro\n"
                f"linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
                f"linux /boot/vmlinuz-6.12.0-ming root=UUID={expected_uuid} ro\n"
            )
            grub_cfg.write_text(valid_lines, encoding="utf-8")
            valid = validate(grub_cfg)
            self.assertEqual(0, valid.returncode, valid.stderr)

            invalid_cases = {
                "wrong": "linux /boot/vmlinuz-6.12.0-ming root=UUID=stale-root ro\n",
                "missing": "linux /boot/vmlinuz-6.12.0-ming ro quiet\n",
                "duplicate": (
                    f"linux /boot/vmlinuz-6.12.0-ming root=UUID={expected_uuid} "
                    "root=UUID=stale-root ro\n"
                ),
                "slot-a-wrong": "linux /ming-slots/A/vmlinuz root=UUID=stale-slot-a ro\n",
                "slot-b-wrong": "linux /ming-slots/B/vmlinuz root=UUID=stale-slot-b ro\n",
            }
            for name, invalid_line in invalid_cases.items():
                with self.subTest(name=name):
                    grub_cfg.write_text(
                        f"linux /ming-slots/A/vmlinuz root=UUID={expected_uuid} ro\n"
                        f"linux /ming-slots/B/vmlinuz root=UUID={slot_b_uuid} ro\n"
                        f"linux /vmlinuz root=UUID={expected_uuid} ro\n"
                        + invalid_line,
                        encoding="utf-8",
                    )
                    rejected = validate(grub_cfg)
                    self.assertNotEqual(0, rejected.returncode, rejected.stderr)

    def test_build_gate_deploys_and_checks_receipt_paths(self):
        build = BUILD.read_text(encoding="utf-8")
        desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        self.assertIn("ming-installer-verify.py", build)
        self.assertIn("usr/local/sbin/ming-installer-verify", build)
        self.assertIn("settings.conf missing ming-installer-target-receipt instance", build)
        self.assertIn("fresh receipt reset must run before mount", build)
        self.assertIn("ming-installer-target-receipt", desktop)
        self.assertIn('globalstorage.value("rootMountPoint")', desktop)

    def test_fresh_erase_install_uses_native_ota_ready_partition_layout(self):
        build = BUILD.read_text(encoding="utf-8")
        self.assertIn('partition.get("allowManualPartitioning") is not False', build)
        self.assertIn(
            "partition.conf must disable manual partitioning for the OTA-ready layout",
            build,
        )
        for source in (BASE_MODULE.read_text(encoding="utf-8"),
                       DESKTOP_MODULE.read_text(encoding="utf-8")):
            self.assertIn("partitionLayout:", source)
            for label in ("MING-BOOT", "MING-ROOT-A", "MING-ROOT-B", "MING-HOME"):
                self.assertIn('name: "%s"' % label, source)
            self.assertIn('mountPoint: "/boot"', source)
            self.assertIn('mountPoint: "/"', source)
            self.assertIn('mountPoint: "/home"', source)
            root_b = source.split('name: "MING-ROOT-B"', 1)[1].split("- name:", 1)[0]
            self.assertNotIn("mountPoint:", root_b)
            self.assertIn("requiredStorage: 32", source)
            self.assertIn("initialPartitioningChoice: none", source)
            self.assertIn("allowManualPartitioning: false", source)

    def test_live_verifier_accepts_only_the_one_click_ota_ready_partition_mode(self):
        verifier = load_verifier()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = write(root, "run/ming-installer/filesystem.squashfs", "rootfs")
            write(
                root,
                "etc/calamares/settings.conf",
                "sequence:\n  - show:\n      - partition\n",
            )
            write(
                root,
                "etc/calamares/modules/partition.conf",
                "initialPartitioningChoice: none\n"
                "allowManualPartitioning: false\n",
            )
            write(
                root,
                "etc/calamares/modules/unpackfs.conf",
                "source: /run/ming-installer/filesystem.squashfs\n",
            )

            accepted = verifier.verify_live(root=root, source=source)
            self.assertTrue(accepted["ok"], accepted)
            self.assertEqual("disabled", accepted["manual_partitioning"])

            write(
                root,
                "etc/calamares/modules/partition.conf",
                "initialPartitioningChoice: none\n"
                "allowManualPartitioning: true\n",
            )
            rejected = verifier.verify_live(root=root, source=source)
            self.assertFalse(rejected["ok"], rejected)
            self.assertIn(
                "Calamares manual partitioning must be disabled",
                rejected["errors"],
            )

    def test_identity_has_bounded_slow_disk_budget_and_stage_diagnostics(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        config = base.split("<< IDENTITYCONF", 1)[1].split("\nIDENTITYCONF", 1)[0]
        self.assertRegex(config, r"(?m)^timeout: 420$")
        self.assertIn('"/usr/local/sbin/ming-fix-installed-identity"', config)
        identity = base.split("<< 'MINGIDENTITY'", 1)[1].split("\nMINGIDENTITY", 1)[0]
        self.assertIn('identity_stage "copying managed desktop profile"', identity)
        self.assertIn('migrate_installed_ming_profile || exit 30', identity)
        self.assertIn('identity_stage "complete"', identity)

    def test_installed_identity_writes_fail_closed_ab_layout_and_grub_entries(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        identity = base.split("cat > /usr/local/sbin/ming-fix-installed-identity", 1)[1].split(
            "\nMINGIDENTITY", 1)[0]
        for marker in (
            "MING-BOOT", "MING-ROOT-A", "MING-ROOT-B", "MING-HOME",
            "/etc/ming-update/slots.json", "Ming OS slot A", "Ming OS slot B",
            "/etc/ming-update/ota-ready", "ming-ota-slot",
        ):
            self.assertIn(marker, identity)
        self.assertIn("sort -u | wc -l", identity)
        self.assertIn("physical_disk_for_device", identity)
        self.assertIn('"${candidate_disk}" == "${target_disk}"', identity)
        self.assertIn("chmod 0600", identity)
        self.assertIn("__MING_BOOT_UUID__", identity)
        self.assertIn("search --no-floppy --fs-uuid --set=root __MING_BOOT_UUID__", identity)
        self.assertIn("linux /ming-slots/A/vmlinuz root=UUID=__MING_ROOT_A_UUID__", identity)
        self.assertIn("linux /ming-slots/B/vmlinuz root=UUID=__MING_ROOT_B_UUID__", identity)
        self.assertIn("/boot/ming-slots/A", identity)
        self.assertIn('"${target}/boot/ming-slots/B"', identity)
        self.assertIn("insmod ext2", identity)
        self.assertIn("seed both shared-boot slot payloads", identity)

    def test_installed_identity_reads_back_real_fat_esp_on_target_disk(self):
        identity = BASE_MODULE.read_text(encoding="utf-8").split(
            "cat > /usr/local/sbin/ming-fix-installed-identity", 1
        )[1].split("\nMINGIDENTITY", 1)[0]
        for marker in (
            "MING-ESP",
            "esp_device",
            "esp_fstype",
            "esp_parttype",
            "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",
        ):
            self.assertIn(marker, identity)

    def test_installed_identity_resolves_gpt_partition_labels_not_only_filesystem_labels(self):
        identity = BASE_MODULE.read_text(encoding="utf-8").split(
            "cat > /usr/local/sbin/ming-fix-installed-identity", 1
        )[1].split("\nMINGIDENTITY", 1)[0]
        self.assertIn("/dev/disk/by-partlabel", identity)
        self.assertIn("PARTLABEL=", identity)
        self.assertNotIn('blkid -L MING-ESP', identity)
        self.assertNotIn('blkid -L MING-BOOT', identity)
        self.assertNotIn('blkid -L MING-ROOT-A', identity)
        self.assertNotIn('blkid -L MING-ROOT-B', identity)
        self.assertNotIn('blkid -L MING-HOME', identity)

    def test_partition_type_normalizer_requires_explicit_esp_before_mount(self):
        normalizer = BASE_MODULE.read_text(encoding="utf-8").split(
            "cat > /usr/local/sbin/ming-fix-partition-types << 'MINGFIXPARTTYPES'", 1
        )[1].split("\nMINGFIXPARTTYPES", 1)[0]
        self.assertIn("MING-ESP", normalizer)
        self.assertIn("MING-ESP:ef00", normalizer)
        self.assertIn("missing partition label ${label}", normalizer)
        self.assertNotIn("claim_auto_esp_as_ming_esp", normalizer)
        self.assertNotIn("find_auto_esp_partition", normalizer)
        self.assertNotIn("Calamares auto ESP", normalizer)
        self.assertNotIn("sgdisk --change-name=", normalizer)

    def test_installed_identity_normalizes_esp_device_paths_before_mount_check(self):
        identity = BASE_MODULE.read_text(encoding="utf-8").split(
            "cat > /usr/local/sbin/ming-fix-installed-identity", 1
        )[1].split("\nMINGIDENTITY", 1)[0]
        self.assertIn('readlink -f -- "${esp_device}"', identity)
        self.assertIn('readlink -f -- "${esp_mount_source}"', identity)
        self.assertIn("esp_mount_source", identity)
        self.assertIn('[[ "${esp_mount_source}" == "${esp_device}" ]]', identity)

    def test_installed_identity_binds_mounts_and_fstab_to_readback_uuids(self):
        identity = BASE_MODULE.read_text(encoding="utf-8").split(
            "cat > /usr/local/sbin/ming-fix-installed-identity", 1
        )[1].split("\nMINGIDENTITY", 1)[0]
        self.assertIn("mounted_from_device", identity)
        for device, mountpoint in (
            ("boot_device", "/boot"),
            ("home_device", "/home"),
            ("esp_device", "/boot/efi"),
        ):
            self.assertIn(f'mounted_from_device "${{{device}}}" "${{target}}{mountpoint}"', identity)
        self.assertIn("fstab_uses_uuid", identity)
        for uuid, mountpoint in (
            ("boot_uuid", "/boot"),
            ("home_uuid", "/home"),
            ("esp_uuid", "/boot/efi"),
        ):
            self.assertIn(f'fstab_uses_uuid "${{{uuid}}}" "{mountpoint}"', identity)

    def test_installed_identity_keeps_the_existing_slots_json_interface(self):
        identity = BASE_MODULE.read_text(encoding="utf-8").split(
            "cat > /usr/local/sbin/ming-fix-installed-identity", 1
        )[1].split("\nMINGIDENTITY", 1)[0]
        slots_template = identity.split(
            'cat > "${target}/etc/ming-update/slots.json" <<SLOTS', 1
        )[1].split("\nSLOTS", 1)[0]
        self.assertNotIn('"esp":', slots_template)
        for field in ('"schema":1', '"layout":"ming-ab-v1"', '"slots":', '"boot":', '"home":'):
            self.assertIn(field, slots_template)

    def test_uefi_install_requires_a_real_fat_esp_and_no_nvram_fallback(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        bootloader = base.split("cat > /usr/local/sbin/ming-install-bootloader", 1)[1].split(
            "\nMINGBOOTLOADER", 1
        )[0]
        uefi = bootloader.split("install_uefi_grub()", 1)[1].split("install_bios_grub()", 1)[0]
        self.assertIn("FSTYPE", uefi)
        self.assertIn("PARTTYPE", uefi)
        self.assertIn("vfat", uefi)
        self.assertGreaterEqual(uefi.count("--no-nvram"), 2)

    def test_installed_identity_removes_the_live_only_installer_entry(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        identity = base.split("cat > /usr/local/sbin/ming-fix-installed-identity", 1)[1].split(
            "\nMINGIDENTITY", 1
        )[0]
        self.assertIn('"${target}/usr/share/applications/Install Ming OS.desktop"', identity)
        self.assertIn('"${target}"/home/*/Desktop/"Install Ming OS.desktop"', identity)
        self.assertIn('"${target}"/etc/skel/Desktop/"Install Ming OS.desktop"', identity)


    def test_installed_identity_removes_live_root_helper_and_policy(self):
        identity = BASE_MODULE.read_text(encoding="utf-8").split(
            "cat > /usr/local/sbin/ming-fix-installed-identity", 1
        )[1].split("\nMINGIDENTITY", 1)[0]
        self.assertIn("ming-live-installer-root", identity)
        self.assertIn("org.ming.live.installer.policy", identity)

    def test_privileged_installer_logs_never_use_the_world_writable_tmp_directory(self):
        base = BASE_MODULE.read_text(encoding="utf-8")
        desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        scripts = (
            desktop.split("cat > /usr/local/sbin/ming-calamares-preflight", 1)[1].split(
                "\nCALAMARESPREFLIGHT", 1
            )[0],
            desktop.split("cat > /usr/local/sbin/ming-live-installer-root", 1)[1].split(
                "\nLIVEINSTALLERROOT", 1
            )[0],
            base.split("cat > /usr/local/sbin/ming-ota-preflight", 1)[1].split(
                "\nMINGOTAPREFLIGHT", 1
            )[0],
            base.split("cat > /usr/local/sbin/ming-install-bootloader", 1)[1].split(
                "\nMINGBOOTLOADER", 1
            )[0],
            base.split("cat > /usr/local/sbin/ming-finish-install-reboot", 1)[1].split(
                "\nMINGFINISHREBOOT", 1
            )[0],
        )
        for script in scripts:
            with self.subTest(script=script[:80]):
                self.assertNotIn("/tmp/ming-installer", script)
                self.assertIn("/run/ming-installer", script)
        self.assertNotIn("install -d -m 1777 /tmp/ming-installer", scripts[1])


if __name__ == "__main__":
    unittest.main()
