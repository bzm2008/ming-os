"""Fixed, offline KVM checks. Only --check-only can be run by this probe.

The two boot services have no API, credentials, variable command, or arbitrary
file input. The actual transaction is exclusively the installed GTK Store's.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import subprocess
import sys
import zipfile


MODE = "wps_protected_remove"
# Integration 12 remains a recorded failure. Only a new reviewed image
# and all four product files can be pinned here, never in a request.
PIN = dict(image='52710716424 84ad76c9fafe1da13b44617e6963f26f17b89466 d0d65b5b961a19419282bca0a771155283082fa421ca928f4311609d4bc13d44 1882224640',
           build='2700-release-84ad76c9fafe-20261230T082013Z',
           helper='fe5d3963df8d233bec6f69653c62acbd36d491dd4743003d315dad6b6787af9c',
           control='16d141ff43bf47e6a31c404a94b32ecad079cc699e8c1cf8298aec7c5da44650',
           store='35caf9746c60effa4b9d89e58b4ec857cc6939ad46b935a647848d21e5a4fb75',
           installer='bd89e2964898d483b97f4e7b950fafea5e221bb9c4ba975b9721ed9f3412f879')
PATCH_PIN = dict(image='52952548523 5669ed59e2f33d0004cc076e3dfb1892e824be9c 74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488',
                 build='2701-release-5669ed59e2f3-20261231T110035Z',
                 helper='eaa6c6dc92b05c8d73f44e921d535f309bb95b34c7f066d361e756559ef198c4',
                 control='f1651fd56082afc7777e00a1a0e265a6faad711e48892986b7ea1fbb0703aa6e',
                 store='049c3b66f38eb7b655a01608cc1cf8aca50ca05dcab3294b96d46c1f7c1f62f8',
                 installer='d002d8168cfd7b16aaedb778e0cd3cfb801914edecb76b4b9346a150b9e10fde')
ROOT = Path("/usr/local/lib/ming-qa-domestic")
SCRIPT = ROOT / "wps_protection.py"
ARM = ROOT / "wps-seed-ready"
DEPLOY = ROOT / "wps-deployment"
SAMPLE_BASELINE = ROOT / "wps-sample-baseline"
INSTALLED = ROOT / "wps-install-verified"
CANCEL = ROOT / "wps-cancel-verified"
HELPER = Path("/usr/local/lib/ming-os/ming_wps_maintenance.py")
CONTROL = Path("/usr/local/sbin/ming-store-control")
STORE = Path("/usr/local/bin/ming-store")
INSTALLER = Path("/usr/local/sbin/ming-package-installer")
PRODUCT = {"helper": HELPER, "control": CONTROL, "store": STORE, "installer": INSTALLER}
PRIVATE_DIR = Path("/opt/kingsoft/.auth")
READ_ONLY = "ReadOnlyPaths=" + str(PRIVATE_DIR)
EMPTY_HOME = Path("/home/ming-maintenance-empty")
HOME_MASK = "TemporaryFileSystem=" + str(EMPTY_HOME) + ":ro,nosuid,nodev,noexec,mode=0700"
MASKED = "TemporaryFileSystem=" + str(PRIVATE_DIR) + ":ro,nosuid,nodev,noexec,mode=0700"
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
DOCX_SAMPLE = "Documents/MingQA/ordinary-document.docx"
SAMPLES = (
    "Documents/MingQA/ordinary-document.txt",
    ".config/Kingsoft/default.ini", ".config/Kingsoft/office6/default.ini",
    ".local/share/Kingsoft/updates/ming-qa.txt", ".local/share/Kingsoft/Ksearch/ming-qa.txt",
    ".kingsoft/wps/jsaddons/ming-qa.txt", ".local/share/mime/packages/Override.xml",
    DOCX_SAMPLE,
)
# These are exclusively test-created trees. Never enumerate vendor state
# in /opt or walk an unexpected child of a user directory.
SAMPLE_ROOTS = ("Documents/MingQA", ".config/Kingsoft", ".local/share/Kingsoft", ".kingsoft")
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
    prefix = "2701-release-" if PIN == PATCH_PIN else "2700-release-"
    need(int(run) > 52677348764 and not sha.startswith(("3f820701a94f", "2c23deb343c7"))
         and digest != "999eb2237b73c409f17ef4736780548b36eb4e1cc178bb255417affc7019a274"
         and re.fullmatch(prefix + sha[:12] + r"-[0-9]{8}T[0-9]{6}Z", PIN["build"]))
    return run, sha, digest, int(size)


def request(row, publisher):
    global PIN
    if row.get("image") == PATCH_PIN["image"]:
        PIN = PATCH_PIN
    pin()
    need(set(row) == {MODE, "brands", "image", "attempt"} and row[MODE] is True
         and row["brands"] == ["wps"] and type(row["attempt"]) is int and 1 <= row["attempt"] <= 99
         and row["image"] == PIN["image"] and publisher["sha256"] == DEB
         and publisher["package"] == PACKAGE and publisher["version"] == VERSION
         and publisher["bytes"] == 574534378 and publisher["host"] == "wps-linux-personal.wpscdn.cn"
         and {k: v["sha256"] for k, v in publisher["maintainers"].items()} == SCRIPTS)


def identity(build, plan):
    global PIN
    if build.get("build_id") == PATCH_PIN["build"]:
        PIN = PATCH_PIN
    _, sha, _, _ = pin()
    version = "27.0.1" if PIN == PATCH_PIN else "27.0.0"
    need(build["source_commit"] == sha and build["build_id"] == PIN["build"]
         and build["architecture"] == "amd64" and build["profile"] == "release-candidate"
         and build["version"] == version and build["xiahai_included"] is False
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
    # Inert, deterministic and distinct for the test user and root. No tokens.
    tag = ("fixture-%s-%02d" % ("system" if home == ROOT_HOME else "user", index)).encode()
    if SAMPLES[index] == DOCX_SAMPLE:
        target = io.BytesIO()
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr(zipfile.ZipInfo("[Content_Types].xml"),
                             b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                             b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                             b'<Default Extension="xml" ContentType="application/xml"/>'
                             b'<Override PartName="/word/document.xml" '
                             b'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                             b'</Types>')
            archive.writestr(zipfile.ZipInfo("_rels/.rels"),
                             b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                             b'<Relationship Id="rId1" '
                             b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                             b'Target="word/document.xml"/></Relationships>')
            archive.writestr(zipfile.ZipInfo("word/document.xml"),
                             b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             b'<w:body><w:p><w:r><w:t>Ming OS QA synthetic document; ' + tag +
                             b'</w:t></w:r></w:p><w:sectPr/></w:body></w:document>')
        return target.getvalue()
    if SAMPLES[index].endswith(".xml"):
        return (b'<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">'
                b'<!--' + tag + b'--></mime-info>\n')
    return b"# Ming OS offline sample " + tag + b"\n"


def seed(home, uid, gid, create):
    # The root service is forbidden to write the user's home. Both run only
    # at boot, before the greeter. A collision refuses the entire sample set.
    need(os.getuid() == os.geteuid() == uid and home == (ROOT_HOME if uid == 0 else USER_HOME)
         and home.resolve(strict=True) == home and home.stat().st_uid == uid)
    need(os.getgid() == os.getegid() == gid)
    targets = [home / rel for rel in SAMPLES]
    if create:
        need(all(not os.path.lexists(home / name) for name in SAMPLE_ROOTS))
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


def private_directory(lstat):
    # The only permitted operation is lstat of the fixed directories.
    # In particular never resolve, list, open or hash PRIVATE_DIR.
    for path in (Path("/opt"), Path("/opt/kingsoft"), PRIVATE_DIR):
        uid, gid, mode, inode = lstat(path)
        need(stat.S_ISDIR(mode) and uid == gid == 0 and inode > 0)
        if path == PRIVATE_DIR:
            need(not mode & 0o007)
            return (inode, stat.S_IMODE(mode))
        need(not mode & 0o022)


def dir_fields(path):
    info = path.lstat()
    return info.st_uid, info.st_gid, info.st_mode, info.st_ino


def expected_children():
    children = {}
    for relative in SAMPLES:
        path = Path(relative)
        while path.parent != Path("."):
            ancestor = path.parent
            if any(Path(root) == ancestor or Path(root) in ancestor.parents for root in SAMPLE_ROOTS):
                children.setdefault(ancestor, set()).add(path.name)
            path = ancestor
    return children


def sample_manifest(home, uid, gid):
    # Read only the exact synthetic samples. An unexpected entry stops
    # verification without opening or enumerating it.
    need(home in (USER_HOME, ROOT_HOME) and home.resolve(strict=True) == home)
    fields = []
    for relative, allowed in sorted(expected_children().items()):
        folder = home / relative
        need(folder.resolve(strict=True) == folder)
        st = folder.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid == uid and st.st_gid == gid
             and stat.S_IMODE(st.st_mode) == 0o700 and set(os.listdir(folder)) == allowed)
        fields.append(st.st_ino)
    for i, relative in enumerate(SAMPLES):
        path = home / relative
        info = path.lstat()
        need(path.parent.resolve(strict=True) == path.parent and stat.S_ISREG(info.st_mode)
             and info.st_uid == uid and info.st_gid == gid and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == len(sample_bytes(home, i))
             and path.read_bytes() == sample_bytes(home, i))
        fields.append(info.st_ino)
    return fields


def sample_identity(user, root):
    # Private inode manifest for fixture nodes only, never authorization state.
    return digest(json.dumps([user, root], separators=(",", ":")).encode()).encode()


def write_once(path, value):
    need(path in (DEPLOY, SAMPLE_BASELINE, proof_path("reopen"), proof_path("remove")))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(value)
        f.flush()
        os.fchmod(f.fileno(), 0o644)
        os.fsync(f.fileno())


def unit(user):
    dependency = "" if user else "Requires=" + SEED + "\nAfter=" + SEED + "\n"
    return ("""[Unit]
