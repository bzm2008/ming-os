"""Static evidence only. Python 3.14, offline sandbox. No download, extraction, or package execution."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile

HERE = Path(__file__).resolve().parent
REVIEW = json.loads((HERE / "uuyc-static.json").read_bytes())


def require(value):
    if not value:
        raise ValueError("unverified")


def verify(raw):
    from compression import zstd
    pin = json.loads((HERE / "vm-pins.json").read_bytes())["uuyc"]
    require(all(REVIEW[k] == pin[k] for k in ("bytes", "version", "package", "sha256"))
            and REVIEW["control"] == {k: v["sha256"] for k, v in pin["maintainers"].items()})
    require(len(raw) == pin["bytes"] and hashlib.sha256(raw).hexdigest() == pin["sha256"]
            and raw[:8] == b"!<arch>\n")
    pos = 8
    for member in ("debian-binary", "control.tar.zst", "data.tar.zst"):
        require(raw[pos:pos+16].decode().strip() == member and raw[pos+58:pos+60] == b"`\n")
        length = int(raw[pos+48:pos+58])
        pos += 60
        require(0 < length <= len(raw)-pos)
        compressed = raw[pos:pos+length]
        pos += length + length % 2
        if member == "debian-binary":
            require(compressed == b"2.0\n")
            continue
        wanted = REVIEW[member.split(".")[0]]
        seen = {}
        with zstd.ZstdFile(io.BytesIO(compressed), "rb") as stream, tarfile.open(fileobj=stream, mode="r|") as archive:
            for entry in archive:
                name = entry.name[2:] if entry.name.startswith("./") else entry.name
                if name not in wanted:
                    continue
                require(entry.isfile() and name not in seen and 0 < entry.size < 64*1024**2)
                if name == "opt/uuyc/libexec/fusermount3":
                    require(entry.mode == 0o4755 and entry.uid == 0)
                seen[name] = hashlib.sha256(archive.extractfile(entry).read()).hexdigest()
        require(seen == wanted)
    require(pos == len(raw))
    return dict(archive=pin["sha256"], control=len(REVIEW["control"]), payload=len(REVIEW["data"]),
                inspected_only=True, installed=False, executed=False)


if __name__ == "__main__":
    try:
        print(json.dumps(verify(sys.stdin.buffer.read(REVIEW["bytes"] + 1))))
    except Exception:
        raise SystemExit("Static evidence did not verify") from None
