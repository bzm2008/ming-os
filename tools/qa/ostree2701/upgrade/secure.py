"""Pin enrolled OVMF, and fill only the disposable UEFI install's own ESP."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "secure-boot27"))
import measure

OVMF = Path("/usr/share/OVMF")
CODE = OVMF / "OVMF_CODE_4M.secboot.fd"
TEMPLATE = OVMF / "OVMF_VARS_4M.ms.fd"
BRANCH = "refs/heads/dot/2702-ostree-uefi-20270101"
GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
FILL = "/MINGQA-ESP-FULL.BIN"
MIB = 1024 * 1024
FLAGS = ["-global", "driver=cfi.pflash01,property=secure,value=on"]
SECURE_SESSION = {"SecureBoot": 1, "SetupMode": 0}
LOCKED = {"none [integrity] confidentiality", "none integrity [confidentiality]"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def setup(vm):
    require(vm.firmware == "uefi" and vm.proc is None and
            os.environ.get("GITHUB_REF") == BRANCH and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and vm.work.parent == Path("/tmp") and vm.work.resolve() == vm.work,
            "unexpected enrolled firmware test")
    vm.secure_module = sys.modules[__name__]
    vm.native_secure_boot = True
    vm.nvram = vm.work / "secure-uefi.fd"
    require(not vm.nvram.exists(), "not a fresh NVRAM")
    shutil.copyfile(TEMPLATE, vm.nvram)
    vm.flags = [*FLAGS, "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={CODE}",
                "-drive", f"if=pflash,unit=1,format=raw,file={vm.nvram}"]
    vm.enrollment = measure.enrollment(TEMPLATE)
    measure.check_enrollment(vm.enrollment)
    vm.report["enrolled_ovmf"] = {"code_sha256": measure.digest(CODE), "template_sha256": measure.digest(TEMPLATE),
                                  "protected_flash": True, "smm": True}
    vm.report["esp_lab"] = {"checks": {}}
    check_enrollment(vm)


def check_enrollment(vm):
    require(vm.proc is None or vm.proc.poll() == 0, "cannot check firmware in a running guest")
    real = measure.enrollment(vm.nvram)
    measure.check_enrollment(real)
    require(real["sha256"] == vm.enrollment["sha256"] and set(real["sha256"]) == {"PK", "KEK", "db", "dbx"},
            "firmware trust database changed")


def volumes(g, parts):
    disk, = g.list_devices()
    require(g.part_get_parttype(disk) == "gpt", "not a GPT UEFI install")
    esp, = [partition for partition in g.list_partitions() if g.vfs_type(partition) == "vfat"]
    match = re.fullmatch(re.escape(disk) + r"([1-9][0-9]?)", esp)
    require(esp not in parts.values() and match and g.part_get_gpt_type(disk, int(match[1])).lower() == GUID
            and 32*MIB <= g.blockdev_getsize64(esp) <= 1024*MIB, "unexpected EFI candidate")
    return esp


def boot_files(g):
    names = ["/EFI/Ming_OS/shimx64.efi", "/EFI/BOOT/BOOTX64.EFI",
             "/EFI/Ming_OS/grubx64.efi", "/EFI/BOOT/grubx64.efi",
             "/EFI/Ming_OS/mmx64.efi", "/EFI/BOOT/mmx64.efi",
             "/EFI/Ming_OS/grub.cfg", "/EFI/BOOT/grub.cfg"]
    return {name: g.checksum("sha256", name) for name in names}


def space(g):
    result = g.statvfs("/")
    return result["bavail"] * result["frsize"]


def pressure(vm):
    """Fill only the locally created FAT ESP, never a host /boot or real disk."""
    import observe
    check_enrollment(vm)
    with observe.appliance(vm, write=True) as (g, parts):
        esp = volumes(g, parts)
        # Independently bind each fallback and vendor file to installed,
        # signed packages; no arbitrary EFI app is pushed into the partition.
        g.mount_ro(parts["A"], "/")
        trusted = [g.checksum("sha256", path) for path in (
            "/usr/lib/shim/shimx64.efi.signed", "/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed",
            "/usr/lib/shim/mmx64.efi.signed")]
        g.umount_all()
        g.mount_ro(parts["boot"], "/")
        boot_bytes = space(g)
        g.umount_all()
        g.mount(esp, "/")
        hashes = boot_files(g)
        for pair, digest in zip((("Ming_OS/shimx64.efi", "BOOT/BOOTX64.EFI"),
                                 ("Ming_OS/grubx64.efi", "BOOT/grubx64.efi"),
                                 ("Ming_OS/mmx64.efi", "BOOT/mmx64.efi")), trusted):
            require(all(hashes["/EFI/" + name] == digest for name in pair), "signed EFI package mismatch")
        start = space(g)
        require(16*MIB <= start <= 1024*MIB and boot_bytes >= 128*MIB
                and not g.exists(FILL) and not g.is_symlink(FILL), "unexpected capacity or occupied test path")
        g.fill(0, start, FILL)
        g.sync()
        require(g.filesize(FILL) == start and space(g) == 0, "did not genuinely fill the ESP")
        require(boot_files(g) == hashes, "EFI assets changed")
        g.umount_all()
        vm.report["esp_lab"].update(
            initial_free=start, filled_free=0, ext4_boot_free=boot_bytes,
            files=hashes, digest_full=g.checksum_device("sha256", esp), checks={})
    observe.save(vm, "ESP-space-zero")


def audit(vm, stage, *, remove=False):
    import observe
    check_enrollment(vm)
    with observe.appliance(vm, write=remove) as (g, parts):
        esp = volumes(g, parts)
        report = vm.report["esp_lab"]
        raw = g.checksum_device("sha256", esp)
        (g.mount if remove else g.mount_ro)(esp, "/")
        require(g.filesize(FILL) == report["initial_free"] and space(g) == 0
                and boot_files(g) == report["files"], "EFI assets or full-disk fixture changed")
        report["checks"][stage] = dict(free=0, raw_sha256=raw, raw_unchanged=(raw == report["digest_full"]),
                                       protected_files_unchanged=True)
        if remove:
            g.rm(FILL)
            g.sync()
            require(not g.exists(FILL) and space(g) == report["initial_free"]
                    and boot_files(g) == report["files"], "filler removal not isolated")
            report["restored_free"] = space(g)
            report["test_file_removed"] = True
        g.umount_all()
    observe.save(vm, "ESP-check-" + stage)


def session(valid):
    return isinstance(valid, dict) and set(valid) == (set(SECURE_SESSION) | {"lockdown"}) \
        and all(type(valid[key]) is int and valid[key] == value for key, value in SECURE_SESSION.items()) \
        and valid["lockdown"] in LOCKED
