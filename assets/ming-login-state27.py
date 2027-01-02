#!/usr/bin/python3 -IB
"""Read only the current local account's protection state, without a shadow reader.

Neither preferences nor first-setup answers are authentication facts.  Unknown,
locked, expired and administrative accounts never qualify for a privacy shade.
The locker independently checks PAM account policy before showing and dismissing it.
"""
import os
from pathlib import Path
import pwd
import re
import subprocess
import stat
import sys

VALID = ("password", "empty", "unavailable", "locked", "expired", "deferred")
ADMIN_GROUPS = frozenset(("sudo", "wheel", "admin", "root", "lxd", "docker", "disk", "nopasswdlogin", "autologin"))


def read(argv):
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=2, check=True,
                            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"})
    if not result.stdout or len(result.stdout) > 4096:
        raise ValueError()
    return result.stdout.decode("ascii", "strict")


def classify(user, status, groups, aging):
    fields = status.strip().split()
    if len(fields) != 7 or fields[0] != user or len(status.strip().splitlines()) != 1:
        return "unavailable"
    if fields[1] in ("L", "LK"):
        return "locked"
    if fields[1] == "P":
        return "password"
    if fields[1] != "NP" or not groups or ADMIN_GROUPS.intersection(groups):
        return "unavailable"
    if not re.fullmatch(r"\d{4}-\d\d-\d\d|\d\d/\d\d/\d{4}", fields[2]):
        return "unavailable"
    if any(not re.fullmatch("-?[0-9]+", s) for s in fields[3:]):
        return "unavailable"
    # Deliberately narrow: unsupported expiration policies stay on the
    # authenticated path even if a local password has been removed.
    details = {}
    for line in aging.splitlines():
        key, sep, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not sep or not key or key in details or not value:
            return "unavailable"
        details[key] = value
    for key in ("Account expires", "Password expires", "Password inactive"):
        if key not in details:
            return "unavailable"
        if details[key] != "never":
            return "expired"
    if not details.get("Last password change") or "must be changed" in details["Last password change"]:
        return "expired"
    return "empty"


def is_public_session(uid, user, status):
    # This is a UI/shade decision only. The display manager repeats the root
    # proof against the actual locked shadow entry before local admission.
    if uid != 1000 or user != "ming" or classify(user, status, (), "") != "locked":
        return False
    flag = Path("/run/ming-private-login/seat.conf")
    try:
        info = flag.lstat()
        base = flag.parent.lstat()
        return (base.st_uid == info.st_uid == 0 and stat.S_ISDIR(base.st_mode)
                and not base.st_mode & 0o022 and stat.S_ISREG(info.st_mode)
                and stat.S_IMODE(info.st_mode) == 0o644 and info.st_nlink == 1
                and 0 < info.st_size < 1024 and flag.resolve(strict=True) == flag
                and "pam-autologin-service=ming-deferred" in flag.read_text().splitlines())
    except (ValueError, OSError):
        return False


def query():
    try:
        uid = os.getuid()
        if uid != os.geteuid() or not 1000 <= uid < 60000:
            return "unavailable"
        entry = pwd.getpwuid(uid)
        user = entry.pw_name
        if (entry.pw_uid != uid or not re.fullmatch("[a-z_][a-z0-9_-]{0,31}", user)
                or user in ("minglive", "root", "nobody") or entry.pw_dir != "/home/"+user):
            return "unavailable"
        records = [s.split(":") for s in Path("/etc/passwd").read_text().splitlines()]
        local = [r for r in records if len(r)==7 and (r[0]==user or r[2]==str(uid))]
        if (len(local)!=1 or local[0][:3] != [user, "x", str(uid)] or local[0][5]!=entry.pw_dir
                or local[0][6] not in ("/bin/bash", "/bin/sh", "/usr/bin/bash")):
            return "unavailable"
        status = read(["/usr/bin/passwd", "-S", user])
        if is_public_session(uid, user, status) and status == read(["/usr/bin/passwd", "-S", user]):
            return "deferred"
        if status.split()[1:2] != ["NP"]:
            return classify(user, status, (), "")
        groups = read(["/usr/bin/id", "-nG", user]).split()
        aging = read(["/usr/bin/chage", "-l", user])
        if status != read(["/usr/bin/passwd", "-S", user]):
            return "unavailable"
        return classify(user, status, groups, aging)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        return "unavailable"


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit(2)
    print(query())