Description=Ming isolated WPS no-change check
ConditionVirtualization=vm
ConditionPathExists=%s
After=local-fs.target dbus.socket
Before=ming-qa-domestic.service display-manager.service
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
        and module["PROPERTIES"][-2:] == (MASKED, HOME_MASK)
        and sum(p.startswith("TemporaryFileSystem=") for p in module["PROPERTIES"]) == 2
        and not any(p.startswith(("ReadOnlyPaths=", "ReadWritePaths=", "NoExecPaths=",
                                  "ExecPaths=", "BindPaths=", "BindReadOnlyPaths="))
                    or str(PRIVATE_DIR) in p or str(EMPTY_HOME) in p for p in module["PROPERTIES"][:-2])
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
    need(phase in ("old", "reopen", "remove"))
    identity(json.loads(trusted(Path("/etc/ming-os-build.json"))), json.loads(trusted(ROOT / "plan.json")))
    check_product()
    home_id = trusted(ARM, 64).decode()
    need(UUID.fullmatch(home_id))
    home_device = (Path("/dev/disk/by-uuid") / home_id).stat()
    need(stat.S_ISBLK(home_device.st_mode) and home_device.st_rdev == USER_HOME.stat().st_dev
         and USER_HOME.stat().st_dev != ROOT_HOME.stat().st_dev)
    if phase == "remove":
        need(trusted(CANCEL, 128) == trusted(proof_path("reopen"), 128))
    user = pwd.getpwnam("mingtester")
    need(user.pw_uid >= 1000 and Path(user.pw_dir) == USER_HOME)
    if os.getuid() != 0:
        seed(USER_HOME, user.pw_uid, user.pw_gid, phase == "old")
        return
    seed(ROOT_HOME, 0, 0, phase == "old")
    samples = sample_identity(sample_manifest(USER_HOME, user.pw_uid, user.pw_gid),
                              sample_manifest(ROOT_HOME, 0, 0))
    if phase == "old":
        # This marker is required by the existing guest/relay identity check.
        # Publish it last, only after both independently seeded homes verify.
        need(not any(os.path.lexists(p) for p in (CANCEL, INSTALLED, DEPLOY, SAMPLE_BASELINE)))
        write_once(SAMPLE_BASELINE, samples)
        write_once(DEPLOY, PIN["build"].encode())
        return
    need(trusted(SAMPLE_BASELINE, 128) == samples)
    metadata = private_directory(dir_fields)
    need(trusted(INSTALLED, 128) == json.dumps(metadata).encode())
    # The trusted product decides the complete namespace contract. No other
    # worker argument, shell, service, or fallback removal is available here.
    need(not os.path.lexists(EMPTY_HOME))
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
    need(private_directory(dir_fields) == metadata and not os.path.lexists(EMPTY_HOME))
    write_once(proof_path(phase), outcome + b" " + boot_token())
    need(outcome == b"verified")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(1) from None
