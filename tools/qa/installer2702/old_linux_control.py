"""Make two tiny, fully bootable synthetic Linux controls for the isolated QA guest.

Use the GitHub runner's normal Linux kernel, its matching block/fs modules,
and an explicit mini initramfs. Do not presume that release Live initramfs
can mount an ordinary installed ext4 root. Keep all generated media private.
"""

import gzip
import hashlib
import re
import shlex
import stat
import subprocess
from pathlib import Path

from manual import host, require

GRUB = b"MING_QA_GRUB_ENTERED"
RAM = b"MING_QA_RAM_ENTERED"
MOUNT = b"MING_QA_EXT4_MOUNTED"
PRIMARY = b"MING_QA_PRIMARY_OLD_ROOT"
SECONDARY = b"MING_QA_SECONDARY_OLD_ROOT"


def cpio(members):
    """Emit a deterministic newc archive understood by the Linux kernel."""
    result = bytearray()
    for ino, (name, mode, data) in enumerate([*members, ("TRAILER!!!", 0, b"")], 1):
        name = name.encode("ascii") + b"\0"
        fields = (ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name), 0)
        result.extend(("070701" + "".join(f"{v:08x}" for v in fields)).encode("ascii"))
        result.extend(name)
        result.extend(b"\0" * (-len(result) % 4))
        result.extend(data)
        result.extend(b"\0" * (-len(result) % 4))
    return bytes(result)


def module_files(kernel_release):
    root = Path("/lib/modules") / kernel_release
    names = {}
    for mod in ("virtio_pci", "virtio_blk", "ext4"):
        output = subprocess.check_output(["modprobe", "--set-version", kernel_release, "--show-depends", mod],
                                         universal_newlines=True, timeout=15)
        for line in output.splitlines():
            parts = shlex.split(line)
            if not parts or parts[0] == "builtin":
                continue
            require(len(parts) == 2 and parts[0] == "insmod", "unexpected old fixture module argument")
            path = Path(parts[1])
            require(path.is_relative_to(root) and path.is_file()
                    and (path.suffix == ".ko" or path.suffix in (".zst", ".xz", ".gz")), "wrong control module")
            names[path] = None
    return list(names)


def make_payload(work):
    candidate = subprocess.check_output(["uname", "-r"], universal_newlines=True, timeout=5).strip()
    require(re.fullmatch(r"[a-zA-Z0-9.+_-]+", candidate), "invalid runner Linux kernel version")
    kernel = Path("/boot") / f"vmlinuz-{candidate}"
    if not kernel.is_file() or not (Path("/lib/modules") / candidate / "modules.dep").is_file():
        instead = sorted(Path("/boot").glob("vmlinuz-*"), reverse=True)
        kernel = next((p for p in instead if p.is_file() and
                       (Path("/lib/modules") / p.name[len("vmlinuz-"):] / "modules.dep").is_file()), None)
    require(kernel is not None and kernel.is_file(), "no runner Linux kernel with matching module dependency list")
    release = kernel.name[len("vmlinuz-"):]
    b = Path("/bin/busybox")
    require(b.is_file(), "static BusyBox is required for synthetic control")
    members = [(directory, stat.S_IFDIR | 0o755, b"") for directory in ("qa", "dev", "proc", "sys", "newroot")]
    members.extend((
        ("qa/busybox", stat.S_IFREG | 0o755, b.read_bytes()),
        ("init", stat.S_IFREG | 0o755, (
            b"#!/qa/busybox sh\n"
            b"b=/qa/busybox\n"
            b"$b mount -t devtmpfs devtmpfs /dev || exit 10\n"
            b"exec 0</dev/console 1>/dev/console 2>&1\n"
            b"echo " + RAM + b"\n"
            b"$b mount -t proc proc /proc || exit 11\n"
            b"$b mount -t sysfs sysfs /sys || exit 12\n"
            b"while IFS= read -r module; do $b insmod \"$module\" || exit 13; done </qa/modules\n"
            b"tries=0\n"
            b"while [ ! -b /dev/vda2 ]; do\n"
            b"  tries=$((tries+1)); [ \"$tries\" -le 25 ] || exit 14; $b sleep 1\n"
            b"done\n"
            b"$b mount -t ext4 -o ro,noload /dev/vda2 /newroot || exit 15\n"
            b"echo " + MOUNT + b"\n"
            b"$b mount --move /dev /newroot/dev || exit 16\n"
            b"$b mount --move /proc /newroot/proc || exit 17\n"
            b"$b mount --move /sys /newroot/sys || exit 18\n"
            b"exec $b switch_root /newroot /sbin/init\n"
        )),
    ))
    ordered = []
    for i, path in enumerate(module_files(release)):
        raw = (path.read_bytes() if path.suffix == ".ko" else subprocess.check_output(
               [{".zst": "zstd", ".xz": "xz", ".gz": "gzip"}[path.suffix], "-d", "-c", str(path)], timeout=30))
        require(0 < len(raw) < 32 * 1024**2 and raw.startswith(b"\x7fELF"), "wrong Linux module content")
        slot = f"qa/{i:03d}.ko"
        members.append((slot, stat.S_IFREG | 0o644, raw))
        ordered.append("/" + slot + "\n")
    members.append(("qa/modules", stat.S_IFREG | 0o644, "".join(ordered).encode("ascii")))
    initrd = work / "control-initrd.gz"
    initrd.write_bytes(gzip.compress(cpio(members), mtime=0))
    return kernel, initrd, {
        "kernel_release": release, "control_modules": len(ordered),
        "initramfs_sha256": hashlib.sha256(initrd.read_bytes()).hexdigest(),
        "root_handoff": "standalone GRUB -> Linux initramfs -> ext4 ro,noload -> switch_root -> disk init",
    }


