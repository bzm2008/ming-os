#!/usr/bin/python3 -ISB
"""Optional root-owned device binding and recovery, disabled without a site pin.

No root network connection: only a filesystem socket to an unprivileged fixed
HTTPS relay. This command only supports binding/management from the active
local seat; the final reset path is callable only by the isolated boot unit.
"""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import socket
import stat
import sys
import time

PIN=Path("/etc/ming-update/scallion-recovery-pin.json")
STATE=Path("/home/.ming-first-run/scallion-recovery-v1.json")
CLIENT="/usr/libexec/ming-scallion-recovery-client"
ACCESS="/usr/libexec/ming-owner-access"
SOCKET=Path("/run/ming-scallion-recovery.sock")
LIMIT=16384


def require(ok):
    if not ok:
        raise ValueError("recovery denied")


def context(access):
    owner,shadow=access["current"]()
    require(access["protected"](shadow) and not os.path.lexists(access["DEFERRED"]))
    # Local-only binding to original account, installation and credential. Do
    # not send this value, shadow data or hash to Scallion.
    return hashlib.sha256(access["encode"](owner)+shadow[1].encode("ascii")).hexdigest()


def client(access,session=None):
    config=json.loads(access["locked_file"](PIN,mode=0o644))
    require(set(config)=={"schema","site_public_key"} and config["schema"]==1
            and re.fullmatch(r"[a-f0-9]{64}",config["site_public_key"]))
    module=runpy.run_path(CLIENT)
    # CLOCK_BOOTTIME includes sleep. A different boot always invalidates pending.
    class Clock:
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        @property
        def wall(self):return int(time.time())
        @property
        def tick(self):return int(time.clock_gettime(time.CLOCK_BOOTTIME))
    clock=Clock()
    return module["LocalBinding"](STATE,config["site_public_key"],clock,lambda:context(access),session=session),module


def broker(action,body):
    require(action in ("issue","consume"))
    value=SOCKET.lstat()
    require(stat.S_ISSOCK(value.st_mode) and value.st_uid==0 and stat.S_IMODE(value.st_mode)==0o600)
    data=json.dumps(dict(action=action,body=body),separators=(",",":")).encode("ascii")
    require(len(data)<=LIMIT)
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(12)
        s.connect(str(SOCKET))
        s.sendall(data);s.shutdown(socket.SHUT_WR)
        with s.makefile("rb") as f:
            out=f.read(LIMIT+1)
    require(0<len(out)<=LIMIT)
    return json.loads(out)


def begin(local,module,request):
    obj=broker("issue",request)
    require(set(obj)=={"challenge","signature"})
    proof=local.prove(obj["challenge"],obj["signature"])
    ch=proof["challenge"]
    return dict(device=ch["request"]["device"],nonce=ch["nonce"],
                device_suffix=ch["request"]["device"][-8:],
                purpose=ch["request"]["purpose"])


def finish(local,module,purpose):
    # Load the exact previously verified challenge and sign it again. The
    # private key and protected state never cross the network relay.
    row=local.read()
    require(row and row.get("pending",{}).get("request",{}).get("purpose")==purpose)
    ch=row["pending"]["challenge"]
    local.timely(ch,row["pending"])
    proof=module["sign"](module["request_key"](row),"prove",ch)
    reply=broker("consume",dict(challenge=ch,proof=proof))
    return local.accept(reply)


def verify_password(access,password):
    require(type(password) is str and 0<len(password.encode("utf8"))<=1024 and "\0" not in password)
    initial=access["current"]()
    _,shadow=initial
    require(access["protected"](shadow))
    # Explicit fresh original password check; a cached Polkit grant is not
    # sufficient. No command argv or audit output contains the password.
    lib=ctypes.CDLL("libcrypt.so.1")
    fn=lib.crypt
    fn.argtypes=(ctypes.c_char_p,ctypes.c_char_p);fn.restype=ctypes.c_char_p
    hashed=fn(password.encode("utf8"),shadow[1].encode("ascii"))
    require(hashed and secrets.compare_digest(hashed,shadow[1].encode("ascii"))
            and access["current"]()==initial)


