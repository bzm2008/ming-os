"""A single direct selector TLS stream, then one CDN stream. Never inspect HTTP."""
import os
from pathlib import Path
import re
import stat
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "vm27")]
from lark_scope import HOSTS, require
import vendor_forward as tunnel

public_address = tunnel.public_address
LABELS = tunnel.MEASURES


def address(host, ip, permit):
    require(any(host in row for row in HOSTS.values())
            and re.fullmatch(r"/tmp/ming27-[a-z0-9_]{8}/vendor-access", permit))
    return public_address(ip)


def ticket(host, ip, grant):
    lines = grant.splitlines()
    origins = tuple(line.split(" ")[0] for line in lines)
    require(origins in HOSTS.values() and host + " " + ip in lines)
    for name, line in zip(origins, lines):
        require(line == name + " " + public_address(line.split(" ")[1]))
    return origins, "selector" if host == origins[0] else "content"


def forward(host, ip, permit):
    require(__debug__ and os.geteuid() == 0 and sys.flags.isolated and sys.platform == "linux"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release")
    address(host, ip, permit)
    end = time.monotonic() + 6
    while not os.path.exists(permit) and os.path.exists(permit + ".pending") and time.monotonic() < end:
        time.sleep(.04)
    folder = Path(permit).parent
    require(folder.resolve() == folder and folder.stat().st_uid == 0 and not folder.stat().st_mode & 0o077)
    fd = os.open(permit, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and not info.st_mode & 0o077 and 0 < info.st_size < 512)
        origins, role = ticket(host, ip, os.read(fd, 512).decode("ascii"))
        if role == "content":
            require((folder / "selector").is_file())
        # All eligible CDN nodes share this ticket. No reconnects, including
        # by install scripts, even if the GUI event loop stops responding.
        (folder / role).touch(mode=0o600, exist_ok=False)
        require(os.fstat(fd).st_nlink == 1)
    finally:
        os.close(fd)
    tunnel.HOSTS = origins
    tunnel.forward(host, ip, permit)


if __name__ == "__main__":
    try:
        forward(*sys.argv[1:])
    except Exception:
        raise SystemExit(1) from None
