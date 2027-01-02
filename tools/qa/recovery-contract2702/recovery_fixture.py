"""Offline contract specimen. No transport, persistent keys, OS accounts or reset hook."""
from dataclasses import asdict, dataclass
import json
import re
import secrets
from threading import Lock

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


BIND = "bind-recovery-device"
SHOW = "show-local-password-form"
TTL = 90
SKEW = 5


class Denied(Exception):
    """No account or binding details in the public failure."""


def require(condition):
    if not condition:
        raise Denied()


def fresh_id():
    return secrets.token_hex(32)


def public_hex(key):
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


@dataclass(frozen=True)
class Request:
    account: str
    device: str
    public_key: str
    client_nonce: str
    purpose: str


@dataclass(frozen=True)
class Challenge:
    request: Request
    nonce: str
    issued_at: int
    expires_at: int


def message(phase, challenge):
    # Fixed test audience. No caller-controlled algorithms, keys or endpoints.
    body = {"aud": "test.invalid/ming-owner-recovery/v1", "phase": phase, **asdict(challenge)}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")


def verify(key, phase, challenge, signature):
    require(type(signature) is bytes and len(signature) == 64)
    try:
        key.verify(signature, message(phase, challenge))
    except (InvalidSignature, TypeError, ValueError) as exc:
        raise Denied() from exc


def timely(challenge, clock, started):
    wall, tick = started
    require(all(type(v) is int and v >= 0 for v in (wall, tick, clock.elapsed)))
    now = clock.wall
    elapsed = clock.elapsed - tick
    require(type(now) is int and type(challenge.issued_at) is int
            and type(challenge.expires_at) is int and challenge.issued_at > 0
            and challenge.expires_at == challenge.issued_at + TTL
            and challenge.issued_at - SKEW <= now < challenge.expires_at
            and 0 <= elapsed < TTL and abs((now - wall) - elapsed) <= SKEW)


class FakeScallion:
    """One simulated browser session, with a separate server-side approval event."""

    def __init__(self, clock):
        self.clock = clock
        self._signer = Ed25519PrivateKey.generate()
        self._lock = Lock()
        self._bound = {}
        self._revoked = set()
        self.session_changed(None)

    @property
    def pin(self):
        return self._signer.public_key()

    def session_changed(self, account):
        with self._lock:
            require(account in (None, "synthetic-a", "synthetic-b"))
            self._account = account
            self._pending = {}
            self._approved = {}

    def revoke(self, device):
        """Simulate an already authorized administrative revocation."""
        with self._lock:
            self._revoked.add(device)
            self._bound.pop(device, None)
            self._pending.pop(device, None)
            self._approved.pop(device, None)

    def _check_binding(self, req):
        require(type(req) is Request)
        require(all(type(field) is str and re.fullmatch("[0-9a-f]{64}", field)
                    for field in (req.device, req.public_key, req.client_nonce)))
        require(self._account and self._account == req.account and req.device not in self._revoked)
        if req.purpose == BIND:
            require(req.device not in self._bound)
        else:
            require(req.purpose == SHOW and self._bound.get(req.device) == (req.account, req.public_key))

    def issue(self, req):
        with self._lock:
            self._check_binding(req)
            now = self.clock.wall
            require(type(now) is int and now > 0)
            challenge = Challenge(req, fresh_id(), now, now + TTL)
            # A second request supersedes the first, including any earlier approval.
            self._approved.pop(req.device, None)
            self._pending[req.device] = (challenge, (now, self.clock.elapsed))
            return challenge, self._signer.sign(message("challenge", challenge))

    def _pending_check(self, challenge):
        require(type(challenge) is Challenge)
        self._check_binding(challenge.request)
        device = challenge.request.device
        active, started = self._pending.get(device, (None, None))
        require(active == challenge)
        timely(challenge, self.clock, started)

    def browser_step_up(self, challenge, *, verified):
        """Test-only outcome of server-side reauthentication for this precise request."""
        with self._lock:
            self._pending_check(challenge)
            if verified is not True:
                del self._pending[challenge.request.device]
                raise Denied()
            self._approved[challenge.request.device] = challenge.nonce

    def consume(self, challenge, proof):
        with self._lock:
            self._pending_check(challenge)
            req = challenge.request
            require(self._approved.get(req.device) == challenge.nonce)
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(req.public_key))
            verify(key, "device-proof", challenge, proof)
            del self._approved[req.device]
            del self._pending[req.device]
            if req.purpose == BIND:
                self._bound[req.device] = (req.account, req.public_key)
            return self._signer.sign(message("consumed", challenge))


class FakeConsole:
    """A single protected synthetic local owner. No account is read or changed."""

    def __init__(self, pin, clock):
        self._pin = pin
        self.clock = clock
        self._key = Ed25519PrivateKey.generate()
        self._device = fresh_id()
        self._binding = None
        self._lock = Lock()
        self.context_changed()

    def context_changed(self, *, owner_or_password_changed=False):
        """Cancel on session revision, seat, boot or account changes."""
        with self._lock:
            self._pending = None
            if owner_or_password_changed:
                self._binding = None

    def begin(self, purpose, account, *, local_password_verified=False, consent=False):
        with self._lock:
            self._pending = None
            require(consent is True and account in ("synthetic-a", "synthetic-b"))
            if purpose == BIND:
                require(local_password_verified is True and self._binding is None)
            else:
                require(purpose == SHOW and self._binding == account)
            req = Request(account, self._device, public_hex(self._key), fresh_id(), purpose)
            self._pending = (req, (self.clock.wall, self.clock.elapsed), None)
            return req

    def prove(self, challenge, signature):
        with self._lock:
            pending, self._pending = self._pending, None
            require(pending is not None)
            req, started, previous = pending
            require(type(challenge) is Challenge and previous is None and challenge.request == req)
            require(type(challenge.nonce) is str and re.fullmatch("[0-9a-f]{64}", challenge.nonce))
            verify(self._pin, "challenge", challenge, signature)
            timely(challenge, self.clock, started)
            self._pending = (req, started, challenge)
            return self._key.sign(message("device-proof", challenge))

    def may_show_form(self, challenge, receipt):
        """One local decision only. Even a successful binding never shows the form."""
        with self._lock:
            pending, self._pending = self._pending, None
            if pending is None:
                return False
            req, started, previous = pending
            try:
                require(previous is not None and previous == challenge)
                verify(self._pin, "consumed", challenge, receipt)
                timely(challenge, self.clock, started)
            except Denied:
                return False
            if req.purpose == BIND:
                self._binding = req.account
                return False
            return req.purpose == SHOW and self._binding == req.account
