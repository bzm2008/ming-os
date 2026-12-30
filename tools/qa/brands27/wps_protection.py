"""Fixed, offline KVM checks. Only --check-only can be run by this probe.

The two boot services have no API, credentials, variable command, or arbitrary
file input. The actual transaction is exclusively the installed GTK Store's.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import subprocess
import sys


MODE = "wps_protected_remove"
# Closed until the exact candidate, image job, worker and both Store files
# have been reviewed. No request can supply or override this binding.
PIN = dict(image='52677348764 2c23deb343c7090242ee23b541a97dc113917262 999eb2237b73c409f17ef4736780548b36eb4e1cc178bb255417affc7019a274 1882216448',
           build='2700-release-2c23deb343c7-20261230T041441Z',
           helper='a560993c31d76ce9af3a31cc22fb6fdfc819a38338b81de2f1d3550f875a0a24',
           control='4040dbb97fefb432d35c0c7738a359e34bdefb4214b1e4f520a80369cb01e4dd',
           store='e13d8a95d042780de08613d6b16926862e3523602710981667cddfc7b94b6b03')
ROOT = Path("/usr/local/lib/ming-qa-domestic")
SCRIPT = ROOT / "wps_protection.py"
ARM = ROOT / "wps-seed-ready"
CANCEL = ROOT / "wps-cancel-verified"
HELPER = Path("/usr/local/lib/ming-os/ming_wps_maintenance.py")
CONTROL = Path("/usr/local/sbin/ming-store-control")
STORE = Path("/usr/local/bin/ming-store")
PRODUCT = {"helper": HELPER, "control": CONTROL, "store": STORE}
PACKAGE = "wps-office"
VERSION = "12.1.2.30327.AK.preread.sw"
DEB = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
SCRIPTS = {
    "preinst": "b6b23471aec1fce9d58896fe77888ca2b6e0f899e7cd42377e252ea0d4389f96",
    "postinst": "dd6be003e90c7508caf17ac466eb60d8448cb4c261f140b88c58d206fda095ef",
    "prerm": "8d82e3ea9fe1bfa0cac9d91aaf493d66cd4f384d3091a9217cd6d975af0b5881",
    "postrm": "5f22411a7180b4c99785c7c09afb5c15dd946a93b4bb61cdd0547e7beca003e6",
}
USER_HOME = Path("/home/mingtester")
ROOT_HOME = Path("/root")
SAMPLES = (
    ".config/Kingsoft/kdcaccount.conf", ".config/Kingsoft/default.ini",
    ".config/Kingsoft/office6/default.ini", ".config/Kingsoft/office6/mailconfig/encrypt.txt",
    ".local/share/Kingsoft/updates/ming-qa.txt", ".local/share/Kingsoft/ns/ming-qa.txt",
    ".local/share/Kingsoft/account/ming-qa.txt", ".local/share/Kingsoft/Ksearch/ming-qa.txt",
    ".local/share/Kingsoft/office6/mailconfig/encrypt.txt", ".kingsoft/wps/jsaddons/ming-qa.txt",
    ".local/share/mime/packages/Override.xml",
)
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
SERVICE = "ming-qa-wps-check.service"
SEED = "ming-qa-wps-samples.service"


def need(value):
    if not value:
        raise RuntimeError("protected-removal-boundary")


def pin():
    need(type(PIN) is dict and set(PIN) == {"image", "build", *PRODUCT})
    need(all(re.fullmatch("[0-9a-f]{64}", PIN[k]) for k in PRODUCT))
    need(re.fullmatch(r"[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}", PIN["image"]))
    run, sha, digest, size = PIN["image"].split()
    need(int(run) > 52671562825 and not sha.startswith("3f820701a94f")
         and re.fullmatch("2700-release-" + sha[:12] + r"-[0-9]{8}T[0-9]{6}Z", PIN["build"]))
    return run, sha, digest, int(size)


def request(row, publisher):
    pin()
    need(set(row) == {MODE, "brands", "image", "attempt"} and row[MODE] is True
         and row["brands"] == ["wps"] and type(row["attempt"]) is int and 1 <= row["attempt"] <= 99
         and row["image"] == PIN["image"] and publisher["sha256"] == DEB
         and publisher["package"] == PACKAGE and publisher["version"] == VERSION
         and publisher["bytes"] == 574534378 and publisher["host"] == "wps-linux-personal.wpscdn.cn"
         and {k: v["sha256"] for k, v in publisher["maintainers"].items()} == SCRIPTS)


def identity(build, plan):
    _, sha, _, _ = pin()
    need(build["source_commit"] == sha and build["build_id"] == PIN["build"]
         and build["architecture"] == "amd64" and build["profile"] == "release-candidate"
         and build["version"] == "27.0.0" and build["xiahai_included"] is False
         and build["release_eligible"] is True and plan.get(MODE) is True
         and "wps_install_remove_only" not in plan and plan["app"] == "wps"
         and plan["package"] == PACKAGE and plan["legacy"] is False
         and plan["new"] == plan["old"] and plan["old"]["sha256"] == DEB
         and plan["old"]["size"] == 574534378 and plan["old"]["version"] == VERSION)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def trusted(path, limit=1024*1024):
    for folder in path.parents:
        st = folder.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022)
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
         and info.st_nlink == 1 and 0 < info.st_size <= limit)
    return path.read_bytes()


def check_product():
    pin()
    for key, target in PRODUCT.items():
        need(digest(trusted(target)) == PIN[key])


def sample_bytes(home, index):
    # Inert, deterministic and distinct for every account/target. No tokens.
    tag = ("fixture-%s-%02d" % ("system" if home == ROOT_HOME else "user", index)).encode()
    if SAMPLES[index].endswith(".xml"):
        return (b'<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">'
                b'<!--' + tag + b'--></mime-info>\n')
    return b"# Ming OS offline sample " + tag + b"\n"


def seed(home, uid, gid, create):
    # The root service is forbidden to write the user's home. Both run only
    # at boot, before the greeter. A collision refuses the entire sample set.
    need(os.getuid() == os.geteuid() == uid and home == (ROOT_HOME if uid == 0 else USER_HOME)
         and home.resolve(strict=True) == home and home.stat().st_uid == uid)
    targets = [home / rel for rel in SAMPLES]
    for path in targets:
        for parent in reversed(path.parents):
            if home in parent.parents and os.path.lexists(parent):
                info = parent.lstat()
                need(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o002)
        need(os.path.lexists(path) != create)
    for i, path in enumerate(targets):
        if create:
            for folder in reversed(path.parents):
                if home in folder.parents and not os.path.lexists(folder):
                    folder.mkdir(mode=0o700)
            need(path.parent.resolve(strict=True) == path.parent)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(sample_bytes(home, i))
                f.flush()
                os.fsync(f.fileno())
        info = path.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == uid
             and info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o600
             and info.st_size == len(sample_bytes(home, i)) and path.read_bytes() == sample_bytes(home, i))


def unit(user):
    dependency = "" if user else "Requires=" + SEED + "\nAfter=" + SEED + "\n"
    return ("""[Unit]
