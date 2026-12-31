"""UI-to-disk UEFI preservation acceptance with two bootable Linux controls.

Only the KVM test VM's requested ext4 volume and the Ming-specific contents of
its already-existing ESP may change. Every disk is lab-created; no signing,
remote boot or release publication occurs.
"""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manual import GIB, MIB, Lab, PINS, guestfs, host, image, ocr, require
import manual_install
from old_linux_control import GRUB, MOUNT, PRIMARY, RAM, SECONDARY, install_control, make_payload

SECONDARY_BYTES = 512 * MIB
ESP_TYPE = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
BRANCH = "refs/heads/dot/2702-installer-accept-20270101"
# Foreground-only text masks from the manually reviewed 52999638983
# manual-target.png. Quantizing to black/white avoids theme background
# variance. Bind exact drive, filesystem labels and both device names.
DRIVE_SELECTOR = ((416, 79, 574, 101), "84c9eb3473486d43c1544d48b0455b10600c9fbd1976708aad4779e8f7a3f8f8")
ROW_LABELS = {
    1: (225, (350, 218, 414, 233), "3e1f6909c1b4e050f79444e02751a47756eb698c5e8e3733a0cf9465fb66fecd",
        (943, 218, 1031, 233), "208945fd7764acb9905e9d12ea22bbdc86fa63d36233633e464761fa63b54884", "fat32"),
    3: (265, (350, 258, 414, 273), "5987f1de3b318b6e76be3f01a90ae2fbb8b688375cd474cd89365b69f005f166",
        (943, 258, 1031, 273), "6fde159e87c3654a39942bb6241190dd29c606486efc982b6ed6775adf408a3b", "ext4"),
}


def text_mask(frame, box):
    return hashlib.sha256(frame.crop(box).convert("L").point(lambda x: 0 if x < 100 else 255).tobytes()).hexdigest()


def reviewed_row(frame, part):
    y, device, device_digest, label, label_digest, _ = ROW_LABELS[part]
    selector, selector_digest = DRIVE_SELECTOR
    return y if (text_mask(frame, selector) == selector_digest and text_mask(frame, device) == device_digest
                 and text_mask(frame, label) == label_digest) else None


def accept_editor(vm, part):
    import re
    import time
    require(part in ROW_LABELS, "only the approved synthetic ESP or ext4 row may be edited")
    observed = time.monotonic() + 20
    while time.monotonic() < observed:
        snapshot = image(vm, f"manual-target-{part}")
        y = reviewed_row(snapshot, part)
        if y:
            break
        time.sleep(.4)
    else:
        raise RuntimeError(f"reviewed exact /dev/vda{part} device and fixture label are not visible")
    vm.click(500, y)
    selected = image(vm, f"manual-edit-{part}")
    require(all(r < 100 and 95 < g < 175 and b > 155 for r, g, b in
                (selected.getpixel((480, y)), selected.getpixel((760, y)))), "intended explicit row is not highlighted")
    dark = sum(max(c) < 70 for c in selected.crop((996, 512, 1040, 528)).getdata())
    require(dark >= 18, "reviewed Edit control is disabled")
    vm.click(1017, 520)
    vm.wait(f"existing-root-editor-{part}", r"编辑.*分区|EditExistingPartition|格式化|FormatPartition", 20, 1)
    dialog = image(vm, f"existing-root-editor-{part}")
    words = "".join(ocr(dialog, (343, 150, 952, 656), "chi_sim+eng", p, 2) for p in (6, 11))
    require(re.search("挂载[点點]|MountPoint", words) and re.search("保留|Keep|格式化|Format", words, re.I)
            and ROW_LABELS[part][-1] in words.lower(), f"unexpected existing /dev/vda{part} dialog")
    vm.report[f"reviewed_vda{part}_editor"] = True


def format_partition(g, volume, kind, label, marker):
    g.mkfs(kind, volume)
    g.set_label(volume, label)
    g.mount(volume, "/")
    g.write("/never-touch-" + marker, ("offline partition probe " + marker + "\n").encode("ascii"))
    g.umount_all()