def install_control(g, esp, root, work, payload, secondary=False):
    key = "secondary" if secondary else "primary"
    name = "other-disk-data" if secondary else "old-os"
    marker = SECONDARY if secondary else PRIMARY
    kernel, initrd, _ = payload
    root_uuid = g.vfs_uuid(root)
    require(re.fullmatch(r"[a-f0-9-]{36}", root_uuid), "invalid synthetic root ID")
    config = work / (key + ".cfg")
    config.write_text(
        "serial --unit=0 --speed=115200\n"
        "terminal_output serial\n"
        f"echo {GRUB.decode()}\n"
        "insmod part_gpt\ninsmod fat\n"
        "set root='hd0,gpt1'\n"
        "linux /EFI/Old_Linux/vmlinuz console=ttyS0,115200n8 loglevel=4\n"
        "initrd /EFI/Old_Linux/initrd.img\nboot\n", encoding="ascii"
    )
    boot = work / (key + ".efi")
    host(["grub-mkstandalone", "-O", "x86_64-efi", "-o", str(boot), f"boot/grub/grub.cfg={config}"], 60)
    g.mount(root, "/")
    for dirname in ("bin", "sbin", "boot", "dev", "proc", "sys", "run", "tmp"):
        g.mkdir_p("/" + dirname)
    g.upload("/bin/busybox", "/bin/busybox")
    g.chmod(0o755, "/bin/busybox")
    g.write("/sbin/init", (
        b'#!/bin/busybox sh\n'
        + f'test "$(/bin/busybox cat /never-touch-{name})" = "offline partition probe {name}" || exit 21\n'.encode("ascii")
        + b"echo " + marker + b"\nexec /bin/busybox poweroff -f\n"
    ))
    g.chmod(0o755, "/sbin/init")
    g.umount_all()
    g.mount(esp, "/")
    g.mkdir_p("/EFI/BOOT")
    g.mkdir_p("/EFI/Old_Linux")
    g.upload(str(boot), "/EFI/BOOT/BOOTX64.EFI")
    g.upload(str(boot), "/EFI/Old_Linux/Old.efi")
    # In the one-disk controller the same partition which supplied the
    # EFI entry can supply kernel/initrd. The old Linux root still has to
    # be found and mounted by the actual Linux kernel, never by GRUB.
    g.upload(str(kernel), "/EFI/Old_Linux/vmlinuz")
    g.upload(str(initrd), "/EFI/Old_Linux/initrd.img")
    g.umount_all()
