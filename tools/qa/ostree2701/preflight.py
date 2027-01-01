"""Uninstalled native-pilot capacity gate. Reads directories; never arms a boot.

The caller must have independently authorized media, layout, mount namespace,
firmware and capacity bounds. This is not a downloader or signature verifier.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys

from ostree_deploy import Refused, require

ROLES = {"repo", "deploy", "boot"}
LIMIT = (1 << 63) - 1


@dataclass(frozen=True)
class Volume:
    major: int
    minor: int
    mount_id: int

    @property
    def device(self):
        return self.major, self.minor


@dataclass(frozen=True)
class Space:
    volume: Volume
    available_bytes: int
    available_inodes: int
    writable: bool


@dataclass(frozen=True)
class Need:
    bytes: int
    inodes: int
    reserve_bytes: int
    reserve_inodes: int


def valid_count(value, *, positive=False):
    return type(value) is int and int(positive) <= value <= LIMIT


def valid_volume(value):
    return (isinstance(value, Volume) and valid_count(value.major) and valid_count(value.minor)
            and valid_count(value.mount_id, positive=True))


def inspect_dir(path):
    # Use directory FDs for every path component, then read mount identity
    # and capacity from the same FD. No symlink, external command or mkdir.
    path = Path(path)
    require(sys.platform == "linux" and path.anchor == "/" and ".." not in path.parts,
            "need an absolute Linux directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        st = os.fstat(fd)
        facts = os.fstatvfs(fd)
        fields = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii")
        mount_id, = re.findall(r"^mnt_id:\s*([1-9][0-9]*)$", fields, re.M)
        volume = Volume(os.major(st.st_dev), os.minor(st.st_dev), int(mount_id))
        return Space(volume, facts.f_bavail * facts.f_frsize, facts.f_favail,
                     not bool(facts.f_flag & os.ST_RDONLY))
    except (OSError, UnicodeError, ValueError) as exc:
        raise Refused("cannot read an unambiguous directory mount") from exc
    finally:
        os.close(fd)


def account(active, inactive, expected, needs, observed, *, protected=()):
    """Check every planned allocation and return a device-grouped review record."""
    require(all(valid_volume(item) for item in (active, inactive, *protected)),
            "invalid inspected layout identity")
    blocked = {active.device, *(volume.device for volume in protected)}
    require(inactive.device not in blocked, "fallback, active or personal filesystem cannot be the target")
    require(set(expected) == set(needs) == set(observed) == ROLES, "incomplete native capacity requirements")
    require(expected["repo"] == expected["deploy"] == inactive,
            "repository and deployment are not on the authorized inactive mount")
    groups = {}
    for role in sorted(ROLES):
        pin, need, actual = expected[role], needs[role], observed[role]
        require(valid_volume(pin) and isinstance(actual, Space) and actual.volume == pin
                and actual.volume.device not in blocked and actual.writable is True, "unexpected or read-only mount")
        require(isinstance(need, Need) and valid_count(need.bytes, positive=True)
                and valid_count(need.inodes, positive=True) and valid_count(need.reserve_bytes)
                and valid_count(need.reserve_inodes) and valid_count(actual.available_bytes)
                and valid_count(actual.available_inodes), "invalid measured or estimated capacity")
        groups.setdefault(pin.device, []).append((role, need, actual))
    ledger = []
    for dev, rows in sorted(groups.items()):
        needed_bytes = sum(need.bytes for _, need, _ in rows) + max(need.reserve_bytes for _, need, _ in rows)
        needed_inodes = sum(need.inodes for _, need, _ in rows) + max(need.reserve_inodes for _, need, _ in rows)
        available_bytes = min(actual.available_bytes for _, _, actual in rows)
        available_inodes = min(actual.available_inodes for _, _, actual in rows)
        require(available_bytes >= needed_bytes, "insufficient free blocks")
        require(available_inodes >= needed_inodes, "insufficient free inodes")
        ledger.append(dict(device=list(dev), roles=[role for role, _, _ in rows],
                           required_bytes=needed_bytes, required_inodes=needed_inodes,
                           available_bytes=available_bytes, available_inodes=available_inodes))
    return ledger


def inspect_and_account(active, inactive, paths, expected, needs, *, protected=()):
    """Read fresh capacity against earlier identities. No result promises a future write."""
    require(set(paths) == ROLES, "incomplete staging directories")
    require(all(inspect_dir(path).volume == volume for path, volume in (active, inactive, *protected)),
            "active, inactive or personal mount identity changed")
    return account(active[1], inactive[1], expected, needs,
                   {role: inspect_dir(path) for role, path in paths.items()},
                   protected=tuple(volume for _, volume in protected))
