"""Maintain one exact WPS build inside a transient, restricted system service.

No app launch. Fresh installs use only a root-owned reviewed copy, the
authenticated installer UID and a sealed, cached dependency plan. Existing
state is never migrated. Removal sees only a new, empty, read-only tmpfs in
place of protected data. This does not change interactive application startup.
"""
import contextlib
import errno
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


PACKAGE = "wps-office"
VERSION = "12.1.2.30327.AK.preread.sw"
SCRIPT = "/usr/local/lib/ming-os/ming_wps_maintenance.py"
CONTROLS = {
    "prerm": "8d82e3ea9fe1bfa0cac9d91aaf493d66cd4f384d3091a9217cd6d975af0b5881",
    "postrm": "5f22411a7180b4c99785c7c09afb5c15dd946a93b4bb61cdd0547e7beca003e6",
    "postinst": "dd6be003e90c7508caf17ac466eb60d8448cb4c261f140b88c58d206fda095ef",
}
BASE = Path("/opt/kingsoft")
STATE = BASE / ".auth"
SIZE = 574534378
DEB_SHA = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
COMMON = (
    "PrivatePIDs=yes", "PrivateMounts=yes", "PrivateNetwork=yes", "PrivateTmp=yes",
    "PrivateDevices=yes", "PrivateIPC=yes", "ProtectHome=tmpfs",
    "ProtectKernelTunables=yes", "ProtectKernelModules=yes", "ProtectKernelLogs=yes",
    "ProtectControlGroups=yes", "ProtectClock=yes", "ProtectHostname=yes",
    "RestrictNamespaces=yes", "NoNewPrivileges=yes", "RestrictRealtime=yes",
    "CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_FOWNER CAP_FSETID CAP_SETUID CAP_SETGID",
    "SystemCallFilter=~@mount @swap @module @reboot @raw-io @debug",
    "InaccessiblePaths=-/media -/mnt -/srv -/run/media -/run/systemd/private -/run/dbus/system_bus_socket",
)
# postrm may test and delete shared state even on ordinary removal. A
# read-only bind still exposes the original files. Isolate removal scripts
# from those files altogether, just as ProtectHome does for home directories.
EMPTY_STATE = "TemporaryFileSystem=" + str(STATE) + ":ro,nosuid,nodev,noexec,mode=0700"
# Do not also set ReadOnlyPaths or NoExecPaths on this path. On the
# installed systemd those can replace the mask with a bind of the real
# directory. Require all four flags on the tmpfs itself and verify in worker.
# The verified post-removal program probes the owner of /home/* before
# checking that the glob matched. An empty tmpfs would make it abort. A
# single inert child is visible in the removal namespace only. It is never
# a bind of a real home, never initialized on disk and never used at launch.
EMPTY_HOME = Path("/home/ming-maintenance-empty")
HOME_MASK = "TemporaryFileSystem=" + str(EMPTY_HOME) + ":ro,nosuid,nodev,noexec,mode=0700"
PROPERTIES = COMMON + (EMPTY_STATE, HOME_MASK)
CONTEXT = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8",
           "HOME": "/root", "DEBIAN_FRONTEND": "noninteractive"}


class Refused(Exception):
    pass


class SpaceRefused(Refused):
    pass


# The only diagnostics returned by this worker are fixed phase names.
PHASE = "namespace"


def need(ok):
    if not ok:
        raise Refused()


def _worker(properties, *args):
    return ("/usr/bin/systemd-run", "--wait", "--quiet", "--pipe", "--collect", "--no-ask-password",
            "--service-type=exec", "--expand-environment=no",
            *("--property=" + p for p in properties), "--", "/usr/bin/python3", "-IB", SCRIPT, *args)


def ensure_placeholder_absent():
    parent = EMPTY_HOME.parent.lstat()
    need(stat.S_ISDIR(parent.st_mode) and parent.st_uid == 0 and not parent.st_mode & 0o022)
    try:
        EMPTY_HOME.lstat()
    except FileNotFoundError:
        return
    raise Refused()


