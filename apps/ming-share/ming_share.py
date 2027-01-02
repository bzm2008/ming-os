"""Explicit, temporary two-party file transfer. No directory or clipboard service."""
from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable

PAIR_SECONDS = 120
SHARE_SECONDS = 600
LIMIT = 64 * 1024 * 1024
BLOCK = 64 * 1024
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


class ShareError(Exception):
    """A user-facing failure, safe to display without paths or private data."""


def clock():
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


def token():
    return secrets.token_urlsafe(24)


def check(condition, message="连接已失效，请重新扫码。"):
    if not condition:
        raise ShareError(message)


def validate_name(name):
    check(isinstance(name, str) and name and name.strip() == name and not name.startswith(".")
          and not any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in name)
          and len(name.encode("utf-8")) <= 220, "请使用简短的普通文件名，不含路径、隐藏前缀或控制字符。")
    return name


def validate_size(size):
    check(type(size) is int and 0 <= size <= LIMIT, "每个文件最多 64 MiB。")
    return size


@dataclass(frozen=True)
class Network:
    name: str
    address: ipaddress.IPv4Interface

    @property
    def ip(self):
        return str(self.address.ip)

    def is_lan(self):
        net = self.address.network
        return (net.prefixlen <= 30 and self.address.ip not in (net.network_address, net.broadcast_address)
                and any(net.subnet_of(item) for item in PRIVATE))

    def permits(self, peer):
        addr = ipaddress.ip_address(peer)
        if self.ip == "127.0.0.1":  # Only used by the injected loopback test fixture.
            return peer == self.ip
        net = self.address.network
        return self.is_lan() and addr in net and addr not in (self.address.ip, net.network_address, net.broadcast_address)


def parse_networks(rows):
    found = []
    for row in rows:
        flags = set(row.get("flags", []))
        name = row.get("ifname", "")
        if (not {"UP", "BROADCAST"}.issubset(flags) or flags & {"LOOPBACK", "POINTOPOINT", "NOARP"}
                or name.startswith(("docker", "virbr", "veth", "br-", "tun", "tap", "wg", "tailscale"))):
            continue
        for info in row.get("addr_info", []):
            if info.get("family") != "inet" or info.get("scope") != "global":
                continue
            interface = Network(name, ipaddress.IPv4Interface(f"{info['local']}/{info['prefixlen']}"))
            if interface.is_lan():
                found.append(interface)
    return found


def networks():
    # Local kernel interface metadata only. No probes, broadcasts or DNS.
    data = subprocess.check_output(["ip", "-j", "-4", "addr", "show", "up"],
                                   timeout=4, stderr=subprocess.DEVNULL)
    return parse_networks(json.loads(data))


