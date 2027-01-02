"""Isolation-only 27.0.3 recovery candidate.

SQLite serializes approvals, revocations and consumption across independent
connections, and synthetic browser credentials live in the same transactions.
This module is not installed into the OS or web server; no password reset hook.
Never instantiate with actual user records, site signing keys, or production data.
"""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import re
import secrets
import sqlite3
from threading import Lock

from recovery_fixture import (
    BIND, SHOW, TTL, Denied, require, fresh_id, public_hex, Request, Challenge,
    Ed25519PrivateKey, Ed25519PublicKey, verify, timely, message,
)
from cryptography.exceptions import InvalidSignature


SCHEMA = """
CREATE TABLE IF NOT EXISTS synthetic_accounts (
  id TEXT PRIMARY KEY, salt BLOB NOT NULL, verifier BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS synthetic_sessions (
  id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES synthetic_accounts(id),
  revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS reservations (
  device TEXT PRIMARY KEY, account TEXT NOT NULL, public_key TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS bindings (
  device TEXT PRIMARY KEY, account TEXT NOT NULL, public_key TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS challenges (
  device TEXT PRIMARY KEY, payload TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE,
  boot TEXT NOT NULL, wall INTEGER NOT NULL, tick INTEGER NOT NULL,
  approved_session TEXT);
CREATE TABLE IF NOT EXISTS used_request_nonces (
  device TEXT NOT NULL, client_nonce TEXT NOT NULL, PRIMARY KEY(device,client_nonce));
"""


