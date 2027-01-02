"""Small, synthetic partition *files*. No host block devices, loop or mounts.

The only outputs are O_EXCL files below the current private CI scratch
directory. No filesystem writer is ever given a disk device or disk image.
The assembled disk images are solely attached to the guest as read-only.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

MIB = 1024 ** 2
SIZES = {"windows": 128, "legacy": 80, "blank": 48}
TEXT = b"Ming storage synthetic data - original content\r\n"
EXTENDED_MIB = 216
# Public 11-byte filesystem signature only, as recognized by libblkid.
# No keys, encrypted payload, decryption, or valid encrypted metadata.
LOCKED_SIGNATURE = b"\xeb\x52\x90-FVE-FS-"
INTEGRATION_01 = "49a7523fac54e09456107caeb4c2c6de1ddf2771"


def extended_diagnostics(build):
    return (build.get("profile") == "release-candidate" and build.get("version") in ("27.0.0", "27.0.1", "27.0.2")
            and build["source_commit"] != INTEGRATION_01)


def features(commit, browser_present):
    # Only the exact first candidate predates managed downloads, marker
    # binding, and scratch routing. Missing files on a later image must fail.
    if commit == INTEGRATION_01:
        check(not browser_present)
        return False
    check(re.fullmatch("[0-9a-f]{40}", commit) and browser_present)
    return True


def check(ok):
    if not ok:
        raise ValueError("unexpected storage media")


def _regular(path, size):
    info = path.lstat()
    check(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
          and info.st_nlink == 1 and info.st_uid == os.geteuid() and info.st_size == size)


def _new(path, size):
    with path.open("xb") as stream:
        stream.truncate(size)
    _regular(path, size)


def _run(command, stdin=b""):
    return subprocess.run(command, input=stdin, check=True, timeout=35,
                          stdout=subprocess.PIPE).stdout


def files_lane():
    if "MING_STORAGE_2702" in os.environ:
        from storage_files2702 import host
        host()
        return True
    return os.environ.get("MING_STORAGE_2701") == "files"


def _seed_exfat(path):
    """Only the new standalone exFAT blob in a private, offline appliance."""
    import guestfs
    _private_ci(path.parent.parent)
    _regular(path, 64*MIB)
    check(path.name == "exfat.part" and files_lane() and os.environ.get("LIBGUESTFS_BACKEND") == "direct")
    if "MING_STORAGE_2702" not in os.environ:
        check(os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-0-1")
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.set_backend("direct")
        g.set_network(False)
        g.add_drive_opts(str(path), format="raw", readonly=False)
        g.launch()
        device, = g.list_devices()
        check(not g.list_partitions() and g.blockdev_getsize64(device) == 64*MIB
              and g.vfs_type(device) == "exfat")
        g.mount_options("nodev,nosuid,noexec", device, "/")
        check(not g.ls("/"))
        g.write("/Evidence.txt", TEXT)
        g.sync()
        check(g.read_file("/Evidence.txt") == TEXT)
        g.umount_all()
        g.shutdown()
    finally:
        g.close()
    _regular(path, 64*MIB)


def _partition(work, fs, size):
    path = work / (fs + ".part")
    _new(path, size*MIB)
    sample = work / "Evidence.txt"
    # These are newly created standalone data blobs, never a whole disk.
    # No physical or existing partition is selected or modified.
    if fs == "ntfs":
        _run(["mkntfs", "-Q", "-F", "-s", "512", "-L", "Archive", str(path)])
        _run(["ntfscp", str(path), str(sample), "/Evidence.txt"])
        check(_run(["ntfscat", str(path), "/Evidence.txt"]) == TEXT)
        # A header marker only. No Windows software, user memory or actual
        # suspended state. Never call a read-write probe or repair tool.
        signature = work / "header.bin"
        with signature.open("xb") as stream:
            stream.write(b"HIBR" + bytes(4092))
        _run(["ntfscp", str(path), str(signature), "/hiberfil.sys"])
        check(_run(["ntfscat", str(path), "/hiberfil.sys"]) == signature.read_bytes())
    elif fs == "vfat":
        _run(["mformat", "-i", str(path), "-v", "Public", "::"])
        _run(["mcopy", "-i", str(path), str(sample), "::Evidence.txt"])
        check(_run(["mtype", "-i", str(path), "::Evidence.txt"]) == TEXT)
        _run(["mmd", "-i", str(path), "::Documents"])
        _run(["mcopy", "-i", str(path), str(sample), "::Documents/Evidence.txt"])
        check(_run(["mtype", "-i", str(path), "::Documents/Evidence.txt"]) == TEXT)
    elif fs == "exfat":
        _run(["mkfs.exfat", "-L", "Legacy", str(path)])
        if files_lane():
            _seed_exfat(path)
    else:
        raise ValueError("bad fixture type")
    _regular(path, size*MIB)
    check(_run(["blkid", "-p", "-o", "value", "-s", "TYPE", str(path)]).decode().strip() == fs)
    return path


def _private_ci(root):
    check(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("CI") == "true"
          and root.resolve(strict=True) == root and root.parent == Path("/tmp")
          and re.fullmatch(r"ming27-[a-z0-9_]{8}", root.name)
          and stat.S_ISDIR(root.lstat().st_mode) and root.stat().st_uid == os.geteuid()
          and not root.stat().st_mode & 0o077)


def _volume_field_offsets(stream, size):
    """Locate the two $Volume flag words in our synthetic, fixed-size NTFS.

    Only the expected layout generated by mkntfs -s 512 -c 4096 is valid.
    No writes here. Never pass a device or an existing filesystem to this code.
    """
    stream.seek(0)
    boot = stream.read(512)
    check(size == 64 * MIB and len(boot) == 512 and boot[3:11] == b"NTFS    "
          and boot[11:14] == b"\x00\x02\x08" and boot[64] == 246)
    fields = []
    for slot in (48, 56):
        mft = int.from_bytes(boot[slot:slot+8], "little") * 4096
        address = mft + 3*1024
        check(4096 <= mft and address+1024 <= size)
        stream.seek(address)
        record = stream.read(1024)
        check(len(record) == 1024 and record[:4] == b"FILE")
        pos = int.from_bytes(record[20:22], "little")
        check(42 <= pos <= 960)
        while pos <= 1000:
            kind = int.from_bytes(record[pos:pos+4], "little")
            length = int.from_bytes(record[pos+4:pos+8], "little")
            check(length >= 24 and pos+length <= 1024 and length % 8 == 0)
            if kind == 0x70:
                # Resident VOLUME_INFORMATION, major/minor 3.1, flag bit 0.
                offset = int.from_bytes(record[pos+20:pos+22], "little")
                check(record[pos+8] == 0 and 24 <= offset <= length-12)
                flag = pos+offset+10
                check(flag % 512 < 509 and record[flag-2:flag] == b"\x03\x01")
                fields.append(address+flag)
                break
            pos += length
    check(len(fields) == len(set(fields)) == 2)
    return fields


def _flag_values(stream, size):
    values = []
    for location in _volume_field_offsets(stream, size):
        stream.seek(location)
        values.append(int.from_bytes(stream.read(2), "little"))
    return values


def _extra_parts(work):
    _private_ci(work.parent)
    check(work.resolve(strict=True) == work and work.stat().st_uid == os.getuid()
          and stat.S_IMODE(work.stat().st_mode) == 0o700)
    parts = {}
    evidence = {}
    for key in ("clean", "dirty"):
        path = work / (key + ".part")
        size = 64*MIB
        _new(path, size)
        _run(["mkntfs", "-Q", "-F", "-s", "512", "-c", "4096", "-L", "Test" + key, str(path)])
        _run(["ntfscp", str(path), str(work/"Evidence.txt"), "/Evidence.txt"])
        check(_run(["ntfscat", str(path), "/Evidence.txt"]) == TEXT)
        _regular(path, size)
        before = _run(["ntfsinfo", "-m", str(path)])
        parsed = re.search(rb"Volume Flags:\s*0x([0-9a-fA-F]+)", before)
        check(parsed and not int(parsed[1], 16) & 1)
        with path.open("r+b") as stream:
            check(_flag_values(stream, size) == [int(parsed[1], 16)] * 2)
            if key == "dirty":
                for location in _volume_field_offsets(stream, size):
                    stream.seek(location)
                    stream.write((int(parsed[1], 16) | 1).to_bytes(2, "little"))
                stream.flush()
                os.fsync(stream.fileno())
        with path.open("rb") as stream:
            flags = _flag_values(stream, size)
        check(flags[0] == flags[1] and bool(flags[0] & 1) == (key == "dirty"))
        evidence[key + "_volume_flags"] = flags
        parts[key] = path
    locked = work/"signature.part"
    _new(locked, 8*MIB)
    with locked.open("r+b") as stream:
        stream.write(LOCKED_SIGNATURE)
        stream.flush()
        os.fsync(stream.fileno())
    parts["signature"] = locked
    for key, path in parts.items():
        kind = _run(["blkid", "-p", "-o", "value", "-s", "TYPE", str(path)]).decode().strip()
        check(kind.casefold() == ("bitlocker" if key == "signature" else "ntfs"))
        evidence[key+"_blkid"] = kind
        with path.open("rb") as stream:
            evidence[key+"_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    evidence["signature_only"] = True
    evidence["real_encrypted_data"] = False
    evidence["suspended_memory"] = False
    return parts, evidence


def create(root, *, diagnostic=None, windows_only=False):
    _private_ci(root)
    check(not windows_only or diagnostic is None)
    sizes = {"windows": SIZES["windows"]} if windows_only else dict(SIZES)
    if diagnostic is not None:
        check(type(diagnostic) is dict and not diagnostic)
        sizes["legacy"] = EXTENDED_MIB
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        work = Path(scratch)
        with (work / "Evidence.txt").open("xb") as stream:
            stream.write(TEXT)
        filesystems = [("ntfs", 64), ("vfat", 32)]
        if not windows_only:
            filesystems.append(("exfat", 64))
        parts = {fs: _partition(work, fs, size) for fs, size in filesystems}
        if diagnostic is not None:
            variants, facts = _extra_parts(work)
            parts.update(variants)
            diagnostic.update(facts)
        for name, size in sizes.items():
            path = root / (name + ".raw")
            _new(path, size*MIB)
            if name == "blank":
                continue
            if name == "windows":
                spec = """label: gpt
