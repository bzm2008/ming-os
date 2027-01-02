"""Scallion recovery wire protocol and private, boot-bound local binding.

No network, UI, PAM, password writes, or account selection in this module.
Root entry points must validate local authorisation and hold the owner lock;
the unprivileged network client can only carry signed objects.
"""
import hashlib
import json
import unicodedata
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

# The existing root owner service deliberately starts Python -ISB. Debian
# distro packages are not on the path under -S. Add only the immutable
# root-owned distro package directory, never user site or .pth processing.
if sys.flags.no_site and sys.platform.startswith("linux"):
    distro=Path("/usr/lib/python3/dist-packages")
    st=distro.lstat()
    if (distro.resolve(strict=True)!=distro or not stat.S_ISDIR(st.st_mode)
            or st.st_uid!=0 or st.st_mode&0o022):
        raise ImportError("untrusted distribution package directory")
    sys.path.append(str(distro))

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption

AUD = "sca-hub.cn/ming-os/recovery/v1"
TTL = 90
SKEW = 5


class Denied(Exception):
    pass


def require(ok):
    if not ok:
        raise Denied("recovery denied")


def canonical(obj):
    # Protocol contains ASCII keys, hex IDs, purpose enums, integer UTC seconds.
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def message(phase,body):
    return canonical(dict(aud=AUD,phase=phase,body=body))


def hexd(v,length=64):
    return type(v) is str and re.fullmatch(r"[a-f0-9]{%d}" % length,v) is not None


def exact(v,fields):
    return type(v) is dict and set(v)==set(fields.split())


def public_hex(key):
    return key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()


def sign(key,phase,body):
    return key.sign(message(phase,body)).hex()


def verify(pub,phase,body,sig):
    try:
        require(hexd(pub) and hexd(sig,128))
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(bytes.fromhex(sig),message(phase,body))
        return True
    except (InvalidSignature,ValueError,TypeError,Denied):
        return False


def approval_url(device,nonce):
    require(hexd(device) and (hexd(nonce) or nonce=="revoke"))
    return "https://sca-hub.cn/ming-recovery#"+device+"."+nonce


def binding_hint(device,name):
    require(hexd(device) and type(name) is str and 0<len(name)<=100 and name==name.strip()
            and "\0" not in name and all(c.isprintable() for c in name))
    return hashlib.sha256(b"ming-account-hint-v1\0"+device.encode("ascii")+b"\0"+
                          unicodedata.normalize("NFC",name).encode("utf8")).hexdigest()


def request_key(state):
    require(hexd(state.get("private_key")))
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(state["private_key"]))


