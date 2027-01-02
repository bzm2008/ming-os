#!/usr/bin/env python3
"""Dependency-free validation for Ming's Calamares install target."""


import argparse
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping


STABLE_SQUASHFS_SOURCE = "/run/ming-installer/filesystem.squashfs"
TARGET_RECEIPT_PATH = Path("/run/ming-installer/target-receipt.json")
TARGET_RECEIPT_ATTEMPT_PATH = Path("/run/ming-installer/target-receipt-attempt.json")
TARGET_RECEIPT_SCHEMA = "ming-installer-target-receipt/v1"
TARGET_RECEIPT_ATTEMPT_SCHEMA = "ming-installer-target-receipt-attempt/v1"
TARGET_RECEIPT_VERSION = 1
TARGET_RECEIPT_ATTEMPT_VERSION = 1
UUID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
FILESYSTEM_UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
FAT_FILESYSTEM_UUID_PATTERN = re.compile(r"^[0-9a-fA-F]{4}-[0-9a-fA-F]{4}$")
NONCE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
TEMPORARY_ROOT_SOURCES = (
    "overlay",
    "tmpfs",
    "squashfs",
    "/dev/loop",
    "/run/live/",
    "/run/ventoy/",
    "filesystem.squashfs",
)
TEMPORARY_LIVE_MEDIA_MARKERS = (
    "/run/live/",
    "/lib/live/",
    "/run/ming-installer/",
    "/run/ventoy/",
    "/media/ventoy/",
    "filesystem.squashfs",
    "iso-scan/",
    "ventoy",
    "/dev/loop",
)
REQUIRED_DESKTOP_EXECUTABLES = (
    "usr/sbin/lightdm",
    "usr/bin/startxfce4",
    "usr/bin/xfce4-session",
    # The window manager was absent from the product recipe until 2026-10-05 and
    # nothing measured it, so images with no WM at all passed every gate while the
    # desktop had no decorations, focus or EWMH.  Require the real binary.
    "usr/bin/xfwm4",
    "usr/local/bin/ming-phone-desktop",
    "usr/local/bin/ming-session-healthcheck",
)
REQUIRED_INSTALLED_PACKAGES = (
    "xfwm4",
)
REQUIRED_ADMIN_EXECUTABLES = (
    "usr/bin/sudo",
    "usr/bin/pkexec",
)
REQUIRED_DESKTOP_FILES = (
    "usr/share/xsessions/xfce.desktop",
    "home/user/.config/autostart/ming-session-healthcheck.desktop",
)
LOCAL_USER_PATTERN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
REQUIRED_PROFILE_FILES = {
    ".config/autostart/ming-session-healthcheck.desktop": (
        "/usr/local/bin/ming-session-healthcheck --session",
        "X-GNOME-Autostart-enabled=true",
    ),
    ".config/autostart/ming-apply-appearance.desktop": (
        "/usr/local/bin/ming-apply-appearance",
        "X-GNOME-Autostart-enabled=true",
    ),
}
# ``ming-phone-desktop.desktop`` remains a compatibility entry, while
# ``ming-session-healthcheck.desktop`` is the single installed coordinator.
COMPAT_PROFILE_ENTRY = ".config/autostart/ming-phone-desktop.desktop"
REQUIRED_CANONICAL_DESKTOPS = (
    "ming-settings.desktop",
    "ming-files.desktop",
    "ming-terminal.desktop",
    "ming-store.desktop",
    "ming-toolbox.desktop",
)
INSTALL_MODE_SCHEMA = "ming-install-mode/v1"
INSTALL_MODE_POLICIES = {
    "blank_ab": "ab_slot",
    "dual_boot_preserve": "disabled_dual_boot",
    "legacy_mbr": "ab_slot",
}
BIOS_BOOT_PARTITION_GUID = "21686148-6449-6e6f-744e-656564454649"
ESP_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"


class TargetReceiptError(RuntimeError):
    """The authoritative Calamares target receipt is unsafe or stale."""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _result(errors: Iterable[str], **values: Any) -> "dict[str, Any]":
    messages = list(errors)
    return {"ok": not messages, "errors": messages, **values}


def _yaml_scalar(text: str, key: str) -> "str | None":
    pattern = re.compile(r"^\s*(?:-\s+)?%s\s*:\s*(.*?)\s*(?:#.*)?$" % re.escape(key))
    for line in text.splitlines():
        match = pattern.match(line)
        if not match:
            continue
        value = match.group(1).strip()
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        return value
    return None


def _yaml_bool(text: str, key: str) -> "bool | None":
    value = _yaml_scalar(text, key)
    if value is None:
        return None
    if value.casefold() == "true":
        return True
    if value.casefold() == "false":
        return False
    return None


def _partition_layout_block(text: str, label: str) -> str:
    pattern = re.compile(
        r"(?ms)^[ \t]*-[ \t]+name:[ \t]*[\"']?"
        + re.escape(label)
        + r"[\"']?[ \t]*\n(?P<body>.*?)(?=^[ \t]*-[ \t]+name:|\Z)"
    )
    match = pattern.search(text)
    return match.group(0) if match else ""


def _yaml_map_block(text: str, key: str) -> str:
    """Return a simple top-level YAML map and its indented children."""
    lines = text.splitlines()
    header = re.compile(r"^(?P<indent>[ \t]*)" + re.escape(key) + r"\s*:\s*$")
    start = None
    base_indent = 0
    for index, line in enumerate(lines):
        match = header.match(line)
        if match:
            start = index
            base_indent = len(match.group("indent").expandtabs(2))
            break
    if start is None:
        return ""
    selected = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.strip():
            selected.append(line)
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if indent <= base_indent:
            break
        selected.append(line)
    return "\n".join(selected)


def _firmware_efi_detected() -> bool:
    return Path("/sys/firmware/efi").is_dir()


