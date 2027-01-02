"""Local synthetic tests for the single sparse OTA payload and route policy.

The descriptor represents already-authorized metadata. Neither network access nor
real signing keys, aria2 processes, Linux disks, or OTA installation is involved.
"""
import hashlib
import io
import os
import re
from types import SimpleNamespace

import pytest

from assets import ming_ota_torrent as torrent


STEP = 16384
NAME = "ming-os-synthetic-adaptive.iso"


def image(count=12):
    return b"".join(bytes([i + 1]) * STEP for i in range(count - 1)) + b"tail" * 73


def signed_fixture(data, *, wrong_digest=False):
    digest = "0" * 64 if wrong_digest else hashlib.sha256(data).hexdigest()
    release = torrent.Release(NAME, len(data), digest, torrent.BASE + digest + ".iso")
    info = {
        b"name": NAME.encode(),
        b"length": len(data),
        b"piece length": STEP,
        b"pieces": b"".join(
            hashlib.sha1(data[i:i + STEP]).digest() for i in range(0, len(data), STEP)
        ),
    }
    raw = torrent.bencode({
        b"info": info,
        b"announce": torrent.NATIVE_TRACKER.encode(),
        b"announce-list": [[torrent.NATIVE_TRACKER.encode()], [torrent.WEB_TRACKER.encode()]],
        b"url-list": release.url.encode(),
    })
    descriptor = {
        "schema_version": 1,
        "iso_sha256": digest,
        "filename": NAME,
        "size": len(data),
        "infohash": hashlib.sha1(torrent.bencode(info)).hexdigest(),
        "torrent_sha256": hashlib.sha256(raw).hexdigest(),
        "torrent_url": release.torrent_url,
        "trusted_comment": torrent.COMMENT,
    }
    metadata = torrent.validate_metainfo(raw, descriptor, release)
    return release, metadata


def staging(path, data, *, selected=(), corrupted=(), wrong_digest=False):
    release, metadata = signed_fixture(data, wrong_digest=wrong_digest)
    path.touch(mode=0o600)
    with path.open("r+b") as handle:
        handle.truncate(len(data))
        for index in selected:
            handle.seek(index * STEP)
            handle.write(data[index * STEP:(index + 1) * STEP])
        for index in corrupted:
            handle.seek(index * STEP)
            handle.write(b"x" * min(STEP, len(data) - index * STEP))
    return torrent.Pieces(path, release, metadata)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


class Response(io.BytesIO):
    def __init__(self, body, url, headers, status=206, read_hook=None):
        super().__init__(body)
        self.url = url
        self.headers = headers
        self.status = status
        self.read_hook = read_hook

    def geturl(self):
        return self.url

    def read(self, size=-1):
        if self.read_hook:
            self.read_hook(size)
        return super().read(size)


class R2:
    """Serve exact requested spans, optionally corrupting or interrupting reads."""

    def __init__(self, data, *, clock=None, duration=1):
        self.data = data
        self.requests = []
        self.clock = clock
        self.duration = duration
        self.tag = '"fixture-v1"'
        self.override = {}
        self.status = 206
        self.redirect = None
        self.transform = lambda body: body
        self.read_hook = None

    def __call__(self, url, headers):
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"])
        assert match
        lo, hi = map(int, match.groups())
        assert 0 <= lo <= hi < len(self.data)
        self.requests.append((lo, hi, dict(headers)))
        header = {
            "Content-Range": f"bytes {lo}-{hi}/{len(self.data)}",
            "Content-Length": str(hi - lo + 1),
            "Content-Encoding": "identity",
            "ETag": self.tag,
            **self.override,
        }
        if self.clock:
            self.clock.now += self.duration
        return Response(
            self.transform(self.data[lo:hi + 1]), self.redirect or url, header,
            self.status, self.read_hook,
        )


