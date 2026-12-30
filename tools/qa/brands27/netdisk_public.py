"""One publisher-selected public Linux package. Strictly static CI intake.

No accounts, session tokens, configured proxies, installer execution, reusable
redirect URL, new Store policy, or permission to distribute an artifact.
"""
import http.client
import ipaddress
import os
from pathlib import Path
import re
import socket
import ssl
import tempfile
import time
from urllib.parse import urlsplit


ORIGIN = "https://pkg-ant.baidu.com/issue/netdisk/LinuxGuanjia/8.11.2/baidunetdisk_8.11.2_amd64.deb"
SIZE = 265624332


def check(cond, label="redirect-denied"):
    if not cond:
        raise ValueError(label)


def destination(url, redirected):
    check(type(url) is str and re.fullmatch(r"[!-~]{1,4096}", url)
          and "\\" not in url and "#" not in url and url.startswith("https://"))
    parts = urlsplit(url)
    if not redirected:
        check(url == ORIGIN)
    else:
        # The publisher download selector currently delegates to one TLS CDN
        # host and a nondefault port. This is NOT a general redirect rule.
        check(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.antpcdn\.com:19001", parts.netloc)
              and parts.path.startswith("/") and not parts.path.startswith("//")
              and not any(t in (".","..") for t in parts.path.split("/")))
    return parts


def routable(value):
    ip = ipaddress.ip_address(value)
    return (ip.version == 4 and ip.is_global and not ip.is_multicast
            and not ip.is_reserved and not ip.is_unspecified and not ip.is_loopback)


def connect(addresses, port):
    # Let HTTPS use a second upstream A record if the first TCP connection
    # stalls. Never repeat TLS validation, a GET, a denial or a short body.
    choices = list(dict.fromkeys(addresses))[:2]
    check(choices and all(routable(x) for x in choices))
    for i, addr in enumerate(choices):
        try:
            return socket.create_connection((addr, port), timeout=22)
        except (TimeoutError, ConnectionRefusedError):
            if i + 1 == len(choices):
                raise


def request(parts, report):
    report["transfer_step"] = "resolve"
    port = parts.port or 443
    hosts = socket.getaddrinfo(parts.hostname, port, socket.AF_INET, socket.SOCK_STREAM)
    public = {entry[4][0] for entry in hosts}
    check(0 < len(public) <= 64 and all(routable(h) for h in public))
    # Use the validated numeric address for the connection and the original
    # DNS name for both TLS verification and the HTTPS Host header.
    tls = ssl.create_default_context()
    conn = http.client.HTTPSConnection(parts.hostname, port, timeout=35, context=tls)
    report["transfer_step"] = "connect"
    raw = connect([row[4][0] for row in hosts], port)
    try:
        check(raw.getpeername()[0] in public)
        raw.settimeout(35)
        report["transfer_step"] = "tls"
        conn.sock = tls.wrap_socket(raw, server_hostname=parts.hostname)
        report["transfer_step"] = "headers"
        conn.request("GET", parts.path + ("?" + parts.query if parts.query else ""),
                     headers={"User-Agent":"Ming-Store/1", "Accept-Encoding":"identity"})
        return conn, conn.getresponse()
    except BaseException:
        raw.close()
        conn.close()
        raise


def retrieve(dest, report):
    check(__debug__ and os.getuid() != 0 and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
          and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release"
          and dest == Path(os.environ["RUNNER_TEMP"]) / "packet/official.deb"
          and dest.parent.resolve(strict=True) == dest.parent and not os.path.lexists(dest), "identity")
    report.update(static_only=True, release_hold=True, store_direct_install=False, origin_status=None,
                  delegated=False, publisher_signature_verified=False, new_application_count=0)
    started = time.monotonic()
    url = ORIGIN
    for delegated in (False, True):
        parts = destination(url, delegated)
        report["delegated"] = delegated
        conn, response = request(parts, report)
        try:
            if not delegated:
                report["origin_status"] = response.status
            if response.status == 302 and not delegated:
                links = response.headers.get_all("Location", [])
                check(len(links) == 1)
                url = links[0]
                continue
            report["response_status"] = response.status
            check(response.status == 200)
            check(response.headers.get_all("Content-Length") == [str(SIZE)]
                  and not response.getheader("Transfer-Encoding")
                  and response.getheader("Content-Encoding", "identity") == "identity", "length")
            report["transfer_step"] = "body"
            with tempfile.TemporaryDirectory(dir=str(dest.parent)) as tmp:
                artifact = Path(tmp) / "object"
                with artifact.open("xb") as out:
                    while out.tell() < SIZE:
                        check(time.monotonic()-started < 380, "limit")
                        data = response.read(min(256*1024, SIZE-out.tell()))
                        check(data, "length")
                        if not out.tell():
                            check(data.startswith(b"!<arch>\ndebian-binary"), "not-deb")
                        out.write(data)
                    check(out.tell() == SIZE and not response.read(1), "length")
                os.link(artifact, dest)
            report["transfer_step"] = "received"
            return
        finally:
            response.close()
            conn.close()
    raise ValueError("redirect-denied")
