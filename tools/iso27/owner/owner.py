#!/usr/bin/python3 -ISB
"""Single use, local-console owner setup. No password reset or session API."""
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
import subprocess
import sys
import time

ROOT = Path("/")
STATE = Path("etc/ming-update")
PENDING = STATE / "owner-pending.json"
CLAIMED = STATE / "owner-claimed.json"
SERVICE = "ming-owner-setup.service"
RUNTIME = Path("/run/ming-owner")
USER = "ming"
UI = "ming-setup"
GROUPS = ("users", "sudo", "audio", "video", "render", "plugdev", "netdev", "lp")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": "/root"}
SYSTEM_UID = 0
# Only this fixed status code reaches the caller on error. See QA.md.
FAILURE = 80


def require(ok):
    if not ok:
        raise ValueError("owner state rejected")


def directory(path):
    st = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(st.st_mode)
            and st.st_uid == SYSTEM_UID and not st.st_mode & 0o022)
    return st


def read(path, uid=None, mode=None, limit=4096):
    uid = SYSTEM_UID if uid is None else uid
    require(path.resolve(strict=True) == path)
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_nlink == 1
                and not st.st_mode & 0o022 and 0 < st.st_size <= limit)
        if mode is not None:
            require(stat.S_IMODE(st.st_mode) == mode)
        value = stream.read(limit+1)
        require(len(value) == st.st_size)
        return value


def sync(path):
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def command(args, data=None, timeout=20):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=ENV, timeout=timeout, check=True).stdout


def accounts(root, name, length):
    data = {}
    for line in read(root/"etc"/name, limit=1024**2).decode().splitlines():
        row = line.split(":")
        require(len(row) == length and row[0] and row[0] not in data)
        data[row[0]] = row
    return data


def people(root):
    entries = accounts(root, "passwd", 7)
    require([row[0] for row in entries.values() if int(row[2]) == 0] == ["root"])
    return [row for row in entries.values() if 1000 <= int(row[2]) < 60000]


def identity(root):
    user, = people(root)
    require(user[:3] == [USER, "x", "1000"] and user[4:] == ["设备拥有者", "/home/ming", "/bin/bash"])
    groups = accounts(root, "group", 4)
    require(groups[USER][2] == user[3] and int(user[3]) >= 1000)
    grants = {name for name, row in groups.items() if USER in row[3].split(",")}
    require(grants == set(GROUPS))
    setup = accounts(root, "passwd", 7)[UI]
    require(0 < int(setup[2]) < 1000 and 0 < int(setup[3]) < 1000 and groups[UI][2] == setup[3]
            and setup[5:] == ["/nonexistent", "/usr/sbin/nologin"]
            and not any(UI in row[3].split(",") for row in groups.values()))
    shadow = accounts(root, "shadow", 9)
    require(shadow["root"][1].startswith(("!", "*")) and shadow[UI][1].startswith(("!", "*")))
    return user, setup, shadow[USER]


def creation(root):
    for folder in ("etc", STATE, "home"):
        directory(root/folder)
    build = json.loads(read(root/"etc/ming-os-build.json"))
    require(build["version"] in ("27.0.2", "27.0.3") and build["profile"] == "release-candidate" and
            build["release_eligible"] is True and build["architecture"] == "amd64" and
            re.fullmatch("[a-f0-9]{40}", build["source_commit"]) and
            re.fullmatch(build["version"].replace(".", "") + "-release-" + build["source_commit"][:12] + "-[0-9]{8}T[0-9]{6}Z", build["build_id"]))
    require(read(root/"etc/ming-version").strip() == build["version"].encode("ascii"))
    home = root/"home"
    proof = json.loads(read(root/STATE/"empty-home.json"))
    require(proof["build_id"] == build["build_id"] and proof["home_inode"] == home.stat().st_ino
            and re.fullmatch("[a-f0-9]{32}", proof["id"]))
    for name in ("home/.ming-ota", STATE/"account-migration.json", CLAIMED):
        require(not os.path.lexists(root/name))
    return proof


def hosts(hostname):
    return "127.0.0.1 localhost\n127.0.1.1 "+hostname+"\n::1 localhost ip6-localhost ip6-loopback\n"


def write_hostname(root):
    directory(root/"etc")
    hostname = "ming-" + secrets.token_hex(4)
    files = ((root/"etc/hostname", hostname+"\n"), (root/"etc/hosts", hosts(hostname)))
    for path, _ in files:
        read(path)
    for path, value in files:
        fd = os.open(str(path), os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "wb") as stream:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == SYSTEM_UID)
            stream.truncate()
            stream.write(value.encode("ascii"))
            stream.flush()
            os.fchmod(fd, 0o644)
            os.fsync(fd)
    require(hostname_from(root) == hostname)


