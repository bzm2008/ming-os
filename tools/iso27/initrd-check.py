"""Fail the image build if mkinitramfs replaced the configured zstd with gzip."""

import filecmp
from pathlib import Path
import re
import sys


CPIO_MAGIC = {b"070701", b"070702"}
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def align4(offset):
    return (offset + 3) & ~3


def zstd_frame_offset(stream, size):
    """Follow cpio record boundaries; compressed modules may contain magic bytes."""
    in_archive = False
    while stream.tell() < size:
        offset = stream.tell()
        prefix = stream.read(6)
        if not in_archive:
            if prefix.startswith(ZSTD_MAGIC) and len(prefix) == 6:
                return offset
            if prefix[:1] == b"\0":
                stream.seek(offset + 1)
                continue
        if prefix not in CPIO_MAGIC:
            raise ValueError("initramfs payload is not zstd")
        fields = stream.read(104)
        if not re.fullmatch(b"[0-9a-fA-F]{104}", fields):
            raise ValueError("malformed initramfs cpio header")
        data_size = int(fields[48:56], 16)
        name_size = int(fields[88:96], 16)
        if not 1 <= name_size <= 4096:
            raise ValueError("invalid initramfs cpio name length")
        end = align4(stream.tell() + name_size) + align4(data_size)
        if end > size:
            raise ValueError("truncated initramfs cpio record")
        name = stream.read(name_size)
        if not name.endswith(b"\0"):
            raise ValueError("unterminated initramfs cpio name")
        in_archive = name.rstrip(b"\0") != b"TRAILER!!!"
        if not in_archive and data_size:
            raise ValueError("invalid initramfs cpio trailer")
        stream.seek(end)
    raise ValueError("missing zstd initramfs payload")


def check(root, live):
    boot = (root / "boot").resolve(strict=True)
    initrd = (root / "initrd.img").resolve(strict=True)
    prefix = "initrd.img-"
    name = initrd.name[len(prefix):] if initrd.name.startswith(prefix) else initrd.name
    if initrd.parent != boot or name == initrd.name or not name:
        raise ValueError("initramfs must resolve to a versioned file under /boot")
    config = (boot / ("config-" + name)).read_text(encoding="ascii")
    if "CONFIG_RD_ZSTD=y" not in config.splitlines():
        raise ValueError("kernel does not support CONFIG_RD_ZSTD=y")
    if not filecmp.cmp(initrd, live, shallow=False):
        raise ValueError("rootfs and Live initramfs differ")
    size = initrd.stat().st_size
    with initrd.open("rb") as stream:
        offset = zstd_frame_offset(stream, size)
    print(f"initramfs: zstd, {size} bytes ({size - offset} byte zstd payload)")


if __name__ == "__main__":
    try:
        check(*(Path(arg) for arg in sys.argv[1:]))
    except (OSError, ValueError) as error:
        raise SystemExit(f"initrd-check: {error}") from None
