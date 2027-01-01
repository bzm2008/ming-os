"""Strict independent postflight for the exact disposable storage matrix."""
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan import REQUEST, select


def check(ok):
    if not ok:
        raise ValueError("incomplete storage evidence")


def require_flags(mapping, names):
    check(all(mapping.get(key) is True for key in names.split()))


def gate(rows, mode, firmware):
    check((mode, firmware) in (("storage", "uefi"), ("files", "bios"), ("cow", "bios"), ("cow", "uefi")))
    owner = rows("owner-handoff")
    require_flags(owner, "normal_login_card no_install_account_form issued_on_clean_boot entered_twice offline")
    check(owner["assigned_username"]=="ming")
    target = rows("storage-install-target")["device"]
    loader = rows("storage-boot-selection")
    summary = rows("storage-summary")
    check(loader["system_target"] == summary["system_target"] == target
          and loader["matched"] is True and summary["match"] is True)
    originals = rows("storage-before-hashes")["original"]
    check(set(originals) == {"blank", "windows", "legacy"})
    for name in ("storage-before-hashes", "storage-after-live-hashes", "storage-final-hashes"):
        item = rows(name)
        check(item["actual"] == item["original"] == originals and item["unchanged"] is True)
    if mode == "cow":
        receipt = rows("storage-independent-boot")
        require_flags(receipt, "passed disk_only_login secondary_disks_detached installer_detached")
        check(receipt["firmware"] == firmware and receipt["system_target"] == target
              and receipt["iso_sha256"] == rows("build")["iso_sha256"])
        for stage in ("after-live", "final"):
            records = rows("storage-logical-"+stage)
            check(set(records) == set(originals))
            for key, proof in records.items():
                require_flags(proof, "unchanged entire_device includes_sector_zero includes_partition_table_and_gaps")
                check(proof["compare_exit"] == 0 and proof["original_sha256"] == originals[key])
    elif mode == "storage":
        joined, absent, returned = (rows("storage-"+stage) for stage in ("joined", "absent", "returned"))
        require_flags(joined, "passed reserve_rejected usb_rejected managed_path_verified system_package_unchanged "
                      "app_noexec_refused directory_bound gpt_usb mbr_nvme ntfs_fat_exfat")
        check(joined["extra_delta_bytes"] > 0 and joined["package_copy_blocks"] > 0
              and joined["target_device"] != joined["home_device"])
        check(joined["cache_sha256"] == hashlib.sha256(bytes(range(256))*8192+b"ming-qa-storage").hexdigest())
        require_flags(rows("storage-cut"), "midwrite qemu_terminated")
        require_flags(absent, "passed no_naked_mount_writes app_offline_refused offline_rejected pending_preserved")
        require_flags(returned, "passed package_copy_rejoined sata crash_recovered uuid_rejoined app_confirmed "
                      "app_watermark_refused app_enospc_observed app_upgraded app_reconnected app_rollback app_uninstall "
                      "app_preferences_preserved app_no_home_copy")
        require_flags(rows("storage-readonly"), "passed existing_directory synthetic_hibr_header signature_locked")
        require_flags(rows("storage-firefox"), "tested loopback firefox_get secondary_device")
        check(returned["app_v1_sha256"] != returned["app_v2_sha256"] and
              returned["app_free_delta"] >= returned["app_bytes_allocated"] > 0 and
              returned["app_bytes_released"] >= returned["app_bytes_allocated"])
        check(rows("storage-application-mount")["device"] == returned["app_disk_dev"])
    else:
        files = rows("storage-gui")
        first, second = rows("storage-discovery-first"), rows("storage-discovery-restart")
        check(first["disks"]==4 and second["disks"]==5 and second["sata_ext4"] is True and first["sata_ext4"] is False)
        for stage in (first,second):
            check(stage["usb_gpt_parts"]==5 and stage["internal_nvme_mbr_parts"]==4 and stage["ntfs_count"]==3)
            require_flags(stage,"fat exfat encrypted_signature recovery_and_pool empty_disk")
        require_flags(files, "row_double_click association_unchanged returned_to_files text_verified_by_ocr")
        require_flags(files, "passed files_desktop ntfs vfat exfat ext4 hotplug sata bitlocker hibernation "
                      "dirty_unmounted_unknown nvme_exfat_premounted_readonly")
        check(files["readonly_mount_dialogs"] == 2 and files["content_sha256"] ==
              hashlib.sha256(b"Ming storage synthetic data - original content\r\n").hexdigest())
    return target


def main(folder, mode, firmware):
    def read(name):
        path = folder/(name+".json")
        check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024**2)
        return json.loads(path.read_bytes())

    data = select(REQUEST.read_bytes().decode("ascii"))
    check(dict(firmware=firmware, probe=mode) in json.loads(data["matrix"])["include"])
    build = read("build")
    check(build["version"] == "27.0.1" and build["source_commit"] == data["commit"]
          and build["iso_sha256"] == data["digest"] and build["iso_size"] == int(data["size"])
          and build["profile"] == "release-candidate" and build["release_eligible"] is True)
    check((folder/"passed.txt").is_file())
    target = gate(read, mode, firmware)
    if mode == "files":
        guard = read("storage-nvme-guard")
        require_flags(guard,"qmp_read_only whole_disk_hash_verified exfat_vfs_read_only after_hash_verified")
        check(guard["physical_media"] is False and type(guard["guest_namespace_ro"]) is bool
              and guard["whole_disk_sha256"] == read("storage-before-hashes")["original"]["legacy"])
    with (folder/"storage-verdict.json").open("x") as stream:
        json.dump(dict(firmware=firmware, probe=mode, image_run=data["image_run"], commit=data["commit"],
                       sha256=data["digest"], size=build["iso_size"], retry=data["retry"],
                       qa_run=os.environ["GITHUB_RUN_ID"], qa_commit=os.environ["GITHUB_SHA"],
                       passed=True, synthetic_only=True, target=target, physical_hardware=False), stream, indent=2)


if __name__ == "__main__":
    main(Path(sys.argv[1]), *sys.argv[2:])
