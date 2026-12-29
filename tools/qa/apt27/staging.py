"""Cross-UID staging checks in the offline synthetic Debian container only."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import runpy
import shutil
import subprocess
import sys

sys.path.insert(0, "/code/assets")
import ming_install_review as policy

UID = 1001
HOME = Path("/home/apt-test")
RUNTIME = Path("/run/user/1001")
SOURCE = HOME / "图形安装验证.deb"


def require(ok):
    if not ok:
        raise RuntimeError("invalid staging proof")


def guard():
    require(Path("/.dockerenv").is_file() and sys.flags.isolated and Path.cwd()==Path("/code")
            and Path("/.ming-apt27-throwaway").read_bytes()==b"empty-container\n"
            and set(os.listdir("/sys/class/net"))=={"lo"} and pwd.getpwuid(UID).pw_dir==str(HOME)
            and pwd.getpwuid(UID).pw_name=="apt-test" and HOME.resolve()==HOME and HOME.stat().st_uid==UID)


def child(kind):
    guard()
    require(os.getuid()==os.geteuid()==UID and Path.home()==HOME and kind in ("runtime","cache","legacy"))
    # Reproduce the VM private-group default in this throwaway child only.
    os.umask(0o002)
    base=RUNTIME if kind=="runtime" else HOME/".cache"
    os.environ["XDG_RUNTIME_DIR"] = str(RUNTIME if kind=="runtime" else HOME/"absent")
    if kind=="legacy":
        legacy=base/"ming-os/store"
        require(legacy.stat().st_mode & 0o777 == 0o700)
        legacy.chmod(0o775)
    store=runpy.run_path("/code/assets/ming-store.py",run_name="probe")
    controller=store["StoreController"](catalog=object())
    detail=controller.local_deb_detail(SOURCE)
    plan,problem=controller.dependency_preview(detail)
    require(plan["ok"] and not problem and not plan["needs_network"])
    approved=policy.approval(plan)
    path=controller.stage_local_deb(SOURCE,approval=approved)
    expected=base/policy.PRIVATE_STAGE if kind=="legacy" else base.joinpath(*policy.STAGES)
    require(expected==path.parent and expected.lstat().st_mode & 0o777==0o700)
    if kind=="legacy":
        require(legacy.stat().st_mode & 0o777 == 0o775)
    else:
        require(all(base.joinpath(*policy.STAGES[:n]).lstat().st_mode & 0o777==0o700 for n in (1,2,3)))
    fd, info, token = policy.private_source(path,UID,HOME)
    os.close(fd)
    require(token==approved and info.st_mode & 0o777==0o600 and info.st_uid==UID)
    print(json.dumps([str(path), approved]))


def verify(source, baseline):
    guard()
    require(os.getuid()==os.geteuid()==0 and not os.path.lexists(RUNTIME)
            and not os.path.lexists(SOURCE) and not (HOME/".cache/ming-os").exists())
    RUNTIME.mkdir(mode=0o700,parents=True)
    os.chown(RUNTIME,UID,pwd.getpwuid(UID).pw_gid)
    shutil.copyfile(source,SOURCE)
    SOURCE.chmod(0o400)
    os.chown(SOURCE,UID,pwd.getpwuid(UID).pw_gid)
    for kind in ("runtime","cache","legacy"):
        raw=subprocess.check_output(["/usr/sbin/runuser","-u","apt-test","--",
                "/usr/bin/python3","-IB",str(Path(__file__).resolve()),kind],timeout=75,
                cwd="/code",stdin=subprocess.DEVNULL)
        name, expected=json.loads(raw)
        target=Path(name)
        require(expected==policy.approval(baseline) and target.parent in policy.stage_directories(UID,HOME)
                and policy.STAGED.fullmatch(target.name) and target.resolve()==target)
        with policy.authorized_copy(target, str(UID)) as (private,token):
            require(token==expected and Path(private).stat().st_uid==0
                    and hashlib.sha256(Path(private).read_bytes()).hexdigest()==baseline["primary"]["sha256"])
            require(policy.review(private,baseline["primary"]["name"],baseline["primary"]["version"],
                                  local=True,expected=token)==baseline)
        require(not Path(private).exists())
        target.unlink()
        print("Authenticated synthetic owner file",kind,"matched",file=sys.stderr,flush=True)
    return True


if __name__=="__main__":
    require(len(sys.argv)==2)
    child(sys.argv[1])