def json_bytes(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("ascii")


def request_message(req):
    return json_bytes({"aud": "test.invalid/ming-owner-recovery/v1",
                       "phase": "issue-request", "request": asdict(req)})


def hexid(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def check_req(req):
    require(type(req) is Request and req.purpose in (BIND, SHOW)
            and all(hexid(x) for x in (req.account, req.device, req.public_key, req.client_nonce)))


def request_key(req, sig):
    check_req(req)
    require(type(sig) is bytes and len(sig) == 64)
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(req.public_key)).verify(sig,request_message(req))
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise Denied() from exc


@contextmanager
def transaction(db):
    conn=sqlite3.connect(db, timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize(db):
    conn=sqlite3.connect(db,timeout=10)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


class SyntheticAccounts:
    """Fixture-only account verifier. Browser reauth never traverses the console."""

    def __init__(self,db):
        self.db=db
        initialize(db)

    @staticmethod
    def verifier(password,salt):
        require(type(password) is str and len(password.encode("utf8")) <= 1024)
        return hashlib.pbkdf2_hmac("sha256",password.encode("utf8"),salt,600000)

    def create(self,password):
        id=fresh_id()
        salt=secrets.token_bytes(32)
        with transaction(self.db) as db:
            db.execute("INSERT INTO synthetic_accounts VALUES (?,?,?)",
                       (id,salt,self.verifier(password,salt)))
        return id

    def session(self,account):
        id=fresh_id()
        with transaction(self.db) as db:
            db.execute("INSERT INTO synthetic_sessions(id,account) VALUES (?,?)",(id,account))
        return id

    def logout(self,session):
        with transaction(self.db) as db:
            db.execute("UPDATE synthetic_sessions SET revoked=1 WHERE id=?",(session,))
            db.execute("DELETE FROM challenges WHERE approved_session=?",(session,))

    def change_password(self,session,old,new):
        with transaction(self.db) as db:
            row=db.execute("SELECT account FROM synthetic_sessions WHERE id=? AND revoked=0",
                           (session,)).fetchone()
            require(row is not None)
            account=row[0]
            self.reauth(db,session,account,old)
            salt=secrets.token_bytes(32)
            db.execute("UPDATE synthetic_accounts SET salt=?,verifier=? WHERE id=?",
                       (salt,self.verifier(new,salt),account))
            db.execute("UPDATE synthetic_sessions SET revoked=1 WHERE account=?",(account,))
            db.execute("UPDATE bindings SET revoked=1 WHERE account=?",(account,))
            db.execute("UPDATE reservations SET revoked=1 WHERE account=?",(account,))
            db.execute("DELETE FROM challenges WHERE device IN (SELECT device FROM reservations WHERE account=?)",
                       (account,))

    @staticmethod
    def active(db,session,account):
        return bool(hexid(session) and db.execute(
            "SELECT 1 FROM synthetic_sessions WHERE id=? AND account=? AND revoked=0",
            (session,account)).fetchone())

    def reauth(self,db,session,account,password):
        require(self.active(db,session,account))
        row=db.execute("SELECT salt,verifier FROM synthetic_accounts WHERE id=?",(account,)).fetchone()
        require(row is not None and secrets.compare_digest(row[1],self.verifier(password,row[0])))


class DurableScallion:
    """SQLite transaction boundary; direct internal methods, no HTTP endpoint."""

    def __init__(self,db,signer,clock,credentials):
        require(db==credentials.db and isinstance(credentials,SyntheticAccounts))
        self.db=db
        self.signer=signer
        self.clock=clock
        self.credentials=credentials
        initialize(db)

    def check_binding(self,db,req):
        check_req(req)
        row=db.execute("SELECT account, public_key, revoked FROM bindings WHERE device=?",
                       (req.device,)).fetchone()
        require(db.execute("SELECT 1 FROM synthetic_accounts WHERE id=?",(req.account,)).fetchone())
        if req.purpose==BIND:
            require(row is None)
            reserved=db.execute("SELECT account,public_key,revoked FROM reservations WHERE device=?",
                                (req.device,)).fetchone()
            require(reserved is None or reserved==(req.account,req.public_key,0))
        else:
            require(row==(req.account,req.public_key,0))

    def issue(self,req,signature):
        request_key(req,signature)
        with transaction(self.db) as db:
            self.check_binding(db,req)
            require(type(self.clock.wall) is int and self.clock.wall>0)
            # Authenticate device ownership BEFORE invalidating current approval.
            # Exact request replays cannot extend validity or supersede approvals.
            seen=db.execute("SELECT 1 FROM used_request_nonces WHERE device=? AND client_nonce=?",
                            (req.device,req.client_nonce)).fetchone()
            require(not seen)
            db.execute("INSERT INTO used_request_nonces VALUES (?,?)",(req.device,req.client_nonce))
            if req.purpose==BIND:
                db.execute("INSERT OR IGNORE INTO reservations(device,account,public_key) VALUES (?,?,?)",
                           (req.device,req.account,req.public_key))
            c=Challenge(req,fresh_id(),self.clock.wall,self.clock.wall+TTL)
            db.execute("INSERT OR REPLACE INTO challenges VALUES (?,?,?,?,?,?,NULL)",
                       (req.device,json_bytes(asdict(c)).decode("ascii"),c.nonce,
                        self.clock.boot,self.clock.wall,self.clock.elapsed))
            return c,self.signer.sign(message("challenge",c))

    def pending(self,db,c):
        require(type(c) is Challenge and hexid(c.nonce))
        self.check_binding(db,c.request)
        row=db.execute("SELECT payload,nonce,boot,wall,tick,approved_session FROM challenges WHERE device=?",
                       (c.request.device,)).fetchone()
        require(row is not None and row[0]==json_bytes(asdict(c)).decode("ascii")
                and row[1]==c.nonce and row[2]==self.clock.boot)
        timely(c,self.clock,(row[3],row[4]))
        return row[5]

    def browser_step_up(self,c,session,password,*,confirm):
        denied=False
        with transaction(self.db) as db:
            # Invalid input cannot cancel unrelated requests. Invalidation is
            # for a presented, exact, live challenge and a failed user event.
            require(self.pending(db,c) is None)
            try:
                require(confirm is True)
                self.credentials.reauth(db,session,c.request.account,password)
            except Denied:
                db.execute("DELETE FROM challenges WHERE device=? AND nonce=?",(c.request.device,c.nonce))
                denied=True
            else:
                db.execute("UPDATE challenges SET approved_session=? WHERE device=? AND nonce=?",
                           (session,c.request.device,c.nonce))
        require(not denied)

    def consume(self,c,proof):
        with transaction(self.db) as db:
            session=self.pending(db,c)
            req=c.request
            require(self.credentials.active(db,session,req.account))
            verify(Ed25519PublicKey.from_public_bytes(bytes.fromhex(req.public_key)),
                   "device-proof",c,proof)
            r=db.execute("DELETE FROM challenges WHERE device=? AND nonce=?",
                         (req.device,c.nonce))
            require(r.rowcount==1)
            if req.purpose==BIND:
                db.execute("INSERT INTO bindings(device,account,public_key) VALUES (?,?,?)",
                           (req.device,req.account,req.public_key))
            return self.signer.sign(message("consumed",c))

    def revoke(self,device,session,password,*,confirm):
        require(hexid(device) and confirm is True)
        with transaction(self.db) as db:
            row=db.execute("SELECT account FROM bindings WHERE device=? AND revoked=0",(device,)).fetchone()
            require(row is not None)
            self.credentials.reauth(db,session,row[0],password)
            db.execute("UPDATE bindings SET revoked=1 WHERE device=?",(device,))
            db.execute("DELETE FROM challenges WHERE device=?",(device,))


class LocalConsole:
    """Test-only local ownership model, no secret leaves the device."""

    def __init__(self,pin,clock):
        self.pin=pin
        self.clock=clock
        self._key=Ed25519PrivateKey.generate()
        self._device=fresh_id()
        self._binding=None
        self._pending=None
        self._lock=Lock()

    def context_changed(self,*,owner_or_password_changed=False):
        with self._lock:
            self._pending=None
            if owner_or_password_changed:
                self._binding=None
                self._key=Ed25519PrivateKey.generate()
                self._device=fresh_id()

    def begin(self,purpose,account,*,local_verified):
        with self._lock:
            self._pending=None
            require(hexid(account))
            if purpose==BIND:
                # This argument is a synthetic local verifier outcome, never
                # an API field from a browser or unprivileged OS application.
                require(local_verified is True and self._binding is None)
            else:
                require(purpose==SHOW and self._binding==account)
            req=Request(account,self._device,public_hex(self._key),fresh_id(),purpose)
            self._pending=(req,(self.clock.wall,self.clock.elapsed),self.clock.boot,None)
            return req,self._key.sign(request_message(req))

    def prove(self,c,sig):
        with self._lock:
            p,self._pending=self._pending,None
            require(p is not None)
            req,started,boot,prior=p
            require(type(c) is Challenge and prior is None and c.request==req
                    and hexid(c.nonce) and boot==self.clock.boot)
            verify(self.pin,"challenge",c,sig)
            timely(c,self.clock,started)
            self._pending=(req,started,boot,c)
            return self._key.sign(message("device-proof",c))

    def may_show_form(self,c,receipt):
        with self._lock:
            p,self._pending=self._pending,None
            if p is None:
                return False
            req,started,boot,prior=p
            try:
                require(prior==c and prior is not None and boot==self.clock.boot)
                verify(self.pin,"consumed",c,receipt)
                timely(c,self.clock,started)
            except Denied:
                return False
            if req.purpose==BIND:
                self._binding=req.account
                return False
            return req.purpose==SHOW and self._binding==req.account