class LocalBinding:
    """Root-only, atomic file state. The caller, not a request, supplies context.

    The software key is protected against ordinary unprivileged processes,
    not against privileged disk clones. Do not advertise hardware-backed keys.
    """

    def __init__(self,path,pin,clock,context,owner_uid=0,session=None):
        require(hexd(pin))
        self.path=Path(path)
        self.pin=pin
        self.clock=clock
        self.context=context
        self.uid=os.getuid() if owner_uid is None else owner_uid
        self.session=session

    def directory(self):
        p=self.path.parent
        s=p.lstat()
        require(p.resolve(strict=True)==p and stat.S_ISDIR(s.st_mode) and s.st_uid==self.uid
                and not s.st_mode&0o022)

    def read(self):
        self.directory()
        try:
            fd=os.open(self.path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise Denied() from exc
        with os.fdopen(fd,"rb") as f:
            s=os.fstat(f.fileno())
            require(stat.S_ISREG(s.st_mode) and s.st_uid==self.uid and s.st_nlink==1
                    and stat.S_IMODE(s.st_mode)==0o600 and 0<s.st_size<=16384)
            data=f.read(16385)
            require(len(data)==s.st_size)
        try:
            row=json.loads(data)
            require(type(row) is dict and row.get("schema")==1 and hexd(row.get("device"))
                    and hexd(row.get("context")) and hexd(row.get("private_key"))
                    and row.get("binding") is not None and (not row["binding"] or hexd(row["binding"])))
        except (ValueError,TypeError) as exc:
            raise Denied() from exc
        if row["context"]!=self.context():
            self.remove()
            return None
        return row

    def fsyncdir(self):
        fd=os.open(self.path.parent, os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def save(self,state):
        self.directory()
        fd, name=tempfile.mkstemp(dir=self.path.parent,prefix=".scallion-recovery-")
        try:
            with os.fdopen(fd,"wb") as f:
                os.fchmod(f.fileno(),0o600)
                data=canonical(state)
                require(len(data)<=16384)
                f.write(data);f.flush();os.fsync(f.fileno())
            os.replace(name,self.path)
            self.fsyncdir()
        finally:
            if os.path.lexists(name):
                os.unlink(name)

    def remove(self):
        self.directory()
        if os.path.lexists(self.path):
            self.path.unlink()
            self.fsyncdir()

    def status(self):
        r=self.read()
        if not r or not r["binding"]:
            return {"state":"unbound"}
        return {"state":"bound","device_suffix":r["device"][-8:],"device":r["device"]}

    def start(self,row,purpose,expected_name=None):
        require(type(self.clock.wall) is int and self.clock.wall>0 and type(self.clock.tick) is int
                and self.clock.tick>=0 and hexd(row["context"]) and bool(self.clock.boot))
        key=request_key(row)
        req=dict(device=row["device"],public_key=public_hex(key),client_nonce=secrets.token_hex(32),
                 issued_at=self.clock.wall,purpose=purpose,binding=(binding_hint(row["device"],expected_name) if purpose=="bind" else row["binding"]))
        row["pending"]=dict(request=req,wall=self.clock.wall,tick=self.clock.tick,boot=self.clock.boot,session=self.session)
        self.save(row)
        return dict(request=req,signature=sign(key,"issue",req))

    def begin_binding(self,local_verified,expected_name):
        require(local_verified is True)
        old=self.read()
        require(not old or not old["binding"])
        k=Ed25519PrivateKey.generate()
        context=self.context()
        require(hexd(context))
        row=dict(schema=1,device=secrets.token_hex(32),binding="",context=context,
                 private_key=k.private_bytes(Encoding.Raw,PrivateFormat.Raw,NoEncryption()).hex())
        return self.start(row,"bind",expected_name)

    def begin_recovery(self,purpose):
        require(purpose in ("show","reset"))
        row=self.read()
        require(row is not None and hexd(row["binding"]))
        return self.start(row,purpose)

    def timely(self,challenge,pending):
        require(exact(challenge,"request nonce issued_at expires_at") and hexd(challenge["nonce"])
                and challenge["request"]==pending["request"]
                and type(challenge["issued_at"]) is int and type(challenge["expires_at"]) is int
                and challenge["expires_at"]==challenge["issued_at"]+TTL
                and abs(challenge["issued_at"]-pending["wall"])<=SKEW
                and pending["boot"]==self.clock.boot and pending.get("session")==self.session)
        elapsed=self.clock.tick-pending["tick"]
        require(0<=elapsed<TTL and abs((self.clock.wall-pending["wall"])-elapsed)<=SKEW
                and challenge["issued_at"]-SKEW<=self.clock.wall<challenge["expires_at"])

    def prove(self,challenge,signature):
        row=self.read()
        require(row and "pending" in row)
        pending=row.pop("pending")
        self.save(row)  # any failed verification consumes the local attempt
        require("challenge" not in pending)
        self.timely(challenge,pending)
        require(verify(self.pin,"challenge",challenge,signature))
        pending["challenge"]=challenge
        row["pending"]=pending; self.save(row)
        return dict(challenge=challenge,proof=sign(request_key(row),"prove",challenge))

    def accept(self,obj):
        row=self.read()
        require(row and "pending" in row)
        p=row.pop("pending")
        self.save(row)  # prevent replay even if the signature or binding is wrong
        require(exact(obj,"receipt signature"))
        receipt=obj["receipt"]
        require(exact(receipt,"challenge binding consumed_at") and p.get("challenge")==receipt["challenge"]
                and hexd(receipt["binding"]) and type(receipt["consumed_at"]) is int)
        c=receipt["challenge"]
        self.timely(c,p)
        require(c["issued_at"]<=receipt["consumed_at"]<c["expires_at"]
                and receipt["consumed_at"]<=self.clock.wall+SKEW
                and verify(self.pin,"consumed",receipt,obj["signature"]))
        purpose=p["request"]["purpose"]
        if purpose=="bind":
            require(not row["binding"])
            row["binding"]=receipt["binding"]
            self.save(row)
            return "bound"
        require(row["binding"]==receipt["binding"])
        if purpose=="reset":
            # Consume the *binding itself* durably before a caller may change
            # the local password. Failure leaves offline recovery independent.
            self.remove()
            return "reset"
        require(purpose=="show")
        return "show"

    def cancel(self):
        row=self.read()
        if row and "pending" in row:
            del row["pending"];self.save(row)

    def revoke_local(self):
        # Caller must have reauthenticated. Server revocation is separate;
        # removing the device key never grants online authorization.
        self.read()
        self.remove()