def hostname_from(root):
    hostname = read(root/"etc/hostname", mode=0o644).decode("ascii").strip()
    require(re.fullmatch("ming-[a-f0-9]{8}", hostname))
    require(read(root/"etc/hosts", mode=0o644) == hosts(hostname).encode("ascii"))
    return hostname


def create():
    global FAILURE
    FAILURE = 81
    proof = creation(ROOT)
    home = ROOT/"home"
    require(not people(ROOT) and proof["device"] == home.stat().st_dev and home.stat().st_dev != ROOT.stat().st_dev)
    require(not os.path.lexists(ROOT/PENDING) and not os.path.lexists(ROOT/"etc/ming-ota-slot"))
    require(not {USER, UI, "minglive"}.intersection(accounts(ROOT, "passwd", 7)))
    for path in home.iterdir():
        require(path.name == "lost+found")
        directory(path)
        require(not any(path.iterdir()))
    # A non-login, no-home UID owns the isolated first-boot UI. It is never
    # an administrator, a password target or an interactive login account.
    FAILURE = 82
    command(["/usr/sbin/useradd", "--system", "-U", "-M", "-d", "/nonexistent", "-s", "/usr/sbin/nologin", UI])
    command(["/usr/sbin/useradd", "-U", "-u", "1000", "-m", "-d", "/home/ming",
             "-c", "设备拥有者", "-s", "/bin/bash", "-K", "HOME_MODE=0700",
             "-G", ",".join(GROUPS), USER])
    require(identity(ROOT)[2][1] == "!")
    FAILURE = 83
    write_hostname(ROOT)


def profile_fingerprint(home, uid, gid):
    """Bind the freshly copied skeleton without ever serializing filenames or content."""
    digest = hashlib.sha256()
    count = 0
    size = 0
    device = home.stat().st_dev

    def visit(path, depth):
        nonlocal count, size
        count += 1
        st = path.lstat()
        require(depth <= 24 and count <= 4096 and st.st_dev == device
                and (st.st_uid, st.st_gid) == (uid, gid) and path.resolve(strict=True) == path)
        record = [str(path.relative_to(home)), st.st_mode, st.st_ino, st.st_uid, st.st_gid]
        if stat.S_ISREG(st.st_mode):
            size += st.st_size
            require(size <= 32*1024**2 and st.st_nlink == 1)
            with os.fdopen(os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                require(os.path.samestat(st, os.fstat(stream.fileno())))
                record.append(hashlib.sha256(stream.read(st.st_size+1)).hexdigest())
        else:
            require(stat.S_ISDIR(st.st_mode))
            for item in sorted(path.iterdir()):
                visit(item, depth+1)
        digest.update(json.dumps(record).encode("ascii")+b"\n")
    visit(home, 0)
    return digest.hexdigest()


def current(root):
    proof = creation(root)
    user, setup, shadow = identity(root)
    uid, gid = int(user[2]), int(user[3])
    base = root/"home"
    owner = base/USER
    require({p.name for p in base.iterdir()} - {"lost+found"} == {USER, ".ming-first-run"})
    if os.path.lexists(base/"lost+found"):
        directory(base/"lost+found")
        require(not any((base/"lost+found").iterdir()))
    require(stat.S_IMODE(owner.lstat().st_mode) == 0o700)
    first = base/".ming-first-run"
    directory(first)
    allowed = {"installation.json", "answer"}
    if shadow[1].startswith(("$y$", "$6$")) and (first/"recovery-v1.json").exists():
        read(first/"recovery-v1.json", mode=0o600)
        allowed.add("recovery-v1.json")  # power loss after durable enrollment
    # Private, interrupted atomic writes may precede a reboot. They never
    # establish a credential. Random user files or links remain fatal.
    for candidate in first.iterdir():
        if re.fullmatch(r"\.owner-[a-z0-9_]{8}", candidate.name):
            st = candidate.lstat()
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == SYSTEM_UID
                    and stat.S_IMODE(st.st_mode) == 0o600 and st.st_size <= 16384)
            allowed.add(candidate.name)
    require({p.name for p in first.iterdir()} == allowed)
    record = json.loads(read(first/"installation.json", mode=0o644))
    require(record == dict(schema=1, build_id=proof["build_id"], id=proof["id"], uid=uid, gid=gid,
                           home_inode=proof["home_inode"], profile_inode=owner.lstat().st_ino))
    require(read(first/"answer", uid, 0o600) == ("P "+proof["id"]+"\n").encode("ascii"))
    require(read(owner/".config/ming-os/oobe-account-done", uid, 0o600) == b"configured\n")
    require(read(root/"etc/ming-ota-slot") == b"A\n" and read(root/STATE/"ota-ready") == b"ming-ab-v1\n")
    mode = json.loads(read(root/STATE/"install-mode.json"))
    require(mode["schema"] == "ming-install-mode/v1" and mode["mode"] in ("blank_ab", "legacy_mbr")
            and mode["major_ota"] == "ab_slot")
    hostname = hostname_from(root)
    slots = read(root/STATE/"slots.json", mode=0o600)
    return dict(schema=1, installation=record, slot="A", mode=mode["mode"], hostname=hostname,
                user=user, setup=setup, slots_sha256=hashlib.sha256(slots).hexdigest(),
                initial_profile=profile_fingerprint(owner, uid, gid)), shadow