Description=Ming isolated WPS no-change check
ConditionVirtualization=vm
ConditionPathExists=%s
After=local-fs.target dbus.socket
Before=display-manager.service
%s[Service]
Type=oneshot
User=%s
UMask=0077
NoNewPrivileges=yes
ExecStart=/usr/bin/python3 -IB %s
StandardInput=null
StandardOutput=null
StandardError=null
TimeoutStartSec=100
""" % (ARM, dependency, "mingtester" if user else "root", SCRIPT)).encode()


def runner_command(module):
    command = module["service_command"](check_only=True)
    need(type(command) is tuple and command[:8] == (
        "/usr/bin/systemd-run", "--wait", "--quiet", "--pipe", "--collect", "--no-ask-password",
        "--service-type=exec", "--expand-environment=no")
        and command[-5:] == ("--", "/usr/bin/python3", "-IB", str(HELPER), "--check-only")
        and command[8:-5] == tuple("--property=" + param for param in module["PROPERTIES"])
        and {"ProtectHome=tmpfs", "PrivatePIDs=yes", "PrivateNetwork=yes", "PrivateMounts=yes",
             "NoNewPrivileges=yes", "RestrictNamespaces=yes"} <= set(module["PROPERTIES"]))
    return command


def proof_path(phase):
    need(phase in ("reopen", "remove"))
    return ROOT / ("check-" + phase)


def boot_token():
    return digest(Path("/proc/sys/kernel/random/boot_id").read_bytes()).encode()


def check_proof(phase):
    check_product()
    need(trusted(proof_path(phase), 128) == b"verified " + boot_token())
    if phase == "remove":
        need(trusted(CANCEL, 128) == trusted(proof_path("reopen"), 128)
             and trusted(CANCEL, 128) != trusted(proof_path("remove"), 128))


def main():
    need(sys.platform == "linux" and sys.flags.isolated and sys.dont_write_bytecode and len(sys.argv) == 1
         and Path(__file__).resolve(strict=True) == SCRIPT and not Path("/run/live").exists()
         and set(os.listdir("/sys/class/net")) == {"lo"})
    dmi = Path("/sys/class/dmi/id")
    need((dmi / "sys_vendor").read_text().strip() == "QEMU"
         and (dmi / "product_name").read_text().strip() == "MingQADomestic")
    phase = (dmi / "product_version").read_text().strip()
    need(phase in ("reopen", "remove"))
    identity(json.loads(trusted(Path("/etc/ming-os-build.json"))), json.loads(trusted(ROOT / "plan.json")))
    check_product()
    home_id = trusted(ARM, 64).decode()
    need(UUID.fullmatch(home_id))
    home_device = (Path("/dev/disk/by-uuid") / home_id).stat()
    need(stat.S_ISBLK(home_device.st_mode) and home_device.st_rdev == USER_HOME.stat().st_dev
         and USER_HOME.stat().st_dev != ROOT_HOME.stat().st_dev)
    if phase == "remove":
        need(trusted(CANCEL, 128) == trusted(proof_path("reopen"), 128))
    if os.getuid() != 0:
        user = pwd.getpwnam("mingtester")
        seed(USER_HOME, user.pw_uid, user.pw_gid, phase == "reopen")
        return
    seed(ROOT_HOME, 0, 0, phase == "reopen")
    # The trusted product decides the complete namespace contract. No other
    # worker argument, shell, service, or fallback removal is available here.
    command = runner_command(runpy.run_path(str(HELPER)))
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=False, timeout=85,
                            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"})
    token = result.stdout.strip()
    outcome = b"rejected"
    if result.returncode == 0 and token == b"wps-check-verified":
        outcome = b"verified"
    elif token in (b"wps-removal-unverified-namespace", b"wps-removal-unverified-identity",
                   b"wps-removal-unverified-database", b"wps-removal-unverified-simulation"):
        outcome = token.rsplit(b"-", 1)[1]
    fd = os.open(proof_path(phase), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(outcome + b" " + boot_token())
        f.flush()
        os.fchmod(f.fileno(), 0o644)
        os.fsync(f.fileno())
    need(outcome == b"verified")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(1) from None