def host_boundary():
    """Confirm directory boundaries using only metadata on the host."""
    need(os.geteuid() == 0)
    ensure_placeholder_absent()
    for parent in (BASE.parent, BASE):
        info = parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)
    info = STATE.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o7007)
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = row.partition(" - ")[0].split()
        need(len(fields) >= 6 and fields[4] != str(STATE) and not fields[4].startswith(str(STATE) + "/"))
    return (info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns)


def service_command(*, check_only):
    need(type(check_only) is bool)
    return _worker(PROPERTIES, "--check-only" if check_only else "--remove-reviewed")


def install_args(token, uid, approval):
    need(type(uid) is str and re.fullmatch(r"[1-9][0-9]{3,4}", uid) and 1000 <= int(uid) < 60000)
    need(type(token) is str and re.fullmatch(r"ming-wps-[0-9a-z_]{8}", token))
    need(type(approval) is str and re.fullmatch(r"[0-9a-f]{64}", approval))
    return Path("/var/cache") / token / "reviewed.deb"


def verify_plan(plan):
    primary = plan["primary"]
    need(plan["ok"] is True and (primary["name"], primary["version"], primary["architecture"],
         primary["sha256"], primary["archive_bytes"]) == (PACKAGE, VERSION, "amd64", DEB_SHA, SIZE))
    need(not primary.get("previous_version") and len(plan["dependencies"]) <= 1
         and all(row["name"] == "libglu1-mesa" and not row.get("previous_version")
                 for row in plan["dependencies"]))


def _private_copy(path):
    folder = path.parent
    need(path.name == "reviewed.deb" and path.resolve(strict=True) == path)
    st, parent = path.lstat(), folder.lstat()
    need(parent.st_uid == 0 and stat.S_IMODE(parent.st_mode) == 0o700 and stat.S_ISDIR(parent.st_mode)
         and stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
         and stat.S_IMODE(st.st_mode) == 0o600 and st.st_size == SIZE)


@contextlib.contextmanager
def staged_install(source, uid, plan, *, validate_stage=None):
    """Only a previously authorized system copy may be moved out of PrivateTmp."""
    verify_plan(plan)
    need(os.geteuid() == 0 and not plan["needs_network"] and plan["download_bytes"] == 0)
    origin = Path(source)
    if validate_stage is None:
        need(re.fullmatch(r"/var/tmp/ming-install-[0-9a-z_]{8}/reviewed[.]deb", source))
    else:
        # The caller verifies the exact currently mounted root and the
        # root-only directory, not a path received from the user.
        need(validate_stage(origin))
    _private_copy(origin)
    cache = Path("/var/cache")
    need(cache.resolve(strict=True) == cache and cache.lstat().st_uid == 0 and not cache.lstat().st_mode & 0o022)
    with tempfile.TemporaryDirectory(prefix="ming-wps-", dir=str(cache)) as directory:
        token = Path(directory).name
        dest = install_args(token, uid, plan["digest"])
        need(dest.parent == Path(directory) and not os.path.lexists(dest))
        try:
            os.rename(origin, dest)
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise
            def available():
                info = os.statvfs(cache)
                return max(0, info.f_bavail) * (info.f_frsize or info.f_bsize)

            required = SIZE + 64 * 1024**2
            free = available()
            if free < required:
                raise SpaceRefused("WPS 的系统保护暂存需要 %.1f MiB（含 64 MiB 余量），系统缓存只剩 %.1f MiB。"
                                   "未安装 WPS，请释放空间后重试。" % (required / 1024**2, free / 1024**2))
            try:
                with origin.open("rb") as src, dest.open("xb") as out:
                    os.fchmod(out.fileno(), 0o600)
                    remaining = SIZE
                    while remaining:
                        buf = src.read(min(remaining, 1024**2))
                        need(buf)
                        out.write(buf)
                        remaining -= len(buf)
                    need(not src.read(1))
                    out.flush()
                    os.fsync(out.fileno())
            except OSError as exc:
                if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                    raise SpaceRefused("写入 WPS 的系统保护暂存时空间不足；需要 %.1f MiB，当前可用 %.1f MiB。"
                                       "未安装 WPS。" % (required / 1024**2, available() / 1024**2)) from None
                raise
        _private_copy(dest)
        yield _worker(COMMON + ("ReadOnlyPaths=" + directory,), "--install-reviewed",
                      token, uid, plan["digest"])


