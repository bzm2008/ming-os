"""Unprivileged, isolated GUI comparison. Never enters or reads a password."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

assert os.getuid() != 0
assert Path("/sys/fs/cgroup/memory.max").read_text().strip() == "4294967296"
assert {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}
assert "VERSION_CODENAME=trixie" in Path("/etc/os-release").read_text().splitlines()
assert os.environ["DISPLAY"].startswith(":") and Path(os.environ["XAUTHORITY"]).is_file()
assert all(not os.environ.get(k) for k in ("PKEXEC_UID", "SUDO_UID", "WAYLAND_DISPLAY"))
name = "Ming OS 管理员初始化（1/2）"
prompt = "请输入新的管理员密码（第 1 次）"
args = ["/usr/bin/zenity", "--entry", "--hide-text", "--title="+name, "--text="+prompt, "--width=440"]
base = {k: os.environ[k] for k in ("DISPLAY", "XAUTHORITY", "HOME", "PATH", "LANG")}
normalize = lambda text: re.sub(r"[^\w]", "", text, flags=re.UNICODE).casefold()

def inspect(mode, environment):
    p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, env=environment)
    try:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and p.poll() is None:
            ids = subprocess.run(["xdotool","search","--onlyvisible","--pid",str(p.pid)],
                                 text=True,capture_output=True,check=False).stdout.split()
            for wid in ids:
                label = subprocess.run(["xdotool","getwindowname",wid],
                                       text=True,capture_output=True,check=False).stdout.strip()
                if label != name:
                    continue
                with tempfile.TemporaryDirectory() as work:
                    shot = Path(work)/"dialog.png"
                    subprocess.run(["import","-window",wid,"-resize","250%",str(shot)],
                                   check=True,timeout=8)
                    actual = subprocess.check_output(
                        ["tesseract",str(shot),"stdout","-l","chi_sim+eng","--psm","6"],
                        env={**base,"OMP_THREAD_LIMIT":"1"}, text=True,
                        stderr=subprocess.DEVNULL, timeout=8)
                if normalize("请输入新的管理员密码") in normalize(actual):
                    return {"mode":mode,"visible_prompt":True,"typed_anything":False,"scope":"unprivileged X11 comparison"}
            time.sleep(.3)
        return {"mode":mode,"visible_prompt":False,"typed_anything":False,
                "dialog_exited_before_observation":p.poll() is not None,
                "scope":"unprivileged X11 comparison"}
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)

baseline = inspect("minimal_environment", base)
cairo = inspect("explicit_cairo", {**base,"GSK_RENDERER":"cairo"})
print("MING_QA_ZENITY_COMPONENT "+json.dumps([baseline,cairo]), flush=True)
assert cairo["visible_prompt"], "the proposed renderer did not display the isolated prompt"
