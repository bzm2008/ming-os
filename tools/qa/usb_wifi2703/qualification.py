"""Offline release-qualification predicate only. Never sends a USB command.

This is the promotion gate for a future exact per-device runtime dispatcher,
not a replacement for physical testing or runtime storage safety checks.
"""
import re

# Debian data contains the first three rules/configs; AIC requires a separate
# vendor-revision-specific recipe, driver ABI and legally redistributable FW.
REVIEWED_STORAGE = frozenset({"0bda:1a2b", "0cf3:20ff", "0e8d:2870"})
AIC_STORAGE = "a69c:5721"
ID = re.compile(r"[0-9a-f]{4}:[0-9a-f]{4}\Z")


def qualifies(record, image_kernel):
    """Fail closed on incomplete evidence; booleans must be literal true."""
    if not isinstance(record, dict) or not isinstance(image_kernel, str) or not image_kernel:
        return False
    storage, target = record.get("storage_id"), record.get("operational_id")
    if (not isinstance(storage, str) or storage not in REVIEWED_STORAGE | {AIC_STORAGE}
            or not isinstance(target, str) or not ID.fullmatch(target) or target == storage
            or target == "1111:1111" or target != record.get("reviewed_recipe_target_id")
            or (storage == "0e8d:2870" and target != "0e8d:7612")
            or (storage == "0cf3:20ff" and target != "0cf3:7010")
            or record.get("verified_kernel") != image_kernel):
        return False
    common = (
        "exact_revision_confirmed", "switch_recipe_reviewed", "driver_source_reviewed",
        "firmware_redistribution_reviewed", "driver_abi_verified",
        "module_signature_verified", "live_coldplug_passed", "live_hotplug_passed",
        "installed_reboot_passed", "installed_hotplug_passed", "scan_associate_dhcp_passed",
        "suspend_resume_passed", "installer_and_storage_protected", "no_repeat_switch",
        "signed_ota_upgrade_rollback_passed", "source_and_license_preserved",
    )
    if not all(record.get(key) is True for key in common):
        return False
    return storage != AIC_STORAGE or all(record.get(key) is True for key in (
        "aic_mcu_revision_confirmed", "aic_firmware_loader_matched",
        "aic_exact_usb_id_supported"))


if __name__ == "__main__":
    # The candidate contains no accepted radio record. No fabricated hardware
    # or simulated RF test may promote this driver to an enabled udev rule.
    raise SystemExit("qualification predicate only; no device operations")
