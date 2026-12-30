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
EXPECTED = "c5c9bfd2e11998351da54cd5439b1702ab24bd139b20c2f7ac2294ff706d0c72"
SRC = "5621d4db7bcd28d08541cdaf51802ac963af27ee"
IMAGE = "e55e952d6e59c9748ab63e5ecaced4a925662fff589883e84496e5b19567c147"
ID = "2700-release-5621d4db7bcd-20261230T071019Z"
EMPTY = Path("/home/ming-maintenance-empty")
OPTIONS = ":ro,nosuid,nodev,noexec,mode=0700"
KEYS = {"one", "top", "tmpfs", "ro", "noexec", "nosuid", "nodev", "marker_hidden",
        "private", "owner", "statvfs_ro", "accepted", "worker_pid", "ok",
        "home_empty", "only_synthetic_home", "home_restricted", "owner_loop_completed",
        "owner_loop_exit_one", "no_home_created"}


def require(value):
    if not value:
        raise ValueError("invalid disposable mount test")


def schema(records):
    require(type(records) is dict and set(records) == {"current", "separate", "combined"})
    for row in records.values():
        require(type(row) is dict and set(row) == KEYS | {"mode"}
                and all(type(row[key]) is bool for key in KEYS)
                and type(row["mode"]) is int and 0 <= row["mode"] <= 0o7777)
    return records


def properties(module):
    base = module["COMMON"]
    require("ProtectHome=tmpfs" in base and "PrivatePIDs=yes" in base)
    opts = tuple(s.replace(str(module["STATE"]), str(DEMO)) for s in module["PROPERTIES"])
    tmpfs = "TemporaryFileSystem=" + str(DEMO) + OPTIONS
    require(opts == base + (tmpfs,))
    return {"current": opts, "separate": opts + ("TemporaryFileSystem=" + str(EMPTY) + OPTIONS,),
            "combined": base + (tmpfs + " " + str(EMPTY) + OPTIONS,)}


def owner_loop(module, text):
    # No shell until we have verified a synthetic read-only /home and its
    # entire visible set. This test writes nothing, even in the synthetic tree.
    module["check_namespace"](text, Path("/proc/self/status").read_text())
    require(not os.listdir("/root") and not os.listdir("/run/user"))
    children = os.listdir("/home")
    require(children in ([], [EMPTY.name]))
    restricted = False
    if children:
        module["require_read_only_view"](EMPTY, text, masked=True)
        meta = EMPTY.lstat()
        require(stat.S_ISDIR(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o700
                and meta.st_uid == meta.st_gid == 0 and not os.listdir(EMPTY)
                and os.statvfs(EMPTY).f_flag & os.ST_RDONLY)
        restricted = True
    # Small independent reproduction of a failing owner probe, no supplier
    # code, no user-controlled interpreter options, no logging of any name.
    script = ('set -e\nfor candidate in /home/*; do\n'
              '  owner="$(/usr/bin/stat -c %U -- "$candidate" 2>/dev/null)"\n'
              '  test -d "$candidate" && test "$owner" = root\ndone')
    proc = subprocess.run(("/bin/bash", "--noprofile", "--norc", "-c", script),
                          env={"LC_ALL":"C.UTF-8", "PATH":"/usr/bin:/bin"},
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=4)
    return dict(home_empty=not children, only_synthetic_home=bool(children),
                home_restricted=restricted, owner_loop_completed=proc.returncode == 0,
                owner_loop_exit_one=proc.returncode == 1)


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
        text = Path("/proc/self/mountinfo").read_text()
        row = observation(text, module["require_read_only_view"])
        row.update(owner_loop(module, text))
        print(json.dumps(row))
        return
    require(not sys.argv[1:] and os.getpid() > 1 and not os.path.lexists(OUT)
            and FLAG.read_bytes() == b"inert\n")
    require(not os.path.lexists(EMPTY) and Path("/home").resolve(strict=True) == Path("/home"))
    before = Path("/home").lstat()
    records = {}
    for key, props in properties(module).items():
        cmd = ("/usr/bin/systemd-run","--wait","--quiet","--pipe","--collect","--no-ask-password",
               "--service-type=exec","--expand-environment=no", *("--property="+p for p in props),
               "--","/usr/bin/python3","-IB",str(FILE),"--read-view")
        proc = subprocess.run(cmd, env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C.UTF-8"},
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12)
        records[key] = (json.loads(proc.stdout) if proc.returncode == 0 and 0 < len(proc.stdout) <= 1024
                        else dict(dict.fromkeys(KEYS,False),mode=0))
        after = Path("/home").lstat()
        require(not os.path.lexists(EMPTY) and os.path.samestat(before, after) and
                before.st_ctime_ns == after.st_ctime_ns and FLAG.read_bytes() == b"inert\n")
        records[key]["no_home_created"] = True
    with OUT.open("x") as stream:
        json.dump(schema(records),stream,sort_keys=True)


if __name__=="__main__":
    observe()
