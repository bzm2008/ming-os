"""Disposable KVM only. The private account never exists in LightDM's namespace."""
import grp
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import string
import subprocess
import sys

BASE = Path("/usr/libexec/ming-authlab")
PROBE = BASE / "authlab_guest.py"
USER = "minglabnp27"
UID = 45927
HOME = Path("/home") / USER
ORDER = ("private", "standard", "skip", "shade", "set", "unlock", "expired", "locked", "complete")
CASES = ORDER[2:-1]
STEPS = ("start", "identity", "home", "runtime", "tools", "loader", "display", "bus", "session",
         "status", "status-locked", "status-password", "status-empty", "status-expired", "status-unavailable",
         "gtk", "mapped", "warning", "declined", "language", "later", "returned", "receipt", "np-preserved",
         "passwd", "changed", "age", "surface", "no-return", "manual", "prompt", "rejection", "accepted",
         "blocked", "finished", "timeout", "failed", "wrapper", "xauth", "server", "bus-failed",
         "library", "timeout-display", "incomplete")


def require(ok):
    if not ok:
        raise RuntimeError("fixture rejected")


def safe_mounts(lines):
    mounts = {}
    for line in lines:
        fields = line.split()
        mounts.setdefault(fields[4], []).append((fields[3], fields[fields.index("-")+1], fields[5].split(",")))
    for item in ("/etc", "/home", "/run", "/tmp", "/var"):
        (root, kind, flags), = mounts[item]
        require(root == "/" and kind == "tmpfs" and "rw" in flags)
    for item in ("/etc/pam.d", "/etc/security", "/etc/login.defs"):
        (_, _, flags), = mounts[item]
        require("ro" in flags)
    for item in ("passwd", "group", "shadow", "gshadow"):
        require("/etc/"+item not in mounts)
    require(not any(name.startswith("/home/") for name in mounts))


def identity(build):
    require(__debug__ and sys.platform == "linux" and os.getuid() == os.geteuid() == 0
            and os.getppid() == 1 and Path(__file__).resolve(strict=True) == PROBE
            and PROBE.stat().st_uid == 0 and not PROBE.stat().st_mode & 0o022)
    require(Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
            and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAAuthLab"
            and Path("/etc/ming-ota-slot").read_text().strip() == "A"
            and int(Path("/sys/block/vda/size").read_text()) == 48 * 1024**3 // 512
            and sorted(p.name for p in Path("/sys/block").glob("vd*")) == ["vda"]
            and os.listdir("/sys/class/net") == ["lo"])
    for ns in ("net", "mnt"):
        require(os.stat("/proc/1/ns/"+ns).st_ino != os.stat("/proc/self/ns/"+ns).st_ino)
    safe_mounts(Path("/proc/self/mountinfo").read_text().splitlines())
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(receipt["version"] == "27.0.0" and receipt["profile"] == "release-candidate"
            and receipt["architecture"] == "amd64" and receipt["release_eligible"] is True
            and receipt["build_id"] == build and re.fullmatch(r"[0-9a-f]{40}", receipt["source_commit"])
            and re.fullmatch("2700-release-"+receipt["source_commit"][:12]+r"-[0-9]{8}T[0-9]{6}Z", build))
    require(not any(Path("/home").iterdir()) and not Path("/run/dbus/system_bus_socket").exists())
    for name in ("passwd", "shadow", "group", "gshadow"):
        require(not os.path.lexists("/etc/"+name))


def mark(code):
    require(code in ORDER + ("failed",))
    print("MING_AUTHLAB:"+code+";", flush=True)


def detail(case, step):
    require(case in CASES and step in STEPS)
    print("MING_AUTHSTEP:"+case+"/"+step+";", flush=True)


def checks(case, raw):
    # Only explicit finite labels. Never forward an arbitrary output line,
    # exception, package error, credential or return code to the serial port.
    last = None
    for step in re.findall(rb"^AUTHSTEP:([a-z-]{1,22})$", raw or b"", re.MULTILINE)[:32]:
        if step.decode("ascii") in STEPS:
            last = step.decode("ascii")
            detail(case, last)
    return last


def wrapper_hint(errors):
    for needle, name in ((b"error while loading shared libraries", "library"), (b"Xvfb failed", "server"),
                         (b"xauth:", "xauth"), (b"dbus-run-session:", "bus-failed")):
        if needle in errors:
            return name
    return "wrapper"


def command(args):
    subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=12, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})


def standard():
    user = pwd.getpwnam(USER)
    require(user.pw_uid == UID and pwd.getpwuid(UID) == user and user.pw_dir == str(HOME)
            and user.pw_shell == "/bin/bash" and grp.getgrgid(user.pw_gid).gr_name == USER
            and os.getgrouplist(USER, user.pw_gid) == [user.pw_gid]
            and [u.pw_name for u in pwd.getpwall() if 1000 <= u.pw_uid < 60000] == [USER]
            and HOME.resolve(strict=True) == HOME and HOME.stat().st_uid == UID)
    return user.pw_gid