def tls_context(address):
    with tempfile.TemporaryDirectory(prefix="ming-share-") as tmp:
        crt, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
        config = Path(tmp) / "tls.cnf"
        config.write_text("[req]\ndistinguished_name = dn\n[dn]\n", encoding="ascii")
        subprocess.run(["openssl", "req", "-config", str(config), "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-sha256", "-days", "1", "-subj", "/CN=Ming Share",
                        "-addext", "subjectAltName=IP:" + address,
                        "-addext", "basicConstraints=critical,CA:FALSE",
                        "-keyout", str(key), "-out", str(crt)], check=True, timeout=12,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(crt, key)
        der = ssl.PEM_cert_to_DER_cert(crt.read_text("ascii"))
        return ctx, hashlib.sha256(der).hexdigest().upper(), ssl.DER_cert_to_PEM_cert(der)


def qr_png(url):
    # Never put a live invitation on the command line or in a persistent file.
    return subprocess.check_output(["qrencode", "-l", "M", "-s", "5", "-m", "4", "-o", "-"],
                                   input=url.encode("ascii"), timeout=5, stderr=subprocess.DEVNULL)


def identity(fd):
    info = os.fstat(fd)
    check(stat.S_ISREG(info.st_mode), "只能发送本机普通文件。")
    validate_size(info.st_size)
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


def open_folder(path):
    """Pin each path component without following links, including the final parent."""
    check(path.is_absolute() and path.anchor == "/" and ".." not in path.parts, "请选择本机目录。")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_destination(folder, name, size):
    try:
        os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        space = os.fstatvfs(folder)
        check(space.f_bavail * space.f_frsize >= size + 1048576, "保存位置空间不足。")
        return
    raise ShareError("已存在同名文件，请换一个名字。")


@dataclass
class Transfer:
    id: str
    direction: str
    name: str
    size: int
    state: str
    fd: int = -1
    dest: str = ""
    stamp: tuple = ()
    done: int = 0
    interrupt: Callable | None = None
    verify_location: Callable | None = None

    def public(self):
        return {key: getattr(self, key) for key in ("id", "direction", "name", "size", "state", "done")}

    def release(self):
        if self.fd != -1:
            os.close(self.fd)
            self.fd = -1


class Session:
    """One QR invitation, at most one approved peer and one outstanding transfer."""

    def __init__(self):
        self.lock = threading.RLock()
        self.until = clock() + PAIR_SECONDS
        self.page = "/" + token()
        self.invite = token()
        self.phase = "waiting"
        self.peer = self.code = self.secret = self.notice = ""
        self.transfer = None

    def active(self):
        with self.lock:
            if self.phase != "closed" and clock() >= self.until:
                self.close("连接已到期，已停止共享。")
            return self.phase != "closed"

    def close(self, notice="已停止共享。"):
        with self.lock:
            if self.phase != "closed":
                self.phase, self.notice = "closed", notice
                self.page = self.invite = self.code = self.secret = ""
                self.clear(interrupt=True)

    def pair(self, ip, invite):
        with self.lock:
            check(self.active() and self.phase == "waiting" and secrets.compare_digest(invite, self.invite))
            self.phase = "pending"
            self.page = self.invite = ""
            self.peer = ip
            self.code = f"{secrets.randbelow(1000000):06d}"
            self.secret = token()
            return {"secret": self.secret, "code": self.code}

    def authorize(self, ip, secret, pending=False):
        with self.lock:
            check(self.active() and self.peer == ip and self.secret and secrets.compare_digest(secret, self.secret)
                  and (self.phase == "paired" or (pending and self.phase == "pending")))

    def approve(self, code):
        with self.lock:
            check(self.active() and self.phase == "pending" and self.code == code)
            self.phase = "paired"
            self.until = clock() + SHARE_SECONDS
            self.code = ""

    def status(self, desktop=False):
        with self.lock:
            self.active()
            result = {"phase": self.phase, "seconds": max(0, int(self.until - clock() + .99)),
                      "file": self.transfer.public() if self.transfer else None, "notice": self.notice}
            if desktop:
                result.update(peer=self.peer, code=self.code)
            return result

    def ready(self):
        check(self.active() and self.phase == "paired")
        check(not self.transfer, "请先完成当前文件。")

    def send(self, path):
        name = validate_name(path.name)
        with self.lock:
            self.ready()
        folder = open_folder(path.parent)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        finally:
            os.close(folder)
        try:
            stamp = identity(fd)
            with self.lock:
                self.ready()
                self.transfer = Transfer(token(), "download", name, stamp[0], "ready", fd, stamp=stamp)
                self.notice = ""
        except BaseException:
            os.close(fd)
            raise

    def offer(self, name, size):
        with self.lock:
            self.ready()
            self.transfer = Transfer(token(), "upload", validate_name(name), validate_size(size), "offered")
            self.notice = ""
            return self.transfer.id

    def item(self, key, state=None):
        check(self.active() and self.phase == "paired")
        item = self.transfer
        check(item and item.id == key and (state is None or item.state == state), "文件已撤销或状态已改变。")
        return item

    def accept(self, key, path, *, directory=None, verify_location=None):
        name = validate_name(path.name)
        with self.lock:
            size = self.item(key, "offered").size
        fd = open_folder(path.parent) if directory is None else os.dup(directory)
        try:
            check_destination(fd, name, size)
            with self.lock:
                item = self.item(key, "offered")
                item.fd, item.dest, item.state = fd, name, "ready"
                item.verify_location = verify_location
        except BaseException:
            os.close(fd)
            raise

    def clear(self, interrupt=False):
        if self.transfer:
            if interrupt and self.transfer.interrupt:
                self.transfer.interrupt()
            self.transfer.release()
            self.transfer = None

    def cancel(self, key):
        with self.lock:
            self.item(key)
            self.clear(interrupt=True)
            self.notice = "已取消本次文件传输。"

    @contextlib.contextmanager
    def stream(self, key, direction, interrupt, length=None):
        with self.lock:
            item = self.item(key, "ready")
            check(item.direction == direction and (length is None or item.size == length), "文件信息不一致。")
            fd = os.dup(item.fd)
            item.state = "active"
            item.interrupt = interrupt
        try:
            yield item, fd
        except BaseException:
            with self.lock:
                if self.transfer is item:
                    self.clear()
                    self.notice = "传输中断，请检查文件、连接和磁盘空间后重试。"
            raise
        finally:
            os.close(fd)

    def copy(self, item, read, write):
        while item.done < item.size:
            with self.lock:
                self.item(item.id, "active")
            chunk = read(min(BLOCK, item.size - item.done))
            check(chunk, "传输中断。")
            with self.lock:
                self.item(item.id, "active")
            write(chunk)
            with self.lock:
                item.done += len(chunk)

    def download(self, key, begin, write, interrupt=None):
        with self.stream(key, "download", interrupt) as (item, fd):
            check(identity(fd) == item.stamp, "文件已更改，请重新选择。")
            begin(item.size)
            def read(count):
                chunk = os.read(fd, count)
                check(identity(fd) == item.stamp, "文件已更改，请重新选择。")
                return chunk
            self.copy(item, read, write)
            with self.lock:
                self.item(key, "active")
                self.clear()
                self.notice = "已发送，请在手机上保存。"

    def upload(self, key, length, read, interrupt=None):
        with self.stream(key, "upload", interrupt, length) as (item, folder):
            def verify(size):
                if item.verify_location:
                    try:
                        item.verify_location(folder, size)
                    except (OSError, ValueError) as exc:
                        raise ShareError("授权位置已变化，请重新选择。") from exc

            verify(length)
            temp = ".ming-share-" + token()
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            created = os.fstat(fd)
            try:
                with os.fdopen(fd, "wb") as out:
                    self.copy(item, read, out.write)
                    out.flush()
                    os.fsync(out.fileno())
                verify(0)
                with self.lock:
                    self.item(key, "active")
                    check(os.path.samestat(created, os.stat(temp, dir_fd=folder, follow_symlinks=False)),
                          "暂存文件已更改，未发布。")
                    # Publish only a complete file. link fails atomically on any existing name.
                    os.link(temp, item.dest, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
                    self.clear()
                    self.notice = "文件已保存到电脑。"
            finally:
                if os.path.samestat(created, os.stat(temp, dir_fd=folder, follow_symlinks=False)):
                    os.unlink(temp, dir_fd=folder)
                    os.fsync(folder)
