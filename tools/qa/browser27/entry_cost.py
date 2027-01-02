"""Measure launcher-only costs on the installed Debian interpreter, using synthetic directories.

All binaries, displays, D-Bus and the volume selector are intercepted in
entry_fixture.py. This does not measure Firefox window paint or real disk I/O.
"""
from pathlib import Path
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
BASELINE = "abf1eb78427f5461e2e12cf234909e1d758bdfd6"
CASES = ["absent", "disabled", "malformed", "enabled"]
EXTRA = ["symlink", "writable", "untrusted", "hardlink", "bad_uuid"]
FILES = ["apps/ming-browser/storage-launch.py", "assets/ming-storage27.py", "assets/ming_storage_routes.py"]
A = Path.cwd() / ".ming-entry-prior"
B = Path.cwd()
EXPECTED = {'A': {'apps/ming-browser/storage-launch.py': '23f7c8be306a84779182d0d5f55f4c3dd8cd828b43e477757ec17ca037489b6c',
       'assets/ming-storage27.py': '8fb28e95f576cbc2a057ba470bc42f3d859724153dad066e7ec20ac696130781',
       'assets/ming_storage_routes.py': '47d4a83d3d9722cd3888b3af0d6f13479eba4e648903279b3545632d3df654b8'},
 'B': {'apps/ming-browser/storage-launch.py': '72e2b55679b7a1e1ca2802b3bfca2e87012a3c388f5ba5e087c1327f3bac623f',
       'assets/ming-storage27.py': '4c3d0d9818b1e1105f27746625c3c0292ca7e7aca227c34b962030c7951238c7',
       'assets/ming_storage_routes.py': '2e9ff9a3e81edb10105dfc426dcba9b91f97ac4692b42c5afa0f1aefc76f816b'}}

assert (sys.flags.isolated and sys.platform == "linux" and Path("/.dockerenv").is_file()
        and os.getuid() == os.geteuid() != 0 and os.environ["HOME"] == "/home/ming-ci"
        and os.environ["TMPDIR"] == "/home/ming-ci/tmp")
N = 40
assert N >= 2 and N % 2 == 0 and not sys.flags.optimize
output = Path(os.environ["TMPDIR"]) / "browser-entry.json"
assert not output.exists()


def fixture(home, case):
    home.mkdir(mode=0o700)
    if case == "absent":
        return
    config = home / ".config/ming-os"
    config.mkdir(parents=True, mode=0o700)
    policy = config / "storage-policy-v1.json"
    data = dict(version=1, enabled=case == "enabled", approved={}, bindings={}, preferred="", transfer=None)
    if data["enabled"] or case == "disabled":
        volume = home / "volume"
        volume.mkdir(mode=0o700)
        (volume / "Ming Downloads").mkdir(mode=0o700)
        marker = volume / ".ming-storage-id"
        marker.write_text("a"*64)
        marker.chmod(0o600)
        key = "626b7786-5e87-4c2f-847d-768650b14f22"
        data.update(approved={key: volume.stat().st_ino}, bindings={key: "a"*64}, preferred=key)
    if case == "bad_uuid":
        data.update(approved={"bad": 1})
    policy.write_text("{" if case == "malformed" else json.dumps(data))
    policy.chmod(0o600)
    if case == "symlink":
        config.rename(config.with_name("actual"))
        config.symlink_to("actual")
    elif case == "writable":
        config.chmod(0o777)
    elif case == "untrusted":
        policy.chmod(0o644)
    elif case == "hardlink":
        os.link(policy, home / "alias")

def sample(folder, home, case, mode, warm):
    command = [sys.executable, "-I"]
    if mode == "source" or not warm:
        command.append("-B")
    command += [str(HERE / "entry_fixture.py"), str(folder / "storage-launch.py"), str(folder), case]
    env = {"HOME": str(home), "TMPDIR": str(home), "MING_ESR_DOWNLOAD_PORTAL": "1000/f123"}
    row = subprocess.check_output([*command, str(time.perf_counter_ns())], env=env, cwd=home, universal_newlines=True, timeout=5)
    full, inner, modules = row.strip().split()
    return dict(total_ms=int(full)/1e6, entry_ms=int(inner)/1e6, modules=modules)

def stats(values):
    return [round(statistics.median(values),3), round(sorted(values)[math.ceil(len(values)*.95)-1],3)]

report = dict(baseline=BASELINE, python=sys.version, kernel=list(os.uname())[::2],
              network_calls=False, browser_launched=False, real_volumes=False, synthetic_home=True,
              n=N, sha256={}, rows=[], summary={}, negative_controls={})
with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
    root = Path(tmp).resolve()
    for case in CASES + EXTRA:
        fixture(root / case, case)
    for mode in ("source", "pyc"):
        dirs = [root/(mode + "-" + side) for side in ("A", "B")]
        for side, folder in enumerate(dirs):
            folder.mkdir()
            for file in FILES:
                actual = (A, B)[side] / file
                assert actual.is_file() and not actual.is_symlink()
                content = actual.read_bytes()
                assert hashlib.sha256(content).hexdigest() == EXPECTED["AB"[side]][file]
                (folder / Path(file).name).write_bytes(content)
                report["sha256"].setdefault("AB"[side], {})[file] = hashlib.sha256(content).hexdigest()
            for case in CASES + EXTRA:
                sample(folder, root/case, case, mode, True)
            assert bool(list(folder.glob("__pycache__/ming*.pyc"))) == (mode == "pyc")
            report["negative_controls"][folder.name] = EXTRA
        for i in range(N):
            for k in range(len(CASES)):
                case = CASES[(k+i) % len(CASES)]
                order = "AB" if (i+CASES.index(case))%2 == 0 else "BA"
                row = dict(round=i, mode=mode, case=case, order=order)
                for side in order:
                    row[side] = sample(dirs["AB".index(side)], root/case, case, mode, False)
                report["rows"].append(row)
        for case in CASES:
            rows = [r for r in report["rows"] if r["case"] == case and r["mode"] == mode]
            assert sum(r["order"] == "AB" for r in rows)*2 == len(rows) == N
            group = report["summary"][mode+"-"+case] = {}
            for metric in ("total_ms", "entry_ms"):
                a,b = [[r[side][metric] for r in rows] for side in "AB"]
                group[metric] = dict(A=stats(a), B=stats(b), paired_saved=stats([x-y for x,y in zip(a,b)]),
                                     count_faster=sum(x>y for x,y in zip(a,b)))
            group["modules"] = {side:sorted({r[side]["modules"] for r in rows}) for side in "AB"}
            print(mode, case, group["total_ms"], group["modules"], flush=True)
with output.open("x") as out:
    json.dump(report, out, indent=2)