def peer_write(pieces, data, indexes):
    with pieces.path.open("r+b") as handle:
        for i in indexes:
            handle.seek(i * STEP)
            handle.write(data[i * STEP:(i + 1) * STEP])
        handle.flush()
        os.fsync(handle.fileno())
    pieces.scan(reset=True)


def test_noncontiguous_sparse_cache_and_corruption_readback(tmp_path):
    data = image()
    pieces = staging(tmp_path / "iso.part", data, selected=(0, 3, 8, 11), corrupted=(2, 6))
    pieces.scan()
    assert pieces.good == {0, 3, 8, 11}
    assert pieces.verified == 3 * STEP + len(data[11 * STEP:])
    assert pieces.path.stat().st_size == len(data)

    # Reset after a peer phase must discard any credited block changed by its writer.
    with pieces.path.open("r+b") as stream:
        stream.seek(3 * STEP)
        stream.write(b"x" * STEP)
    pieces.scan(reset=True)
    assert pieces.good == {0, 8, 11}


def test_r2_fills_only_gaps_and_binds_repeated_strong_etag(tmp_path):
    data = image(6)
    pieces = staging(tmp_path / "iso.part", data, selected=(0, 2, 4))
    pieces.scan()
    service = R2(data)
    pieces.https(service, sample=True)
    pieces.https(service)
    pieces.https(service)

    assert [r[:2] for r in service.requests] == [
        (STEP, 2 * STEP - 1), (3 * STEP, 4 * STEP - 1), (5 * STEP, len(data) - 1)
    ]
    assert "If-Range" not in service.requests[0][2]
    assert all(req[2]["If-Range"] == service.tag for req in service.requests[1:])
    assert pieces.verified == len(data)
    assert pieces.spent == 2 * STEP + len(data[5 * STEP:])
    assert torrent.complete(pieces.path, pieces.release)


@pytest.mark.parametrize("condition", [
    "range", "size", "encoding", "redirect", "full-response", "weak-etag",
    "changed-etag", "missing-etag", "bad-piece", "short-piece", "long-response",
])
def test_invalid_r2_responses_cannot_credit_unverified_data(tmp_path, condition):
    data = image(5)
    pieces = staging(tmp_path / "iso.part", data)
    service = R2(data)
    pieces.https(service, sample=True)
    before = pieces.path.read_bytes()
    if condition == "range":
        service.override["Content-Range"] = f"bytes 0-{STEP - 1}/{len(data)}"
    elif condition == "size":
        service.override["Content-Length"] = "0"
    elif condition == "encoding":
        service.override["Content-Encoding"] = "gzip"
    elif condition == "redirect":
        service.redirect = "https://example.invalid/iso"
    elif condition == "full-response":
        service.status = 200
    elif condition == "weak-etag":
        service.tag = 'W/"fixture-v1"'
    elif condition == "changed-etag":
        service.tag = '"fixture-v2"'
    elif condition == "missing-etag":
        service.tag = None
    elif condition == "bad-piece":
        service.transform = lambda body: b"x" + body[1:]
    elif condition == "short-piece":
        service.transform = lambda body: body[:-1]
    elif condition == "long-response":
        service.transform = lambda body: body + b"x"

    with pytest.raises(torrent.Refused):
        pieces.https(service, sample=True)

    # A long response may already contain a complete, hash-verified piece before
    # the extra byte is detected. Even then no unauthorized byte reaches storage.
    if condition == "long-response":
        assert pieces.path.read_bytes()[STEP:2 * STEP] == data[STEP:2 * STEP]
        assert pieces.good == {0, 1}
    else:
        assert pieces.good == {0}
        assert pieces.path.read_bytes() == before


def test_choice_hysteresis_under_jitter_and_sustained_route_slowdown():
    choice = torrent.Choice()
    choice.sample("r2", 100, 0)
    choice.begin(0)
    for now, speed in enumerate((95, 78, 109, 79, 100, 91), 1):
        assert not choice.sample("peer", speed, now)
    assert not choice.sample("peer", 30, 7)
    assert choice.sample("peer", 25, 8)
    choice.begin(8)
    assert not choice.sample("r2", 10, 9)
    assert not choice.sample("r2", 10, 10)
    assert choice.sample("r2", 10, 11)


