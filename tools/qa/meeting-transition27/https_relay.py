"""Single-use HTTPS permit for the pinned Store update. No listening socket or TLS interception."""
import os
from pathlib import Path
import re
import stat
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "vm27")]
from meeting_scope import HOSTS, gate, require
import vendor_forward as tunnel

public_address = tunnel.public_address
LABELS = tunnel.MEASURES


def address(host, ip, permit):
    require(host == HOSTS[0] and re.fullmatch(r"/tmp/ming27-[a-z0-9_]{8}/vendor-access", permit))
    return public_address(ip)


def consume(folder, grant, host, ip):
    require(host == HOSTS[0] and grant == (host + " " + public_address(ip) + "\n").encode("ascii"))
    (folder / "meeting-stream").touch(mode=0o600, exist_ok=False)


def forward(host, ip, permit):
    gate()
    require(__debug__ and os.geteuid() == 0 and sys.flags.isolated and sys.platform == "linux"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release")
    address(host, ip, permit)
    folder = Path(permit).parent
    require(folder.resolve() == folder and folder.stat().st_uid == 0 and not folder.stat().st_mode & 0o077)
    end = time.monotonic() + 6
    while not os.path.exists(permit) and os.path.exists(permit + ".pending") and time.monotonic() < end:
        time.sleep(.04)
    fd = os.open(permit, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and meta.st_nlink == 1
                and not meta.st_mode & 0o077 and 0 < meta.st_size < 512)
        consume(folder, os.read(fd, 512), host, ip)
        require(os.fstat(fd).st_nlink == 1)
    finally:
        os.close(fd)
    tunnel.forward(host, ip, permit)


if __name__ == "__main__":
    try:
        forward(*sys.argv[1:])
    except Exception:
        raise SystemExit(1) from None
