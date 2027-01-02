"""Bounded verification for public ToDesk DEBs. No disk image, extraction or package installation."""
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import re
import runpy
import sys
import tarfile
import time
import urllib.request

TYPES = {"todesk": "5.2.5.0", "todesk-previous": "5.2.4.0"}
SIGNALS = {
    "service": rb"\bsystemctl\b|update-rc\.d|/etc/init\.d|start-stop-daemon|invoke-rc\.d",
    "user-data": rb"(\.config|/home|\.local|\.todesk|user_info\.ini)",
    "startup": rb"autostart|rc\.local|cron|systemd/system",
    "removal": rb"\brm\s+-|/uninstall",
    "privileged": rb"sudoers|setcap|polkit|chmod\s+[246][0-7]{3}",
    "fetch": rb"\b(?:apt-get|curl|wget|ssh|apt-key)\b",
    "policy": rb"apparmor|firewall|ufw|sources\.list|iptables",
    "launch": rb"\b(ToDesk|ToDesk_Service)\b",
}


def require(value):
    if not value:
        raise ValueError("publisher object mismatch")


def control(data):
    # Use an in-memory reader. Never extract script content, names or paths to disk.
    rows = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|*") as tar:
        total = 0
        for count, member in enumerate(tar):
            total += member.size
            require(count < 256 and 0 <= member.size and total < 4 * 1024**2)
            name = str(Path(member.name))
            if name not in ("control", "preinst", "prerm", "postinst", "postrm"):
                continue
            require(name not in rows and member.isfile() and member.size <= 2*1024**2)
            body = tar.extractfile(member).read()
            rows[name] = dict(sha256=hashlib.sha256(body).hexdigest())
            if name == "control":
                for key in ("Package", "Version", "Architecture"):
                    match = re.findall(rb"^" + key.encode() + rb":[ \t]*([a-zA-Z0-9.+:~-]{1,95})\s*$", body, re.M)
                    require(len(match) == 1)
                    rows[name][key] = match[0].decode()
            else:
                rows[name]["signals"] = {label: hits for label, hits in [
                    (key, [n for n, line in enumerate(body.splitlines(), 1)
                           if not line.strip().startswith(b"#") and re.search(pattern, line, re.I)])
                    for key, pattern in SIGNALS.items()] if hits}
    require(rows.get("control",{}).get("Architecture") == "amd64")
    return rows


def archive(stream, size, deadline):
    digest = hashlib.sha256()
    count = 0
    def consume(n):
        nonlocal count
        require(0 <= n <= 2097152 and time.monotonic() <= deadline and count+n <= size)
        part = stream.read(n)
        require(len(part) == n)
        count += len(part)
        digest.update(part)
        return part
    require(consume(8) == b"!<arch>\n")
    result = {}
    for i in range(3):
        header = consume(60)
        require(header[58:] == b"\x60\n" and header[48:58].strip().isdigit())
        name = header[:16].strip().rstrip(b"/")
        n = int(header[48:58])
        require(0 < n <= size-count)
        if i == 0:
            require(name == b"debian-binary" and n == 4 and consume(n) == b"2.0\n")
        elif i == 1:
            require(name in (b"control.tar",b"control.tar.gz",b"control.tar.xz",b"control.tar.bz2"))
            result["metadata"] = control(consume(n))
        else:
            require(name in (b"data.tar.xz",b"data.tar.gz",b"data.tar.zst",b"data.tar.bz2"))
            while n > 0:
                n -= len(consume(min(n, 524288)))
        if count % 2:
            require(consume(1) == b"\n")
    require(count == size and stream.read(1) == b"")
    return dict(result, bytes=count, sha256=digest.hexdigest())


def audit(app):
    require(app in TYPES)
    source = runpy.run_path(str(Path(__file__).resolve().with_name("sources.py")))
    _, url, size, _ = source["STATIC"][app]
    require(url == "https://dl.todesk.com/linux/todesk-v" + TYPES[app] + "-amd64.deb")
    opener = urllib.request.build_opener(source["BoundRedirect"](url,url))
    request = urllib.request.Request(url,headers={"User-Agent":"Ming-Store/1 (X11; Linux x86_64)"})
    with opener.open(request,timeout=30) as conn:
        require(conn.status == 200 and conn.geturl() == url and conn.headers.get("Content-Length")==str(size))
        result = archive(conn,size,time.monotonic()+300)
    fields = result["metadata"]["control"]
    require(fields["Package"] == "ToDesk" and fields["Version"] == TYPES[app])
    return dict(result,app=app,source=url,utc=dt.datetime.now(dt.timezone.utc).isoformat(),
                publisher_digest_checked=False,signature_verified=False,inspected_payload=False,
                installed=False,launched=False,release_approved=False)


if __name__ == "__main__":
    require(len(sys.argv)==2 and sys.argv[1] in TYPES)
    try:
        print(json.dumps(audit(sys.argv[1]),sort_keys=True,indent=2))
    except Exception as error:
        print(json.dumps(dict(app=sys.argv[1],failure=type(error).__name__,
                              status=getattr(error,"code",None))))
        raise SystemExit(1) from None