def make_fixture(vm):
    vm.secondary_bytes = SECONDARY_BYTES
    vm.disposable_other = vm.work / "other.qcow2"
    require(vm.work.parent == Path("/tmp") and vm.work.resolve() == vm.work and vm.work.stat().st_mode & 0o777 == 0o700,
            "unexpected fixture directory")
    original = [vm.work / "base.qcow2", vm.work / "other-base.qcow2"]
    for d, n in zip(original, (48 * GIB, SECONDARY_BYTES), strict=True):
        host(["qemu-img", "create", "-f", "qcow2", str(d), str(n)], 15)
    g = guestfs.GuestFS(python_return_dict=True)
    payload = make_payload(vm.work)
    vm.report["control_build"] = payload[-1]
    try:
        for d in original:
            g.add_drive_opts(str(d), format="qcow2")
        g.launch()
        primary, secondary = g.list_devices()
        require([g.blockdev_getsize64(dev) for dev in (primary, secondary)] == [48 * GIB, SECONDARY_BYTES],
                "exact fixture capacities")
        for dev, boundaries in (
            (primary, (1, 513, 6657, 27137, 35329)),
            (secondary, (1, 97, 500)),
        ):
            sector = g.blockdev_getss(dev)
            require(sector == 512, "only QEMU's reviewed 512 logical sector geometry")
            g.part_init(dev, "gpt")
            for start, end in zip(boundaries, boundaries[1:]):
                g.part_add(dev, "p", start * MIB // sector, end * MIB // sector - 1)
            g.part_set_gpt_type(dev, 1, ESP_TYPE)
        rows = (
            ("vfat", "OLDBOOT", "firmware"), ("ext4", "OLDLINUX2702", "old-os"),
            ("ext4", "ROOTQA2702", "destination"), ("ext4", "OLDDATA2702", "same-disk-data"),
            ("vfat", "EXTRAESP", "other-disk-firmware"), ("ext4", "SECONDARYQA", "other-disk-data"),
        )
        vols = g.list_partitions()
        require(len(vols) == len(rows), "fixture partition count")
        for i, (volume, (kind, label, marker)) in enumerate(zip(vols, rows, strict=True)):
            g.part_set_name(primary if i < 4 else secondary, i + 1 if i < 4 else i - 3, label)
            format_partition(g, volume, kind, label, marker)
        g.mount(vols[1], "/")
        g.mkdir("/etc")
        g.write("/etc/os-release", b'NAME="Fixture Linux"\nID=fixture\nPRETTY_NAME="Fixture Linux 1"\n')
        g.umount_all()
        install_control(g, vols[0], vols[1], vm.work, payload)
        install_control(g, vols[4], vols[5], vm.work, payload, secondary=True)
    finally:
        g.close()
    for src, dest in zip(original, (vm.disk, vm.disposable_other), strict=True):
        require(src.parent == dest.parent == vm.work and not src.is_symlink() and not dest.is_symlink(), "bad lens")
        host(["qemu-img", "convert", "-f", "qcow2", "-O", "qcow2", str(src), str(dest)], 90)
    return original


def boot_control(vm, phase, target, marker):
    """Fresh OVMF, its own read-only disk only; no ISO, NIC or other root."""
    require(phase in ("primary-before", "secondary-before", "primary-after", "secondary-after")
            and target in (vm.disk, vm.disposable_other)
            and target.parent == vm.work and target.resolve() == target and target.is_file()
            and target.stat().st_nlink == 1, "unexpected independent boot disk")
    serial = vm.work / (phase + ".serial")
    nvram = vm.work / (phase + ".fd")
    shutil.copyfile("/usr/share/OVMF/OVMF_VARS_4M.fd", nvram)
    command = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "1536",
               "-smp", "2", "-display", "none", "-nic", "none", "-no-reboot", "-monitor", "none",
               "-drive", "if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
               "-drive", f"if=pflash,format=raw,unit=1,file={nvram}",
               "-drive", f"file={target},if=none,format=qcow2,readonly=on,id=control",
               "-device", "virtio-blk-pci,drive=control,bootindex=1",
               "-serial", f"file:{serial}", "-boot", "strict=on"]
    try:
        proc = subprocess.run(command, stdin=subprocess.DEVNULL, timeout=65)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        code = None
    data = serial.read_bytes() if serial.exists() else b""
    signatures = [GRUB, RAM, MOUNT, marker]
    # Only allowlisted markers and the stage booleans leave the VM.
    seen = [text in data for text in signatures]
    vm.report[phase] = dict(single_disk_only=True, disk_readonly=True, media_detached=True, nic="none",
                           clean_exit=code == 0, grub=seen[0], initramfs=seen[1], ext4_mount=seen[2],
                           intended_root=seen[3])
    if code != 0 or not all(seen):
        # Synthetic boot logs contain no user input. Print a bounded tail to
        # locate the failure, but do not save the raw console as an artifact.
        print(f"{phase} diagnostics:", data[-2500:].decode("utf-8", "replace"), flush=True)
    require(code == 0 and all(seen) and [data.index(s) for s in signatures] ==
            sorted(data.index(s) for s in signatures), f"{phase}: boot control failed before proving the old root")
    print(f"{phase}: independent disk-only Linux boot and intended ext4 root confirmed", flush=True)