def _command_stdout(args: "list[str]") -> str:
    try:
        completed = subprocess.run(
            args,
            check=False,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _system_storage_info(root_source: str) -> "dict[str, Any]":
    """Return target-disk facts needed to gate the installed boot layout."""
    if os.name == "nt":
        return {"available": False}
    if not isinstance(root_source, str) or not root_source.startswith("/dev/"):
        return {"available": False}
    ancestors = _command_stdout(["lsblk", "-s", "-nrpo", "NAME,TYPE", root_source])
    disk = ""
    for line in ancestors.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[-1] == "disk":
            disk = fields[0]
    if not disk:
        return {"available": False}
    table = _command_stdout(["lsblk", "-ndo", "PTTYPE", disk]).casefold()
    parts = _command_stdout(["lsblk", "-nrpo", "NAME,TYPE,PARTN,PARTTYPE,PARTLABEL", disk])
    bios_boot_present = False
    bios_boot_parttype = ""
    bios_boot_partlabel = ""
    esp_present = False
    partition_records: list[dict[str, Any]] = []
    root_partition_number = _command_stdout(["lsblk", "-ndo", "PARTN", root_source])
    root_partition_type = _command_stdout(["lsblk", "-ndo", "PARTTYPE", root_source]).casefold()
    for line in parts.splitlines():
        fields = line.split(None, 4)
        if len(fields) < 4 or fields[1] != "part":
            continue
        try:
            part_number = int(fields[2])
        except ValueError:
            continue
        parttype = fields[3].casefold()
        partlabel = fields[4] if len(fields) > 4 else ""
        partition_records.append({"number": part_number, "parttype": parttype, "partlabel": partlabel})
        if partlabel == "MING-BIOSBOOT":
            bios_boot_parttype = parttype
            bios_boot_partlabel = partlabel
        if parttype == BIOS_BOOT_PARTITION_GUID:
            bios_boot_present = True
            if not bios_boot_parttype:
                bios_boot_parttype = parttype
                bios_boot_partlabel = partlabel
        if parttype in {ESP_GUID, "0xef", "ef"}:
            esp_present = True
    return {
        "available": True,
        "disk": disk,
        "partition_table": table,
        "root_partition_number": int(root_partition_number) if root_partition_number.isdigit() else None,
        "root_partition_type": root_partition_type,
        "partitions": partition_records,
        "esp_present": esp_present,
        "bios_boot_present": bios_boot_present,
        "bios_boot_parttype": bios_boot_parttype,
        "bios_boot_partlabel": bios_boot_partlabel,
    }


def _read_install_mode(path: Path) -> "dict[str, Any] | None":
    """Read an optional install-mode receipt without following target symlinks."""
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise TargetReceiptError(f"cannot inspect install mode receipt: {exc}") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise TargetReceiptError("install mode receipt is not a regular file")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise TargetReceiptError(f"install mode receipt is malformed: {exc}") from exc
    if not isinstance(payload, dict):
        raise TargetReceiptError("install mode receipt must be a JSON object")
    mode = payload.get("mode")
    expected_ota = INSTALL_MODE_POLICIES.get(mode)
    if (
        payload.get("schema") != INSTALL_MODE_SCHEMA
        or payload.get("version") != 1
        or expected_ota is None
        or payload.get("major_ota") != expected_ota
        or not isinstance(payload.get("message"), str)
        or not payload["message"].strip()
    ):
        raise TargetReceiptError("install mode receipt does not match a supported policy")
    return payload


def _calamares_show_steps(settings: str) -> "set[str]":
    steps: set[str] = set()
    in_show = False
    show_indent = -1
    for line in settings.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if re.match(r"-\s+show\s*:\s*$", stripped):
            in_show = True
            show_indent = indent
            continue
        if in_show and indent <= show_indent and stripped.startswith("-"):
            in_show = False
        if in_show:
            match = re.match(r"-\s+([^\s#]+)", stripped)
            if match:
                steps.add(match.group(1))
    return steps


def verify_live(root: "Path | str" = "/", source: "Path | str | None" = None) -> "dict[str, Any]":
    root_path = Path(root)
    errors: list[str] = []
    settings = _read_text(root_path / "etc/calamares/settings.conf")
    partition = _read_text(root_path / "etc/calamares/modules/partition.conf")
    unpackfs = _read_text(root_path / "etc/calamares/modules/unpackfs.conf")
    if "partition" not in _calamares_show_steps(settings):
        errors.append("Calamares show sequence does not expose the partition page")
    initial_choice = _yaml_scalar(partition, "initialPartitioningChoice")
    manual_enabled = _yaml_bool(partition, "allowManualPartitioning")
    explicit_mode = False
    try:
        mode_payload = _read_install_mode(
            root_path / "run/ming-installer/install-mode.json"
        )
    except TargetReceiptError as exc:
        errors.append(str(exc))
        mode_payload = None
        explicit_mode = True
    if mode_payload is None:
        # Compatibility for older callers that validate the static A/B config
        # before the launcher has written the root-only mode receipt.
        install_mode = "blank_ab"
        major_ota = "ab_slot"
    else:
        explicit_mode = True
        install_mode = mode_payload["mode"]
        major_ota = mode_payload["major_ota"]
    if install_mode == "blank_ab":
        if initial_choice not in {"erase", "none"}:
            errors.append(
                "Calamares blank A/B mode must use erase or the bounded Live auto-select flow"
            )
        if manual_enabled is not False:
            errors.append("Calamares manual partitioning must be disabled")
        if explicit_mode:
            default_table = (_yaml_scalar(partition, "defaultPartitionTableType") or "").casefold()
            required_table = (_yaml_scalar(partition, "requiredPartitionTableType") or "").casefold()
            if default_table != "gpt" or required_table != "gpt":
                errors.append("Calamares blank A/B layout must require GPT")
            if partition.count('name: "MING-BIOSBOOT"') != 1:
                errors.append("Calamares A/B partition layout must contain exactly one MING-BIOSBOOT")
            else:
                bios_block = _partition_layout_block(partition, "MING-BIOSBOOT")
                if _yaml_scalar(bios_block, "filesystem") != "unformatted":
                    errors.append("Calamares A/B MING-BIOSBOOT must be unformatted")
                if (_yaml_scalar(bios_block, "type") or "").casefold() != BIOS_BOOT_PARTITION_GUID:
                    errors.append("Calamares A/B MING-BIOSBOOT must use the BIOS Boot Partition GPT type")
                if _yaml_scalar(bios_block, "mountPoint") not in (None, ""):
                    errors.append("Calamares A/B MING-BIOSBOOT must not be mounted")
                if (
                    'name: "MING-BOOT"' in partition
                    and partition.index('name: "MING-BIOSBOOT"') > partition.index('name: "MING-BOOT"')
                ):
                    errors.append("Calamares A/B MING-BIOSBOOT must be before MING-BOOT")
            efi_block = _yaml_map_block(partition, "efi")
            uses_auto_efi = bool(efi_block)
            if "efiSystemPartition" in partition and not uses_auto_efi:
                errors.append("Calamares A/B EFI configuration must use the efi map")
            if uses_auto_efi:
                if _yaml_scalar(efi_block, "mountPoint") != "/boot/efi":
                    errors.append("Calamares automatic EFI partition must mount at /boot/efi")
                if _yaml_scalar(efi_block, "label") != "MING-ESP":
                    errors.append("Calamares automatic EFI partition must use the MING-ESP label")
                if _yaml_scalar(efi_block, "recommendedSize") != "512M":
                    errors.append("Calamares automatic EFI partition must recommend 512M")
                if _yaml_scalar(efi_block, "minimumSize") != "300M":
                    errors.append("Calamares automatic EFI partition must require at least 300M")
                if partition.count('name: "MING-ESP"'):
                    errors.append("Calamares UEFI A/B layout must not add a second explicit MING-ESP")
            elif partition.count('name: "MING-ESP"') != 1:
                errors.append("Calamares BIOS A/B partition layout must contain exactly one MING-ESP")
            else:
                esp_block = _partition_layout_block(partition, "MING-ESP")
                if _yaml_scalar(esp_block, "filesystem") not in {"fat32", "vfat"}:
                    errors.append("Calamares A/B MING-ESP must use fat32/vfat")
                if _yaml_scalar(esp_block, "mountPoint") != "/boot/efi":
                    errors.append("Calamares A/B MING-ESP must mount at /boot/efi")
                if (_yaml_scalar(esp_block, "type") or "").casefold() != ESP_GUID:
                    errors.append("Calamares A/B MING-ESP must use the EFI System Partition GPT type")
                if (
                    'name: "MING-BIOSBOOT"' in partition
                    and partition.index('name: "MING-BIOSBOOT"') > partition.index('name: "MING-ESP"')
                ):
                    errors.append("Calamares A/B MING-ESP must be after MING-BIOSBOOT")
                if (
                    'name: "MING-BOOT"' in partition
                    and partition.index('name: "MING-ESP"') > partition.index('name: "MING-BOOT"')
                ):
                    errors.append("Calamares A/B MING-ESP must be before MING-BOOT")
            expected_layout = {
                "MING-BOOT": ({"ext4"}, "/boot"),
                "MING-ROOT-A": ({"ext4"}, "/"),
                "MING-ROOT-B": ({"ext4"}, None),
                "MING-HOME": ({"ext4"}, "/home"),
            }
            if not uses_auto_efi:
                expected_layout["MING-ESP"] = ({"fat32", "vfat"}, "/boot/efi")
            for label, (filesystems, mountpoint) in expected_layout.items():
                if partition.count(f'name: "{label}"') != 1:
                    errors.append(f"Calamares A/B partition layout must contain exactly one {label}")
                    continue
                block = _partition_layout_block(partition, label)
                if _yaml_scalar(block, "filesystem") not in filesystems:
                    errors.append(
                        f"Calamares A/B {label} must use {'/'.join(sorted(filesystems))}"
                    )
                if _yaml_scalar(block, "mountPoint") != mountpoint:
                    expected_mount = mountpoint if mountpoint is not None else "no mount point"
                    errors.append(f"Calamares A/B {label} must use {expected_mount}")
    elif install_mode == "dual_boot_preserve":
        if initial_choice != "none":
            errors.append("Calamares dual-boot mode must require manual partition selection")
        if manual_enabled is not True:
            errors.append("Calamares dual-boot mode must enable manual partitioning")
        if "MING-ROOT-B" in partition:
            errors.append("Calamares dual-boot mode must not create an A/B root slot")
    elif install_mode == "legacy_mbr":
        if initial_choice not in {"erase", "none"}:
            errors.append("Calamares legacy MBR mode must use the automatic erase flow")
        if manual_enabled is not False:
            errors.append("Calamares legacy MBR mode must disable manual partitioning")
        if (_yaml_scalar(partition, "defaultPartitionTableType") or "").casefold() != "msdos":
            errors.append("Calamares legacy MBR layout must require msdos")
        if (_yaml_scalar(partition, "requiredPartitionTableType") or "").casefold() != "msdos":
            errors.append("Calamares legacy MBR layout must require msdos")
        expected_layout = {
            "MING-BOOT": "/boot",
            "MING-ROOT-A": "/",
            "MING-ROOT-B": None,
            "MING-HOME": "/home",
        }
        for label, mountpoint in expected_layout.items():
            if partition.count(f'name: "{label}"') != 1:
                errors.append(f"Calamares legacy MBR layout must contain exactly one {label}")
                continue
            block = _partition_layout_block(partition, label)
            if (_yaml_scalar(block, "filesystem") or "").casefold() != "ext4":
                errors.append(f"Calamares legacy MBR {label} must use ext4")
            if _yaml_scalar(block, "mountPoint") != mountpoint:
                errors.append(
                    f"Calamares legacy MBR {label} must use "
                    f"{mountpoint if mountpoint is not None else 'no mount point'}"
                )
        if "MING-ESP" in partition or "MING-BIOSBOOT" in partition:
            errors.append("Calamares legacy MBR layout must not contain ESP or BIOS Boot partitions")
    if explicit_mode and install_mode in ("blank_ab", "legacy_mbr"):
        # The 26 GiB recipe gives the remaining space to /home. Neither
        # system slot nor /boot may subsidize the lower whole-disk floor.
        if _yaml_scalar(partition, "requiredStorage") != "26":
            errors.append("Calamares A/B install must require 26 GiB")
        for label, field, expected in (
            ("MING-BOOT", "size", "1G"),
            ("MING-ROOT-A", "minSize", "10G"),
            ("MING-ROOT-B", "minSize", "10G"),
            ("MING-HOME", "minSize", "4G"),
            ("MING-HOME", "size", "100%"),
        ):
            if _yaml_scalar(_partition_layout_block(partition, label), field) != expected:
                errors.append(f"Calamares {label} must use {field} {expected}")
    unpack_source = _yaml_scalar(unpackfs, "source")
    source_path = Path(source) if source is not None else Path(unpack_source or "")
    if not unpack_source:
        errors.append("Calamares unpackfs source is missing")
    elif unpack_source != STABLE_SQUASHFS_SOURCE and source is None:
        errors.append("Calamares unpackfs must use the stable Ming squashfs source")
    if not source_path.is_file():
        errors.append("Live filesystem.squashfs source is unavailable")
    elif source_path.name != "filesystem.squashfs":
        errors.append("Live installer source must be live/filesystem.squashfs")
    if install_mode == "legacy_mbr" and (root_path / "sys/firmware/efi").is_dir():
        errors.append("Calamares legacy MBR mode requires the installer to boot in Legacy/CSM mode")
    return _result(
        errors,
        manual_partitioning="enabled" if manual_enabled is True else "disabled",
        full_disk_install=(
            "selected"
            if explicit_mode and install_mode in {"blank_ab", "legacy_mbr"} and initial_choice in {"erase", "none"}
            else "available" if initial_choice == "none" else "unknown"
        ),
        source=str(source_path),
        unpackfs_source=unpack_source or "",
        install_mode=install_mode,
        major_ota=major_ota,
    )


def _safe_path(value: object, field: str) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value or "\n" in value:
        raise TargetReceiptError(f"{field} is not a safe non-empty path")
    path = Path(value)
    if not path.is_absolute() or any(part == ".." for part in path.parts):
        raise TargetReceiptError(f"{field} is not an absolute traversal-free path")
    try:
        canonical = path.resolve(strict=False)
    except OSError as exc:
        raise TargetReceiptError(f"{field} cannot be canonicalized: {exc}") from exc
    if canonical == Path("/"):
        raise TargetReceiptError(f"{field} must not point at the Live root")
    return canonical


def _command_value(*command: str) -> str:
    try:
        completed = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
            timeout=4,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TargetReceiptError(f"cannot inspect mounted target: {exc}") from exc
    value = completed.stdout.strip()
    if completed.returncode != 0 or not value or "\n" in value:
        raise TargetReceiptError(f"mount inspection failed for {' '.join(command)}")
    return value


def _system_mount_info(target: Path) -> "dict[str, Any]":
    mount_target = _safe_path(
        _command_value("findmnt", "-nro", "TARGET", "--target", str(target)),
        "mount target",
    )
    if mount_target != target:
        raise TargetReceiptError("rootMountPoint does not resolve to its own mounted target")
    source = _command_value("findmnt", "-nro", "SOURCE", "--target", str(target))
    fstype = _command_value("findmnt", "-nro", "FSTYPE", "--target", str(target))
    if not source.startswith("/dev/") or any(item in source for item in TEMPORARY_ROOT_SOURCES):
        raise TargetReceiptError(f"mounted target source is not a persistent block device: {source}")
    if not fstype or fstype in {"overlay", "tmpfs", "squashfs"}:
        raise TargetReceiptError(f"mounted target filesystem is not persistent: {fstype or 'unknown'}")
    try:
        source_stat = os.stat(source)
    except OSError as exc:
        raise TargetReceiptError(f"mounted target source is unavailable: {source}") from exc
    if not stat.S_ISBLK(source_stat.st_mode):
        raise TargetReceiptError(f"mounted target source is not a block device: {source}")
    return {
        "target": str(target),
        "canonical_target": str(target),
        "source": source,
        "canonical_source": os.path.realpath(source),
        "fstype": fstype,
        "uuid": _command_value("blkid", "-s", "UUID", "-o", "value", source),
        "is_block": True,
    }


def _validate_mount_info(target: Path, mount_info: Mapping[str, Any]) -> "dict[str, str]":
    fields = ("target", "canonical_target", "source", "canonical_source", "fstype", "uuid")
    if not isinstance(mount_info, Mapping) or any(
        not isinstance(mount_info.get(field), str) for field in fields
    ):
        raise TargetReceiptError("mounted target record is incomplete")
    mount_target = _safe_path(mount_info["target"], "mount target")
    canonical_target = _safe_path(mount_info["canonical_target"], "canonical mount target")
    if mount_target != target or canonical_target != target:
        raise TargetReceiptError("mounted target does not match Calamares rootMountPoint")
    source = mount_info["source"]
    canonical_source = mount_info["canonical_source"]
    fstype = mount_info["fstype"]
    uuid = mount_info["uuid"]
    if (
        not source.startswith("/dev/")
        or not canonical_source.startswith("/dev/")
        or any(item in source for item in TEMPORARY_ROOT_SOURCES)
        or any(item in canonical_source for item in TEMPORARY_ROOT_SOURCES)
    ):
        raise TargetReceiptError("mounted target source is not a persistent block device")
    if mount_info.get("is_block") is not True:
        raise TargetReceiptError("mounted target source is not a block device")
    if not fstype or fstype in {"overlay", "tmpfs", "squashfs"}:
        raise TargetReceiptError("mounted target filesystem is not persistent")
    if not UUID_PATTERN.fullmatch(uuid):
        raise TargetReceiptError("mounted target UUID is invalid")
    if (target / ".disk/info").exists():
        raise TargetReceiptError("mounted target is Live media")
    return {
        "target": str(target),
        "canonical_target": str(target),
        "source": source,
        "canonical_source": canonical_source,
        "fstype": fstype,
        "uuid": uuid,
    }


TARGET_BOUNDARY_DIRECTORIES = (
    "etc",
    "etc/grub.d",
    "etc/lightdm",
    "etc/lightdm/lightdm.conf.d",
    "boot",
    "boot/grub",
)
TARGET_BOUNDARY_FILES = (
    "etc/fstab",
    "etc/passwd",
    "etc/group",
    "etc/sudoers",
    "etc/grub.d/09_ming_os",
    "boot/grub/grub.cfg",
    "etc/lightdm/lightdm.conf.d/60-ming-autologin.conf",
    "usr/sbin/lightdm",
    "usr/bin/sudo",
    "usr/bin/pkexec",
    "usr/bin/startxfce4",
    "usr/bin/xfce4-session",
    "usr/local/bin/ming-phone-desktop",
    "usr/local/bin/ming-session-healthcheck",
    "usr/share/xsessions/xfce.desktop",
    "home/user/.config/autostart/ming-session-healthcheck.desktop",
)


def _validate_target_entry_metadata(
    relative: str, metadata: object, *, expect_directory: bool
) -> None:
    mode = getattr(metadata, "st_mode", 0)
    if stat.S_ISLNK(mode):
        raise TargetReceiptError(f"unsafe target path (symlink): {relative}")
    if expect_directory:
        valid = stat.S_ISDIR(mode)
    else:
        valid = stat.S_ISREG(mode)
    if not valid:
        raise TargetReceiptError(f"unsafe target path (not a regular {'directory' if expect_directory else 'file'}): {relative}")


def _validate_target_boundary_entry(
    root: Path, relative: str, *, expect_directory: bool, allow_missing_leaf: bool = False
) -> Path:
    current = root
    root_string = str(root)
    components = relative.split("/")
    for index, component in enumerate(components):
        current = current / component
        try:
            metadata = os.lstat(current)
        except FileNotFoundError as exc:
            if allow_missing_leaf and index == len(components) - 1:
                return current
            raise TargetReceiptError(f"unsafe target path (missing): {relative}") from exc
        except OSError as exc:
            raise TargetReceiptError(f"unsafe target path (cannot inspect): {relative}: {exc}") from exc
        _validate_target_entry_metadata(
            relative,
            metadata,
            expect_directory=expect_directory if index == len(components) - 1 else True,
        )
        try:
            resolved = current.resolve(strict=True)
            if os.path.commonpath((root_string, str(resolved))) != root_string:
                raise TargetReceiptError(f"unsafe target path (escapes target): {relative}")
        except TargetReceiptError:
            raise
        except OSError as exc:
            raise TargetReceiptError(f"unsafe target path (cannot resolve): {relative}: {exc}") from exc
    return current


def validate_target_boundary(root: "Path | str", *, before_grub: bool = False) -> Path:
    """Reject symlink, FIFO, and outside-target paths before installed reads/writes."""
    root_path = _safe_path(str(root), "installed target")
    try:
        root_metadata = os.lstat(root_path)
    except OSError as exc:
        raise TargetReceiptError(f"unsafe target path (cannot inspect root): {exc}") from exc
    _validate_target_entry_metadata(".", root_metadata, expect_directory=True)
    for relative in TARGET_BOUNDARY_DIRECTORIES:
        _validate_target_boundary_entry(root_path, relative, expect_directory=True)
    for relative in TARGET_BOUNDARY_FILES:
        # The installed account is selected by Calamares and may not be named
        # ``user``.  The legacy path remains in the boundary contract for
        # existing images, while the actual account profile is validated by
        # _validate_installed_profile below.
        if relative.startswith("home/user/") and not (root_path / "home/user").exists():
            continue
        # The final bootloader job generates grub.cfg after the identity and
        # desktop gates. Only its absent leaf is valid before that job, never
        # a wrong file type, dangling link, or missing parent directory.
        _validate_target_boundary_entry(
            root_path, relative, expect_directory=False,
            allow_missing_leaf=before_grub and relative == "boot/grub/grub.cfg",
        )
    return root_path


def _passwd_has_user(root_path: Path, user: str) -> bool:
    for line in _read_text(root_path / "etc/passwd").splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split(":")
        if len(fields) >= 7 and fields[0] == user:
            return True
    return False


def _group_members(root_path: Path, group: str) -> "set[str]":
    for line in _read_text(root_path / "etc/group").splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split(":")
        if len(fields) >= 4 and fields[0] == group:
            return {member for member in fields[3].split(",") if member}
    return set()


def _sudoers_allows_sudo_group(root_path: Path) -> bool:
    for line in _read_text(root_path / "etc/sudoers").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^%sudo\s+ALL\s*=", stripped):
            return True
    return False


def _local_user_records(root_path: Path) -> "list[tuple[str, int, str]]":
    records: list[tuple[str, int, str]] = []
    for line in _read_text(root_path / "etc/passwd").splitlines():
        fields = line.split(":")
        if len(fields) < 7 or not LOCAL_USER_PATTERN.fullmatch(fields[0]):
            continue
        try:
            uid = int(fields[2])
        except ValueError:
            continue
        if uid < 1000 or uid >= 60000 or fields[0] in {"nobody"} or fields[0].startswith("systemd-"):
            continue
        home = fields[5]
        if not home.startswith("/home/") or "/../" in home or "/./" in home or home.endswith("/"):
            continue
        records.append((fields[0], uid, home))
    return records


def _configured_lightdm_user(root_path: Path) -> str:
    candidates = [root_path / "etc/lightdm/lightdm.conf"]
    candidates.extend(sorted((root_path / "etc/lightdm/lightdm.conf.d").glob("*.conf")))
    for config in candidates:
        try:
            if config.is_symlink() or not config.is_file():
                continue
            text = config.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        match = re.search(r"^\s*autologin-user\s*=\s*([^\s#]+)", text, flags=re.MULTILINE)
        if match and LOCAL_USER_PATTERN.fullmatch(match.group(1)):
            return match.group(1)
    return ""


def _discover_primary_user(root_path: Path) -> "tuple[str, str] | None":
    records = _local_user_records(root_path)
    if not records:
        return None
    by_name = {name: (name, home) for name, _uid, home in records}
    configured = _configured_lightdm_user(root_path)
    if configured in by_name:
        return by_name[configured]
    uid_1000 = [record for record in records if record[1] == 1000]
    if len(uid_1000) == 1:
        name, _uid, home = uid_1000[0]
        return name, home
    if len(records) == 1:
        name, _uid, home = records[0]
        return name, home
    return None


def _safe_profile_path(root_path: Path, home: str, relative: str) -> "Path | None":
    if not home.startswith("/home/") or "/../" in home or "/./" in home:
        return None
    relative_parts = [part for part in relative.split("/") if part]
    if any(part in {".", ".."} for part in relative_parts):
        return None
    path = root_path / home.lstrip("/")
    try:
        home_metadata = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(home_metadata.st_mode) or not stat.S_ISDIR(home_metadata.st_mode):
        return None
    current = path
    for part in relative_parts:
        current = current / part
        try:
            metadata = os.lstat(current)
        except FileNotFoundError:
            return current
        except OSError:
            return None
        if stat.S_ISLNK(metadata.st_mode):
            return None
    return current


def _validate_installed_packages(
    root_path: Path,
    errors: "list[str]",
    packages: "tuple[str, ...]" = REQUIRED_INSTALLED_PACKAGES,
) -> None:
    """Measure the target's own dpkg database for the required packages.

    Matching a script's text is not evidence that a package is installed - that
    blind spot is exactly how every image shipped without a window manager.  The
    binary assertion above stays primary; this only refuses a target whose dpkg
    database is readable and does not list the package as installed.  Unreadable
    or absent databases are tolerated so fixture/recovery targets do not fail.
    """
    try:
        status_text = (root_path / "var/lib/dpkg/status").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return
    installed: set[str] = set()
    for stanza in status_text.split("\n\n"):
        name = ""
        state = ""
        for line in stanza.splitlines():
            if line.startswith("Package: "):
                name = line[len("Package: "):].strip()
            elif line.startswith("Status: "):
                state = line[len("Status: "):].strip()
        if name and state == "install ok installed":
            installed.add(name)
    for package in packages:
        if package not in installed:
            errors.append(f"Installed system does not have package installed: {package}")


def _validate_installed_profile(
    root_path: Path,
    primary_user: str,
    primary_home: str,
    errors: "list[str]",
) -> None:
    """Require the profile that keeps the installed desktop alive after reboot."""
    # The managed session starts the native taskbar through its watchdog.
    # These image files replace Plank; do not require a second dock's prefs.
    for relative in ("usr/local/bin/ming-taskbar", "usr/local/bin/ming-taskbar-watchdog"):
        path = root_path / relative
        if path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
            errors.append(f"Installed taskbar executable is missing or unsafe: {relative}")
    home_path = _safe_profile_path(root_path, primary_home, "")
    if home_path is None or not home_path.is_dir():
        errors.append(f"Installed primary user home is missing or unsafe: {primary_home}")
        return
    for relative, markers in REQUIRED_PROFILE_FILES.items():
        path = _safe_profile_path(root_path, primary_home, relative)
        if path is None:
            errors.append(f"Installed {primary_user} desktop profile path is unsafe: {relative}")
            continue
        if not path.is_file():
            errors.append(f"Installed {primary_user} desktop profile is missing: {relative}")
            continue
        text = _read_text(path)
        for marker in markers:
            if marker not in text:
                errors.append(f"Installed {primary_user} desktop profile missing {marker}: {relative}")
    theme_marker = _safe_profile_path(root_path, primary_home, ".config/ming-os/ming-mint-theme")
    theme_config = _safe_profile_path(
        root_path,
        primary_home,
        ".config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml",
    )
    theme_text = _read_text(theme_marker) if theme_marker and theme_marker.is_file() else ""
    if theme_config and theme_config.is_file():
        theme_text += "\n" + _read_text(theme_config)
    if "Ming-Mint" not in theme_text:
        errors.append(f"Installed {primary_user} profile does not select Ming-Mint")
    for launcher in REQUIRED_CANONICAL_DESKTOPS:
        path = root_path / "usr/share/applications" / launcher
        if path.is_symlink() or not path.is_file():
            errors.append(f"Installed canonical Ming desktop entry is missing: {launcher}")


def _validate_installed_admin(root_path: Path, errors: "list[str]") -> "tuple[str, str]":
    """The installed desktop must remain maintainable after the ISO is removed."""
    primary = _discover_primary_user(root_path)
    if primary is None:
        errors.append("Installed primary user account is missing or ambiguous")
        primary_user, primary_home = "", ""
    else:
        primary_user, primary_home = primary
    if not primary_user:
        primary_user = "user"
    if primary_user not in _group_members(root_path, "sudo"):
        errors.append("Installed primary user must belong to sudo group")
    if not _sudoers_allows_sudo_group(root_path):
        errors.append("Installed sudoers does not authorize the sudo group")
    for relative in REQUIRED_ADMIN_EXECUTABLES:
        path = root_path / relative
        if not path.is_file() or not os.access(path, os.X_OK):
            errors.append(f"Installed administrator executable is missing: {relative}")
    return primary_user, (primary[1] if primary is not None else "")


def _read_regular_at(directory_fd: int, name: str, relative: str) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(name, flags, dir_fd=directory_fd)
    except OSError as exc:
        raise TargetReceiptError(f"unsafe target path (cannot open): {relative}: {exc}") from exc
    try:
        metadata = os.fstat(descriptor)
        _validate_target_entry_metadata(relative, metadata, expect_directory=False)
        with os.fdopen(descriptor, "r", encoding="utf-8", errors="replace") as handle:
            descriptor = -1
            return handle.read()
    except TargetReceiptError:
        raise
    except OSError as exc:
        raise TargetReceiptError(f"cannot read target file {relative}: {exc}") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _fstab_without_root_entries(text: str) -> "list[str]":
    preserved: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        fields = stripped.split()
        if stripped and not stripped.startswith("#") and len(fields) >= 3 and fields[1] == "/":
            continue
        preserved.append(line)
    return preserved


def ensure_target_root_fstab(
    root: "Path | str", root_uuid: str, root_fstype: str, *, before_grub: bool = False
) -> None:
    """Atomically normalize target fstab without following target-side links."""
    if not UUID_PATTERN.fullmatch(root_uuid) or not root_fstype or root_fstype in {"overlay", "tmpfs", "squashfs"}:
        raise TargetReceiptError("authoritative root filesystem identity is invalid")
    root_path = validate_target_boundary(root, before_grub=before_grub)
    fstab_path = root_path / "etc/fstab"
    if os.name == "nt":
        original = _read_text(fstab_path)
        has_authoritative = False
        for fields in _fstab_entries(original):
            if fields[1] == "/":
                if fields[0] == f"UUID={root_uuid}" and fields[2] == root_fstype:
                    has_authoritative = True
        if has_authoritative and sum(1 for fields in _fstab_entries(original) if fields[1] == "/") == 1:
            return
        lines = _fstab_without_root_entries(original)
        content = "\n".join(lines) + ("\n" if lines else "")
        content += f"UUID={root_uuid} / {root_fstype} defaults 0 1\n"
        temporary = fstab_path.with_name(f".fstab.ming.{secrets.token_hex(8)}")
        try:
            with temporary.open("x", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, fstab_path)
        except OSError as exc:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise TargetReceiptError(f"cannot atomically replace target fstab: {exc}") from exc
        return

    root_fd = etc_fd = fstab_fd = temporary_fd = -1
    temporary_name = ""
    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        root_fd = os.open(root_path, directory_flags)
        etc_fd = os.open("etc", directory_flags, dir_fd=root_fd)
        original = _read_regular_at(etc_fd, "fstab", "etc/fstab")
        entries = list(_fstab_entries(original))
        has_authoritative = any(
            fields[1] == "/" and fields[0] == f"UUID={root_uuid}" and fields[2] == root_fstype
            for fields in entries
        )
        root_count = sum(1 for fields in entries if fields[1] == "/")
        if has_authoritative and root_count == 1:
            return
        preserved = _fstab_without_root_entries(original)
        content = "\n".join(preserved) + ("\n" if preserved else "")
        content += f"UUID={root_uuid} / {root_fstype} defaults 0 1\n"
        temporary_name = f".fstab.ming.{secrets.token_hex(8)}"
        temporary_fd = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=etc_fd,
        )
        os.write(temporary_fd, content.encode("utf-8"))
        os.fsync(temporary_fd)
        os.fchmod(temporary_fd, 0o644)
        os.close(temporary_fd)
        temporary_fd = -1
        os.replace(temporary_name, "fstab", src_dir_fd=etc_fd, dst_dir_fd=etc_fd)
        temporary_name = ""
        os.fsync(etc_fd)
    except TargetReceiptError:
        raise
    except OSError as exc:
        raise TargetReceiptError(f"cannot atomically replace target fstab: {exc}") from exc
    finally:
        if temporary_fd >= 0:
            os.close(temporary_fd)
        if temporary_name and etc_fd >= 0:
            try:
                os.unlink(temporary_name, dir_fd=etc_fd)
            except OSError:
                pass
        for descriptor in (fstab_fd, etc_fd, root_fd):
            if descriptor >= 0:
                os.close(descriptor)


