"""Non-listening, two-origin TLS byte relay for the private publisher guest only."""
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from vendor_forward import public_address, transfer, MEASURES

HOSTS = ("flathub.org", "dl.flathub.org")


def forward(host, address, permit):
    if host not in HOSTS or os.geteuid() != 0 or not re.fullmatch(r"/tmp/ming27-[a-z0-9_]{8}/publisher-access", permit):
        raise ValueError("unknown origin")
    public_address(address)
    fd = os.open(permit, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_nlink != 1
            or (host + " " + address) not in os.read(fd, 512).decode("ascii").splitlines()):
        raise ValueError("missing approval")
    stats = os.open(permit + ".stats", os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
    account = pwd.getpwnam("nobody")
    os.chdir("/")
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    os.environ.clear()

    def count(label):
        if label in MEASURES:
            os.write(stats, f"{host} {label}\n".encode("ascii"))

    # Existing forwarder checks complete ClientHello/SNI before opening the
    # pinned public IPv4:443 and checks permit link count throughout transfer.
    transfer(fd, host, address, time.monotonic() + 360, count)


if __name__ == "__main__":
    try:
        forward(*sys.argv[1:])
    except Exception:
        raise SystemExit(1) from None
