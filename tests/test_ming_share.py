"""Synthetic loopback only. No desktop session, real interfaces or personal files."""
import hashlib
import http.client
import io
import ipaddress
import json
import os
from pathlib import Path
import ssl
import stat
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1] / "apps" / "ming-share"
sys.path.insert(0, str(ROOT))
try:
    import ming_share as share
    from share_server import Host
finally:
    sys.path.pop(0)


@pytest.fixture
def folder(tmp_path):
    # macOS /var is a link. The application deliberately rejects symlink components.
    return tmp_path.resolve()


@pytest.fixture
def paired():
    session = share.Session()
    result = session.pair("127.0.0.1", session.invite)
    session.approve(result["code"])
    try:
        yield session
    finally:
        session.close()


def test_local_interface_filter():
    def row(name, ip, prefix=24):
        return {"ifname": name, "flags": ["UP", "BROADCAST"],
                "addr_info": [{"family": "inet", "scope": "global", "local": ip, "prefixlen": prefix}]}

    rows = [row("wlan0", "192.168.1.2"), row("lo", "127.0.0.1"), row("public", "203.0.113.4"),
            row("badmask", "192.168.1.2", 8), row("tun0", "10.0.0.5"), row("docker0", "172.16.1.2"),
            row("not-private", "169.254.2.1"), row("small", "10.0.0.2", 32)]
    lan, = share.parse_networks(rows)
    assert lan.name == "wlan0" and lan.permits("192.168.1.44")
    for ip in ("192.168.1.0", "192.168.1.255", "192.168.1.2", "192.168.0.4", "203.0.113.4", "127.0.0.1"):
        assert not lan.permits(ip)


def test_single_use_pair_and_expiry(monkeypatch):
    now = [5]
    monkeypatch.setattr(share, "clock", lambda: now[0])
    session = share.Session()
    invitation = session.invite
    client = session.pair("127.0.0.1", invitation)
    assert session.status()["seconds"] == 120 and len(client["code"]) == 6
    assert not session.page and not session.invite
    for action in (lambda: session.pair("127.0.0.1", invitation),
                   lambda: session.offer("test", 0), lambda: session.approve("stale"),
                   lambda: session.authorize("127.0.0.1", client["secret"]),
                   lambda: session.authorize("127.0.0.2", client["secret"], pending=True)):
        with pytest.raises(share.ShareError):
            action()
    now[0] += 120
    with pytest.raises(share.ShareError):
        session.approve(client["code"])
    assert session.status()["phase"] == "closed" and not session.secret


@pytest.mark.parametrize("name", ["", "/absolute", "a/b", "a\\b", ".", "..", ".profile", "a:1", "a\n",
                                  "hello\x00.jpg", "photo\u202e.jpg", "表" * 80, 42])
def test_unsafe_name(paired, name):
    with pytest.raises(share.ShareError):
        paired.offer(name, 5)
    assert paired.transfer is None


@pytest.mark.parametrize("size", [-1, True, "9", share.LIMIT + 1])
def test_invalid_size(paired, size):
    with pytest.raises(share.ShareError):
        paired.offer("sample", size)


def test_explicit_upload_approval_and_collision(paired, folder):
    data = b"synthetic"
    key = paired.offer("手机 原名.txt", len(data))
    with pytest.raises(share.ShareError):
        paired.upload(key, len(data), io.BytesIO(data).read)
    assert not list(folder.iterdir())
    dest = folder / "另存为.txt"
    dest.write_bytes(b"keep")
    with pytest.raises(share.ShareError):
        paired.accept(key, dest)
    dest = folder / "test.txt"
    paired.accept(key, dest)
    assert not dest.exists() and "test.txt" not in json.dumps(paired.status())
    with pytest.raises(share.ShareError):
        paired.upload(key, 0, io.BytesIO(data).read)
    dest.write_bytes(b"newer")
    with pytest.raises(FileExistsError):
        paired.upload(key, len(data), io.BytesIO(data).read)
    assert dest.read_bytes() == b"newer"
    assert len(list(folder.iterdir())) == 2
    assert paired.transfer is None


def test_truncated_or_revoked_upload_cleans_up(paired, folder):
    dest = folder / "photo.jpg"
    key = paired.offer("photo.jpg", 8)
    paired.accept(key, dest)
    with pytest.raises(share.ShareError):
        paired.upload(key, 8, io.BytesIO(b"half").read)
    assert not list(folder.iterdir())
    key = paired.offer("photo.jpg", 8)
    paired.accept(key, dest)

    def cancel(count):
        paired.cancel(key)
        return b"x" * count

    with pytest.raises(share.ShareError):
        paired.upload(key, 8, cancel)
    assert not list(folder.iterdir())


def test_symlinks_directories_and_special_files(paired, folder):
    source = folder / "synthetic.txt"
    source.write_text("chosen")
    alias = folder / "link"
    alias.symlink_to(source)
    link = folder / "subdir"
    link.symlink_to(folder)
    pipe = folder / "pipe"
    os.mkfifo(pipe)
    for path in (alias, folder, pipe, link / source.name):
        with pytest.raises((OSError, share.ShareError)):
            paired.send(path)
    key = paired.offer(source.name, 3)
    for path in (alias, link / "new.txt"):
        with pytest.raises((OSError, share.ShareError)):
            paired.accept(key, path)
    assert source.read_text() == "chosen"


def test_changed_file_and_cancelled_download(paired, folder):
    source = folder / "sample"
    source.write_bytes(b"before")
    paired.send(source)
    key = paired.transfer.id
    source.write_bytes(b"after")
    out = io.BytesIO()
    with pytest.raises(share.ShareError):
        paired.download(key, lambda _: None, out.write)
    assert not out.getvalue() and not paired.transfer
    source.write_bytes(b"x" * (2 * share.BLOCK))
    paired.send(source)
    key = paired.transfer.id

    def write(chunk):
        out.write(chunk)
        paired.close()

    with pytest.raises(share.ShareError):
        paired.download(key, lambda _: None, write)
    assert len(out.getvalue()) == share.BLOCK and not paired.active()


