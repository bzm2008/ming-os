"""Offline DingTalk package inventory. No extraction, code execution or vendor interface access."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lark_scope import require

ROOT = "/opt/apps/com.alibabainc.dingtalk/"
APP = ROOT + "entries/applications/"
ID = "com.alibabainc.dingtalk.desktop"
HIDDEN = APP + "com.alibabainc.dingtalk_std_int.desktop"
AUTOSTART = ROOT + "entries/autostart/" + ID
NATIVE = "/usr/share/applications/" + ID
ENTRIES = {APP + ID: 296, HIDDEN: 319, AUTOSTART: 243, NATIVE: 296}
HIDDEN_HASH = "efb3443cead562448295c202be3b2ccfc97119e36c0be67b7396ce1f987e5ae6"


def scan(stream, modes=None):
    elf, entries = {}, {}
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            rel = PurePosixPath(member.name)
            require(not rel.is_absolute() and ".." not in rel.parts)
            path = "/" + str(rel)
            if path.endswith(".desktop"):
                require(path in ENTRIES and path not in entries and member.isfile()
                        and member.mode == 0o644 and member.uid == member.gid == 0 and member.size == ENTRIES[path])
                body = archive.extractfile(member).read()
                entries[path] = hashlib.sha256(body).hexdigest()
                if path == HIDDEN:
                    require(b"NoDisplay=true" in body.splitlines())
            if (not member.isfile() or not member.mode & 0o111 or not path.startswith(ROOT + "files/")
                    or re.search(r"\.so(?:\..*)?$", rel.name) or member.size < 64):
                continue
            with archive.extractfile(member) as f:
                head = f.read(20)
                if head[:4] != b"\x7fELF":
                    continue
                require(head[4:6] == b"\x02\x01" and head[18:20] == b"\x3e\x00"
                        and member.uid == member.gid == 0 and not member.mode & 0o7022 and member.size <= 512 * 1024**2
                        and len(elf) < 128 and path not in elf)
                digest = hashlib.sha256(head)
                for block in iter(lambda: f.read(1024**2), b""):
                    digest.update(block)
                elf[path] = digest.hexdigest()
                if modes is not None:
                    modes[path] = member.mode
    return {"entries": entries, "elf": elf}


def validate(data, pin):
    require(set(data) == {"entries", "elf"} and data["entries"].keys() == ENTRIES.keys()
            and data["entries"][NATIVE] == data["entries"][APP + ID] == pin["desktop_sha256"]
            and data["entries"][HIDDEN] == HIDDEN_HASH and 0 < len(data["elf"]) <= 128)
    for path, digest in data["elf"].items():
        require(path.startswith(ROOT + "files/") and str(PurePosixPath(path)) == path and ".." not in Path(path).parts
                and len(path) < 512 and path.isprintable() and re.fullmatch("[a-f0-9]{64}", digest))
    require(re.fullmatch("[a-f0-9]{64}", data["entries"][AUTOSTART]))
    return data


def main():
    require(sys.platform == "linux" and sys.flags.isolated and __debug__ and os.getuid() != 0
            and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net")) == {"lo"})
    packet = Path("/packet")
    pin = json.loads(Path("/qa/vm-pins.json").read_bytes())["dingtalk"]
    package = packet / "official.deb"
    require(package.is_file() and package.resolve() == package and package.stat().st_size == pin["bytes"])
    with package.open("rb") as archive:
        require(hashlib.file_digest(archive, "sha256").hexdigest() == pin["sha256"])
    with subprocess.Popen(["timeout", "180s", "dpkg-deb", "--fsys-tarfile", str(package)],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            modes = {}
            data = validate(scan(proc.stdout, modes), pin)
            require(proc.wait(timeout=10) == 0)
        finally:
            if proc.poll() is None:
                proc.kill()
    with (packet / "ding-modes.json").open("x") as file:
        json.dump(modes, file)
    with (packet / "ding.json").open("x") as file:
        json.dump(data, file)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("DingTalk inventory stopped:", type(exc).__name__)
        raise SystemExit(1) from None