def test_adaptive_two_way_switches_share_verified_piece_state(tmp_path, monkeypatch):
    data = image()
    _, metadata = signed_fixture(data)
    pieces = staging(tmp_path / "payload", data)
    clock = FakeClock()
    service = R2(data, clock=clock, duration=2)
    peer_calls = []
    monkeypatch.setattr(torrent, "time", clock)

    def run_peer(state, meta, exe, limit, opener, stop, stall, policy):
        peer_calls.append(set(state.good))
        if len(peer_calls) == 1:
            # The peer route has useful pieces, but stops before it can finish.
            peer_write(state, data, (2, 4, 6, 8, 10))
            policy.begin(clock.now)
            policy.sample("peer", STEP * 20, clock.now)
        else:
            unfilled = sorted(set(range(state.count)) - state.good)
            peer_write(state, data, unfilled[:-1])

    monkeypatch.setattr(torrent, "peer_window", run_peer)
    route = torrent.adaptive(pieces, metadata, "unused-aria2", 32, service, 100, 10)
    assert route == "r2"
    assert len(peer_calls) == 2
    assert peer_calls[0] == {0}
    assert peer_calls[1] > peer_calls[0]
    assert pieces.verified == len(data)
    assert torrent.complete(pieces.path, pieces.release)
    requested_indexes = [
        i for lo, hi, _ in service.requests for i in range(lo // STEP, hi // STEP + 1)
    ]
    assert len(requested_indexes) == len(set(requested_indexes))
    assert not set(requested_indexes) & {2, 4, 6, 8, 10}


def test_cancelled_range_reopens_and_rechecks_good_prefix(tmp_path):
    data = image(6)
    pieces = staging(tmp_path / "payload", data, selected=(4,))
    pieces.scan()
    service = R2(data)
    reads = 0

    def cancel(size):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise torrent.Cancelled()

    service.read_hook = cancel
    with pytest.raises(torrent.Cancelled):
        pieces.https(service)

    release, metadata = signed_fixture(data)
    recovered = torrent.Pieces(pieces.path, release, metadata)
    recovered.scan(reset=True)
    assert recovered.good == {0, 4}
    second = R2(data)
    while recovered.verified < len(data):
        recovered.https(second)
    assert [item[:2] for item in second.requests] == [
        (STEP, 4 * STEP - 1), (5 * STEP, len(data) - 1)
    ]
    assert torrent.complete(recovered.path, release)


def test_insufficient_space_pauses_before_network(tmp_path, monkeypatch):
    data = image()
    pieces = staging(tmp_path / "payload", data, selected=(0,))
    _, metadata = signed_fixture(data)
    service = R2(data)
    monkeypatch.setattr(
        torrent.shutil, "disk_usage", lambda path: SimpleNamespace(free=torrent.RESERVE)
    )
    with pytest.raises(torrent.Paused, match="insufficient space"):
        torrent.adaptive(pieces, metadata, "unused-aria2", 32, service, 100, 10)
    assert len(service.requests) == 0
    assert pieces.good == {0}


def enable_transfer_on_test_host(monkeypatch):
    # All writers in these tests are ordinary files/fixtures. Do not change
    # global sys.platform or execute any Linux-specific peer process.
    if os.geteuid() == 0:
        pytest.skip("transfer explicitly refuses the root account")
    ns = SimpleNamespace(platform="linux", stderr=io.StringIO())
    monkeypatch.setattr(torrent, "sys", ns)


def test_old_dual_cache_merge_uses_signed_noncontiguous_blocks(tmp_path, monkeypatch):
    data = image(8)
    target = tmp_path / "download"
    release, metadata = signed_fixture(data)
    staging(target, data, selected=(1, 4), corrupted=(2,))
    folder = target.with_name(target.name + "." + metadata.infohash + ".bt")
    folder.mkdir(mode=0o700)
    staging(folder / NAME, data, selected=(0, 3, 6), corrupted=(4,))
    service = R2(data)
    monkeypatch.setattr(torrent, "peer_window", lambda *args: None)
    enable_transfer_on_test_host(monkeypatch)

    assert torrent.transfer(release, metadata, target, 32, opener=service) == "r2"
    assert torrent.complete(target, release)
    assert not folder.exists()
    assert [item[:2] for item in service.requests] == [
        (2 * STEP, 3 * STEP - 1), (5 * STEP, 6 * STEP - 1), (7 * STEP, len(data) - 1)
    ]


def test_full_sha_is_required_before_promotion(tmp_path, monkeypatch):
    data = image(3)
    release, metadata = signed_fixture(data, wrong_digest=True)
    target = tmp_path / "download"
    folder = target.with_name(target.name + "." + metadata.infohash + ".bt")
    folder.mkdir(mode=0o700)
    payload = folder / NAME
    payload.write_bytes(data)
    enable_transfer_on_test_host(monkeypatch)
    with pytest.raises(torrent.Refused, match="SHA256"):
        torrent.transfer(release, metadata, target, 32, opener=R2(data))
    assert not target.exists()
    assert not payload.exists()



def test_dual_cache_migration_honors_reserve_before_any_copy(tmp_path, monkeypatch):
    data = image(5)
    release, metadata = signed_fixture(data)
    target = tmp_path / "download"
    staging(target, data, selected=(1,))
    folder = target.with_name(target.name + "." + metadata.infohash + ".bt")
    folder.mkdir(mode=0o700)
    payload = folder / NAME
    staging(payload, data, selected=(0,))
    original = target.read_bytes()
    partial = payload.read_bytes()
    service = R2(data)
    enable_transfer_on_test_host(monkeypatch)
    monkeypatch.setattr(
        torrent.shutil, "disk_usage", lambda path: SimpleNamespace(free=torrent.RESERVE)
    )

    with pytest.raises(torrent.Paused):
        torrent.transfer(release, metadata, target, 32, opener=service)
    assert target.read_bytes() == original
    assert payload.read_bytes() == partial
    assert not service.requests


def test_peer_process_failure_still_uses_r2_and_existing_verified_pieces(tmp_path, monkeypatch):
    data = image(6)
    _, metadata = signed_fixture(data)
    pieces = staging(tmp_path / "payload", data, selected=(3,))
    service = R2(data)

    def peer_unavailable(*args):
        raise OSError("synthetic unavailable peer process")

    monkeypatch.setattr(torrent, "peer_window", peer_unavailable)
    assert torrent.adaptive(pieces, metadata, "unused-aria2", 32, service, 100, 10) == "r2"
    assert torrent.complete(pieces.path, pieces.release)
    assert [item[:2] for item in service.requests] == [
        (0, STEP - 1), (STEP, 3 * STEP - 1), (4 * STEP, len(data) - 1)
    ]


def test_initial_r2_unavailable_falls_back_to_peer_without_discarding_cache(tmp_path, monkeypatch):
    data = image(7)
    _, metadata = signed_fixture(data)
    pieces = staging(tmp_path / "payload", data, selected=(1, 4))
    service = R2(data)
    service.status = 503

    def available_peer(state, *args):
        assert state.good == {1, 4}
        peer_write(state, data, sorted(set(range(state.count)) - state.good))

    monkeypatch.setattr(torrent, "peer_window", available_peer)
    assert torrent.adaptive(pieces, metadata, "unused-aria2", 32, service, 100, 10) == "torrent"
    assert torrent.complete(pieces.path, pieces.release)
    assert len(service.requests) == 1


def test_transfer_cancellation_keeps_cache_for_later_same_target_retry(tmp_path, monkeypatch):
    data = image(6)
    release, metadata = signed_fixture(data)
    target = tmp_path / "download"
    folder = target.with_name(target.name + "." + metadata.infohash + ".bt")
    payload = folder / NAME
    service = R2(data)
    enable_transfer_on_test_host(monkeypatch)
    monkeypatch.setattr(torrent, "peer_window", lambda *args: None)
    blocks = 0

    def cancel_third(size):
        nonlocal blocks
        if size > 1:
            blocks += 1
            if blocks == 3:
                raise torrent.Cancelled()

    service.read_hook = cancel_third
    with pytest.raises(torrent.Cancelled):
        torrent.transfer(release, metadata, target, 32, opener=service)

    assert not target.exists()
    assert payload.exists()
    recovered = torrent.Pieces(payload, release, metadata)
    recovered.scan(reset=True)
    assert recovered.good == {0, 1}

    second = R2(data)
    assert torrent.transfer(release, metadata, target, 32, opener=second) == "r2"
    assert torrent.complete(target, release)
    assert not folder.exists()
    assert [item[:2] for item in second.requests] == [
        (2 * STEP, 3 * STEP - 1), (3 * STEP, len(data) - 1)
    ]


def test_ignore_nonzero_200_once_then_accept_only_matching_206(tmp_path):
    data = image(8)
    pieces = staging(tmp_path/"media", data, selected=(0, 2, 5))
    pieces.scan()
    service = R2(data)
    pieces.fetch(service)
    before = pieces.path.read_bytes()
    credited = pieces.verified
    calls = []

    def ignore_first(url, headers):
        calls.append(dict(headers))
        assert pieces.path.read_bytes() == before and pieces.verified == credited
        if len(calls) == 1:
            return Response(data, url, {"ETag":service.tag}, 200,
                            lambda size: pytest.fail("must not consume a 200 at an offset"))
        return service(url, headers)
    pieces.fetch(ignore_first)
    assert calls == [{"Range": f"bytes={3*STEP}-{5*STEP-1}", "If-Range":service.tag}]*2
    assert pieces.good == set(range(6))
    pieces.fetch(service)
    assert torrent.complete(pieces.path, pieces.release)
    assert pieces.spent == len(data)-3*STEP


def test_sustained_gain_does_not_pay_switch_overhead_at_finish():
    def decision(left):
        p = torrent.Choice()
        p.sample("r2", 8*STEP, 0)
        p.begin(1)
        assert not p.sample("peer", 2*STEP, 3, remaining=left, setup=1.5)
        return p.sample("peer", 2*STEP, 5, remaining=left, setup=1.5)
    assert decision(100*STEP)
    assert not decision(2*STEP)
    assert not decision(4*STEP)


def test_full_server_never_writes_200_at_offset_or_allocates_second_file(tmp_path, monkeypatch):
    data = image(9)
    release, metadata = signed_fixture(data)
    state = staging(tmp_path / "user", data, selected=(0, 2, 3, 8))
    original = state.path.stat().st_ino
    monkeypatch.setattr(torrent, "peer_window", lambda *args: None)
    range_ignored, fresh = [], []

    def opener(url, headers):
        assert url == release.url
        fields = {"ETag": '"real-v1"', "Content-Length": str(len(data))}
        if "Range" in headers:
            range_ignored.append(headers["Range"])
            return Response(data, url, fields, 200,
                            lambda size: pytest.fail("discard unsolicited full representation"))
        fresh.append(headers)
        return Response(data, url, fields, 200)
    assert torrent.adaptive(state, metadata, "unused", 32, opener, 100, 10) == "r2"
    assert len(range_ignored) == 3 and len(fresh) == 2
    assert state.path.stat().st_ino == original and state.spent == len(data) + STEP
    assert state.path.read_bytes() == data and torrent.complete(state.path, release)
