"""Offline VM only. Use installed update panel API, broker, pkexec and A/B helper."""
import asyncio
import base64
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import struct
import sys
import tempfile
import time
from xml.etree import ElementTree

HERE = Path("/usr/local/lib/ming-beta-qa")
RUNTIME = Path("/run/ming-beta-qa")
WIRE = str(RUNTIME / "events")
SOURCE = Path("/home/.ming-beta-qa/target.iso")
KEY = Path("/etc/ming-update/ota-release.minisign.pub")
EVENTS = ("session", "unpaired", "wrong-user", "linked", "bad-signature", "revoked",
          "bad-sha", "partial", "resumed", "downloaded", "preauth", "challenge",
          "postauth", "staged", "clean")
ERRORS = ("failed", "no-focus", "no-user", "no-message", "no-entry", "no-dialog",
          "storage", "space", "offline", "denied", "stage", "integrity", "unverified")


def mark(label):
    assert label in EVENTS + ERRORS
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(label.encode("ascii"), WIRE)


def relay():
    """An unprivileged reporter, no secret or command traffic over the wire."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        channel.settimeout(800)
        for _ in range(30):
            data, meta, flags, _ = channel.recvmsg(32, socket.CMSG_SPACE(12))
            assert not flags and len(meta) == 1
            level, kind, creds = meta[0]
            assert (level, kind) == (socket.SOL_SOCKET, socket.SCM_CREDENTIALS)
            pid, uid, _ = struct.unpack("iII", creds)
            assert uid == os.getuid() and pid > 1
            label = data.decode("ascii")
            assert label in EVENTS + ERRORS
            if label == "challenge":
                assert Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") == [
                    b"/usr/bin/python3", b"-IB", bytes(HERE / "session.py"), b""]
            print(f"BETA_STAGE:{label};", flush=True)
            if label in ERRORS or label == "clean":
                return


class Memory:
    """Synthetic identity and grant are discarded with the desktop process."""
    def __init__(self, value=None):
        self.value = value

    async def lookup(self):
        return self.value

    async def store(self, value):
        self.value = value

    async def clear(self):
        self.value = None


class Site:
    """No external requests. Delivery bytes are the pinned ISO on the private guest disk."""
    def __init__(self, doc):
        self.doc = doc
        payload = base64.urlsafe_b64encode(json.dumps(dict(exp=int(time.time())+1800)).encode()).decode()
        self.account = "offline." + payload.rstrip("=") + "." + secrets.token_hex(24)
        self.device = self.id = self.poll = None
        self.wrong_user = self.bad_signature = self.revoked = False
        self.corrupt = self.interrupt = False
        self.ranges = []
        self.deletes = 0

    def route(self, client, method, path, **options):
        assert options["allow_redirects"] is False
        assert path.startswith(BASE + "/") or path == "/api/auth/me"
        assert (self.account in options["headers"].get("Authorization", "")) == (path == "/api/auth/me")
        return client.request(method, self.loopback + path, **options)

    async def serve(self, req):
        assert req.remote == "127.0.0.1"
        auth = req.headers.get("Authorization")
        route = req.method + " " + req.path
        if route == "GET /api/auth/me":
            assert auth == "Bearer " + self.account
            return web.json_response({"user": {"id": 310}})
        if route == "POST " + BASE + "/auth/device":
            assert not auth and await req.json() == {}
            self.id, self.poll = secrets.token_hex(16), secrets.token_urlsafe(32)
            return web.json_response(dict(deviceId=self.id, userCode=secrets.token_hex(5).upper(),
                pollToken=self.poll, expiresIn=600, interval=3,
                verificationUrl=ORIGIN + "/device/authorize?client=ming-os-beta&device=" + self.id))
        if route == "POST " + BASE + "/auth/token":
            assert self.poll and auth == "Bearer " + self.poll and await req.json() == {"deviceId": self.id}
            self.poll = None
            self.device = secrets.token_urlsafe(32)
            return web.json_response(dict(token=self.device, status="approved",
                                          userId=311 if self.wrong_user else 310, expiresIn=1800))
        if not self.device or auth != "Bearer " + self.device:
            return web.Response(status=401)
        if route == "DELETE " + BASE + "/session":
            self.deletes += 1
            self.device = None
            return web.Response(status=204)
        if self.revoked:
            return web.Response(status=403)
        if route == "GET " + BASE + "/check":
            assert dict(req.query) == dict(version="27.0.0-rc.2", arch="amd64",
                                           capabilities="ming-os-beta-iso-v1")
            doc = self.doc.copy()
            if self.bad_signature:
                # A syntax-correct but altered signed field must fail Minisign.
                doc["size"] += 1
            return web.json_response(doc)
        assert route == "GET " + BASE + "/objects/" + self.doc["checksum"]
        match = re.fullmatch("bytes=([0-9]+)-([0-9]+)", req.headers["Range"])
        start, end = map(int, match.groups())
        size = self.doc["size"]
        assert 0 <= start <= end < size and end == min(size, start + CHUNK) - 1
        self.ranges.append((start, end))
        reply = web.StreamResponse(status=206, headers={"Content-Range": f"bytes {start}-{end}/{size}",
                                   "Content-Length": str(end-start+1), "Content-Type": "application/octet-stream"})
        await reply.prepare(req)
        with SOURCE.open("rb") as stream:
            stream.seek(start)
            while stream.tell() <= end:
                data = stream.read(min(256 * 1024, end + 1 - stream.tell()))
                assert data
                if self.corrupt and stream.tell() == size:
                    data = data[:-1] + bytes([data[-1] ^ 1])
                await reply.write(data)
                if self.interrupt and stream.tell() >= start + 1024**2:
                    self.interrupt = False
                    await asyncio.sleep(.15)
                    req.transport.close()  # real premature HTTP EOF during the second slice
                    return reply
        await reply.write_eof()
        return reply


async def call(action, checksum=None, error=None):
    try:
        reply = await asyncio.to_thread(beta.request, action, checksum)
    except beta.Problem as exc:
        if error != exc.reason:
            raise
        return
    assert error is None
    assert not {"token", "pollToken", "userId", "deviceId"}.intersection(reply)
    return reply


async def transfer(site, broker, negative):
    digest, size = site.doc["checksum"], site.doc["size"]
    folder = broker.beta.folder(True)

    async def pair(wrong=False):
        site.wrong_user, site.revoked = wrong, False
        created = await call("start")
        assert created["status"] == "pending" and created["verificationUrl"].endswith(site.id)
        assert (await call("poll"))["status"] == "pending"
        await asyncio.sleep(created["interval"] + .1)
        if wrong:
            await call("poll", error="identity")
            assert site.deletes == 1 and not site.device and await broker.beta.keyring.lookup() is None
        else:
            assert (await call("poll"))["status"] == "linked" and beta.paired()
            assert (await broker.beta.keyring.lookup())["token"] == site.device

    assert not beta.paired() and not any(folder.iterdir())
    await call("check", error="offline_device")
    mark("unpaired")
    if negative:
        await pair(True)
        mark("wrong-user")
    await pair()
    mark("linked")
    slices = (size + CHUNK - 1) // CHUNK
    if negative:
        site.bad_signature = True
        await call("check", error="unverified")
        assert not site.ranges and not (folder / "release.json").exists()
        site.bad_signature = False
        mark("bad-signature")
        assert (await call("fetch", digest))["downloaded"] == CHUNK
        site.revoked = True
        await call("fetch", digest, "ineligible")
        assert not any(folder.iterdir()) and await broker.beta.keyring.lookup() is None
        assert len(site.ranges) == 1
        mark("revoked")
        await pair()
        site.corrupt = True
        for _ in range(slices - 1):
            assert not (await call("fetch", digest))["ready"]
        await call("fetch", digest, "integrity")
        site.corrupt = False
        assert set(folder.iterdir()) == {folder / "paired"}
        assert site.ranges[-1][1] == size - 1
        mark("bad-sha")
    offer = await call("check")
    assert offer["checksum"] == digest and offer["downloaded"] == 0
    assert offer["version"] == site.doc["version"] and offer["size"] == size
    assert (await call("fetch", digest))["downloaded"] == CHUNK
    site.interrupt = True
    await call("fetch", digest, "offline")
    assert not site.interrupt and (await call("cancel"))["status"] == "paused"
    offset = (folder / "image.part").stat().st_size
    assert CHUNK < offset < 2 * CHUNK and (await call("check"))["downloaded"] == offset
    mark("partial")
    for index in range(slices):
        offer = await call("fetch", digest)
        if index == 0:
            assert site.ranges[-1][0] == offset and offer["downloaded"] == min(size, offset + CHUNK)
            mark("resumed")
        if offer["ready"]:
            break
    assert offer["ready"] and offer["downloaded"] == size and site.ranges[-1][1] == size - 1
    assert json.loads((folder / "release.json").read_bytes()) == site.doc
    mark("downloaded")
    return offer


async def stage(offer, bus):
    config = ElementTree.parse("/usr/share/polkit-1/actions/org.mingos.beta-stage.policy")
    action = config.find("./action[@id='org.mingos.update.beta-stage']")
    assert action.findtext("./defaults/allow_active") == "auth_admin"
    labels = {item.text for item in action.findall("./message")}
    assert owner.session(bus)[1] is False and owner.focused_agent() is None
    confirmed = []

    def client(action, checksum):
        assert action == "confirm" and checksum == offer["checksum"] and len(confirmed) < 2
        reply = beta.request(action, checksum)
        assert reply == {"status": "confirmed", "checksum": checksum}
        mark("postauth" if confirmed else "preauth")
        confirmed.append(True)
        return reply

    # The installed panel's own stage() spawns /usr/bin/pkexec. No input,
    # synthetic PKEXEC_UID, test authorization agent or alternate helper.
    task = asyncio.create_task(asyncio.to_thread(beta.stage, offer, api=client))
    reason = "no-dialog"
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        await asyncio.sleep(.22)
        if task.done():
            await task
            raise RuntimeError("no owner challenge")
        if not confirmed:
            continue
        owner.iteration()
        for text in labels:
            reason = owner.inspect_prompt(text)
            if reason == "ready":
                assert owner.focused_agent() and not task.done() and len(confirmed) == 1
                mark("challenge")
                assert await asyncio.wait_for(task, 540) == {"status": "staged"}
                assert len(confirmed) == 2
                mark("staged")
                return
    mark(reason)
    raise TimeoutError()


async def exercise(runtime, bus):
    doc = json.loads((HERE / "release.json").read_bytes())
    assert SOURCE.is_file() and SOURCE.resolve() == SOURCE and SOURCE.stat().st_size == doc["size"]
    assert SOURCE.stat().st_uid == 0 and not SOURCE.stat().st_mode & 0o022
    assert KEY.read_bytes() == (HERE / "test.pub").read_bytes()
    assert KEY.stat().st_uid == 0 and not KEY.stat().st_mode & 0o022
    site = Site(doc)
    server = web.Application()
    server.router.add_route("*", "/{tail:.*}", site.serve)
    runner = web.AppRunner(server, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        (host, port), = runner.addresses
        assert host == "127.0.0.1"
        site.loopback = f"http://127.0.0.1:{port}"
        general = Memory({"token": site.account})
        broker = ScaBroker(runtime, keyring=general, request_upstream=site.route)
        broker.beta = BetaChannel(broker, Memory())
        await broker.start()
        try:
            mark("session")
            offer = await transfer(site, broker, (HERE / "armed").read_text() == "first")
            await stage(offer, bus)
            assert (await call("unlink")) == {"status": "unlinked", "confirmed": True}
            assert site.device is None and not any(broker.beta.folder().iterdir())
        finally:
            await broker.close()
    finally:
        await runner.cleanup()
    mark("clean")


if __name__ == "__main__":
    if not (HERE / "armed").is_file():
        sys.exit(0)
    assert __debug__ and Path(__file__).resolve() == HERE / "session.py"
    assert os.getuid() == os.geteuid() == pwd.getpwnam("mingtester").pw_uid >= 1000
    assert Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
    assert Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAPrevious"
    assert sorted(os.listdir("/sys/class/net")) == ["lo"] and not Path("/run/live/medium").exists()
    assert Path("/etc/ming-ota-slot").read_text().strip() == "A"
    assert Path("/etc/ming-version").read_text().strip() == "27.0.0-rc.2"
    if sys.argv[1:] == ["relay"]:
        relay()
        sys.exit(0)
    try:
        assert not sys.argv[1:] and Path.home() == Path("/home/mingtester")
        sys.path[:0] = [str(HERE), "/usr/local/lib/ming-os", "/usr/local/lib/ming-os/ming-updates"]
        from aiohttp import web
        from ming_sca import ScaBroker
        from ming_beta_manifest import BASE, ORIGIN
        from ming_beta import BetaChannel, CHUNK
        import beta
        import owner_guest as owner
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        time.sleep(6)
        bus = owner.connect()
        assert owner.session(bus)[1] is False
        Atspi.init()
        with tempfile.TemporaryDirectory(dir=os.environ["XDG_RUNTIME_DIR"]) as private:
            os.environ["XDG_RUNTIME_DIR"] = private
            asyncio.run(exercise(Path(private), bus))
    except Exception as exc:
        code = getattr(exc, "reason", None)
        mark(code if code in ERRORS else "failed")
        raise
