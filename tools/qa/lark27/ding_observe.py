"""One non-admitting observation for the exact 09 guest. No install or launch commands."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from lark_scope import DING_DEB, HELPER, IMAGE09, OBSERVE, require

PACKAGE = "com.alibabainc.dingtalk"
FILES = "/opt/apps/" + PACKAGE + "/files/"
WRAPPER = FILES + "Elevator.sh"
NATIVE = "/usr/share/applications/" + PACKAGE + ".desktop"
DESKTOP_DIGEST = "90b205e110b87ab2b9244812e4d708696bc5afa9bb525e9a7518c1a971ee0ada"
BUILD = "2700-release-f640d854197c-20261230T015949Z"
FORBIDDEN = {"security.capability", "system.posix_acl_access", "system.posix_acl_default"}


def helper(plan):
    """Only the sealed archive selects the path. User input cannot name a helper."""
    new = plan["new"]
    require(plan[OBSERVE] is True and plan["app"] == "dingtalk" and plan["package"] == PACKAGE
            and plan["commit"] == IMAGE09.split()[1] and plan["mode"] == "fresh"
            and plan["observation_image"] == IMAGE09 and plan["old"] == new
            and new["sha256"] == DING_DEB and new["size"] == 395944872 and new["version"] == "9.0.0.261201001"
            and plan["command"] == WRAPPER + " %u" and plan["executable"] == WRAPPER
            and new["payload"]["program"]["path"] == WRAPPER and new["payload"]["program"]["wrapper"] is True
            and new["payload"]["program"]["unsafe"] is False
            and new["payload"]["desktop"]["path"] == NATIVE and new["payload"]["desktop"]["sha256"] == DESKTOP_DIGEST,
            "helper-scope")
    elf, modes = plan["inventory"]["elf"], plan["archive_modes"]
    require(elf.keys() == modes.keys() and 0 < len(elf) <= 128, "helper-scope")
    for name, digest in elf.items():
        require(name.startswith(FILES) and Path(name).as_posix() == name and ".." not in Path(name).parts
                and len(name) < 512 and name.isprintable() and re.fullmatch("[a-f0-9]{64}", digest)
                and type(modes[name]) is int and 0 < modes[name] <= 0o755
                and modes[name] & 0o111 and not modes[name] & 0o022, "helper-scope")
    matches = [path for path, digest in elf.items() if digest == HELPER]
    named = [path for path in elf if Path(path).name.casefold() in ("chrome-sandbox", "chrome_sandbox")]
    require(len(matches) == 1 and matches == named and modes[matches[0]] == 0o755, "helper-scope")
    return matches[0]


def identities(plan):
    permitted = helper(plan)
    result = {name: (digest, 0o4755 if name == permitted else plan["archive_modes"][name])
              for name, digest in plan["inventory"]["elf"].items()}
    result[WRAPPER] = (plan["new"]["payload"]["program"]["sha256"], 0o755)
    result[NATIVE] = (DESKTOP_DIGEST, 0o644)
    return result


def secure_meta(mode, uid, gid, links, attrs, expected):
    if uid != 0 or gid != 0 or FORBIDDEN.intersection(attrs):
        return False
    if expected is None:
        return stat.S_ISDIR(mode) and stat.S_IMODE(mode) in (0o755, 0o555)
    return stat.S_ISREG(mode) and links == 1 and stat.S_IMODE(mode) == expected


def all_objects(plan):
    objects = identities(plan)
    for name in sorted({str(p) for path in objects for p in Path(path).parents}):
        yield name, None, None
    for path, (digest, mode) in objects.items():
        yield path, digest, mode


def guest_identity(plan, owned, single_owner):
    """Repeat host ancestry, group, mode and byte checks just before activation."""
    require(os.getuid() == os.geteuid() and 1000 <= os.getuid() < 60000
            and os.getgid() == os.getegid() and os.getgid() != 0
            and set(os.listdir("/sys/class/net")) == {"lo"}, "helper-scope")
    expected = helper(plan)
    require([p for p in owned if os.path.isfile(p) and not os.path.islink(p)
             and os.stat(p).st_mode & 0o6000] == [expected], "helper-count")
    for name, digest, mode in all_objects(plan):
        path = Path(name)
        meta = path.lstat()
        require(path.resolve() == path and secure_meta(meta.st_mode, meta.st_uid, meta.st_gid, meta.st_nlink,
                os.listxattr(path, follow_symlinks=False), mode), "helper-mode")
        if digest is None:
            continue
        require(name in owned and single_owner(path, PACKAGE) and 0 < meta.st_size <= 512*1024**2, "helper-owner")
        with path.open("rb") as stream:
            current = os.fstat(stream.fileno())
            require((current.st_ino, current.st_dev) == (meta.st_ino, meta.st_dev)
                    and hashlib.file_digest(stream, "sha256").hexdigest() == digest, "helper-file")


def host_identity(g, plan):
    listing = "/var/lib/dpkg/info/" + PACKAGE + ".list"
    require(g.is_file(listing) and g.realpath(listing) == listing and g.statns(listing)["st_uid"] == 0
            and 0 < g.filesize(listing) <= 4*1024**2, "package list")
    files = set(g.read_file(listing).decode().splitlines())
    for name, digest, mode in all_objects(plan):
        meta = g.lstatns(name)
        require(g.realpath(name) == name and secure_meta(meta["st_mode"], meta["st_uid"], meta["st_gid"],
                meta["st_nlink"], {x["attrname"] for x in g.lgetxattrs(name)}, mode), "object permissions")
        if digest is not None:
            require(name in files and 0 < meta["st_size"] <= 512*1024**2 and g.checksum("sha256", name) == digest,
                    "object digest")


def attributes(rows, count):
    """Decode libguestfs lxattrlist's length-prefixed results; incomplete lists block."""
    position = 0
    result = []
    for _ in range(count):
        require(position < len(rows), "attributes missing")
        header = rows[position]
        raw = header["attrval"]
        require(header["attrname"] == "" and isinstance(raw, bytes)
                and re.fullmatch(rb"[0-9]{1,3}\x00?", raw), "attributes missing")
        size = int(raw.rstrip(b"\0"))
        position += 1
        require(position + size <= len(rows), "attributes missing")
        group = rows[position:position+size]
        require(all(x["attrname"] for x in group), "malformed attributes")
        result.append({x["attrname"]: x["attrval"] for x in group})
        position += size
    require(position == len(rows), "malformed attributes")
    return result