def arm():
    global FAILURE
    FAILURE = 84
    state, shadow = current(ROOT)
    require(shadow[1] == "!")
    require(not os.path.lexists(ROOT/PENDING))
    state["locked_record"] = shadow[:1] + shadow[2:]  # no password field
    fd = os.open(str(ROOT/PENDING), os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write((json.dumps(state, sort_keys=True)+"\n").encode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())
    sync(ROOT/STATE)
    folder = ROOT/"etc/systemd/system/graphical.target.wants"
    folder.mkdir(mode=0o755, exist_ok=True)
    directory(folder)
    (folder/SERVICE).symlink_to("/usr/lib/systemd/system/"+SERVICE)
    sync(folder)


def eligible(root, status):
    require(status["ready"] is True and status["active_slot"] == "A" and status["inactive_slot"] == "B")
    state, shadow = current(root)
    expected = json.loads(read(root/PENDING, mode=0o600))
    locked = expected.pop("locked_record")
    require(state == expected)
    if shadow[1] != "!":
        # Power may have failed after chpasswd committed and before the
        # receipt rename. Never request or set a second password in that case.
        require(shadow[1].startswith(("$y$", "$6$")) and len(shadow[1]) > 40)
        return None
    require(locked == shadow[:1]+shadow[2:])
    return state


def secret(data):
    require(isinstance(data, bytes) and len(data) <= 1026)
    first, second, tail = data.split(b"\n")
    require(first == second and not tail and not set(first).intersection((0, 10, 13)))
    value = first.decode("utf-8")
    require(8 <= len(value) <= 127 and value.strip() and all(c.isprintable() for c in value))
    return first


def local_state():
    require(os.geteuid() == 0 and os.getppid() == 1 and not os.path.exists("/run/live/medium")
            and "boot=live" not in Path("/proc/cmdline").read_text().split()
            and socket.if_nameindex() == [(1, "lo")] and Path("/dev/tty7").is_char_device()
            and any(line.endswith("/"+SERVICE) for line in Path("/proc/self/cgroup").read_text().splitlines()))
    require(not command(["/usr/bin/loginctl", "list-sessions", "--no-legend", "--no-pager"]).strip())
    return eligible(ROOT, json.loads(command(["/usr/local/sbin/ming-ota-ab", "status"])))


def decode_request(data, mode):
    # Never interpret EOF, a crashed display, an invalid password or an
    # unknown UI version as consent to continue without protection.
    require(mode in ("first", "enroll", "recover", "missing", "invalid",
                     "scallion-confirm", "scallion-password", "scallion-unavailable"))
    if mode.startswith("scallion-"):
        if data == b"CANCEL-2702\n":
            return None
        if mode == "scallion-confirm":
            require(data == b"APPROVE-2703\n")
            return True
        require(mode == "scallion-password")
        header, code, payload = data.split(b"\n", 2)
        require(header == b"OWNER-2702" and not code)
        return secret(payload), b""
    if mode in ("enroll", "recover", "missing", "invalid") and data == b"CANCEL-2702\n":
        return None
    if mode in ("first", "enroll") and data == b"DEFER-2702\n":
        return None
    require(mode in ("first", "enroll", "recover"))
    header, code, payload = data.split(b"\n", 2)
    require(header == b"OWNER-2702" and
            ((mode != "recover" and not code) or re.fullmatch(rb"[0-9]{40}", code)))
    return secret(payload), code


def ui_reply(state, mode="first", public_context=None):
    """One dedicated X display, private auth and a pipe. No root desktop."""
    uid, gid = int(state["setup"][2]), int(state["setup"][3])
    home = RUNTIME/"ui"
    home.mkdir(mode=0o700)
    os.chown(str(home), uid, gid)
    if public_context is not None:
        require(mode == "scallion-confirm" and set(public_context)=={"device","nonce","device_suffix","purpose"}
                and re.fullmatch(r"[a-f0-9]{64}", public_context["device"])
                and re.fullmatch(r"[a-f0-9]{64}", public_context["nonce"])
                and public_context["device_suffix"]==public_context["device"][-8:]
                and public_context["purpose"] in ("show","reset"))
        p = home/".ming-scallion-link"
        p.write_text(json.dumps(public_context),encoding="ascii")
        p.chmod(0o444)
    auth = RUNTIME/"authority"
    require(not os.path.lexists(auth))
    command(["/usr/bin/xauth", "-q", "-f", str(auth), "source", "-"],
            ("add :71 MIT-MAGIC-COOKIE-1 "+secrets.token_hex(16)+"\n").encode("ascii"))
    os.chown(str(auth), 0, gid)
    auth.chmod(0o640)
    env = dict(ENV, HOME=str(home), XAUTHORITY=str(auth), DISPLAY=":71", XDG_SEAT="seat0",
               XDG_RUNTIME_DIR=str(home), GDK_BACKEND="x11", GSK_RENDERER="cairo",
               LANG="zh_CN.UTF-8", GTK_A11Y="none", GTK_IM_MODULE="simple",
               DBUS_SESSION_BUS_ADDRESS="disabled:")
    drop = ["/usr/bin/setpriv", "--reuid="+str(uid), "--regid="+str(gid), "--clear-groups",
            "--no-new-privs", "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all"]
    if Path("/usr/bin/plymouth").is_file():
        subprocess.run(["/usr/bin/plymouth", "quit"], timeout=8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server = subprocess.Popen(["/usr/lib/xorg/Xorg", ":71", "-auth", str(auth), "-noreset",
                               "-nolisten", "tcp", "-seat", "seat0", "vt7", "-logfile", str(RUNTIME/"Xorg.log")],
                              cwd="/", env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for attempt in range(90):
            require(server.poll() is None)
            if Path("/sys/class/tty/tty0/active").read_text().strip() == "tty7":
                ready = subprocess.run(drop+["/usr/bin/xdpyinfo"], env=env, timeout=3,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if ready.returncode == 0:
                    break
            time.sleep(.25)
        else:
            raise RuntimeError("local display unavailable")
        global FAILURE
        FAILURE = 87
        with subprocess.Popen(drop+["/usr/libexec/ming-owner-view", mode], cwd=str(home), env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as ui:
            result = ui.stdout.read(1110)
            require(ui.wait(timeout=10) == 0 and server.poll() is None)
        require(Path("/sys/class/tty/tty0/active").read_text().strip() == "tty7")
        return decode_request(result, mode)
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=7)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=3)


def claim():
    global FAILURE
    FAILURE = 85
    directory(RUNTIME)
    fd = os.open(str(RUNTIME/"lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = local_state()
        if state is not None:
            FAILURE = 86
            password = ui_reply(state)
            FAILURE = 88
            require(local_state() == state)
            FAILURE = 89
            if password is None:
                # No blank or generated password, no group, no system account
                # change. The existing first-owner privilege stays locked.
                runpy.run_path("/usr/libexec/ming-owner-access")["defer"]()
                require(local_state() == state)
            else:
                password, code = password if isinstance(password, tuple) else (password, b"")
                command(["/usr/sbin/chpasswd"], b"ming:"+password+b"\n")
                del password
                require(local_state() is None)
                if os.path.lexists(ROOT/STATE/"owner-deferred.json"):
                    # A crash after recording a deferral may leave the first
                    # wizard pending. Successful password setup supersedes it.
                    (ROOT/STATE/"owner-deferred.json").unlink()
                    sync(ROOT/STATE)
                if code:
                    runpy.run_path("/usr/libexec/ming-owner-access")["bind"](code)
        FAILURE = 90
        sync(ROOT/"etc/shadow")
        sync(ROOT/"etc")
        require(not os.path.lexists(ROOT/CLAIMED))
        os.rename(str(ROOT/PENDING), str(ROOT/CLAIMED))
        sync(ROOT/STATE)
    finally:
        os.close(fd)


def main(args):
    require(os.getuid() == os.geteuid() == 0 and sys.flags.isolated)
    os.umask(0o077)
    if args == ["claim"]:
        claim()
    else:
        require("boot=live" in Path("/proc/cmdline").read_text().split())
        if args == ["create"]:
            create()
        elif args == ["arm"]:
            arm()
        else:
            raise ValueError()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        # Do not put subprocess arguments, private records or input in logs.
        raise SystemExit(FAILURE) from None