def check_namespace(mountinfo, status):
    """Check the effective private views inside the transient service."""
    rows = {}
    for line in mountinfo.splitlines():
        left, sep, right = line.partition(" - ")
        fields = left.split()
        need(sep and len(fields) >= 6 and right.split())
        if fields[4] in ("/home", "/root", "/run/user"):
            need(fields[4] not in rows and fields[3] == "/")
            rows[fields[4]] = (right.split()[0], set(fields[5].split(",")))
    need(len(rows) == 3 and all(fs == "tmpfs" and "ro" in flags for fs, flags in rows.values()))
    limits = dict(row.split(":", 1) for row in status.splitlines() if ":" in row)
    need(limits.get("NoNewPrivs", "").strip() == "1" and limits.get("Seccomp", "").strip() == "2")
    for key in ("CapBnd", "CapEff"):
        # Only CHOWN, DAC_OVERRIDE, FOWNER, FSETID, SETGID and SETUID may remain.
        mask = int(limits[key].strip(), 16)
        need(not mask & ~sum(1 << bit for bit in (0, 1, 3, 4, 6, 7)))


def protected():
    need(sys.platform == "linux" and sys.flags.isolated and sys.dont_write_bytecode
         and os.getuid() == os.geteuid() == 0 and os.getpid() == 1)
    if sys.argv[1:2] == ["--install-reviewed"]:
        need(len(sys.argv) == 5)
        install_args(*sys.argv[2:])
    else:
        need(sys.argv[1:] in (["--check-only"], ["--remove-reviewed"]))
    need(Path(__file__) == Path(SCRIPT).resolve(strict=True) == Path(SCRIPT))
    mounts = Path("/proc/self/mountinfo").read_text()
    check_namespace(mounts, Path("/proc/self/status").read_text())
    need(set(os.listdir("/sys/class/net")) == {"lo"})
    verify_home_views(mounts, removing=sys.argv[1] != "--install-reviewed")


def verify_home_views(mounts, *, removing):
    """Run only after check_namespace checked all three private parents."""
    need(type(removing) is bool)
    for line in mounts.splitlines():
        parts = line.partition(" - ")[0].split()
        need(len(parts) >= 6)
        if parts[4].startswith(("/home/", "/root/", "/run/user/")):
            need(removing and parts[4] == str(EMPTY_HOME))
    need(not os.listdir("/root") and not os.listdir("/run/user"))
    if not removing:
        need(not os.listdir("/home"))
        return
    require_read_only_view(EMPTY_HOME, mounts, masked=True)
    need(os.listdir("/home") == [EMPTY_HOME.name])
    info = EMPTY_HOME.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
         and stat.S_IMODE(info.st_mode) == 0o700
         and os.statvfs(EMPTY_HOME).f_flag & os.ST_RDONLY and not os.listdir(EMPTY_HOME))


def checked_file(path, expected):
    for parent in path.parents:
        info = parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as src:
        st = os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0 and st.st_nlink == 1
             and stat.S_IMODE(st.st_mode) == 0o755 and 0 < st.st_size <= 512 * 1024)
        need(hashlib.sha256(src.read(512 * 1024 + 1)).hexdigest() == expected)
        need(os.path.samestat(path.lstat(), st) and os.fstat(fd).st_ctime_ns == st.st_ctime_ns)


def query(*command):
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            check=False, env=CONTEXT, timeout=30)
    need(result.returncode == 0 and len(result.stdout) <= 262144)
    return result.stdout.decode("utf-8").strip()


def check_plan(text):
    # Never use an APT target or a list of package names provided by the UI.
    actions = [s for s in text.splitlines() if re.match(r"^(?:Inst|Conf|Purg|Remv)\s", s)]
    need(len(actions) == 1 and re.fullmatch(
        r"Remv wps-office(?::amd64)? \[" + re.escape(VERSION) + r"\]", actions[0]))


def read_only_mount(path):
    require_read_only_view(path, Path("/proc/self/mountinfo").read_text(), masked=path == STATE)
    need(os.statvfs(path).f_flag & os.ST_RDONLY)


