"""One restricted QEMU guestfwd stream. No listener and no TLS termination."""
import os
from pathlib import Path
import pwd
import re
import select
import socket
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "vm27"))
from vendor_forward import public_address, exact, offered_name

HOSTS = ("github.com", "release-assets.githubusercontent.com")
LABELS = ("hello", "connected", "received", "bulk", "failed")


def address(host, ip, permit):
    if host not in HOSTS or not re.fullmatch(r"/tmp/ming27-[a-z0-9_]{8}/vendor-access", permit):
        raise ValueError()
    return public_address(ip)


def forward(host, ip, permit):
    address(host, ip, permit)
    if os.geteuid() != 0 or not sys.flags.isolated or sys.platform != "linux":
        raise ValueError()
    # The real helper may reach TLS before the next GTK tick sees its
    # claimed request. Nothing is read or forwarded until that proof arrives.
    limit = time.monotonic()+5
    while not os.path.exists(permit) and os.path.exists(permit+".pending") and time.monotonic() < limit:
        time.sleep(.04)
    fd = os.open(permit, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid or info.st_nlink != 1
            or host + " " + ip not in os.read(fd, 512).decode("ascii").splitlines()):
        raise ValueError()
    stats = os.open(permit+".stats", os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
    metadata = os.fstat(stats)
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid or metadata.st_nlink != 1 or metadata.st_size >= 8192:
        raise ValueError()
    low = pwd.getpwnam("nobody")
    os.chdir("/")
    os.setgroups([])
    os.setgid(low.pw_gid)
    os.setuid(low.pw_uid)
    os.environ.clear()

    def note(label):
        if label in LABELS:
            os.write(stats, (host + " " + label + "\n").encode("ascii"))

    def allowed():
        return os.fstat(fd).st_nlink == 1 and time.monotonic() < deadline

    deadline = time.monotonic() + 300
    header = exact(5)
    size = int.from_bytes(header[3:], "big")
    if header[:2] != b"\x16\x03" or not 40 <= size <= 16384:
        return
    hello = exact(size)
    if offered_name(hello) != host or not allowed():
        return
    note("hello")
    sent = size + 5
    received = 0
    limit = 2*1024**2 if host == HOSTS[0] else 144*1024**2
    try:
        with socket.create_connection((ip, 443), timeout=10) as stream:
            if not allowed():
                return
            note("connected")
            stream.sendall(header + hello)
            while allowed():
                for channel in select.select([0, stream], [], [], .3)[0]:
                    if channel == 0:
                        chunk = os.read(0, 65536)
                        sent += len(chunk)
                        if not chunk or sent > 128*1024 or not allowed():
                            return
                        stream.sendall(chunk)
                    else:
                        chunk = stream.recv(65536)
                        if not chunk or received + len(chunk) > limit or not allowed():
                            return
                        for threshold, label in ((1, "received"), (100*1024**2, "bulk")):
                            if received < threshold <= received + len(chunk):
                                note(label)
                        received += len(chunk)
                        while chunk and allowed():
                            chunk = chunk[os.write(1, chunk):]
    except Exception:
        note("failed")
        raise


if __name__ == "__main__":
    try:
        forward(*sys.argv[1:])
    except Exception:
        raise SystemExit(1) from None