def _validate_receipt_stat(path: Path, metadata: object) -> None:
    mode = getattr(metadata, "st_mode", 0)
    uid = getattr(metadata, "st_uid", -1)
    if not stat.S_ISREG(mode):
        raise TargetReceiptError(f"receipt is not a regular file: {path}")
    if uid != 0:
        raise TargetReceiptError(f"receipt is not root-owned: {path}")
    if mode & 0o077:
        raise TargetReceiptError(f"receipt permissions are broader than 0600: {path}")


def _ensure_receipt_directory(receipt_path: Path) -> None:
    try:
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        metadata = os.lstat(receipt_path.parent)
    except OSError as exc:
        raise TargetReceiptError(f"cannot prepare receipt directory: {exc}") from exc
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise TargetReceiptError("receipt directory is not a real directory")
    if metadata.st_uid != 0:
        raise TargetReceiptError("receipt directory is not root-owned")
    try:
        if metadata.st_mode & 0o077:
            os.chmod(receipt_path.parent, 0o700)
        final_metadata = os.lstat(receipt_path.parent)
    except OSError as exc:
        raise TargetReceiptError(f"cannot secure receipt directory: {exc}") from exc
    if final_metadata.st_mode & 0o077:
        raise TargetReceiptError("receipt directory permissions are unsafe")


