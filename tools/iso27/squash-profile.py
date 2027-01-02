"""Inspect the on-disk SquashFS codec/profile before creating the ISO.

Debian squashfs-tools 4.6.1 uses zstd level 15 by default and omits the
compressor-options record at that setting. An explicit 15 is also valid.
The existing package-check subsequently reads back the image's actual files.
"""
import json
import os
from pathlib import Path
import struct
import sys


HEADER = struct.Struct("<5I6H8Q")
SQUASHFS_MAGIC = 0x73717368
ZSTD = 6
COMPRESSOR_OPTIONS = 0x400
BLOCK_SIZE = 131072
LEVEL = 15


def inspect(path):
    with path.open("rb") as stream:
        raw = stream.read(HEADER.size)
        if len(raw) != HEADER.size:
            raise ValueError("truncated SquashFS superblock")
        fields = HEADER.unpack(raw)
        magic, block_size, compression, block_log, flags = (
            fields[0], fields[3], fields[5], fields[6], fields[7],
        )
        major, minor, used = fields[9], fields[10], fields[12]
        file_size = os.fstat(stream.fileno()).st_size
        if not (magic == SQUASHFS_MAGIC and (major, minor) == (4, 0)
                and HEADER.size < used <= file_size):
            raise ValueError("invalid SquashFS version or image size")
        if compression != ZSTD or block_size != BLOCK_SIZE or block_log != 17:
            raise ValueError("expected the existing 128 KiB zstd block format")
        explicit = bool(flags & COMPRESSOR_OPTIONS)
        level = LEVEL
        if explicit:
            # compressor options are a stored four-byte little-endian level.
            # No compressed representation can beat these four input bytes.
            options = stream.read(6)
            if len(options) != 6 or struct.unpack_from("<H", options)[0] != 0x8004:
                raise ValueError("invalid zstd compressor options")
            level = struct.unpack_from("<I", options, 2)[0]
        if level != LEVEL:
            raise ValueError(f"expected zstd level {LEVEL}, got {level}")
    return {
        "summary": "zstd level 15 / 128 KiB blocks",
        "compression": "zstd", "compression_level": level,
        "block_size": block_size, "filesystem_version": f"{major}.{minor}",
        "bytes_used": used, "file_size": file_size,
        "explicit_compressor_options": explicit,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(inspect(Path(sys.argv[1])), sort_keys=True))
    except (OSError, ValueError) as error:
        raise SystemExit(f"squash-profile: {error}") from None
