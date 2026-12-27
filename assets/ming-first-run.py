#!/usr/bin/python3 -IS
"""Local onboarding receipt. Never grants a session, a role, or an authorization.

The installer records an empty data volume *before* creating an account.
Only that target root and owner may resume its pending welcome. The receipt
on /home survives slot changes, as does the independent one-byte answer.
No updater, login hook or ordinary account can provision a new receipt.
"""
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import sys

DIRECTORY = ".ming-first-run"
LOCAL = "etc/ming-update"
BUILD = "etc/ming-os-build.json"
MAX = 4096
SYSTEM_UID = 0
USER_MIN = 1000


def require(ok):
    if not ok:
        raise ValueError("first-run state rejected")


def trusted_directory(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == SYSTEM_UID and not (info.st_mode & 0o022))
    return info


def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == SYSTEM_UID and st.st_nlink == 1
                and not st.st_mode & 0o022 and 0 < st.st_size <= MAX)
        value = json.loads(os.read(fd, MAX + 1))
        require(isinstance(value, dict))
        return value
    finally:
        os.close(fd)


def create(path, payload, owner=None):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        require(os.write(fd, payload) == len(payload))
        if owner is None:
            os.fchmod(fd, 0o644)
        else:
            os.fchown(fd, owner.pw_uid, owner.pw_gid)
        os.fsync(fd)
    finally:
        os.close(fd)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def encode(value):
    return (json.dumps(value, sort_keys=True) + "\n").encode("ascii")


def installation(root):
    trusted_directory(root / LOCAL)
    info = trusted_directory(root / "home")
    identity = read(root / BUILD)["build_id"]
    require(isinstance(identity, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,140}", identity))
    return {"build_id": identity, "home_inode": info.st_ino}


def inspect_empty_home(root):
    """Calamares only, after mounting and unpacking, before its users module."""
    require(os.geteuid() == SYSTEM_UID)
    state = installation(root)
    home = root / "home"
    # A reused /home, including one with hidden state, is never a fresh profile.
    if any(p.name != "lost+found" or not stat.S_ISDIR(p.lstat().st_mode) for p in home.iterdir()):
        return False
    create(root / LOCAL / "empty-home.json",
           encode({**state, "device": home.stat().st_dev, "id": secrets.token_hex(16)}))
    return True


def provision(root, owner):
    require(os.geteuid() == SYSTEM_UID)
    marker = root / LOCAL / "empty-home.json"
    if not marker.exists():
        return False
    info = installation(root)
    pre = read(marker)
    require(pre == {**info, "device": (root / "home").stat().st_dev, "id": pre["id"]})
    require(re.fullmatch(r"[a-f0-9]{32}", pre["id"]))
    require(USER_MIN <= owner.pw_uid < 60000 and owner.pw_dir == "/home/" + owner.pw_name
            and re.fullmatch(r"[a-z_][a-z0-9_-]*", owner.pw_name))
    profile = (root / "home" / owner.pw_name)
    profile_st = profile.lstat()
    require(stat.S_ISDIR(profile_st.st_mode) and profile_st.st_uid == owner.pw_uid)
    directory = root / "home" / DIRECTORY
    directory.mkdir(mode=0o755)
    directory.chmod(0o755)
    receipt = {**info, "id": pre["id"], "schema": 1, "uid": owner.pw_uid,
               "gid": owner.pw_gid, "profile_inode": profile_st.st_ino}
    create(directory / "installation.json", encode(receipt))
    create(directory / "answer", ("P " + pre["id"] + "\n").encode("ascii"), owner)
    return True


def status(root, owner, action):
    """Only a positive P record is pending. Never recreate or truncate state."""
    require(action in ("pending", "finish", "skip"))
    require(os.geteuid() == owner.pw_uid and USER_MIN <= owner.pw_uid < 60000)
    require(owner.pw_dir == "/home/" + owner.pw_name)
    current = installation(root)
    proof = read(root / LOCAL / "empty-home.json")
    token = proof["id"]
    require(isinstance(token, str) and re.fullmatch("[a-f0-9]{32}", token))
    require(all(proof.get(key) == val for key, val in current.items()))
    directory = root / "home" / DIRECTORY
    trusted_directory(directory)
    st = (root / "home" / owner.pw_name).lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == owner.pw_uid)
    require(read(directory / "installation.json") ==
            {**current, "id": token, "schema": 1, "uid": owner.pw_uid,
             "gid": owner.pw_gid, "profile_inode": st.st_ino})
    writing = action != "pending"
    fd = os.open(directory / "answer", (os.O_RDWR if writing else os.O_RDONLY)
                 | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == owner.pw_uid
                and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600)
        tail = (" " + token + "\n").encode("ascii")
        state = os.read(fd, len(tail) + 2)
        if state in (b"S" + tail, b"D" + tail):
            return writing
        require(state == b"P" + tail)
        if writing:
            require(os.pwrite(fd, b"D" if action == "finish" else b"S", 0) == 1)
            os.fsync(fd)
        return True
    finally:
        os.close(fd)


def main(args):
    root = Path("/")
    try:
        if args == ["inspect-empty-home"] and os.geteuid() == SYSTEM_UID:
            inspect_empty_home(root)
        elif len(args) == 2 and args[0] == "provision" and os.geteuid() == SYSTEM_UID:
            provision(root, pwd.getpwnam(args[1]))
        elif len(args) == 1 and args[0] in ("pending", "finish", "skip"):
            return 0 if status(root, pwd.getpwuid(os.geteuid()), args[0]) else 1
        else:
            return 2
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, TypeError, OverflowError):
        # No receipt on a live medium, an update, or other users' accounts.
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