def require_read_only_view(path, text, *, masked=False):
    found = 0
    for line in text.splitlines():
        parts = line.partition(" - ")[0].split()
        need(len(parts) >= 6)
        if parts[4] == str(path):
            options = set(parts[5].split(","))
            need("ro" in options)
            if masked:
                # A writable view, a read-only bind of the original medium,
                # and a bind of an arbitrary subdirectory are all invalid.
                fields = line.partition(" - ")[2].split()
                need(parts[3] == "/" and len(fields) >= 3 and fields[0] == "tmpfs"
                     and {"nosuid", "nodev", "noexec"} <= options)
            found += 1
        need(not parts[4].startswith(str(path) + "/"))
    need(found == 1)


def _state_dir(fresh=False):
    info = STATE.lstat()
    need(STATE.resolve(strict=True) == STATE and stat.S_ISDIR(info.st_mode)
         and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o7000)
    need(fresh or not info.st_mode & 0o007)
    return info


def restricted_access(uid):
    """Only narrow the new directory boundary. Do not read or edit license data."""
    before = _state_dir(fresh=True)
    need(re.fullmatch("[1-9][0-9]{3,4}", uid) and 1000 <= int(uid) < 60000)
    fd = os.open(STATE, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        need(os.path.samestat(before, os.fstat(fd)))
        os.fchmod(fd, 0o700)
        rule = "u::rwx,u:" + uid + ":rwx,g::---,m::rwx,o::---"
        query("/usr/bin/setfacl", "--set", rule, "--", str(STATE))
        acl = query("/usr/bin/getfacl", "-cpn", "--", str(STATE))
        need(acl.splitlines() == ["user::rwx", "user:" + uid + ":rwx", "group::---",
                                 "mask::rwx", "other::---"])
        need(os.path.samestat(_state_dir(), before))
    finally:
        os.close(fd)


def fresh_install():
    global PHASE
    PHASE = "namespace"
    protected()
    token, uid, approved = sys.argv[2:]
    current = install_args(token, uid, approved)
    PHASE = "input"
    _private_copy(current)
    read_only_mount(current.parent)
    review_path = Path(SCRIPT).with_name("ming_install_review.py")
    need(review_path.resolve(strict=True) == review_path and review_path.stat().st_uid == 0
         and not review_path.stat().st_mode & 0o022)
    spec = importlib.util.spec_from_file_location("ming_install_review", str(review_path))
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    plan = policy.review(str(current), PACKAGE, VERSION, local=True)
    verify_plan(plan)
    need(not plan["needs_network"] and not plan["download_bytes"] and plan["digest"] == approved)
    PHASE = "prior-state"
    opt = BASE.parent.lstat()
    need(stat.S_ISDIR(opt.st_mode) and opt.st_uid == 0 and not opt.st_mode & 0o022)
    need(all(not os.path.lexists(p) for p in (BASE, "/opt/.auth", "/etc/wps-office/Auth.conf")))
    need(not query("/usr/bin/dpkg", "--audit"))
    # The parent belongs to this fresh transaction only. No existing
    # directory is taken over, and no application is published on failure.
    BASE.mkdir(mode=0o700)
    original = BASE.lstat()
    need(original.st_uid == 0 and stat.S_IMODE(original.st_mode) == 0o700)
    command = policy.secure_target(("apt-get", "-y", "--no-remove", "--no-install-recommends",
                  "-o", "Dpkg::Use-Pty=0", "-o", "Dpkg::Lock::Timeout=30", "install", str(current)), cached=True)
    PHASE = "install"
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=CONTEXT, check=False)
    if result.returncode:
        # Only remove this attempt's empty reservation. Keep any partial
        # state private for inspection, never recursively delete a tree.
        if os.path.samestat(BASE.lstat(), original):
            try:
                BASE.rmdir()
            except OSError:
                pass
        raise Refused()
    PHASE = "directory"
    parent = BASE.lstat()
    need(os.path.samestat(parent, original) and stat.S_IMODE(parent.st_mode) == 0o700)
    restricted_access(uid)
    PHASE = "audit"
    status = query("/usr/bin/dpkg-query", "-W", "-f=${Status}\\t${Version}\\t${Architecture}", PACKAGE)
    need(status.split("\t") == ["install ok installed", VERSION, "amd64"] and not query("/usr/bin/dpkg","--audit"))
    for name, digest in CONTROLS.items():
        checked_file(Path("/var/lib/dpkg/info") / (PACKAGE + "." + name), digest)
    need(os.path.samestat(BASE.lstat(), original))
    BASE.chmod(0o755)


