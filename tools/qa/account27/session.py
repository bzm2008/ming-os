"""A disposable Debian job only. Never supply real user input to this test."""
import json
import os
from pathlib import Path
import pwd
import secrets
import string
import subprocess
import sys
import time

USER = "shadetest27"
STATE = "/usr/libexec/ming-login-state"
OUT = Path("/home/"+USER)/"evidence"


def require(ok, issue):
    if not ok:
        raise RuntimeError(issue)


def run(command, data=None, timeout=12):
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            input=data, timeout=timeout, check=False)
    require(result.returncode == 0, "fixture command failed: "+Path(command[0]).name)
    return result.stdout


def check_lock(case):
    require(pwd.getpwuid(os.getuid()).pw_name == USER and os.geteuid() != 0, "fixture user required")
    require(os.environ.get("DISPLAY","").startswith(":"), "isolated X server required")
    secret = sys.stdin.buffer.read(512)
    actual = run([STATE]).decode().strip()
    require(actual == case, "state mismatch "+case+" vs "+actual)
    locker = subprocess.Popen(["/usr/bin/ming-lock"],stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    def key(code):
        run(["xdotool","key","--clearmodifiers",code])

    try:
        time.sleep(1.5)
        require(locker.poll() is None, "locker did not stay up")
        run(["import","-window","root",str(OUT/(case+".png"))])
        if case == "empty":
            key("Return")
            time.sleep(.3)
            require(locker.poll() is None, "accidental dismissal")
            key("space")
            require(locker.wait(timeout=6) == 0, "shade dismissal failed")
            require(b"privacy shade dismissed" in locker.stderr.read(), "wrong surface")
        else:
            key("space")
            time.sleep(.4)
            require(locker.poll() is None, "unexpected empty account")
            key("Escape")
            trial = secret if case!="password" else secret[:-1]+(b"x" if secret[-1:] != b"x" else b"y")
            run(["xdotool","type","--delay","8","--file","-"],trial)
            key("Return")
            time.sleep(3.4)
            require(locker.poll() is None, "invalid credential accepted")
            if case=="password":
                run(["xdotool","type","--delay","8","--file","-"],secret)
                key("Return")
                require(locker.wait(timeout=6) == 0, "password lock failed")
                require(b"unlocked, exiting" in locker.stderr.read(), "not authenticated")
    finally:
        if locker.poll() is None:
            locker.terminate()
            locker.wait(timeout=5)
    print("ok")


def lab():
    require(os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("GITHUB_REF")=="refs/heads/codex/ming-os-27-rc2"
            and not Path("/home/"+USER).exists() and Path("/.dockerenv").is_file()
            and not Path("/run/systemd/system").exists(), "ephemeral Debian container required")
    # useradd must create a brand-new unprivileged local account. An existing
    # identity always aborts before any password or ageing operation.
    run(["useradd","-m","-s","/bin/bash",USER])
    uid = pwd.getpwnam(USER).pw_uid
    require(1000 <= uid < 60000 and run(["id","-nG",USER]).split()==[USER.encode()], "not private user")
    run(["install","-d","-o",USER,"-g",USER,"-m700",str(OUT)])
    token = "".join(secrets.choice(string.ascii_lowercase) for _ in range(79)).encode()
    report = {"scope":"disposable Debian PAM, Xvfb, no host credentials", "cases":[], "ok":False}
    evidence = Path("/home/mingci/evidence/login27")
    evidence.mkdir(mode=0o700, exist_ok=False)

    def verify(state):
        try:
            cmd = ["runuser","-u",USER,"--","env","HOME=/home/"+USER,"LANG=C.UTF-8",
                   "xvfb-run","-a","-s","-screen 0 1024x768x24",sys.executable,"-IB",
                   str(Path(__file__).resolve()),state]
            proc = subprocess.run(cmd,input=token,stdout=subprocess.PIPE,timeout=42)
            require(proc.returncode==0 and proc.stdout.strip()==b"ok","rejected "+state)
            report["cases"].append(state)
        finally:
            shot=OUT/(state+".png")
            if shot.is_file() and not shot.is_symlink() and shot.stat().st_size<8000000:
                (evidence/shot.name).write_bytes(shot.read_bytes())
            (evidence/"result.json").write_text(json.dumps(report))

    run(["passwd","-d",USER])
    verify("empty")
    # Invoke the real post-authorization operation. No polkit decision is
    # simulated here or reported as tested. The caller has a disposable UID.
    sys.path.insert(0,str(Path("assets").resolve()))
    import runpy
    service=runpy.run_path("assets/ming-account-control.py")
    result=service["set_password"](USER,token.decode())
    require(result["ok"] and result["password_set"],"password setup and readback failed")
    verify("password")
    run(["usermod","-L",USER])
    verify("locked")
    report.update(ok=True, synthetic_length=len(token), normal_login_tested=False, polkit_tested=False)
    (evidence/"result.json").write_text(json.dumps(report,indent=2))
    print(json.dumps(report))


if __name__=="__main__":
    if len(sys.argv)==2 and sys.argv[1] in ("empty","locked","password"):
        check_lock(sys.argv[1])
    elif len(sys.argv)==1:
        lab()
    else:
        raise SystemExit(2)
