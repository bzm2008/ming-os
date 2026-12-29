"""Calamares on amd64 Live media, immediately before/after Debian grub-install.

The normal Debian installer writes the vendor entry and firmware record. The
generic Calamares fallback would put GRUB in the shim slot. Only a confirmed,
fresh guided A/B disk can receive a new fallback here. An existing ESP never
receives one. No entry point outside the Live installer, disk discovery, key
management, download, firmware variable or update operation in this module.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

VENDOR = "Ming_OS"
FILES = {
    "shimx64.efi": "usr/lib/shim/shimx64.efi.signed",
    "grubx64.efi": "usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed",
    "mmx64.efi": "usr/lib/shim/mmx64.efi.signed",
}
# Publish the firmware entry last. Never truncate a prior boot file.
EXTRA = (("grubx64.efi", "grubx64.efi"), ("mmx64.efi", "mmx64.efi"),
         ("grub.cfg", "grub.cfg"), ("shimx64.efi", "BOOTX64.EFI"))
RECEIPT = "efi-witness.json"


def require(ok):
    if not ok:
        raise ValueError("unverified installed boot chain")


def read(path, size=16 * 1024**2):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= size)
        data = stream.read(size + 1)
        require(len(data) == info.st_size)
        return data


def original_files(root, live):
    originals = {}
    for name, source in FILES.items():
        installed = read(root / source)
        require(installed == read(live / source) and installed[:2] == b"MZ")
        originals[name] = installed
    return originals


def directory(parent, name):
    require(parent.is_dir() and parent.resolve(strict=True) == parent)
    names = [item for item in parent.iterdir() if item.name.casefold() == name.casefold()]
    require(len(names) <= 1)
    if not names:
        return None
    path = names[0]
    require(path.is_dir() and path.resolve(strict=True) == path and path.stat().st_dev == parent.stat().st_dev)
    return path


def path_on_esp(esp, name):
    efi = directory(esp, "EFI")
    return directory(efi, name) if efi else None


def witness(esp, policy):
    require(policy in ("blank_ab", "dual_boot_preserve"))
    fallback = path_on_esp(esp, "BOOT")
    preserved = {}
    if fallback:
        # Calamares itself may create the empty directory. The presence
        # of an empty directory is not evidence that this is a clean ESP.
        if policy == "blank_ab":
            require(not any(fallback.iterdir()))
        else:
            for _, name in EXTRA:
                path = fallback / name
                if os.path.lexists(path):
                    preserved[name] = hashlib.sha256(read(path)).hexdigest()
    info = esp.stat()
    return dict(policy=policy, dev=info.st_dev, ino=info.st_ino, fallback=preserved)


def vendor_files(esp, expected, uuid):
    vendor = path_on_esp(esp, VENDOR)
    require(vendor is not None)
    files = {name: read(vendor / name) for name in FILES}
    require(files == expected)
    cfg = read(vendor / "grub.cfg", 64 * 1024)
    # Require the loader stub to refer to this installation's /boot. An
    # installed program can never be a successful check of the optical menu.
    require(re.fullmatch(r"[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}", uuid)
            and uuid.lower().encode("ascii") in cfg.lower()
            and b"configfile" in cfg and b"grub.cfg" in cfg and b"boot=live" not in cfg)
    files["grub.cfg"] = cfg
    return files


def publish(esp, files, before):
    require(before["policy"] == "blank_ab" and witness(esp, "blank_ab") == before)
    efi = directory(esp, "EFI")
    require(efi and set(files) == set(FILES) | {"grub.cfg"})
    folder = directory(efi, "BOOT")
    if not folder:
        (efi / "BOOT").mkdir()
        folder = directory(efi, "BOOT")
    require(folder and not any(folder.iterdir()))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    handle = os.open(folder, flags)
    try:
        require(os.fstat(handle).st_dev == before["dev"] and os.path.samestat(os.fstat(handle), folder.stat()))
        for source, name in EXTRA:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=handle)
            with os.fdopen(fd, "wb") as stream:
                stream.write(files[source])
                stream.flush()
                os.fsync(stream.fileno())
            require(read(folder / name) == files[source])
        os.fsync(handle)
    finally:
        os.close(handle)


def save(state, record):
    fd, tmp = tempfile.mkstemp(prefix=".efi-", dir=str(state))
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, state / RECEIPT)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def check(stage, policy, storage):
    require(stage in ("before", "after") and os.geteuid() == 0)
    state = policy["recheck"]()
    policy["verify_mounted"](storage, state)
    if not Path("/sys/firmware/efi").is_dir():
        require(state["policy"] in ("legacy_mbr", "dual_boot_preserve") and storage.value("firmwareType") != "efi")
        return
    require(storage.value("firmwareType") == "efi" and storage.value("efiSystemPartition") == "/boot/efi")
    root = Path(storage.value("rootMountPoint"))
    esp = root / "boot/efi"
    boot = root / "boot" if os.path.ismount(root / "boot") else root
    require(boot == root / "boot" or state["policy"] == "dual_boot_preserve")
    require(root != Path("/") and root.resolve(strict=True) == root and os.path.ismount(esp))
    def field(name, path):
        return subprocess.check_output(["/usr/bin/findmnt", "-nro", name, "--mountpoint", str(path)],
                                       universal_newlines=True, timeout=8).strip()
    require(field("FSTYPE", esp) == "vfat")
    uuid = field("UUID", boot)
    originals = original_files(root, Path("/"))
    record = witness(esp, state["policy"])
    record.update(boot=uuid, diskseq=state["seq"])
    if stage == "before":
        require(path_on_esp(esp, VENDOR) is None)
        save(policy["STATE"], record)
        return
    original = policy["_read"](RECEIPT)
    require(record == original)
    files = vendor_files(esp, originals, uuid)
    # Revalidate original drive identity and all mount parents just before
    # creating an independent fallback. A shared ESP keeps its original path.
    require(policy["recheck"]() == state)
    policy["verify_mounted"](storage, state)
    if state["policy"] == "blank_ab":
        publish(esp, files, {k: record[k] for k in ("policy", "dev", "ino", "fallback")})