def seat(access):
    require(os.getuid()==os.geteuid()==0 and os.environ.get("PKEXEC_UID")=="1000"
            and access["normal_boot"]() and access["ready_for_changes"]())
    root=runpy.run_path(access["CREATOR"])
    q=root["command"]
    session=q(["/usr/bin/loginctl","show-user","ming","-p","Display","--value"]).decode().strip()
    require(re.fullmatch(r"[a-zA-Z0-9]{1,24}",session))
    props=q(["/usr/bin/loginctl","show-session",session,"-p","Active","-p","Remote","-p","LockedHint",
             "-p","Seat","-p","User","-p","Type"]).decode().splitlines()
    require(set(props)=={"Active=yes","Remote=no","LockedHint=no","Seat=seat0","User=1000","Type=x11"})
    context(access)
    return session


def manage(action):
    access=runpy.run_path(ACCESS)
    session=seat(access)
    local,module=client(access,session=session)
    if action=="status":
        return local.status()
    if action in ("begin-binding","revoke-local"):
        data=sys.stdin.buffer.read(4097)
        require(0<len(data)<=4096)
        obj=json.loads(data)
        require(set(obj)==({"password","confirm","username"} if action=="begin-binding" else {"password","confirm"})
                and obj["confirm"] is True)
        verify_password(access,obj.pop("password"))
        if action=="begin-binding":
            detail=begin(local,module,local.begin_binding(True,obj["username"]))
            return dict(url=module["approval_url"](detail["device"],detail["nonce"]),
                        device_suffix=detail["device_suffix"],purpose="bind")
        state=local.status()
        require(state["state"]=="bound")
        local.revoke_local()
        return {"revocation_url":module["approval_url"](state["device"],"revoke")}
    if action=="complete-binding":
        require(finish(local,module,"bind")=="bound")
        return local.status()
    if action=="cancel":
        local.cancel();return {"state":"cancelled"}
    raise ValueError()


def recover_at_boot(access,module):
    """Only from the already isolated root boot service, no external argv."""
    access["trusted_boot"]()
    require(not module["command"](["/usr/bin/loginctl","list-sessions","--no-legend","--no-pager"]).strip())
    initial=access["current"]()
    original_context=context(access)
    # Each phase takes a fresh snapshot of CLOCK_BOOTTIME in client().
    local,proto=client(access)
    require(local.status()["state"]=="bound")
    first=begin(local,proto,local.begin_recovery("show"))
    if not access["console"](module,"scallion-confirm",first):
        local.cancel();return
    local,proto=client(access)
    require(finish(local,proto,"show")=="show")
    answer=access["console"](module,"scallion-password")
    if answer is None:return
    password,code=answer
    require(not code and b":" not in password and len(password)<=511)
    access["trusted_boot"]()
    require(access["current"]()==initial and context(access)==original_context)
    local,proto=client(access)
    final=begin(local,proto,local.begin_recovery("reset"))
    if not access["console"](module,"scallion-confirm",final):
        local.cancel();return
    access["trusted_boot"]()
    require(access["current"]()==initial and context(access)==original_context)
    local,proto=client(access)
    # Irrevocably consume the new reset-specific grant, not the previous show
    # receipt, and remove shared binding before any password mutation.
    require(finish(local,proto,"reset")=="reset")
    require(access["current"]()==initial)
    module["command"](["/usr/sbin/chpasswd"],b"ming:"+password+b"\n")
    require(access["protected"](access["current"]()[1]) and access["current"]()[1]!=initial[1])
    access["sync"](Path("/etc/shadow"));access["sync"](Path("/etc"))


def main():
    try:
        require(sys.flags.isolated and os.geteuid()==0 and len(sys.argv)==2)
        os.umask(0o077)
        with open("/run/ming-enroll-2702.lock","ab") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            row=manage(sys.argv[1])
            os.write(1,json.dumps(row,separators=(",",":"),ensure_ascii=True).encode("ascii")+b"\n")
    except Exception:
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