def _attempt_path_for(receipt_path: "Path | str", attempt_path: "Path | str | None") -> Path:
    return Path(attempt_path) if attempt_path is not None else Path(receipt_path).with_name(
        TARGET_RECEIPT_ATTEMPT_PATH.name
    )


def _write_secure_json(path: Path, payload: Mapping[str, Any], *, label: str) -> None:
    descriptor = -1
    temporary_name = ""
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.stem}.", suffix=".json", dir=path.parent, text=True
        )
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        temporary_name = ""
        os.chmod(path, 0o600)
    except OSError as exc:
        raise TargetReceiptError(f"cannot atomically write {label}: {exc}") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if temporary_name:
            try:
                os.unlink(temporary_name)
            except OSError:
                pass


def _read_secure_json(
    path: Path,
    *,
    label: str,
    lstat_func: Callable[[Path], object],
    fstat_func: Callable[[int], object],
) -> "dict[str, Any]":
    try:
        _validate_receipt_stat(path, lstat_func(path))
    except OSError as exc:
        raise TargetReceiptError(f"cannot inspect {label}: {exc}") from exc
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise TargetReceiptError(f"cannot securely open {label}: {exc}") from exc
    try:
        _validate_receipt_stat(path, fstat_func(descriptor))
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            descriptor = -1
            payload = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise TargetReceiptError(f"{label} is malformed: {exc}") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if not isinstance(payload, dict):
        raise TargetReceiptError(f"{label} must be a JSON object")
    return payload