def provision(build):
    identity(build)
    mark("private")
    # No copy of /etc/passwd or shadow. Start from Debian's package templates,
    # which contain only disabled service identities and no local user data.
    for name in ("passwd", "group"):
        data = Path("/usr/share/base-passwd", name+".master").read_bytes()
        rows = [s.split(b":") for s in data.splitlines() if s and not s.startswith(b"#")]
        require(rows and all(r[1] in (b"*", b"x", b"!") and not 1000 <= int(r[2]) < 60000 for r in rows))
        path = Path("/etc", name)
        with path.open("xb") as f:
            f.write(data)
        path.chmod(0o644)
    for name in ("shadow", "gshadow"):
        path = Path("/etc", name)
        path.touch(mode=0o600, exist_ok=False)
        os.chown(path, 0, grp.getgrnam("shadow").gr_gid)
        path.chmod(0o640)
    for path in ("/var/mail", "/var/log", "/var/lib", "/var/lib/xkb", "/etc/default"):
        Path(path).mkdir(mode=0o755, exist_ok=True)
        Path(path).chmod(0o755)
    command(["/usr/sbin/useradd", "-M", "-U", "-l", "-u", str(UID), "-s", "/bin/bash", USER])
    HOME.mkdir(mode=0o700)
    os.chown(HOME, UID, grp.getgrnam(USER).gr_gid)
    gid = standard()
    command(["/usr/bin/passwd", "-d", USER])
    mark("standard")
    runtime = Path("/run") / USER
    runtime.mkdir(mode=0o700)
    os.chown(runtime, UID, gid)
    secret = "".join(secrets.choice(string.ascii_lowercase) for _ in range(32)).encode("ascii")
    for case in CASES:
        detail(case, "start")
        require(standard() == gid)
        if case == "expired":
            command(["/usr/bin/chage", "-E", "1", USER])
        elif case == "locked":
            command(["/usr/bin/passwd", "-l", USER])
            # Remove the previous expiry only AFTER the password is locked.
            # A stale expiration must not mask a regression in the locked case.
            command(["/usr/bin/chage", "-E", "-1", USER])
        env = dict(PATH=str(BASE)+":/usr/bin:/bin", HOME=str(HOME), USER=USER, LOGNAME=USER,
                   LANG="C.UTF-8", GDK_BACKEND="x11", GTK_A11Y="none", GSK_RENDERER="cairo",
                   XDG_RUNTIME_DIR=str(runtime), GSETTINGS_BACKEND="memory",
                   XDG_CONFIG_HOME=str(HOME/".config"), XDG_STATE_HOME=str(HOME/".local/state"),
                   XDG_CACHE_HOME=str(HOME/".cache"), XDG_DATA_HOME=str(HOME/".local/share"))
        drop = dict(env=env, user=UID, group=gid, extra_groups=[], cwd=str(HOME))
        if case == "skip":
            require(all(os.access(p, os.X_OK) for p in (BASE/"xvfb-run", BASE/"Xvfb", "/usr/bin/xauth",
                                                       "/usr/bin/xdpyinfo", "/usr/bin/dbus-run-session")))
            detail(case, "tools")
            loaded = subprocess.run(["/lib64/ld-linux-x86-64.so.2", "--list", str(BASE/"Xvfb")],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=6, **drop)
            require(loaded.returncode == 0)
            detail(case, "loader")
        args = ["/usr/bin/python3", "-IB", str(BASE/"authlab_session.py"), case]
        if case != "set":
            if case == "skip":
                args = ["/usr/bin/dbus-run-session", "--"] + args
            # Avoid racing the old display's lockfile on the next case.
            number = str(93+CASES.index(case))
            args = [str(BASE/"xvfb-run"), "-n", number, "-s", "-noreset -screen 0 1280x800x24"] + args
        # Debian 13's Popen drops uid, gid and supplementary groups before exec.
        # Only one-way inputs. No result from this process can choose a command,
        # a UID, a path or an operation to execute as root.
        try:
            proc = subprocess.run(args, input=b"" if case in ("skip", "shade") else secret,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE if case == "skip"
                                  else subprocess.DEVNULL, timeout=30, **drop)
        except subprocess.TimeoutExpired as exc:
            checks(case, exc.stdout)
            detail(case, "timeout")
            raise
        last = checks(case, proc.stdout)
        if last is None:
            detail(case, wrapper_hint(proc.stderr or b""))
        require(proc.returncode == 0 and last == "finished")
        mark(case)
    mark("complete")


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2)
        os.umask(0o077)
        provision(sys.argv[1])
    except Exception:
        mark("failed")
        raise SystemExit(1) from None
