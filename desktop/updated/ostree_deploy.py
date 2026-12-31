"""Offline sysroot adapter for the opt-in OSTree pilot. Not installed by Meson.

Only a caller with an authenticated release pin may stage a commit. No URL,
slot selection, partitioning, live-root mutation or default promotion here.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import socket
import stat
import subprocess


REF = "ming/amd64/27/qa"
REMOTE = "ming-qa"
HEX = r"[0-9a-f]{64}"
LINK = rf"/ostree/boot\.[01]/ming/{HEX}/[0-9]+"
KARGS = ("root=/dev/vda", "rootfstype=ext4", "rw", "console=ttyS0", "panic=1", "quiet")


class Refused(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


@dataclass(frozen=True)
class Release:
    checksum: str
    parent: str
    sequence: int

    def validate(self, current):
        require(type(self.sequence) is int and self.sequence > 0, "invalid sequence")
        require(isinstance(self.checksum, str) and re.fullmatch(HEX, self.checksum), "invalid commit")
        if current is None:
            require(self.parent == "" and self.sequence == 1, "not a bootstrap release")
        else:
            require(self.parent == current.checksum and self.checksum != current.checksum
                    and self.sequence == current.sequence + 1, "replay, skipped or divergent update")


def run(*args):
    return subprocess.check_output(args, timeout=100, stdin=subprocess.DEVNULL, universal_newlines=True).strip()


def sha256(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def parse_bls(text):
    fields = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, value = line.split(None, 1)
        label = key if re.fullmatch("[a-z0-9_-]{1,32}", key) else "malformed"
        require(key not in fields, "duplicate boot setting: " + label)
        require(key in {"title", "version", "linux", "initrd", "options", "aboot", "abootcfg"},
                "unexpected boot setting: " + label)
        fields[key] = value
    require(all(key in fields for key in ("version", "linux", "initrd", "options")), "incomplete BLS")
    require(re.fullmatch(r"[0-9]+", fields["version"]), "non-numeric boot priority")
    args = fields["options"].split()
    links = [arg[7:] for arg in args if arg.startswith("ostree=")]
    require(len(links) == 1 and re.fullmatch(LINK, links[0]), "invalid boot link")
    require(sorted(args) == sorted([*KARGS, "ostree=" + links[0]]), "unexpected kernel argument")
    for key, prefix in (("linux", "vmlinuz-"), ("initrd", "initramfs-")):
        pattern = rf"/(?:boot/)?ostree/ming-{links[0].split('/')[-2]}/{prefix}[a-zA-Z0-9+.\-]+"
        require(re.fullmatch(pattern, fields[key]), "invalid kernel or initrd path")
    # libostree 2025.2 install_deployment_kernel() emits both fallback
    # Android paths even without an Android boot image. Never execute them.
    aboot = None
    if {"aboot", "abootcfg"} & fields.keys():
        match = re.fullmatch(rf"/ostree/deploy/ming/deploy/({HEX}\.[0-9]+)/usr/lib/ostree-boot/aboot\.img",
                             fields.get("aboot", ""))
        require(match and fields.get("abootcfg") == fields["aboot"][:-3] + "cfg",
                "unexpected Android fallback path")
        aboot = match[1]
    return dict(priority=int(fields["version"]), link=links[0], linux=fields["linux"], initrd=fields["initrd"],
                aboot_deployment=aboot)


def require_maintenance_guest(root):
    # This pilot has no production installer. Fail before even reading repo
    # configuration on a workstation, a booted target, or a second real disk.
    require(root == Path("/target") and os.geteuid() == 0 and root.is_mount()
            and root.resolve(strict=True) == root and root.stat().st_dev != Path("/").stat().st_dev,
            "not a separate offline sysroot")
    require(socket.if_nameindex() == [(1, "lo")]
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingTreeQA"
            and Path("/sys/block/vda/serial").read_text().strip() == "MINGTREE-CONTROL"
            and Path("/sys/block/vdb/serial").read_text().strip() == "MINGTREE-TARGET"
            and os.stat("/dev/vdb").st_rdev == root.stat().st_dev, "not in isolated maintenance guest")


class OfflineSysroot:
    """Single-writer maintenance environment, never the running root."""

    def __init__(self, root):
        self.root = Path(root)
        require_maintenance_guest(self.root)
        info = self.root.stat()
        require(info.st_uid == 0 and info.st_mode & 0o022 == 0, "unsafe sysroot ownership")
        self.repo = self.root / "ostree/repo"
        require(self.repo.resolve(strict=True) == self.repo and self.repo.is_dir(), "invalid repo")
        require(self.command("config", "get", "sysroot.bootloader") == "none",
                "pilot requires isolated BLS only")

    def command(self, *args):
        return run("ostree", "--repo=" + str(self.repo), *args)

    def admin(self, action, *args):
        return run("ostree", "admin", action, "--sysroot=" + str(self.root), *args)

    def entries(self):
        entries = []
        folder = self.root / "boot/loader/entries"
        if not folder.exists():
            return []
        require(folder.resolve() in [self.root / f"boot/loader.{n}/entries" for n in (0, 1)],
                "bootloader link escaped")
        for file in folder.glob("*.conf"):
            require(stat.S_ISREG(file.lstat().st_mode), "nonregular BLS file")
            item = parse_bls(file.read_text())
            deployment = (self.root / item["link"][1:]).resolve(strict=True)
            require(deployment.parent == self.root / "ostree/deploy/ming/deploy"
                    and re.fullmatch(HEX + r"\.\d+", deployment.name), "wrong deployment")
            require(item.pop("aboot_deployment") in (None, deployment.name), "stale Android fallback path")
            item["checksum"] = deployment.name.split(".")[0]
            for key in ("linux", "initrd"):
                path = self.root / "boot" / re.sub(r"^/boot/", "/", item[key]).lstrip("/")
                require(path.resolve(strict=True) == path and path.is_file(), "unsafe boot asset")
                item[key] = sha256(path)
            entries.append(item)
        require(len({row["priority"] for row in entries}) == len(entries), "ambiguous boot order")
        return sorted(entries, key=lambda row: -row["priority"])

    def stage(self, target, current):
        target.validate(current)
        expected = [current.checksum] if current else []
        require([e["checksum"] for e in self.entries()] == expected, "not the expected baseline")
        for key in ("gpg-verify", "gpg-verify-summary"):
            require(self.command("config", "get", f'remote "{REMOTE}".{key}') == "true",
                    f"missing trust policy {key}")
        self.command("pull", "--disable-static-deltas", REMOTE, REF)
        commit = self.command("rev-parse", REMOTE + ":" + REF)
        require(commit == target.checksum, "unexpected release pin")
        self.command("fsck", "--quiet")
        if current:
            require(self.command("rev-parse", commit + "^") == target.parent, "wrong ancestry")
        for key, value in (("ming.ref", REF), ("ming.sequence", str(target.sequence)),
                           ("ming.arch", "amd64")):
            require(self.command("show", "--print-metadata-key=" + key, commit) == repr(value),
                    "wrong signed release metadata")
        # Nothing can make a trial the default here, even if the next boot never returns.
        flags = ["--not-as-default"] if current else []
        self.admin("deploy", "--os=ming", "--retain", *flags,
                   *("--karg=" + value for value in KARGS), commit)
        entries = self.entries()
        require([e["checksum"] for e in entries] == expected + [commit], "unexpected default or order")
        return entries
