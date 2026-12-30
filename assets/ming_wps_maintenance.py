"""Remove one reviewed WPS build inside an isolated system service.

Never invokes a publisher launcher. The only caller is an already authorized
Store transaction. No argument, path or environmental value selects a package,
script, account, command or policy. Other programs keep the standard removal
flow. This is filesystem and process protection for the known removal scripts,
not containment of an arbitrary root package or of the interactive WPS app.
"""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


PACKAGE = "wps-office"
VERSION = "12.1.2.30327.AK.preread.sw"
SCRIPT = "/usr/local/lib/ming-os/ming_wps_maintenance.py"
CONTROLS = {
    "prerm": "8d82e3ea9fe1bfa0cac9d91aaf493d66cd4f384d3091a9217cd6d975af0b5881",
    "postrm": "5f22411a7180b4c99785c7c09afb5c15dd946a93b4bb61cdd0547e7beca003e6",
    "postinst": "dd6be003e90c7508caf17ac466eb60d8448cb4c261f140b88c58d206fda095ef",
}
PROPERTIES = (
    "PrivatePIDs=yes", "PrivateMounts=yes", "PrivateNetwork=yes", "PrivateTmp=yes",
    "PrivateDevices=yes", "PrivateIPC=yes", "ProtectHome=tmpfs",
    "ProtectKernelTunables=yes", "ProtectKernelModules=yes", "ProtectKernelLogs=yes",
    "ProtectControlGroups=yes", "ProtectClock=yes", "ProtectHostname=yes",
    "RestrictNamespaces=yes", "NoNewPrivileges=yes", "RestrictRealtime=yes",
    "CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_FOWNER CAP_FSETID CAP_SETUID CAP_SETGID",
    "SystemCallFilter=~@mount @swap @module @reboot @raw-io @debug",
    "InaccessiblePaths=-/media -/mnt -/srv -/run/media -/run/systemd/private -/run/dbus/system_bus_socket",
)
CONTEXT = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8",
           "HOME": "/root", "DEBIAN_FRONTEND": "noninteractive"}


class Refused(Exception):
    pass


# The only diagnostics returned by this worker are fixed phase names.
PHASE = "namespace"


def need(ok):
    if not ok:
        raise Refused()


def service_command(*, check_only):
    need(type(check_only) is bool)
    return ("/usr/bin/systemd-run", "--wait", "--quiet", "--pipe", "--collect", "--no-ask-password",
            "--service-type=exec", "--expand-environment=no",
            *("--property=" + p for p in PROPERTIES), "--", "/usr/bin/python3", "-IB", SCRIPT,
            "--check-only" if check_only else "--remove-reviewed")


def check_namespace(mountinfo, status):
    """Check the effective private views inside the transient service."""
    rows = {}
    for line in mountinfo.splitlines():
        left, sep, right = line.partition(" - ")
        fields = left.split()
        need(sep and len(fields) >= 6 and right.split())
        if fields[4] in ("/home", "/root", "/run/user"):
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
         and os.getuid() == os.geteuid() == 0 and os.getpid() == 1 and sys.argv[1:] in (["--check-only"], ["--remove-reviewed"]))
    need(Path(__file__) == Path(SCRIPT).resolve(strict=True) == Path(SCRIPT))
    check_namespace(Path("/proc/self/mountinfo").read_text(), Path("/proc/self/status").read_text())
    need(set(os.listdir("/sys/class/net")) == {"lo"})
    for home in ("/home", "/root", "/run/user"):
        need(not os.listdir(home))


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


def verify_installed():
    fields = query("/usr/bin/dpkg-query", "-W", "-f=${Status}\\t${Version}\\t${Architecture}", PACKAGE)
    need(fields.split("\t") == ["install ok installed", VERSION, "amd64"])
    # Never remove system licensing state or a linked installation tree.
    need(not os.path.lexists("/opt/kingsoft/.auth"))
    for parent in (Path("/opt"), Path("/opt/kingsoft"), Path("/opt/kingsoft/wps-office")):
        info = parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)
    for name, digest in CONTROLS.items():
        checked_file(Path("/var/lib/dpkg/info") / (PACKAGE + "." + name), digest)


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
            result = subprocess.run(("/usr/bin/dpkg", "--remove", PACKAGE),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env=dict(CONTEXT, DPKG_FRONTEND_LOCKED="1"), check=False)
        finally:
            apt_pkg.pkgsystem_lock_inner()
        need(result.returncode == 0)
        PHASE = "audit"
        need(not query("/usr/bin/dpkg", "--audit"))
    finally:
        apt_pkg.pkgsystem_unlock()


if __name__ == "__main__":
    try:
        run_reviewed_action()
    except Exception:
        # No maintainer output, paths or account state crosses the service.
        print("wps-removal-unverified-" + PHASE)
        raise SystemExit(1) from None
    print("wps-check-verified" if sys.argv[1:] == ["--check-only"] else "wps-removal-verified")