def inspect(primary, secondary, installed):
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        for d in (primary, secondary):
            g.add_drive_opts(str(d), readonly=1, format="qcow2")
        g.launch()
        main_disk, second_disk = g.list_devices()
        esp, oldroot, root, userdata, _, _ = g.list_partitions()
        saved = dict(
            whole_secondary_sha256=g.checksum_device("sha256", second_disk),
            primary_old_root_sha256=g.checksum_device("sha256", oldroot),
            primary_user_data_sha256=g.checksum_device("sha256", userdata),
            primary_start_metadata_sha256=hashlib.sha256(g.pread_device(main_disk, MIB, 0)).hexdigest(),
            primary_end_metadata_sha256=hashlib.sha256(
                g.pread_device(main_disk, MIB, g.blockdev_getsize64(main_disk) - MIB)).hexdigest(),
            primary_partitions=g.part_list(main_disk), root_uuid=g.vfs_uuid(root), esp_uuid=g.vfs_uuid(esp),
        )
        g.mount_ro(esp, "/")
        names = ("/EFI/BOOT/BOOTX64.EFI", "/EFI/Old_Linux/Old.efi", "/EFI/Old_Linux/vmlinuz",
                 "/EFI/Old_Linux/initrd.img", "/never-touch-firmware")
        saved["old_efi_files"] = {f: g.checksum("sha256", f) for f in names}
        saved["ming_efi_loader"] = g.is_file("/EFI/Ming_OS/grubx64.efi") or g.is_file("/EFI/MingOS/grubx64.efi")
        g.umount_all()
        g.mount_ro(root, "/")
        saved["old_target_marker"] = g.is_file("/never-touch-destination")
        if installed:
            mode = json.loads(g.read_file("/etc/ming-update/install-mode.json"))
            require(mode["mode"] == "dual_boot_preserve" and mode["major_ota"] == "disabled_dual_boot"
                    and not g.is_file("/etc/ming-update/slots.json"), "wrong updater mode after manual installation")
            cfg = g.read_file("/boot/grub/grub.cfg")
            require(f"root=UUID={saved['root_uuid']}".encode() in cfg, "new GRUB does not use selected root")
            fstab = [line.split() for line in g.read_file("/etc/fstab").decode().splitlines()
                     if line.strip() and not line.lstrip().startswith("#")]
            expected_mounts = {"/": saved["root_uuid"], "/boot/efi": saved["esp_uuid"]}
            require(all(sum(1 for row in fstab if len(row) >= 2 and row[0] == "UUID=" + uuid and row[1] == point) == 1
                        for point, uuid in expected_mounts.items()), "unexpected installed mounts")
            saved["installed_mode"] = mode["mode"]
        return saved
    finally:
        g.close()


