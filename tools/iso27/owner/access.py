#!/usr/bin/python3 -ISB
"""Local console first enrollment and pre-bound, single-use recovery.

Ordinary users and the greeter can request a UI on the next boot. A request
is never authentication. No argument names a target user, secret, or device.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import secrets
import socket
import stat
import sys
import tempfile
import time

HOME = Path("/home")
ETC = Path("/etc/ming-update")
FIRST = HOME/".ming-first-run"
DEFERRED = ETC/"owner-deferred.json"
RECOVERY = FIRST/"recovery-v1.json"
BOOT = Path("/run/ming-private-login")
SEAT = BOOT/"seat.conf"
REQUEST = HOME/"ming/.config/ming-os/request-owner-setup"
CREATOR = "/usr/libexec/ming-owner-init"
LIVE = "/run/live/medium"
NAME = "ming"
UID = 1000
CONF = b"""[Seat:seat0]
autologin-user=ming
autologin-user-timeout=0
autologin-session=ming-session
pam-autologin-service=ming-deferred
user-session=ming-session
greeter-session=ming-lightdm-greeter
session-wrapper=/etc/X11/Xsession
greeter-hide-users=false
greeter-show-manual-login=true
allow-guest=false
"""
SERVICE = "ming-local-enrollment.service"


def require(ok):
    if not ok:
        raise ValueError("local ownership check failed")


def normal_boot():
    return not os.path.exists(LIVE) and "boot=live" not in Path("/proc/cmdline").read_text().split()


def directory(path, uid=0):
    s = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(s.st_mode)
            and s.st_uid == uid and not s.st_mode & 0o022)
    return s


def locked_file(path, uid=0, mode=0o600):
    require(path.resolve(strict=True) == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(fd)
        require(s.st_uid == uid and stat.S_ISREG(s.st_mode) and s.st_nlink == 1
                and 0 < s.st_size <= 16384 and stat.S_IMODE(s.st_mode) == mode)
        data = f.read(16385)
        require(s.st_size == len(data))
        return data


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, data, mode=0o600):
    directory(path.parent)
    if os.path.lexists(path):
        locked_file(path, mode=mode)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".owner-")
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(fd, mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        sync(path.parent)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def encode(row):
    return (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def current():
    """Only the actual original, separately mounted owner home can match."""
    require(normal_boot() and os.geteuid() == 0 and os.path.ismount(HOME))
    directory(ETC)
    directory(HOME)
    directory(FIRST)
    receipt = json.loads(locked_file(FIRST/"installation.json", mode=0o644))
    user = pwd.getpwnam(NAME)
    profile = directory(HOME/NAME, UID)
    require(user.pw_uid == UID and user.pw_dir == "/home/ming" and user.pw_shell == "/bin/bash"
            and receipt["schema"] == 1 and re.fullmatch("[0-9a-f]{32}", receipt["id"])
            and receipt["uid"] == UID and receipt["gid"] == user.pw_gid
            and receipt["home_inode"] == HOME.stat().st_ino and receipt["profile_inode"] == profile.st_ino)
    local = [line.split(":") for line in Path("/etc/passwd").read_text().splitlines()
             if line.split(":")[0] == NAME or line.split(":")[2] == str(UID)]
    require(len(local) == 1 and local[0][0:3] == [NAME, "x", "1000"] and local[0][5:] == [user.pw_dir,user.pw_shell])
    shadow, = [line.split(":") for line in Path("/etc/shadow").read_text().splitlines()
               if line.startswith(NAME+":")]
    require(len(shadow) == 9 and shadow[2] not in ("", "0") and shadow[7] in ("", "-1")
            and shadow[6] in ("", "-1") and shadow[4] in ("", "-1", "99999"))
    require(shadow[2].isdecimal() and int(shadow[2]) > 0)
    if shadow[4] == "99999":
        require(int(shadow[2]) + 99999 > int(time.time()) // 86400)
    return dict(schema=1, installation=receipt["id"], uid=UID, gid=user.pw_gid, inode=profile.st_ino), shadow


def protected(shadow):
    return shadow[1].startswith(("$y$", "$6$")) and len(shadow[1]) > 40


def deferred_record(identity, shadow):
    require(shadow[1] == "!")
    return encode(dict(owner=identity, fields=shadow[:1]+shadow[2:], kind="first-enrollment-only"))


def defer():
    identity, shadow = current()
    require(not os.path.lexists(RECOVERY) and not os.path.lexists(ETC/"owner-claimed.json"))
    save(DEFERRED, deferred_record(identity, shadow))


def deferred():
    if not os.path.lexists(DEFERRED):
        return False
    owner, shadow = current()
    require(not os.path.lexists(ETC/"owner-pending.json")
            and not os.path.lexists(HOME/".ming-ota/ab-transaction.json")
            and not os.path.lexists(ETC/"account-migration.json") and not os.path.lexists(RECOVERY))
    proof = json.loads(locked_file(ETC/"owner-claimed.json"))
    require(proof["installation"]["id"] == owner["installation"] and proof["slot"] == "A")
    return (shadow[1] == "!" and locked_file(DEFERRED) == deferred_record(owner, shadow)
            and Path("/etc/ming-ota-slot").read_bytes() == b"A\n")


def verifier(owner, shadow, salt, code):
    require(protected(shadow) and re.fullmatch(rb"[0-9]{40}", code)
            and len(salt) == 32)
    # Bind to this installation and the *current* local credential, including
    # its salt. An ordinary password change also revokes the previous code.
    context = hashlib.sha256(encode(owner) + shadow[1].encode("ascii")).digest()
    return hashlib.pbkdf2_hmac("sha256", code, salt + context, 600000).hex()


def spent():
    return RECOVERY.with_name("recovery-in-progress.json")


def intent():
    return ETC/"owner-recovery-intent.json"


def finish_use():
    for file in (spent(), intent()):
        if os.path.lexists(file):
            locked_file(file)
            file.unlink()
            sync(file.parent)


def reconcile_use():
    # The shared recovery record can be retried *only* on the initiating
    # slot, with the original account and still unchanged password. A code
    # is never applied by journal replay; the user must re-enter it.
    if not os.path.lexists(intent()):
        return
    journal = json.loads(locked_file(intent()))
    if os.path.lexists(spent()) and not os.path.lexists(RECOVERY):
        identity, shadow = current()
        row = locked_file(spent())
        require(journal["transaction"] == hashlib.sha256(row).hexdigest())
        if (identity == journal["owner"] and protected(shadow)
                and secrets.compare_digest(journal["context"],
                    hashlib.sha256(row + shadow[1].encode("ascii")).hexdigest())):
            os.replace(spent(), RECOVERY)
            sync(FIRST)
    finish_use()


def bind(code):
    identity, shadow = current()
    salt = secrets.token_bytes(32)
    record = dict(owner=identity, salt=salt.hex(), digest=verifier(identity, shadow, salt, code))
    save(RECOVERY, encode(record))
    finish_use()


def valid(record, identity, shadow, code):
    return (record.get("owner") == identity and protected(shadow)
            and re.fullmatch(rb"[0-9]{40}", code) is not None
            and secrets.compare_digest(record["digest"],
                verifier(identity, shadow, bytes.fromhex(record["salt"]), code)))


def consume(code):
    identity, shadow = current()
    payload = locked_file(RECOVERY)
    if not valid(json.loads(payload), identity, shadow, code):
        return False
    require(not os.path.lexists(spent()) and not os.path.lexists(intent()))
    save(intent(), encode(dict(owner=identity, transaction=hashlib.sha256(payload).hexdigest(),
                              context=hashlib.sha256(payload + shadow[1].encode("ascii")).hexdigest())))
    os.replace(RECOVERY, spent())
    sync(FIRST)
    return True


def ready_for_changes():
    transaction = HOME/".ming-ota/ab-transaction.json"
    if not os.path.lexists(transaction):
        return True
    directory(transaction.parent)
    state = json.loads(locked_file(transaction))
    return state["status"] in ("confirmed","rolled_back")


def finish_interrupted():
    # Sync the already successful password transition. Never repeat the write
    # or replace a marker that belongs to a different device/account.
    if not os.path.lexists(DEFERRED):
        return
    owner, shadow = current()
    if not protected(shadow):
        return
    marker = json.loads(locked_file(DEFERRED))
    proof = json.loads(locked_file(ETC/"owner-claimed.json"))
    require(marker.get("kind") == "first-enrollment-only" and marker.get("owner") == owner
            and proof["installation"]["id"] == owner["installation"])
    sync(Path("/etc/shadow"))
    sync(Path("/etc"))
    DEFERRED.unlink()
    sync(ETC)


def trusted_boot():
    require(os.getuid() == os.geteuid() == 0 and os.getppid() == 1 and normal_boot()
            and socket.if_nameindex() == [(1, "lo")] and Path("/dev/tty7").is_char_device()
            and any(line.endswith("/"+SERVICE) for line in Path("/proc/self/cgroup").read_text().splitlines()))
    require(not os.path.lexists(ETC/"owner-pending.json"))
    require(ready_for_changes())


def requested(path, uid, body):
    # Leave all user files untouched. A root-owned digest consumes one request
    # even after a cancellation. No logic treats the request as a credential.
    try:
        data = locked_file(path, uid)
        st = path.lstat()
        if data != body:
            return False
        marker = ETC/("seen-owner-request-%d" % uid)
        value = hashlib.sha256(encode([uid, st.st_ino, st.st_mtime_ns, st.st_ctime_ns]) + data).hexdigest().encode()
        if os.path.lexists(marker) and locked_file(marker) == value:
            return False
        save(marker, value)
        return True
    except (OSError, ValueError):
        return False


def console(module, mode, public_context=None):
    trusted_boot()
    require(not module["command"](["/usr/bin/loginctl","list-sessions","--no-legend","--no-pager"]).strip())
    viewer = pwd.getpwnam("ming-recover")
    require(0 < viewer.pw_uid < 1000 and 0 < viewer.pw_gid < 1000 and viewer.pw_shell == "/usr/sbin/nologin")
    state = {"setup":["","",viewer.pw_uid,viewer.pw_gid]}
    with tempfile.TemporaryDirectory(dir=BOOT) as path:
        runtime = Path(path)
        runtime.chmod(0o711)
        module["ui_reply"].__globals__["RUNTIME"] = runtime
        if public_context is None:
            return module["ui_reply"](state, mode)
        return module["ui_reply"](state, mode, public_context=public_context)


def process():
    # The trial's health service must be able to finish without this optional
    # unit failing, arming a public session or consuming recovery requests.
    if not ready_for_changes():
        return
    trusted_boot()
    finish_interrupted()
    reconcile_use()
    directory(BOOT)
    module = runpy.run_path(CREATOR)
    wait = deferred()
    greeter = pwd.getpwnam("lightdm")
    request_file = Path(greeter.pw_dir)/".ming-recovery-request"
    recover = requested(request_file,greeter.pw_uid,b"recover\n")
    online = requested(request_file,greeter.pw_uid,b"recover-online\n")
    # Optional capability is not shipped enabled. A failure here must not
    # break the existing local recovery, deferred enrollment or login.
    online_service = None
    if Path("/etc/ming-update/scallion-recovery-pin.json").is_file():
        try:
            online_service = runpy.run_path("/usr/libexec/ming-scallion-recovery-root")
            if protected(current()[1]) and not wait:
                local, _ = online_service["client"](globals())
                local.status()  # invalidate old credential context at boot
        except Exception:
            online_service = None
    if wait and requested(REQUEST, UID, b"enroll\n"):
        answer = console(module, "enroll")
        if answer is not None:
            password, code = answer
            trusted_boot()
            require(deferred())
            module["command"](["/usr/sbin/chpasswd"], b"ming:"+password+b"\n")
            require(protected(current()[1]))
            sync(Path("/etc/shadow"))
            sync(Path("/etc"))
            DEFERRED.unlink()
            sync(ETC)
            if code:
                bind(code)
            wait = False
    elif online and not wait:
        try:
            require(online_service is not None)
            online_service["recover_at_boot"](globals(),module)
        except Exception:
            # No implicit offline bypass and no automatic write on failure.
            # The existing local-code entry remains available after login.
            console(module, "scallion-unavailable")
    elif recover and not wait:
        identity, shadow = current()
        if not protected(shadow) or not os.path.lexists(RECOVERY):
            console(module, "missing")
        else:
            answer = console(module, "recover")
            if answer is not None:
                password, code = answer
                trusted_boot()
                if consume(code):
                    require(current() == (identity, shadow))
                    # The offline path stays independently valid. Invalidate
                    # any former online binding before the actual password write.
                    online_state = FIRST/"scallion-recovery-v1.json"
                    if os.path.lexists(online_state):
                        try:
                            locked_file(online_state)
                            online_state.unlink()
                            sync(FIRST)
                        except (OSError, ValueError):
                            # An unreadable/symlink binding cannot authorize
                            # a recovery. Never withhold the valid offline code.
                            pass
                    module["command"](["/usr/sbin/chpasswd"], b"ming:"+password+b"\n")
                    require(protected(current()[1]) and current()[1] != shadow)
                    sync(Path("/etc/shadow"))
                    sync(Path("/etc"))
                    finish_use()
                else:
                    time.sleep(2)
                    console(module, "invalid")
    if wait and deferred():
        save(SEAT, CONF, 0o644)


def authorize_local_seat():
    require(os.geteuid() == 0 and os.environ.get("PAM_SERVICE") == "ming-deferred"
            and os.environ.get("PAM_TYPE") == "auth" and os.environ.get("PAM_USER") == NAME
            and not os.environ.get("PAM_RHOST", "") and normal_boot()
            and re.fullmatch(r":[0-9]{1,3}(?:\.0)?", os.environ.get("PAM_TTY","")))
    directory(BOOT)
    require(locked_file(SEAT, mode=0o644) == CONF and deferred())


def launch():
    # A default, unmodified LightDM invocation on every other boot. No static
    # autologin user, PAM password exemption, tty, keyring, sudo or remote grant.
    cmd = ["/usr/sbin/lightdm"]
    try:
        if normal_boot() and SEAT.is_file() and locked_file(SEAT, mode=0o644) == CONF and deferred():
            cmd.append("--config=" + str(SEAT))
    except (KeyError, ValueError, OSError, TypeError):
        pass
    os.execv(cmd[0], cmd)


def manage(action):
    # pkexec authenticates every time. No client-selected account or path.
    require(os.getuid() == 0 and os.environ.get("PKEXEC_UID") == "1000" and normal_boot()
            and ready_for_changes())
    module = runpy.run_path(CREATOR)
    query = module["command"]
    seat = query(["/usr/bin/loginctl", "show-user", "ming", "-p", "Display", "--value"]).decode().strip()
    require(re.fullmatch(r"[a-zA-Z0-9]{1,24}", seat))
    props = query(["/usr/bin/loginctl","show-session",seat,"-p","Active","-p","Remote","-p","LockedHint",
                   "-p","Seat","-p","User","-p","Type"]).decode().splitlines()
    require(set(props) == {"Active=yes","Remote=no","LockedHint=no","Seat=seat0","User=1000","Type=x11"})
    require(protected(current()[1]) and not os.path.lexists(DEFERRED))
    if action == "new-code":
        code = ("%040d" % secrets.randbelow(10**40)).encode()
        bind(code)
        os.write(1, code+b"\n")
    else:
        finish_use()
        if os.path.lexists(RECOVERY):
            locked_file(RECOVERY)
            RECOVERY.unlink()
            sync(FIRST)


def main(args):
    require(sys.flags.isolated and os.geteuid() == 0)
    os.umask(0o077)
    if args == ["launch"]:
        require(os.getppid() == 1)
        os.umask(0o022)
        launch()
    elif args == ["pam"]:
        authorize_local_seat()
    elif args == ["boot"] or args in (["new-code"], ["revoke"]):
        with open("/run/ming-enroll-2702.lock", "ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args == ["boot"]:
                process()
            else:
                manage(args[0])
    else:
        raise ValueError()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        raise SystemExit(1) from None