def directory_groups(paths):
    # Both guestfs_lstatnslist and guestfs_lxattrlist take a single parent
    # directory followed by basenames, not a bag of recursive paths.
    groups = {}
    for path in paths:
        require(isinstance(path,str) and path and not {"", ".", ".."}.intersection(path.split("/")),
                "tree scope")
        folder, _, name = path.rpartition("/")
        groups.setdefault("/" + folder, []).append(name)
    for directory, files in groups.items():
        for offset in range(0, len(files), 512):
            yield directory, files[offset:offset + 512]


def privilege_inventory(g, work):
    """Read only an offline disk via the trusted appliance; never execute an installed binary."""
    inventory = {}
    with tempfile.TemporaryDirectory(dir=work) as temp:
        manifest = Path(temp) / "paths"
        g.find0("/", str(manifest))
        require(0 < manifest.stat().st_size <= 96*1024**2, "tree size")
        raw = manifest.read_bytes()
        require(raw.endswith(b"\x00"), "tree incomplete")
        paths = [s.decode().lstrip("/") for s in raw[:-1].split(b"\x00")]
        require(1000 < len(paths) <= 900000 and len(paths) == len(set(paths))
                and "etc/passwd" in paths and "home/mingtester" in paths
                and all(n and not {"", ".", ".."}.intersection(n.split("/")) for n in paths), "tree scope")
    scanned = 0
    for parent, names in directory_groups(paths):
        require(g.realpath(parent)==parent, "noncanonical parent")
        metadata = g.lstatnslist(parent, names)
        require(len(metadata) == len(names), "metadata incomplete")
        extended = attributes(g.lxattrlist(parent, names), len(names))
        for name, meta, attrs in zip(names, metadata, extended):
            scanned += 1
            mode = meta["st_mode"]
            require(meta["st_ino"] > 0, "metadata missing")
            capability = attrs.get("security.capability")
            if not ((stat.S_ISREG(mode) and mode & 0o7000) or capability is not None
                    or stat.S_ISCHR(mode) or stat.S_ISBLK(mode)):
                continue
            path = parent.rstrip("/") + "/" + name
            digest = None
            if stat.S_ISREG(mode):
                require(0 <= meta["st_size"] <= 512*1024**2 and g.realpath(path) == path, "unsafe special file")
                digest = g.checksum("sha256", path)
            inventory[path] = (mode, meta["st_uid"], meta["st_gid"], meta["st_nlink"], capability, digest)
            require(len(inventory) < 4096, "privilege inventory size")
    require(inventory and scanned==len(paths), "empty privilege inventory")
    return inventory


def snapshot(g, work):
    # update_fixture has verified the four UUIDs, active A and empty B.
    slots = json.loads(g.read_file("/etc/ming-update/slots.json"))
    device = g.findfs_uuid(slots["boot"]["uuid"])
    require(device in g.list_partitions() and g.realpath("/boot") == "/boot", "boot identity")
    g.mount_ro(device, "/boot")
    try:
        return privilege_inventory(g, work)
    finally:
        g.umount("/boot")


def exact_delta(baseline, current, plan, installed):
    path = helper(plan)
    if path in baseline:
        return False
    expected = dict(baseline)
    if installed:
        expected[path] = (stat.S_IFREG | 0o4755, 0, 0, 1, None, HELPER)
    return expected == current


def process_identity(pid, owner, plan):
    require(owner in plan["inventory"]["elf"] and owner != helper(plan), "helper-process")
    root = Path("/proc") / str(pid)
    status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines() if ":" in line)
    require(set(status["Uid"].split()) == {str(os.getuid())} and set(status["Gid"].split()) == {str(os.getgid())}
            and int(status["CapEff"], 16) == int(status["CapPrm"], 16) == 0
            and os.readlink(root / "exe") == owner, "helper-process")
    return (root / "stat").read_bytes().rsplit(b") ", 1)[1].split()[19]


def clean_exit(pid, start):
    # Do not reap, attach to, or signal a process. Missing exit status cannot
    # be substituted by a vanished window, absent pid or a timed guest reset.
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            parts = (Path("/proc") / str(pid) / "stat").read_bytes().rsplit(b") ", 1)[1].split()
        except (OSError, IndexError):
            return False
        if len(parts) < 50 or parts[19] != start:
            return False
        if parts[0] == b"Z":
            status = int(parts[49])
            return os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
        time.sleep(.01)
    return False