def verify_installed():
    fields = query("/usr/bin/dpkg-query", "-W", "-f=${Status}\\t${Version}\\t${Architecture}", PACKAGE)
    need(fields.split("\t") == ["install ok installed", VERSION, "amd64"])
    # The outer controller pins the real directory. Here only the transient
    # filesystem may be visible; never inspect any authorization data.
    read_only_mount(STATE)
    need(stat.S_IMODE(_state_dir().st_mode) == 0o700)
    for parent in (Path("/opt"), Path("/opt/kingsoft"), Path("/opt/kingsoft/wps-office")):
        info = parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)
    for name, digest in CONTROLS.items():
        checked_file(Path("/var/lib/dpkg/info") / (PACKAGE + "." + name), digest)


def removal_reason(chunk):
    """Categorize standard package-manager errors. Never retain the original text."""
    labels = (
        (b"read-only file system", "readonly"), (b"device or resource busy", "busy"),
        (b"permission denied", "denied"), (b"operation not permitted", "denied"),
        (b"no space left", "space"), (b"not found", "missing"),
        (b"pre-removal script", "prerm"), (b"post-removal script", "postrm"),
        (b"dependency problems", "dependencies"),
    )
    lower = chunk.lower()
    return next((tag for term, tag in labels if term in lower), None)


def remove_package():
    """Keep the single dpkg action, draining only fixed-size diagnostic chunks."""
    global PHASE
    reason = None
    with subprocess.Popen(("/usr/bin/dpkg", "--remove", PACKAGE), stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          env=dict(CONTEXT, DPKG_FRONTEND_LOCKED="1")) as child:
        for chunk in iter(lambda: child.stderr.readline(4096), b""):
            if reason is None:
                reason = removal_reason(chunk)
        rc = child.wait()
    if rc:
        PHASE = "removal-" + (reason or "failed")
        raise Refused()


def run_reviewed_action():
    global PHASE
    PHASE = "namespace"
    protected()
    PHASE = "database"
    import apt_pkg
    apt_pkg.init()
    need(apt_pkg.config.find_file("Dir::State::status") == "/var/lib/dpkg/status")
    apt_pkg.pkgsystem_lock()
    try:
        need(apt_pkg.pkgsystem_is_locked())
        PHASE = "identity"
        verify_installed()
        PHASE = "simulation"
        need(not query("/usr/bin/dpkg", "--audit"))
        check_plan(query("/usr/bin/apt-get", "-s", "--no-auto-remove", "--no-download", "remove", PACKAGE))
        if sys.argv[1:] == ["--check-only"]:
            return
        need(sys.argv[1:] == ["--remove-reviewed"])
        # Keep the frontend lock across identity checks and the whole removal.
        # dpkg takes its own inner lock. There is no fix-all, retry or purge.
        PHASE = "removal"
        apt_pkg.pkgsystem_unlock_inner()
        try:
            remove_package()
        finally:
            apt_pkg.pkgsystem_lock_inner()
        PHASE = "audit"
        need(not query("/usr/bin/dpkg", "--audit"))
    finally:
        apt_pkg.pkgsystem_unlock()


if __name__ == "__main__":
    installing = sys.argv[1:2] == ["--install-reviewed"]
    try:
        if installing:
            fresh_install()
        else:
            run_reviewed_action()
    except Exception:
        # No maintainer output, paths or account state crosses the service.
        print(("wps-install-unverified-" if installing else "wps-removal-unverified-") + PHASE)
        raise SystemExit(1) from None
    if installing:
        print("wps-install-verified")
        raise SystemExit(0)
    print("wps-check-verified" if sys.argv[1:] == ["--check-only"] else "wps-removal-verified")