unit: sectors

start=2048, size=131072, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7
start=133120, size=65536, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7
start=198656, size=16384, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B
start=215040, size=16384, type=DE94BBA4-06D1-4D40-A16A-BFD50179D6AC
start=231424, size=16384, type=E75CAF8F-F680-4CEE-AFA3-B001E56EFC2D
"""
                extents = [(1, "ntfs"), (65, "vfat")]
            else:
                spec = "label: dos\nunit: sectors\n\nstart=2048, size=131072, type=7\n"
                extents = [(1, "exfat")]
                if diagnostic is not None:
                    spec += ("start=133120, size=131072, type=7\n"
                             "start=264192, size=131072, type=7\n"
                             "start=395264, size=16384, type=7\n")
                    extents += [(65, "clean"), (129, "dirty"), (193, "signature")]
            _run(["sfdisk", "--no-reread", "--no-tell-kernel", "--wipe", "never",
                  "--wipe-partitions", "never", str(path)], spec.encode())
            _regular(path, size*MIB)
            with path.open("r+b") as output:
                for offset, fs in extents:
                    output.seek(offset*MIB)
                    with parts[fs].open("rb") as source:
                        shutil.copyfileobj(source, output, MIB)
                output.flush()
                os.fsync(output.fileno())
            if name == "legacy" and diagnostic is not None:
                with path.open("rb") as stream:
                    for offset, key in extents[1:]:
                        stream.seek(offset*MIB)
                        digest = hashlib.sha256()
                        for _ in range(parts[key].stat().st_size // MIB):
                            digest.update(stream.read(MIB))
                        check(digest.hexdigest() == diagnostic[key + "_sha256"])
                diagnostic["assembled_readback"] = True
    return digests(root, windows_only=windows_only)


def digests(root, *, windows_only=False):
    result = {}
    for key, size in SIZES.items():
        if windows_only and key != "windows":
            continue
        path = root / (key + ".raw")
        if key == "legacy" and path.lstat().st_size == EXTENDED_MIB * MIB:
            size = EXTENDED_MIB
        _regular(path, size*MIB)
        with path.open("rb") as stream:
            result[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def devices(root):
    # AHCI emulation rejects read-only drives. Check it separately with
    # the private reattached ext4 fixture after the installer is gone.
    dev = {"windows": "usb-storage,drive=windows,serial=WinTest,removable=on",
           "legacy": "nvme,drive=legacy,serial=ExTest",
           "blank": "virtio-blk-pci,drive=blank,serial=BlankTest"}
    args = []
    for name in SIZES:
        args += ["-drive", f"file={root}/{name}.raw,if=none,format=raw,readonly=on,id={name}",
                 "-device", dev[name]]
    return args