def main():
    temp = Path(sys.argv[1])
    require(temp == Path("/home/runner/work/_temp") and temp.resolve() == temp and __debug__
            and sys.flags.isolated and sys.platform == "linux" and os.geteuid() == 0
            and os.environ.get("CI") == "true" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os" and os.environ.get("GITHUB_REF") == BRANCH
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and socket.if_nameindex() == [(1, "lo")]
            and Path("/dev/kvm").is_char_device(), "isolated runner host required")
    require(sys.argv[2:] in ([], ["--old-controls-only"]), "unknown lab mode")
    baseline_only = sys.argv[2:] == ["--old-controls-only"]
    iso = receipt = None
    if not baseline_only:
        src = temp / "floor-remaster"
        iso = src / "ming-os-27.0.1-amd64.iso"
        receipt = json.loads((src / "receipt.json").read_bytes())
        require(iso.is_file() and not iso.is_symlink() and receipt["qa_only"] and not receipt["release_authorized"]
                and receipt["base_iso_sha256"] == PINS["release"][2] and receipt["qa_source"] == os.environ.get("GITHUB_SHA")
                and receipt["original_efi_kernel_initrd_readback"], "untethered test media")
        with iso.open("rb") as src_file:
            require(hashlib.file_digest(src_file, "sha256").hexdigest() == receipt["remastered_sha256"], "wrong media hash")
    proof = temp / ("manual-control-preflight" if baseline_only else "manual-install")
    proof.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ming27-manual-accept-") as scratch:
        work = Path(scratch)
        private = work / "private"
        private.mkdir(mode=0o700)
        vm = Lab(work, private, "uefi")
        vm.report = dict(passed=False, qa_only=True, physical_hardware=False, source=receipt,
                         summary_only_explicit_root=False, old_controls_only=baseline_only)
        vm.interaction_check = False
        try:
            _, original_secondary = make_fixture(vm)
            boot_control(vm, "primary-before", vm.disk, PRIMARY)
            boot_control(vm, "secondary-before", vm.disposable_other, SECONDARY)
            if baseline_only:
                vm.report["passed"] = True
                return
            before = vm.report["before"] = inspect(vm.disk, vm.disposable_other, False)
            with patch.object(manual_install, "editor", accept_editor):
                manual_install.install(vm, iso)
            after = vm.report["after"] = inspect(vm.disk, vm.disposable_other, True)
            fields = ("whole_secondary_sha256", "primary_old_root_sha256", "primary_user_data_sha256",
                      "primary_start_metadata_sha256", "primary_end_metadata_sha256", "primary_partitions",
                      "old_efi_files", "esp_uuid")
            vm.report["matching_untouched_fields"] = {key: before[key] == after[key] for key in fields}
            require(all(vm.report["matching_untouched_fields"].values()), "unexpected write outside requested ext4/shared EFI")
            host(["qemu-img", "compare", "-f", "qcow2", "-F", "qcow2",
                  str(original_secondary), str(vm.disposable_other)], 95)
            vm.report["independent_disk_bytewise_identical"] = True
            require(before["old_target_marker"] and not after["old_target_marker"]
                    and before["root_uuid"] != after["root_uuid"]
                    and not before["ming_efi_loader"] and after["ming_efi_loader"],
                    "expected explicit ext4 format and dedicated Ming EFI loader were not observed")
            vm.report["deliberate_changes_correct"] = True
            boot_control(vm, "primary-after", vm.disk, PRIMARY)
            boot_control(vm, "secondary-after", vm.disposable_other, SECONDARY)
            vm.report["passed"] = vm.report.get("new_linux_disk_only_login") is True
        except Exception as exc:
            vm.report["error"] = str(exc)
            raise
        finally:
            vm.stop()
            for name in ("choice-preserve", "manual-action", "manual-next", "manual-target-1", "manual-target-3",
                         "manual-edit-1", "manual-edit-3", "existing-root-editor-1", "existing-root-editor-3",
                         "esp-keep", "target-format-warning", "selected-layout",
                         "manual-summary", "finished", "desktop"):
                image = private / (name + ".png")
                if image.is_file():
                    shutil.copyfile(image, proof / image.name)
            (proof / "report.json").write_text(json.dumps(vm.report, ensure_ascii=False, indent=2) + "\n")
    require(vm.report["passed"], "manual preservation acceptance incomplete")


if __name__ == "__main__":
    main()
