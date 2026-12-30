"""Read only the kernel view of a synthetic mount on one specific disposable image.

There is no office suite, license data, user data or network in this case.
Nothing invokes a package manager or a production maintenance operation.
"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys

ROOT = Path("/usr/local/lib/ming-qa-apt27")
FILE = ROOT / "mount_view.py"
OUT = ROOT / "mount-result.json"
DEMO = ROOT / "synthetic-volume"
FLAG = DEMO / "placeholder"
SERVICE = Path("/usr/local/lib/ming-os/ming_wps_maintenance.py")
EXPECTED = "6907a0af6bcf4d72f9a54ed5f855b587e8f864c239e8e0077f12e986ddee38b6"
SRC = "6c83cdac6d01db98446635918f92511bf0a2d1da"
IMAGE = "f54aba395e74fe5447af1d9d0180b18cdf867aa698901e09d5c29700fc39ed84"
ID = "2700-release-6c83cdac6d01-20261230T063030Z"
KEYS = {"one", "top", "tmpfs", "ro", "noexec", "nosuid", "nodev", "marker_hidden",
        "private", "owner", "statvfs_ro", "accepted", "worker_pid", "ok"}


def require(value):
    if not value:
        raise ValueError("invalid disposable mount test")


def schema(records):
    require(type(records) is dict and set(records) == {"current", "tmpfs", "explicit", "small"})
    for row in records.values():
        require(type(row) is dict and set(row) == KEYS | {"mode"}
                and all(type(row[key]) is bool for key in KEYS)
                and type(row["mode"]) is int and 0 <= row["mode"] <= 0o7777)
    return records


def properties(module):
    path = str(DEMO)
    tmpfs = "TemporaryFileSystem=" + path + ":ro,nosuid,nodev,noexec,mode=0700"
    readonly = "ReadOnlyPaths=" + path
    extra = "NoExecPaths=" + path
    base = module["COMMON"]
    options = tuple(s.replace(str(module["STATE"]), path) for s in module["PROPERTIES"])
    require(options == base + (tmpfs, readonly))
    return {"current": options, "tmpfs": base + (tmpfs,), "explicit": options + (extra,),
            "small": base + (tmpfs + ",size=64K", extra)}


def observation(text, helper):
    info = DEMO.lstat()
    rows = [line for line in text.splitlines() if line.split()[4] == str(DEMO)]
    line = rows[0] if rows else ""
    flags = set(line.split()[5].split(",")) if line else set()
    try:
        helper(DEMO, text, masked=True)
        accepted = True
    except Exception:
        accepted = False
    return dict(one=len(rows)==1, top=bool(line and line.split()[3] == "/"), ok=True,
                tmpfs=" - tmpfs " in line, marker_hidden=not os.path.lexists(FLAG),
                ro="ro" in flags, nodev="nodev" in flags, noexec="noexec" in flags,
                nosuid="nosuid" in flags, statvfs_ro=bool(os.statvfs(DEMO).f_flag & os.ST_RDONLY),
                mode=stat.S_IMODE(info.st_mode), private=stat.S_IMODE(info.st_mode) == 0o700,
                owner=info.st_uid == info.st_gid == 0, accepted=accepted, worker_pid=os.getpid() == 1)


def identity():
    dmi = Path("/sys/class/dmi/id")
    require(__debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform == "linux"
            and os.getuid() == os.geteuid() == 0 and __file__ == str(FILE)
            and not Path("/run/live").exists() and set(os.listdir("/sys/class/net")) == {"lo"}
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == "MingQAApt27"
            and (dmi / "product_version").read_text().strip() == "reject"
            and Path("/etc/ming-ota-slot").read_text().strip() == "A")
    for path in (FILE, SERVICE, ROOT, DEMO):
        require(path.resolve(strict=True) == path and path.stat().st_uid == 0
                and not path.stat().st_mode & 0o022)
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    require(build["build_id"] == ID and build["source_commit"] == SRC
            and build["profile"] == "release-candidate"
            and hashlib.sha256(SERVICE.read_bytes()).hexdigest() == EXPECTED)


def observe():
    identity()
    module = runpy.run_path(str(SERVICE))
    if sys.argv[1:] == ["--read-view"]:
        require(os.getpid() == 1)
        print(json.dumps(observation(Path("/proc/self/mountinfo").read_text(),
                                     module["require_read_only_view"])))
        return
    require(not sys.argv[1:] and os.getpid() > 1 and not os.path.lexists(OUT)
            and FLAG.read_bytes() == b"inert\n")
    records = {}
    for key, props in properties(module).items():
        cmd = ("/usr/bin/systemd-run","--wait","--quiet","--pipe","--collect","--no-ask-password",
               "--service-type=exec","--expand-environment=no", *("--property="+p for p in props),
               "--","/usr/bin/python3","-IB",str(FILE),"--read-view")
        proc = subprocess.run(cmd, env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C.UTF-8"},
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12)
        records[key] = (json.loads(proc.stdout) if proc.returncode == 0 and 0 < len(proc.stdout) <= 1024
                        else dict(dict.fromkeys(KEYS,False),mode=0))
        require(FLAG.read_bytes() == b"inert\n")
    with OUT.open("x") as stream:
        json.dump(schema(records),stream,sort_keys=True)


if __name__=="__main__":
    observe()