def _remove_current_target_receipt(
    path: Path, *, lstat_func: Callable[[Path], object] = os.lstat
) -> None:
    try:
        metadata = lstat_func(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise TargetReceiptError(f"cannot inspect previous target receipt: {exc}") from exc
    _validate_receipt_stat(path, metadata)
    try:
        os.unlink(path)
    except OSError as exc:
        raise TargetReceiptError(f"cannot clear previous target receipt: {exc}") from exc


def begin_target_receipt_attempt(
    *,
    receipt_path: "Path | str" = TARGET_RECEIPT_PATH,
    attempt_path: "Path | str | None" = None,
    nonce_factory: Callable[[int], str] = secrets.token_urlsafe,
    lstat_func: Callable[[Path], object] = os.lstat,
) -> "dict[str, Any]":
    """Clear prior target state and create a new root-only mount-attempt nonce."""
    path = Path(receipt_path)
    attempt = _attempt_path_for(path, attempt_path)
    if attempt.parent != path.parent:
        raise TargetReceiptError("target receipt attempt must stay in the receipt directory")
    _ensure_receipt_directory(path)
    _remove_current_target_receipt(path, lstat_func=lstat_func)
    nonce = nonce_factory(32)
    if not isinstance(nonce, str) or not NONCE_PATTERN.fullmatch(nonce):
        raise TargetReceiptError("target receipt attempt nonce is invalid")
    payload = {
        "schema": TARGET_RECEIPT_ATTEMPT_SCHEMA,
        "version": TARGET_RECEIPT_ATTEMPT_VERSION,
        "nonce": nonce,
    }
    _write_secure_json(attempt, payload, label="target receipt attempt")
    return payload


def _read_target_receipt_attempt(
    receipt_path: "Path | str",
    *,
    attempt_path: "Path | str | None",
    lstat_func: Callable[[Path], object],
    fstat_func: Callable[[int], object],
) -> "dict[str, Any]":
    attempt = _attempt_path_for(receipt_path, attempt_path)
    payload = _read_secure_json(
        attempt,
        label="target receipt attempt",
        lstat_func=lstat_func,
        fstat_func=fstat_func,
    )
    if set(payload) != {"schema", "version", "nonce"}:
        raise TargetReceiptError("target receipt attempt fields are incomplete or unexpected")
    if (
        payload.get("schema") != TARGET_RECEIPT_ATTEMPT_SCHEMA
        or payload.get("version") != TARGET_RECEIPT_ATTEMPT_VERSION
        or not isinstance(payload.get("nonce"), str)
        or not NONCE_PATTERN.fullmatch(payload["nonce"])
    ):
        raise TargetReceiptError("target receipt attempt is invalid")
    return payload


def capture_target_receipt(
    root_mount_point: "Path | str",
    *,
    receipt_path: "Path | str" = TARGET_RECEIPT_PATH,
    attempt_path: "Path | str | None" = None,
    mount_info_provider: "Callable[[Path], Mapping[str, Any]] | None" = None,
    lstat_func: Callable[[Path], object] = os.lstat,
    fstat_func: Callable[[int], object] = os.fstat,
) -> "dict[str, Any]":
    """Capture only Calamares globalstorage.rootMountPoint after mount."""
    target = _safe_path(str(root_mount_point), "rootMountPoint")
    path = Path(receipt_path)
    attempt = _read_target_receipt_attempt(
        path,
        attempt_path=attempt_path,
        lstat_func=lstat_func,
        fstat_func=fstat_func,
    )
    provider = mount_info_provider or _system_mount_info
    payload = {
        "schema": TARGET_RECEIPT_SCHEMA,
        "version": TARGET_RECEIPT_VERSION,
        "attempt_nonce": attempt["nonce"],
        **_validate_mount_info(target, provider(target)),
    }
    _ensure_receipt_directory(path)
    _write_secure_json(path, payload, label="target receipt")
    return payload


def read_target_receipt(
    receipt_path: "Path | str" = TARGET_RECEIPT_PATH,
    *,
    attempt_path: "Path | str | None" = None,
    mount_info_provider: "Callable[[Path], Mapping[str, Any]] | None" = None,
    lstat_func: Callable[[Path], object] = os.lstat,
    fstat_func: Callable[[int], object] = os.fstat,
) -> "dict[str, Any]":
    """Read root-only state and re-check every mount fact before use."""
    path = Path(receipt_path)
    payload = _read_secure_json(
        path,
        label="target receipt",
        lstat_func=lstat_func,
        fstat_func=fstat_func,
    )
    expected_keys = {
        "schema",
        "version",
        "attempt_nonce",
        "target",
        "canonical_target",
        "source",
        "canonical_source",
        "fstype",
        "uuid",
    }
    if set(payload) != expected_keys:
        raise TargetReceiptError("target receipt fields are incomplete or unexpected")
    if payload.get("schema") != TARGET_RECEIPT_SCHEMA or payload.get("version") != TARGET_RECEIPT_VERSION:
        raise TargetReceiptError("target receipt schema is unsupported")
    attempt = _read_target_receipt_attempt(
        path,
        attempt_path=attempt_path,
        lstat_func=lstat_func,
        fstat_func=fstat_func,
    )
    if payload.get("attempt_nonce") != attempt["nonce"]:
        raise TargetReceiptError("target receipt belongs to a previous mount attempt")
    target = _safe_path(payload.get("target"), "receipt target")
    canonical_target = _safe_path(payload.get("canonical_target"), "receipt canonical target")
    if target != canonical_target:
        raise TargetReceiptError("receipt target and canonical target differ")
    provider = mount_info_provider or _system_mount_info
    current = _validate_mount_info(target, provider(target))
    for field in ("target", "canonical_target", "source", "canonical_source", "fstype", "uuid"):
        if payload.get(field) != current[field]:
            raise TargetReceiptError(f"target receipt no longer matches mounted {field}")
    return {key: payload[key] for key in expected_keys}


def _fstab_entries(text: str) -> "Iterable[list[str]]":
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        fields = stripped.split()
        if len(fields) >= 3:
            yield fields


def _validate_blank_ab_storage(
    *,
    root_source: "str | None",
    firmware_efi: "bool | None",
    storage_info_provider: "Callable[[str], Mapping[str, Any]] | None",
    errors: "list[str]",
) -> None:
    if not root_source:
        return
    if firmware_efi is None:
        firmware_efi = _firmware_efi_detected()
    if storage_info_provider is None and (os.name == "nt" or shutil.which("lsblk") is None):
        return
    provider = storage_info_provider or _system_storage_info
    try:
        info = dict(provider(root_source))
    except Exception as exc:  # pragma: no cover - defensive for live hosts
        errors.append(f"Installed A/B storage contract cannot inspect target disk: {exc}")
        return
    if info.get("available") is False:
        errors.append("Installed A/B storage contract cannot inspect target disk")
        return
    table = str(info.get("partition_table", "")).casefold()
    if table and table != "gpt":
        errors.append("Installed A/B target disk must use GPT")
    if not firmware_efi and table == "gpt":
        bios_boot_parttype = str(info.get("bios_boot_parttype", "")).casefold()
        if bios_boot_parttype and bios_boot_parttype != BIOS_BOOT_PARTITION_GUID:
            errors.append("Installed BIOS/GPT A/B install is missing a BIOS Boot Partition")
        elif not info.get("bios_boot_present"):
            errors.append("Installed BIOS/GPT A/B install is missing a BIOS Boot Partition")


def _validate_legacy_mbr_storage(
    *,
    root_source: "str | None",
    storage_info_provider: "Callable[[str], Mapping[str, Any]] | None",
    errors: "list[str]",
) -> None:
    if not root_source:
        return
    if storage_info_provider is None and (os.name == "nt" or shutil.which("lsblk") is None):
        return
    provider = storage_info_provider or _system_storage_info
    try:
        info = dict(provider(root_source))
    except Exception as exc:  # pragma: no cover
        errors.append(f"Installed MBR storage contract cannot inspect target disk: {exc}")
        return
    if info.get("available") is False:
        errors.append("Installed MBR storage contract cannot inspect target disk")
        return
    table = str(info.get("partition_table", "")).casefold()
    if table not in {"dos", "msdos"}:
        errors.append("Installed legacy MBR target disk must use an msdos partition table")
    if table not in {"dos", "msdos"}:
        return
    root_number = info.get("root_partition_number")
    if root_number is None:
        errors.append("Installed legacy MBR root A partition number is unavailable")
    elif root_number != 2:
        errors.append("Installed legacy MBR root A must be partition 2")
    root_type = str(info.get("root_partition_type", "")).casefold()
    if not root_type:
        errors.append("Installed legacy MBR root A partition type is unavailable")
    elif root_type not in {"0x83", "83", "83h"}:
        errors.append("Installed legacy MBR root A must use DOS partition type 0x83")
    partitions = info.get("partitions")
    if not isinstance(partitions, list):
        errors.append("Installed legacy MBR partition type readback is unavailable")
    else:
        by_number = {
            item.get("number"): str(item.get("parttype", "")).casefold()
            for item in partitions
            if isinstance(item, Mapping)
        }
        if set(by_number) != {1, 2, 3, 4}:
            errors.append("Installed legacy MBR layout must contain exactly four primary partitions")
        for number in range(1, 5):
            parttype = by_number.get(number, "")
            if parttype not in {"0x83", "83", "83h"}:
                errors.append(f"Installed legacy MBR partition {number} must use DOS partition type 0x83")
                break
    if info.get("esp_present"):
        errors.append("Installed legacy MBR target disk must not contain an EFI System Partition")
    if info.get("bios_boot_present"):
        errors.append("Installed legacy MBR target disk must not contain a BIOS Boot Partition")


def _validate_legacy_mbr_install(
    root_path: Path,
    errors: "list[str]",
    *,
    root_source: "str | None" = None,
    expected_root_uuid: "str | None" = None,
    storage_info_provider: "Callable[[str], Mapping[str, Any]] | None" = None,
) -> None:
    entries = list(_fstab_entries(_read_text(root_path / "etc/fstab")))
    entries_by_mount: dict[str, list[list[str]]] = {}
    for fields in entries:
        entries_by_mount.setdefault(fields[1], []).append(fields)
    by_mount = {mountpoint: values[-1] for mountpoint, values in entries_by_mount.items()}
    for mountpoint in ("/boot", "/home"):
        if len(entries_by_mount.get(mountpoint, [])) > 1:
            errors.append(f"Installed legacy MBR fstab has duplicate {mountpoint} entries")
        fields = by_mount.get(mountpoint)
        if not fields:
            errors.append(f"Installed legacy MBR fstab is missing {mountpoint}")
        elif fields[2].casefold() not in {"ext2", "ext3", "ext4"}:
            errors.append(f"Installed legacy MBR {mountpoint} must use ext4-compatible filesystem")
    root_entries = entries_by_mount.get("/", [])
    if len(root_entries) != 1:
        errors.append("Installed legacy MBR fstab must contain exactly one root entry")
    try:
        slots = json.loads(_read_text(root_path / "etc/ming-update/slots.json"))
        if slots.get("schema") != 1 or slots.get("layout") != "ming-ab-v1":
            raise ValueError("invalid legacy MBR A/B layout")
        for slot in ("A", "B"):
            uuid = slots["slots"][slot]["uuid"]
            if not isinstance(uuid, str) or not FILESYSTEM_UUID_PATTERN.fullmatch(uuid):
                raise ValueError("invalid legacy MBR slot UUID")
        if expected_root_uuid and slots["slots"]["A"]["uuid"] != expected_root_uuid:
            errors.append("Installed legacy MBR slot A UUID does not match the authoritative receipt")
        for volume, mountpoint in (("boot", "/boot"), ("home", "/home")):
            volume_uuid = slots[volume]["uuid"]
            if not isinstance(volume_uuid, str) or not FILESYSTEM_UUID_PATTERN.fullmatch(volume_uuid):
                raise ValueError(f"invalid {volume} UUID")
            fields = by_mount.get(mountpoint)
            if fields and fields[0] != f"UUID={volume_uuid}":
                errors.append(f"Installed legacy MBR {mountpoint} source UUID does not match slots.json")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        errors.append("Installed legacy MBR system has no valid ming-ab-v1 layout")
    if entries_by_mount.get("/boot/efi"):
        errors.append("Installed legacy MBR fstab must not mount an EFI System Partition")
    for slot in ("A", "B"):
        for payload in ("vmlinuz", "initrd.img"):
            if not (root_path / "boot/ming-slots" / slot / payload).is_file():
                errors.append(f"Installed legacy MBR slot {slot} {payload} payload is missing")
    _validate_legacy_mbr_storage(
        root_source=root_source,
        storage_info_provider=storage_info_provider,
        errors=errors,
    )


def _validate_blank_ab_install(
    root_path: Path,
    errors: "list[str]",
    *,
    root_source: "str | None" = None,
    firmware_efi: "bool | None" = None,
    storage_info_provider: "Callable[[str], Mapping[str, Any]] | None" = None,
) -> None:
    entries = list(_fstab_entries(_read_text(root_path / "etc/fstab")))
    entries_by_mount: dict[str, list[list[str]]] = {}
    for fields in entries:
        entries_by_mount.setdefault(fields[1], []).append(fields)
    by_mount = {mountpoint: values[-1] for mountpoint, values in entries_by_mount.items()}
    required_mounts = {
        "/boot": {"ext2", "ext3", "ext4"},
        "/home": {"ext2", "ext3", "ext4", "xfs", "btrfs"},
        "/boot/efi": {"vfat", "fat", "fat32"},
    }
    for mountpoint, filesystems in required_mounts.items():
        mount_entries = entries_by_mount.get(mountpoint, [])
        if not mount_entries:
            errors.append(f"Installed A/B fstab is missing {mountpoint}")
            continue
        if len(mount_entries) != 1:
            errors.append(f"Installed A/B fstab has duplicate {mountpoint} entries")
            continue
        fields = mount_entries[0]
        if fields[2].casefold() not in filesystems:
            errors.append(
                f"Installed A/B {mountpoint} must use {', '.join(sorted(filesystems))}"
            )

    try:
        slots = json.loads(_read_text(root_path / "etc/ming-update/slots.json"))
        if slots.get("schema") != 1 or slots.get("layout") != "ming-ab-v1":
            raise ValueError("invalid A/B layout")
        for volume, mountpoint in (("boot", "/boot"), ("home", "/home")):
            expected_uuid = slots[volume]["uuid"]
            if not isinstance(expected_uuid, str) or not FILESYSTEM_UUID_PATTERN.fullmatch(expected_uuid):
                raise ValueError(f"invalid {volume} UUID")
            fields = by_mount.get(mountpoint)
            if fields and fields[0] != f"UUID={expected_uuid}":
                errors.append(f"Installed A/B {mountpoint} source UUID does not match slots.json")
        esp_fields = by_mount.get("/boot/efi")
        esp_uuid = esp_fields[0][5:] if esp_fields and esp_fields[0].startswith("UUID=") else ""
        if esp_fields and not (
            FILESYSTEM_UUID_PATTERN.fullmatch(esp_uuid)
            or FAT_FILESYSTEM_UUID_PATTERN.fullmatch(esp_uuid)
        ):
            errors.append("Installed A/B /boot/efi source must use a filesystem UUID")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        errors.append("Installed A/B boot/home UUID contract is missing or invalid")

    for slot in ("A", "B"):
        for payload in ("vmlinuz", "initrd.img"):
            if not (root_path / "boot/ming-slots" / slot / payload).is_file():
                errors.append(f"Installed A/B slot {slot} {payload} payload is missing")
    _validate_blank_ab_storage(
        root_source=root_source,
        firmware_efi=firmware_efi,
        storage_info_provider=storage_info_provider,
        errors=errors,
    )


def _grub_top_level_entries(text: str) -> "list[tuple[str, str]]":
    entries: list[tuple[str, str]] = []
    depth = 0
    pattern = re.compile(
        r"^\s*(menuentry|submenu)\s+(?P<quote>['\"])(?P<title>.*?)(?P=quote)(?:\s|$)"
    )
    for line in text.splitlines():
        match = pattern.match(line) if depth == 0 else None
        if match:
            entries.append((match.group(1), match.group("title")))
        depth = max(0, depth + line.count("{") - line.count("}"))
    return entries


def _final_grub_linux_entries(text: str) -> "list[tuple[str, list[str]]]":
    entries: list[tuple[str, list[str]]] = []
    pattern = re.compile(
        r"^\s*linux\s+(?P<path>/(?:vmlinuz|boot/vmlinuz[^\s]*|ming-slots/[AB]/vmlinuz))"
        r"(?:\s|$)"
    )
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            entries.append((match.group("path"), line.split()))
    return entries


def _read_final_ab_uuids(
    root_path: Path, expected_root_uuid: str, errors: "list[str]"
) -> "tuple[str | None, str | None]":
    try:
        slots = json.loads(_read_text(root_path / "etc/ming-update/slots.json"))
        slot_a_uuid = slots["slots"]["A"]["uuid"]
        slot_b_uuid = slots["slots"]["B"]["uuid"]
        if (
            slots.get("schema") != 1
            or slots.get("layout") != "ming-ab-v1"
            or not isinstance(slot_a_uuid, str)
            or not FILESYSTEM_UUID_PATTERN.fullmatch(slot_a_uuid)
            or not isinstance(slot_b_uuid, str)
            or not FILESYSTEM_UUID_PATTERN.fullmatch(slot_b_uuid)
            or slot_a_uuid != expected_root_uuid
            or slot_b_uuid == slot_a_uuid
        ):
            raise ValueError("invalid final A/B UUID contract")
        return slot_a_uuid, slot_b_uuid
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        errors.append("Final GRUB verification has no valid ming-ab-v1 UUID contract")
        return None, None


def _validate_final_grub(
    root_path: Path,
    errors: "list[str]",
    *,
    install_mode: str,
    expected_root_uuid: "str | None",
) -> None:
    grub_cfg = _read_text(root_path / "boot/grub/grub.cfg")
    if not grub_cfg:
        errors.append("Final grub.cfg is missing or empty")
        return
    if expected_root_uuid is None:
        errors.append("Final GRUB verification requires an authoritative root UUID")
        return
    if re.search(r"__MING_(?:ROOT|BOOT)[A-Z_]*UUID__", grub_cfg):
        errors.append("Final grub.cfg contains an unresolved UUID placeholder")
    if re.search(r"boot=live|ming\.installer=1|安装 Ming OS", grub_cfg):
        errors.append("Final grub.cfg contains Live installer arguments or labels")

    top_level = _grub_top_level_entries(grub_cfg)
    titles = [title for _kind, title in top_level]
    allowed_titles = {"Ming OS", "Ming OS 高级启动", "启动另一个系统"}
    if len(top_level) > 3:
        errors.append("Final grub.cfg has more than three top-level entries")
    if "Ming OS" not in titles or "Ming OS 高级启动" not in titles:
        errors.append("Final grub.cfg is missing the compact Ming OS top-level menu")
    if any(title not in allowed_titles for title in titles):
        errors.append("Final grub.cfg contains an unexpected top-level entry")
    if "启动另一个系统" in titles:
        trusted_chainloader = re.search(
            r"chainloader\s+\(\$esp\)/EFI/(?:Microsoft/Boot/bootmgfw\.efi|Linux/[^\s]+\.efi)",
            grub_cfg,
            re.IGNORECASE,
        )
        if (
            not trusted_chainloader
            or not re.search(r"search\s+--no-floppy\s+--fs-uuid\s+--set=esp\s+\S+", grub_cfg)
        ):
            errors.append("Final grub.cfg contains an untrusted other-system chainloader")

    slot_a_uuid: str | None = expected_root_uuid
    slot_b_uuid: str | None = None
    if install_mode in {"blank_ab", "legacy_mbr"}:
        slot_a_uuid, slot_b_uuid = _read_final_ab_uuids(
            root_path, expected_root_uuid, errors
        )

    linux_entries = _final_grub_linux_entries(grub_cfg)
    if not linux_entries:
        errors.append("Final grub.cfg has no Ming linux stanzas")
    slot_paths: set[str] = set()
    for path, fields in linux_entries:
        if path.startswith("/ming-slots/"):
            slot_paths.add(path)
        roots = [field for field in fields if field.startswith("root=")]
        if len(roots) != 1 or not roots[0].startswith("root=UUID="):
            errors.append("Final grub.cfg Ming stanza must contain exactly one root=UUID argument")
            continue
        expected = expected_root_uuid
        if path == "/ming-slots/A/vmlinuz":
            expected = slot_a_uuid
        elif path == "/ming-slots/B/vmlinuz":
            expected = slot_b_uuid
        if expected is None or roots[0] != f"root=UUID={expected}":
            errors.append("Final grub.cfg Ming stanza uses the wrong root UUID")

    if install_mode in {"blank_ab", "legacy_mbr"}:
        required = {
            "/ming-slots/A/vmlinuz",
            "/ming-slots/B/vmlinuz",
        }
        if not required.issubset(slot_paths):
            errors.append("Final grub.cfg is missing Ming A/B slot linux entries")
        for marker in (
            "/ming-slots/A/initrd.img",
            "/ming-slots/B/initrd.img",
        ):
            if marker not in grub_cfg:
                errors.append(f"Final grub.cfg is missing A/B slot payload {marker}")
    elif any(path.startswith("/ming-slots/") for path, _fields in linux_entries):
        errors.append("Final dual-boot grub.cfg contains false A/B slot state")


def _system_target(path: Path) -> str:
    if path.is_symlink():
        try:
            return os.readlink(path)
        except OSError:
            return ""
    return _read_text(path).strip()


def verify_installed(
    root: "Path | str | None",
    *,
    target_mode: str = "explicit",
    expected_root_uuid: "str | None" = None,
    expected_root_fstype: "str | None" = None,
    final_boot: bool = False,
    root_source: "str | None" = None,
    firmware_efi: "bool | None" = None,
    storage_info_provider: "Callable[[str], Mapping[str, Any]] | None" = None,
    require_desktop_profile: "bool | None" = None,
) -> "dict[str, Any]":
    requested_target = str(root or "")
    if root is None:
        return _result(
            ["Installed Calamares target root was not provided"],
            requested_target=requested_target,
            target="",
            target_mode=target_mode,
            default_target="non-graphical",
            display_manager="missing",
            desktop_session="incomplete",
        )
    try:
        root_path = validate_target_boundary(
            root, before_grub=target_mode == "receipt" and not final_boot,
        )
    except TargetReceiptError as exc:
        return _result(
            [str(exc)],
            requested_target=requested_target,
            target="",
            target_mode=target_mode,
            default_target="non-graphical",
            display_manager="missing",
            desktop_session="incomplete",
        )
    errors: list[str] = []
    root_entry_found = False
    authoritative_root_entry_found = False
    root_entry_count = 0
    for fields in _fstab_entries(_read_text(root_path / "etc/fstab")):
        joined = " ".join(fields).casefold()
        if any(marker in joined for marker in TEMPORARY_LIVE_MEDIA_MARKERS):
            errors.append("Installed fstab contains a temporary live-media or Ventoy path")
        if fields[1] == "/" and fields[2] not in {"tmpfs", "squashfs"}:
            root_entry_found = True
            root_entry_count += 1
            if (
                expected_root_uuid
                and fields[0] == f"UUID={expected_root_uuid}"
                and (expected_root_fstype is None or fields[2] == expected_root_fstype)
            ):
                authoritative_root_entry_found = True
    if not root_entry_found:
        errors.append("Installed fstab has no persistent root filesystem entry")
    elif root_entry_count != 1:
        errors.append("Installed fstab must contain exactly one persistent root filesystem entry")
    elif expected_root_uuid and not authoritative_root_entry_found:
        errors.append("Installed fstab root entry does not match the authoritative root UUID")
    install_mode = "blank_ab"
    major_ota = "ab_slot"
    try:
        mode_payload = _read_install_mode(
            root_path / "etc/ming-update/install-mode.json"
        )
    except TargetReceiptError as exc:
        errors.append(str(exc))
        mode_payload = None
    explicit_install_mode = mode_payload is not None
    if target_mode == "receipt" and mode_payload is None and not any(
        "install mode receipt" in error.casefold() for error in errors
    ):
        errors.append(
            "Receipt-bound installed verification requires an install mode receipt"
        )
    if explicit_install_mode:
        install_mode = mode_payload["mode"]
        major_ota = mode_payload["major_ota"]

    if explicit_install_mode and install_mode == "blank_ab":
        _validate_blank_ab_install(
            root_path,
            errors,
            root_source=root_source,
            firmware_efi=firmware_efi,
            storage_info_provider=storage_info_provider,
        )
    elif explicit_install_mode and install_mode == "legacy_mbr":
        _validate_legacy_mbr_install(
            root_path,
            errors,
            root_source=root_source,
            expected_root_uuid=expected_root_uuid,
            storage_info_provider=storage_info_provider,
        )

    if expected_root_uuid:
        grub_template = _read_text(root_path / "etc/grub.d/09_ming_os")
        if not grub_template:
            errors.append("Installed Ming GRUB template is missing after identity repair")
        elif re.search(r"__MING_(?:ROOT|BOOT)[A-Z_]*UUID__", grub_template):
            errors.append("Installed Ming GRUB template still contains an unresolved UUID placeholder")
        elif install_mode == "dual_boot_preserve":
            # A preserved dual-boot install deliberately has one root.  Any
            # A/B receipt or slot payload would falsely advertise major OTA.
            for relative in (
                "etc/ming-update/slots.json",
                "etc/ming-update/ota-ready",
                "etc/ming-ota-slot",
            ):
                try:
                    metadata = os.lstat(root_path / relative)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    errors.append(f"Installed dual-boot mode cannot inspect {relative}: {exc}")
                    continue
                # Any path with an A/B state name is invalid in preserved mode;
                # directories and special files must not evade the gate.
                errors.append("Installed dual-boot mode must not contain A/B state")
            expected = f"root=UUID={expected_root_uuid}"
            linux_lines = [
                (line.split()[1], line.split())
                for line in grub_template.splitlines()
                if re.match(r"^\s*linux\s+/(?:vmlinuz|boot/vmlinuz[^\s]*)(?:\s|$)", line)
            ]
            if not linux_lines:
                errors.append("Installed Ming GRUB template has no Ming linux stanza")
            for path, fields in linux_lines:
                if path.startswith("/ming-slots/"):
                    errors.append("Installed dual-boot GRUB must not contain A/B slot entries")
                    continue
                roots = [field for field in fields if field.startswith("root=")]
                if len(roots) != 1:
                    errors.append("Installed Ming GRUB template stanza must contain exactly one root UUID")
                elif roots != [expected]:
                    errors.append("Installed Ming GRUB template does not match the authoritative root UUID")
        else:
            slot_a_expected = None
            slot_b_expected = None
            try:
                slots = json.loads(_read_text(root_path / "etc/ming-update/slots.json"))
                if slots.get("schema") != 1 or slots.get("layout") != "ming-ab-v1":
                    raise ValueError("invalid A/B layout")
                if not isinstance(slots.get("slots"), dict) or set(slots["slots"]) != {"A", "B"}:
                    raise ValueError("invalid A/B slot set")
                slot_a_uuid = slots["slots"]["A"]["uuid"]
                slot_b_uuid = slots["slots"]["B"]["uuid"]
                if (
                    not isinstance(slot_a_uuid, str)
                    or not FILESYSTEM_UUID_PATTERN.fullmatch(slot_a_uuid)
                    or not isinstance(slot_b_uuid, str)
                    or not FILESYSTEM_UUID_PATTERN.fullmatch(slot_b_uuid)
                ):
                    raise ValueError("invalid A/B UUID")
                if slot_a_uuid != expected_root_uuid:
                    errors.append("Installed A/B layout slot A root UUID does not match the authoritative receipt")
                if slot_b_uuid == slot_a_uuid:
                    errors.append("Installed A/B layout slot UUIDs must be distinct")
                slot_a_expected = f"root=UUID={slot_a_uuid}"
                slot_b_expected = f"root=UUID={slot_b_uuid}"
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                errors.append("Installed system has no valid ming-ab-v1 layout")

            linux_lines = [
                (line.split()[1], line.split())
                for line in grub_template.splitlines()
                if re.match(
                    r"^\s*linux\s+/(?:vmlinuz|ming-slots/[AB]/vmlinuz)(?:\s|$)",
                    line,
                )
            ]
            expected = f"root=UUID={expected_root_uuid}"
            if not linux_lines:
                errors.append("Installed Ming GRUB template has no Ming linux stanza")
            slot_paths = {path for path, _fields in linux_lines if path.startswith("/ming-slots/")}
            for required_path in ("/ming-slots/A/vmlinuz", "/ming-slots/B/vmlinuz"):
                if required_path not in slot_paths:
                    errors.append(f"Installed Ming GRUB template is missing {required_path}")
            for path, fields in linux_lines:
                roots = [field for field in fields if field.startswith("root=")]
                if len(roots) != 1:
                    errors.append("Installed Ming GRUB template stanza must contain exactly one root UUID")
                    break
                if path == "/ming-slots/A/vmlinuz":
                    stanza_expected = slot_a_expected
                elif path == "/ming-slots/B/vmlinuz":
                    stanza_expected = slot_b_expected
                else:
                    stanza_expected = expected
                if stanza_expected is None or roots != [stanza_expected]:
                    if path == "/ming-slots/B/vmlinuz":
                        errors.append("Installed Ming GRUB template slot B root UUID does not match slots.json")
                    elif path == "/ming-slots/A/vmlinuz":
                        errors.append("Installed Ming GRUB template slot A root UUID does not match the authoritative receipt")
                    else:
                        errors.append("Installed Ming GRUB template does not match the authoritative root UUID")
                    break
    if final_boot:
        _validate_final_grub(
            root_path,
            errors,
            install_mode=install_mode,
            expected_root_uuid=expected_root_uuid,
        )
    default_target = _system_target(root_path / "etc/systemd/system/default.target")
    if "graphical.target" not in default_target:
        errors.append("Installed system default.target is not graphical.target")
    display_manager = _system_target(root_path / "etc/systemd/system/display-manager.service")
    if "lightdm.service" not in display_manager:
        errors.append("Installed system does not enable LightDM as display-manager.service")
    for relative in REQUIRED_DESKTOP_EXECUTABLES:
        path = root_path / relative
        if not path.is_file() or not os.access(path, os.X_OK):
            errors.append(f"Installed desktop executable is missing: {relative}")
    _validate_installed_packages(root_path, errors)
    for relative in REQUIRED_DESKTOP_FILES:
        if relative.startswith("home/user/"):
            # The user-specific healthcheck is validated against the account
            # discovered from the installed passwd/LightDM configuration.
            continue
        if not (root_path / relative).is_file():
            errors.append(f"Installed desktop file is missing: {relative}")
    primary_user, primary_home = _validate_installed_admin(root_path, errors)
    if require_desktop_profile is None:
        # Early receipt and final-boot checks can run before a user profile is
        # materialized in test or recovery targets. The Calamares installed
        # gate opts in explicitly once profile migration has completed.
        require_desktop_profile = False
    if require_desktop_profile and primary_user and primary_home:
        _validate_installed_profile(root_path, primary_user, primary_home, errors)
    autologin = _read_text(root_path / "etc/lightdm/lightdm.conf.d/60-ming-autologin.conf")
    if "autologin-session=xfce" not in autologin:
        errors.append("Installed LightDM configuration does not select the Xfce session")
    return _result(
        errors,
        requested_target=requested_target,
        target=str(root_path),
        target_mode=target_mode,
        install_mode=install_mode,
        major_ota=major_ota,
        default_target="graphical" if "graphical.target" in default_target else "non-graphical",
        display_manager="lightdm" if "lightdm.service" in display_manager else "missing",
        primary_user=primary_user,
        primary_home=primary_home,
        desktop_profile="ready" if require_desktop_profile and not errors else (
            "not_checked" if not require_desktop_profile else "incomplete"
        ),
        desktop_session="ready" if not errors else "incomplete",
    )


def verify_installed_from_receipt(
    receipt_path: "Path | str" = TARGET_RECEIPT_PATH,
    *,
    final_boot: bool = False,
    require_desktop_profile: bool = False,
    attempt_path: "Path | str | None" = None,
    mount_info_provider: "Callable[[Path], Mapping[str, Any]] | None" = None,
    firmware_efi: "bool | None" = None,
    storage_info_provider: "Callable[[str], Mapping[str, Any]] | None" = None,
    lstat_func: Callable[[Path], object] = os.lstat,
    fstat_func: Callable[[int], object] = os.fstat,
) -> "dict[str, Any]":
    receipt = read_target_receipt(
        receipt_path,
        attempt_path=attempt_path,
        mount_info_provider=mount_info_provider,
        lstat_func=lstat_func,
        fstat_func=fstat_func,
    )
    return verify_installed(
        receipt["canonical_target"],
        target_mode="receipt",
        expected_root_uuid=receipt["uuid"],
        expected_root_fstype=receipt["fstype"],
        final_boot=final_boot,
        root_source=receipt["canonical_source"],
        firmware_efi=firmware_efi,
        storage_info_provider=storage_info_provider,
        require_desktop_profile=require_desktop_profile,
    )


def main(argv: "list[str] | None" = None) -> int:
    # Calamares embeds the receipt verifier by absolute path; its Python
    # module search path does not include this CLI script's directory.
    from ming_argparse import add_required_subparsers

    parser = argparse.ArgumentParser(description="Verify Ming Calamares install contracts")
    commands = add_required_subparsers(parser, "command")
    live = commands.add_parser("live")
    live.add_argument("--root", default="/")
    live.add_argument("--source")
    installed = commands.add_parser("installed")
    installed.add_argument("target", nargs="?")
    installed.add_argument("--root")
    installed.add_argument("--receipt", action="store_true")
    installed.add_argument("--receipt-path", default=str(TARGET_RECEIPT_PATH))
    installed.add_argument("--final-boot", action="store_true")
    installed.add_argument("--require-desktop-profile", action="store_true")
    receipt = commands.add_parser("receipt")
    receipt.add_argument("--path", default=str(TARGET_RECEIPT_PATH))
    receipt.add_argument("--begin-attempt", action="store_true")
    receipt.add_argument(
        "--field",
        choices=("target", "canonical_target", "source", "canonical_source", "fstype", "uuid"),
    )
    boundary = commands.add_parser("boundary")
    boundary.add_argument("--target", required=True)
    boundary.add_argument("--before-grub", action="store_true")
    fstab = commands.add_parser("fstab")
    fstab.add_argument("--target", required=True)
    fstab.add_argument("--before-grub", action="store_true")
    fstab.add_argument("--uuid", required=True)
    fstab.add_argument("--fstype", required=True)
    args = parser.parse_args(argv)
    if args.command == "live":
        result = verify_live(args.root, args.source)
    elif args.command == "boundary":
        try:
            target = validate_target_boundary(args.target, before_grub=args.before_grub)
        except TargetReceiptError as exc:
            print(f"ERROR: installed target boundary rejected: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "target": str(target)}, sort_keys=True))
        return 0
    elif args.command == "fstab":
        try:
            ensure_target_root_fstab(
                args.target, args.uuid, args.fstype, before_grub=args.before_grub,
            )
        except TargetReceiptError as exc:
            print(f"ERROR: target fstab rejected: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "target": str(args.target)}, sort_keys=True))
        return 0
    elif args.command == "receipt":
        if args.begin_attempt:
            if args.field:
                print("ERROR: --begin-attempt cannot be combined with --field", file=sys.stderr)
                return 2
            try:
                payload = begin_target_receipt_attempt(receipt_path=args.path)
            except TargetReceiptError as exc:
                print(f"ERROR: cannot begin Calamares target receipt attempt: {exc}", file=sys.stderr)
                return 1
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0
        try:
            payload = read_target_receipt(args.path)
        except TargetReceiptError as exc:
            print(f"ERROR: authoritative Calamares target receipt rejected: {exc}", file=sys.stderr)
            return 1
        print(payload[args.field] if args.field else json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    elif args.receipt:
        try:
            result = verify_installed_from_receipt(
                args.receipt_path,
                final_boot=args.final_boot,
                require_desktop_profile=args.require_desktop_profile,
            )
        except TargetReceiptError as exc:
            result = _result(
                [f"Authoritative Calamares target receipt rejected: {exc}"],
                requested_target="",
                target="",
                target_mode="receipt",
                default_target="non-graphical",
                display_manager="missing",
                desktop_session="incomplete",
            )
    else:
        result = verify_installed(
            args.root or args.target,
            final_boot=args.final_boot,
            require_desktop_profile=args.require_desktop_profile,
        )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