@pytest.fixture
def host():
    server = Host(share.Network("synthetic", ipaddress.ip_interface("127.0.0.1/32")))
    assert server.server_address[0] == "127.0.0.1"
    server.start()
    try:
        yield server
    finally:
        server.stop()
        assert not server.thread.is_alive() and server.socket.fileno() == -1


def request(host, path, auth=None, data=b"", key=None, **headers):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=host.certificate)
    client = http.client.HTTPSConnection(*host.server_address, context=context, timeout=4)
    try:
        client.connect()
        assert hashlib.sha256(client.sock.getpeercert(True)).hexdigest().upper() == host.fingerprint
        if auth:
            headers.setdefault("Origin", host.origin)
            headers["Authorization"] = "Bearer " + auth
        if key:
            headers["X-Ming-File"] = key
        client.request("POST" if auth else "GET", path, data, headers)
        response = client.getresponse()
        assert response.getheader("Cache-Control") == "no-store"
        assert response.getheader("Access-Control-Allow-Origin") is None
        assert response.getheader("Set-Cookie") is None
        return response.status, response.read()
    finally:
        client.close()


def test_https_pair_origin_and_denial(host):
    state = host.state
    page, invitation = state.page, state.invite
    assert request(host, "/") == (404, b"")
    assert request(host, page, Host="other.invalid") == (404, b"")
    status, data = request(host, page)
    assert status == 200 and invitation.encode() not in data and b"MING_NONCE" not in data
    assert request(host, "/pair", invitation, Origin="https://other.invalid") == (403, b"")
    assert request(host, "/pair", invitation, Host="other.invalid") == (403, b"")
    assert request(host, "/pair", share.token()) == (403, b"")
    result = json.loads(request(host, "/pair", invitation)[1])
    assert request(host, page) == (404, b"")
    assert request(host, "/pair", invitation) == (403, b"")
    for route in ("/download", "/upload", "/offer", "/approve", "/cancel"):
        assert request(host, route, result["secret"]) == (403, b"")
    assert json.loads(request(host, "/status", result["secret"])[1])["phase"] == "pending"
    state.close("拒绝")
    host.thread.join(2)
    assert not host.thread.is_alive() and not state.secret


def test_https_both_directions_and_disconnect(host, folder):
    state = host.state
    pair = json.loads(request(host, "/pair", state.invite)[1])
    secret = pair["secret"]
    state.approve(pair["code"])
    assert 598 <= state.status()["seconds"] <= 600
    assert request(host, "/status", share.token())[0] == 403
    source = folder / "电脑 样本.txt"
    source.write_bytes(os.urandom(share.BLOCK + 19))
    assert json.loads(request(host, "/status", secret)[1])["file"] is None
    state.send(source)
    key = json.loads(request(host, "/status", secret)[1])["file"]["id"]
    assert request(host, "/download", secret, key="other")[0] == 403
    assert request(host, "/download", secret, key=key) == (200, source.read_bytes())
    assert request(host, "/download", secret, key=key)[0] == 403

    for i, data in enumerate((b"", os.urandom(share.BLOCK + 17))):
        meta = json.dumps({"name": "手机 样本.txt", "size": len(data)}).encode()
        key = json.loads(request(host, "/offer", secret, meta)[1])["id"]
        # Withhold bytes until approval. A correctly rejected early request may
        # close TLS before sendall finishes; verify denial at the headers instead.
        assert request(host, "/upload", secret, b"", key, **{"Content-Length": str(len(data))})[0] == 403
        assert not (folder / f"接收 {i}.txt").exists()
        target = folder / f"接收 {i}.txt"
        state.accept(key, target)
        assert request(host, "/upload", secret, data, key)[0] == 200
        assert target.read_bytes() == data and stat.S_IMODE(target.stat().st_mode) == 0o600
    assert request(host, "/disconnect", secret)[0] == 200
    assert not state.active()


def test_host_enforces_expiry_without_gui(host):
    host.state.until = share.clock() - 1
    host.thread.join(2)
    assert host.socket.fileno() == -1 and host.state.phase == "closed"


@pytest.mark.parametrize("terminate", [False, True])
def test_interrupted_https_upload_is_removed(host, folder, terminate):
    import time
    pair = json.loads(request(host, "/pair", host.state.invite)[1])
    host.state.approve(pair["code"])
    key = host.state.offer("example.bin", share.BLOCK * 2)
    host.state.accept(key, folder / "synthetic.bin")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=host.certificate)
    client = http.client.HTTPSConnection(*host.server_address, context=context, timeout=4)
    try:
        client.putrequest("POST", "/upload")
        client.putheader("Origin", host.origin)
        client.putheader("Authorization", "Bearer " + pair["secret"])
        client.putheader("X-Ming-File", key)
        client.putheader("Content-Length", str(share.BLOCK * 2))
        client.endheaders()
        client.send(b"x" * share.BLOCK)
        for _ in range(200):
            if host.state.status()["file"]["done"]:
                break
            time.sleep(.01)
        assert host.state.transfer.done == share.BLOCK
        assert not (folder / "synthetic.bin").exists()
        if terminate:
            host.stop()
            assert not host.thread.is_alive()
        else:
            host.state.cancel(key)
            assert host.state.active() and not host.state.transfer
        for _ in range(200):
            if not list(folder.iterdir()):
                break
            time.sleep(.01)
        assert not list(folder.iterdir())
    finally:
        client.close()
