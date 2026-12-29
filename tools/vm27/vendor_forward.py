"""One QEMU guestfwd TCP stream. Forward TLS unchanged to one fixed public origin.

No listener, DNS service, TLS interception or persisted traffic. A short-lived,
root-owned permit is opened before dropping privileges and checked throughout.
"""
import ipaddress
import os
from pathlib import Path
import pwd
import re
import select
import socket
import stat
import sys
import time


HOSTS = ("dldir1v6.qq.com", "qqdl.gtimg.cn", "im.qq.com", "updatecdn.meeting.qq.com",
         "dl3.xmind.app", "open.u-tools.cn", "res.u-tools.cn",
         "download.codebuddy.cn", "www.workbuddy.cn")


def public_address(address):
    ip = ipaddress.IPv4Address(address)
    if (str(ip) != address or not ip.is_global or ip.is_multicast or ip.is_reserved
            or ip.is_loopback or ip.is_link_local or ip.is_unspecified):
        raise ValueError()
    return address


def offered_name(hello):
    """Read only the public SNI of a complete initial TLS ClientHello."""
    pos = 0

    def take(length):
        nonlocal pos
        end = pos + length
        if end > len(hello):
            raise ValueError()
        data = hello[pos:end]
        pos = end
        return data

    def field(width):
        return take(int.from_bytes(take(width), "big"))

    if take(1) != b"\x01" or int.from_bytes(take(3), "big") != len(hello) - 4:
        raise ValueError()
    take(34)
    field(1)
    field(2)
    field(1)
    if int.from_bytes(take(2), "big") != len(hello) - pos:
        raise ValueError()
    name = None
    while pos < len(hello):
        kind, value = take(2), field(2)
        if kind == b"\0\0":
            if (name is not None or len(value) < 6 or int.from_bytes(value[:2], "big") != len(value) - 2
                    or value[2] != 0 or int.from_bytes(value[3:5], "big") != len(value) - 5):
                raise ValueError()
            name = value[5:].decode("ascii")
    return name


def exact(length):
    data = b""
    while len(data) < length:
        if not select.select([0], [], [], 8)[0]:
            raise TimeoutError()
        part = os.read(0, length - len(data))
        if not part:
            raise EOFError()
        data += part
    return data


MEASURES = ("started", "hello", "origin", "connected", "sent", "received", "mib", "bulk", "timeout", "failed")


def forward(host, address, permit):
    if host not in HOSTS or os.geteuid() != 0 or not re.fullmatch(r"/tmp/ming27-[a-z0-9_]{8}/vendor-access", permit):
        raise ValueError()
    public_address(address)
    fd = os.open(permit, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != 0
            or (host + " " + address) not in os.read(fd, 512).decode().splitlines()):
        raise ValueError()
    stats = os.open(permit + ".stats", os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)

    def observe(label):
        if label in MEASURES:
            os.write(stats, (host + " " + label + "\n").encode("ascii"))

    observe("started")
    user = pwd.getpwnam("nobody")
    os.chdir("/")
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    os.environ.clear()
    end = time.monotonic() + 370
    try:
        transfer(fd, host, address, end, observe)
    except TimeoutError:
        observe("timeout")
        raise
    except Exception:
        observe("failed")
        raise


def transfer(fd, host, address, end, observe):
    header = exact(5)
    size = int.from_bytes(header[3:], "big")
    if header[:2] != b"\x16\x03" or not 40 <= size <= 16384:
        return
    hello = exact(size)
    observe("hello")
    if offered_name(hello) != host or os.fstat(fd).st_nlink != 1:
        return
    observe("origin")
    with socket.create_connection((address, 443), timeout=12) as stream:
        observe("connected")
        stream.sendall(header + hello)
        observe("sent")
        received = 0
        while time.monotonic() < end and os.fstat(fd).st_nlink == 1:
            for channel in select.select([0, stream], [], [], 1)[0]:
                if channel == 0:
                    packet = os.read(0, 65536)
                    if not packet:
                        return
                    stream.sendall(packet)
                else:
                    packet = stream.recv(65536)
                    if not packet:
                        return
                    for minimum, label in ((1, "received"), (1024**2, "mib"), (150*1024**2, "bulk")):
                        if received < minimum <= received + len(packet):
                            observe(label)
                    received += len(packet)
                    while packet:
                        packet = packet[os.write(1, packet):]


if __name__ == "__main__":
    try:
        forward(*sys.argv[1:])
    except Exception:
        raise SystemExit(1) from None
