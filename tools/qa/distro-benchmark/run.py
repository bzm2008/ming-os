#!/usr/bin/env python3
"""CI-only stock Live comparison, sequential on one hosted KVM runner."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageOps
from ui_guard import (blocking_setup, safe_try_button, terminal_title, terminal_surface,
                      marker_command, marker_observed, desktop_hint, populated_scene, same_desktop,
                      ubuntu_initial_close, ubuntu_shell_visible, ubuntu_quit_confirmation)


HERE = Path(__file__).resolve().parent
REPO = "bzm2008/ming-os"
FIRMWARE = Path("/usr/share/OVMF")
CFG = json.loads((HERE / "request.json").read_text())
BRANCH = "refs/heads/dot/ming27-distro-benchmark"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def command(args, **kw):
    return subprocess.run(args, check=True, **kw)


def curl(url, target, timeout=600, retries=2):
    require(url.startswith("https://"), "official HTTPS source required")
    # No credentials are available to downloads of foreign ISO media.
    env = {k:v for k,v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    command(["curl", "--silent", "--fail", "--location", "--proto", "=https",
             "--proto-redir", "=https", "--connect-timeout", "20", "--max-time", str(timeout),
             "--retry", str(retries), "--retry-max-time", str(timeout+40), "--output", str(target), url],
            env=env, timeout=timeout+60, stderr=subprocess.DEVNULL)


def checksum(record, path):
    require(path.is_file() and path.stat().st_size == record["size"], "ISO size does not match pin")
    with path.open("rb") as f:
        actual = hashlib.file_digest(f, "sha256").hexdigest()
    require(actual == record["sha256"], "ISO SHA256 does not match pin")
    return {"file": record["file"], "sha256": actual, "size": path.stat().st_size}


def signed_checksums(record, work):
    base, name, fingerprint = record["base"], record["checksums"], record["fingerprint"]
    sums = work / "official-checksums"
    curl(base + name, sums, 60)
    require(sums.stat().st_size <= 1024*1024, "unexpected checksum list size")
    lines = []
    for line in sums.read_text(encoding="utf-8").splitlines():
        m = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?([^/\\]+)", line.strip())
        if m and m.group(2) == record["file"]:
            lines.append(m.group(1).lower())
    require(lines == [record["sha256"]], "official checksum changed or ambiguous")
    if not fingerprint:
        return "official HTTPS SHA256 list (no separate publisher signature available)"
    signature = work / "official-signature"
    key = work / "publisher-key"
    home = work / "gpg"
    home.mkdir(mode=0o700)
    curl(base + name + ".gpg", signature, 60)
    curl("https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x" + fingerprint, key, 60)
    require(signature.stat().st_size <= 1024*1024 and key.stat().st_size <= 1024*1024, "unexpected signature/key size")
    cmd = ["gpg", "--batch", "--no-tty", "--homedir", str(home)]
    command(cmd + ["--import", str(key)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    keys = command(cmd + ["--with-colons", "--list-keys"], capture_output=True, text=True, timeout=30).stdout
    primary = []
    pending = False
    for row in keys.splitlines():
        cols = row.split(":")
        if cols[0] == "pub":
            pending = True
        elif pending and cols[0] == "fpr":
            primary.append(cols[9])
            pending = False
    require(primary == [fingerprint], "publisher primary key fingerprint mismatch")
    verified = subprocess.run(cmd + ["--status-fd", "1", "--verify", str(signature), str(sums)],
                              capture_output=True, text=True, timeout=30, check=False)
    valid = [row.split() for row in verified.stdout.splitlines() if row.startswith("[GNUPG:] VALIDSIG ")]
    require(verified.returncode in (0, 2) and "[GNUPG:] BADSIG " not in verified.stdout
            and any(row[2] == fingerprint or row[-1] == fingerprint for row in valid),
            "pinned publisher signature unavailable")
    return f"publisher-signed SHA256 list; primary fingerprint {fingerprint}"


def media(record, work):
    iso = work / record["file"]
    if "run" in record:
        meta = command(["gh", "api", f"repos/{REPO}/actions/runs/{record['run']}"], capture_output=True, text=True, timeout=60)
        run = json.loads(meta.stdout)
        require(run["head_sha"] == record["commit"] and run["head_branch"] == "codex/ming-os-27-release"
                and run["path"] == ".github/workflows/ming-27-iso.yml", "candidate run identity mismatch")
        jobs = json.loads(command(["gh", "api", f"repos/{REPO}/actions/runs/{record['run']}/jobs"],
                                   capture_output=True, text=True, timeout=60).stdout)
        require(any(j["name"] == "image" and j["conclusion"] == "success" for j in jobs["jobs"]), "candidate image build incomplete")
        command(["gh", "run", "download", str(record["run"]), "-R", REPO, "-n", record["artifact"],
                 "--dir", str(work)], timeout=450)
        build = json.loads((work / "build.json").read_text())
        require(build["source_commit"] == record["commit"] and build["iso_sha256"] == record["sha256"]
                and build["iso_size"] == record["size"] and build["release_eligible"] is True
                and build["profile"] == "release-candidate", "candidate build receipt mismatch")
        auth = "exact candidate CI build/run/pinned SHA256; isolated release candidate, not public release"
    else:
        auth = signed_checksums(record, work)
        download_seconds=record.get("download_timeout_seconds",600)
        require(download_seconds in (600,1200),"unapproved media download limit")
        curl(record.get("image_url",record["base"] + record["file"]), iso,download_seconds,
             retries=0 if download_seconds==1200 else 2)
    return iso, {**checksum(record, iso), "authentication": auth}


SYMBOL = {
    " ": "spc", "-": "minus", "=": "equal", "_": "shift+minus", "+": "shift+equal",
    "/": "slash", "?": "shift+slash", ".": "dot", ",": "comma", ";": "semicolon",
    ":": "shift+semicolon", "'": "apostrophe", '"': "shift+apostrophe", "$": "shift+4",
    "&": "shift+7", ">": "shift+dot", "<": "shift+comma", "|": "shift+backslash",
    "(": "shift+9", ")": "shift+0", "[": "bracket_left", "]": "bracket_right",
    "{": "shift+bracket_left", "}": "shift+bracket_right", "!": "shift+1",
    "*": "shift+8", "%": "shift+5", "\\": "backslash", "~": "shift+grave_accent",
}
PREPARE = ('dev=$(readlink -f /dev/disk/by-label/BENCHDATA); '
           'if test "$(lsblk -dnbo SIZE "$dev")" = 33554432 && (test "$(lsblk -dnro SERIAL "$dev")" = BENCHDATA || udevadm info -q property -n "$dev" | grep -qx ID_SERIAL_SHORT=BENCHDATA); then '
           'udisksctl unmount -b "$dev" >/dev/null 2>&1; '
           'udisksctl mount -o ro -b "$dev"; d=$(findmnt -nro TARGET "$dev"); '
           'test -n "$d" && (cd "$d" && sha256sum -c bench.sha256) && '
           'cp "$d/prepare.sh" /tmp/ming-bench-prepare.sh && . /tmp/ming-bench-prepare.sh; fi')
LAUNCH = ". /tmp/ming-bench-ready/start.sh"



class Guest:
    def __init__(self, work, out, iso, memory):
        self.work, self.out, self.iso, self.memory = work, out, iso, memory
        self.monitor = work / "qmp"
        self.evidence = work / "evidence.fat"
        self.serial = out / "serial.txt"
        self.channel = out / "phase-events.jsonl"
        self.gate_token = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(16))
        self.reference = None
        self.launch_epoch_ns = None
        self.launch_t = None
        self.proc = None
        self.stream = None
        self.sock = None
        self.size = (1280, 800)
        self.start = None
        disk, nvram = work / "system.qcow2", work / "nvram.fd"
        command(["qemu-img", "create", "-f", "qcow2", str(disk), "48G"], stdout=subprocess.DEVNULL)
        shutil.copyfile(FIRMWARE / "OVMF_VARS_4M.fd", nvram)
        with self.evidence.open("wb") as f:
            f.truncate(32 * 1024**2)
        command(["mkfs.vfat", "-n", "BENCHDATA", str(self.evidence)], stdout=subprocess.DEVNULL)
        command(["mcopy", "-i", str(self.evidence), str(HERE / "guest.py"), "::bench.py"])
        command(["mcopy", "-i", str(self.evidence), str(HERE / "start.sh"), "::start.sh"])
        command(["mcopy", "-i", str(self.evidence), str(HERE / "prepare.sh"), "::prepare.sh"])
        pin=(work/"bench.sha256")
        pin.write_text(hashlib.sha256((HERE/"guest.py").read_bytes()).hexdigest()+"  bench.py\n"+
                       hashlib.sha256((HERE/"start.sh").read_bytes()).hexdigest()+"  start.sh\n"+
                       hashlib.sha256((HERE/"prepare.sh").read_bytes()).hexdigest()+"  prepare.sh\n")
        token=(work/"gate.txt")
        token.write_text(self.gate_token+"\n")
        command(["mcopy", "-i", str(self.evidence), str(pin), "::bench.sha256"])
        command(["mcopy", "-i", str(self.evidence), str(token), "::gate.txt"])
        self.args = [
            "qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host",
            "-smp", "2,sockets=1,cores=2,threads=1", "-m", str(memory),
            "-nic", "none", "-nodefaults", "-no-reboot", "-display", "none",
            "-device", "virtio-vga,xres=1280,yres=800",
            "-device", "qemu-xhci", "-device", "usb-tablet",
            "-smbios", "type=1,manufacturer=QEMU,product=MingCrossDistroLive",
            "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={FIRMWARE/'OVMF_CODE_4M.fd'}",
            "-drive", f"if=pflash,format=raw,unit=1,file={nvram}",
            "-drive", f"file={disk},if=none,id=system,format=qcow2,cache=none",
            "-device", "virtio-blk-pci,drive=system,serial=BENCHSYSTEM,bootindex=2",
            "-drive", f"file={self.evidence},if=none,id=evidence,format=raw",
            "-device", ("usb-storage,drive=evidence,serial=BENCHDATA,removable=on" if CFG.get("instrument_medium")=="usb-removable" else "virtio-blk-pci,drive=evidence,serial=BENCHDATA"),
            "-drive", f"file={iso},media=cdrom,if=none,id=media,readonly=on,format=raw,cache=none",
            "-device", "ide-cd,drive=media,bus=ide.1,bootindex=1",
            "-device", "virtio-serial-pci",
            "-chardev", f"file,id=bench,path={self.channel}",
            "-device", "virtserialport,chardev=bench,name=org.ming.bench",
            "-serial", f"file:{self.serial}",
            "-qmp", f"unix:{self.monitor},server=on,wait=off",
        ]
        write(out / "machine.json", {"vcpus": 2, "memory_mib": memory, "firmware": "UEFI OVMF",
             "graphics": "virtio-vga xres=1280 yres=800", "nic": "none",
             "system_disk_gib": 48, "system_disk_new": True, "live_iso_readonly": True,
             "evidence_disk_mib": 32, "evidence_medium": CFG.get("instrument_medium","virtio"), "args": self.args})

    def elapsed(self):
        return round(time.monotonic() - self.start, 3)

    def boot(self):
        # Isolated hosted runner only; prevent the 4GB pass inheriting warm ISO pages.
        os.sync()
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
        self.start = time.monotonic()
        stderr = (self.out / "qemu.stderr").open("wb")
        env = {k:v for k,v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
        self.proc = subprocess.Popen(self.args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=stderr, env=env)
        stderr.close()
        for _ in range(100):
            if self.proc.poll() is not None:
                raise RuntimeError("QEMU exited before QMP connected")
            if self.monitor.exists():
                break
            time.sleep(.1)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(12)
        self.sock.connect(str(self.monitor))
        self.stream = self.sock.makefile("rwb")
        greeting = json.loads(self.stream.readline())
        require("QMP" in greeting, "QMP greeting absent")
        self.call("qmp_capabilities")
        status = self.call("query-kvm")
        require(status.get("enabled") is True, "KVM is not active")
        write(self.out / "kvm.json", status)

    def call(self, method, **args):
        self.stream.write((json.dumps({"execute": method, "arguments": args})+"\n").encode())
        self.stream.flush()
        while True:
            line = self.stream.readline()
            require(line, "QMP closed")
            response = json.loads(line)
            if "error" in response:
                raise RuntimeError(str(response["error"].get("class", "QMP error")))
            if "return" in response:
                return response["return"]

    def key(self, chord):
        keys = [{"type": "qcode", "data": k} for k in chord.split("+")]
        self.call("input-send-event", events=[
            {"type":"key","data":{"down":True,"key":key}} for key in keys])
        time.sleep(.055)
        self.call("input-send-event", events=[
            {"type":"key","data":{"down":False,"key":key}} for key in reversed(keys)])
        time.sleep(.09)

    def type_line(self, line, submit=True):
        for c in line:
            if c.isascii() and c.isalnum():
                code = "shift+"+c.lower() if c.isupper() else c
            else:
                code = SYMBOL[c]
            self.key(code)
        if submit:self.key("ret")

    def click(self, x, y):
        w, h = self.size
        if not 0 < x < w or not 0 < y < h:
            return
        self.call("input-send-event", events=[{"type":"abs","data":{"axis":a,"value":round(32767*v/(n-1))}}
                   for a,v,n in (("x",x,w),("y",y,h))])
        for down in (True, False):
            self.call("input-send-event", events=[{"type":"btn","data":{"button":"left","down":down}}])
            time.sleep(.12)

    def capture(self, label):
        raw = self.work / "frame.ppm"
        self.call("screendump", filename=str(raw))
        with Image.open(raw) as im:
            self.size = im.size
            path = self.out / (label+".png")
            im.save(path)
        return path

    def events(self):
        if not self.channel.exists():return []
        records=[]
        with self.channel.open("rb") as f:
            for row in f.read(1024*1024).splitlines():
                try:
                    value=json.loads(row)
                    if (isinstance(value,dict) and isinstance(value.get("event"),str)
                            and value.get("gate_nonce")==self.gate_token):
                        records.append(value)
                except (ValueError,UnicodeError):continue
        return records

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.call("quit")
            except (OSError, RuntimeError):
                self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        if self.stream:
            self.stream.close()
        if self.sock:
            self.sock.close()
        # Read the FAT only after the guest stopped.
        for name in ("result.json", "events.jsonl"):
            subprocess.run(["mcopy", "-i", str(self.evidence), "::"+name, str(self.out / ("guest-"+name))],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)


def ocr(path):
    result = subprocess.run(["tesseract", str(path), "stdout", "-l", "eng+chi_sim", "--psm", "11", "tsv"],
                           capture_output=True, text=True, timeout=15, check=False)
    if result.returncode:
        return "", []
    groups = {}
    for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
        if row.get("level") != "5" or not row.get("text","").strip():
            continue
        k = tuple(row[x] for x in ("block_num", "par_num", "line_num"))
        x,y,w,h = [int(row[k]) for k in ("left","top","width","height")]
        groups.setdefault(k, []).append((row["text"],x,y,w,h))
    lines = []
    for words in groups.values():
        text = " ".join(v[0] for v in words)
        x = min(v[1] for v in words); y = min(v[2] for v in words)
        xx = max(v[1]+v[3] for v in words); yy = max(v[2]+v[4] for v in words)
        lines.append((text,(x+xx)//2,(y+yy)//2))
    return "\n".join(line[0] for line in lines)[:4000], lines


def terminal_visible(text):
    s = text.lower()
    return bool(re.search(r"(?:minglive|ubuntu|mint|lubuntu|deepin)\s*@|\b[a-z0-9_-]+@[a-z0-9_-]+\s*[:~]|(?:terminal|konsole|qterminal|终端).*[$#]|(?:bash|zsh)[-: ].*[$#]", s))


def try_button(lines):
    # Exact standalone non-destructive choice; never navigate an install or disk dialog.
    for label,x,y in lines:
        normalized = re.sub(r"[^a-z ]", "", label.lower()).strip()
        if normalized in ("try ubuntu", "try lubuntu", "try linux mint", "try deepin", "try deepin desktop"):
            return x,y
    return None


def marker_ocr(path, point, work):
    x,y=point
    with Image.open(path) as im:
        w,h=im.size
        crop=im.crop((max(0,x-460),min(h,y+18),min(w,x+460),min(h,y+500))).convert("L")
        crop=crop.resize((crop.width*2,crop.height*2))
        target=work/"marker-crop.png"
        inverse=work/"marker-crop-inverted.png"
        crop.save(target)
        ImageOps.invert(crop).save(inverse)
    readings=[]
    for source,mode in ((target,"6"),(inverse,"11")):
        r=subprocess.run(["tesseract",str(source),"stdout","-l","eng","--psm",mode],
                         capture_output=True,text=True,timeout=8,check=False)
        if r.returncode==0:readings.append(r.stdout[:2000])
    return "\n".join(readings)


def prove_terminal(g, point, result):
    token="BENCHREADY"+"".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    g.click(point[0],point[1]+70)
    g.type_line(marker_command(token))
    observations=[]
    for i in range(2):
        time.sleep(.5)
        path=g.capture("terminal-marker-"+str(i))
        text=marker_ocr(path,point,g.work)
        observations.append({"png":path.name,"ocr":text})
        if marker_observed(text,token):
            result["terminal_proof"]={"token":token,"actual_output_observed":True,"observations":observations}
            return True
    result["terminal_proof"]={"token":token,"actual_output_observed":False,"observations":observations}
    return False


def prepare_terminal(g,point,result):
    g.type_line(PREPARE)
    token="BENCHPREPARED"+g.gate_token[:6]
    observations=[]
    deadline=time.monotonic()+18
    while time.monotonic()<deadline:
        time.sleep(.5)
        try:
            path=g.capture("prepared-marker-"+str(len(observations)))
            text=marker_ocr(path,point,g.work)
        except (OSError,RuntimeError,subprocess.TimeoutExpired):
            continue
        observations.append({"png":path.name,"ocr":text})
        if marker_observed(text,token):
            result["media_preparation"]={"actual_output_observed":True,"token":token,"observations":observations}
            return True
    result["media_preparation"]={"actual_output_observed":False,"token":token,"observations":observations}
    return False


def host_frame(g,label):
    before=time.time_ns()
    p=g.capture(label)
    after=time.time_ns()
    return {"png":p.name,"host_seconds":g.elapsed(),"wall_ns_before":before,"wall_ns_after":after,
            "resolution":g.size,"same_desktop_reference":g.reference is not None and same_desktop(g.reference,p)}


def confirm_terminal_closed(g,result):
    # The actual shell has only just received Return. Stop a dirty or unknown
    # desktop before its fixed 20s guest settle can finish. No sudo/control
    # device permission is needed in the guest.
    deadline=g.launch_t+15
    observations=[];consecutive=0
    while g.elapsed()<deadline and g.proc.poll() is None:
        original_timeout=g.sock.gettimeout()
        try:
            g.sock.settimeout(max(.2,min(2,deadline-g.elapsed())))
            row=host_frame(g,"idle-gate-"+str(len(observations)))
            observations.append(row)
            consecutive=consecutive+1 if row["same_desktop_reference"] else 0
        except (RuntimeError,OSError,subprocess.TimeoutExpired):
            consecutive=0
        finally:
            g.sock.settimeout(original_timeout)
        if consecutive>=2 and g.elapsed()<deadline:
            result["idle_gate"]={"authorized":True,"observations":observations,"launch_t":g.launch_t,
                                 "launch_epoch_ns":g.launch_epoch_ns,"deadline_seconds":15}
            write(g.out/"boot-observation.json",result)
            return True
        time.sleep(.7)
    result["idle_gate"]={"authorized":False,"observations":observations,"launch_t":g.launch_t,
                         "launch_epoch_ns":g.launch_epoch_ns,"deadline_seconds":15}
    write(g.out/"boot-observation.json",result)
    # This is the isolated disposable test process, not an installed user VM.
    if g.proc.poll() is None:g.proc.terminate()
    return False


def boot_live(g, distro):
    result = {"status": "desktop not instrumented within the bounded stock Live observation",
              "boot_limit_seconds":180,"instrumentation_limit_seconds":300,"timeline":[],
              "first_desktop_visual_timestamp_requires_review":True}
    tried_menu=False; try_attempts=0; last_try=-100; terminal_attempts=0
    launched=False; last_attempt=-100; launch_t=None; reference_candidate=None
    ubuntu_close_attempted=False
    while g.elapsed()<180 or ((g.reference is not None or try_attempts>0 or result.get("visible_desktop_seconds") is not None) and g.elapsed()<300):
        if g.proc.poll() is not None:
            result["status"]="guest exited before desktop instrumentation";break
        name="boot-%03d"%int(g.elapsed())
        try:
            path=g.capture(name);text,lines=ocr(path)
        except (OSError,RuntimeError,subprocess.TimeoutExpired):
            time.sleep(2);continue
        t=g.elapsed()
        row={"seconds":t,"capture":path.name,"resolution":g.size,"ocr":text}
        result["timeline"].append(row)
        write(g.out/"boot-observation.json",result)
        if not tried_menu and 6<t<40 and "grub" in text.lower() and re.search(r"start linux mint|try or install|try deepin desktop|live / install",text,re.I):
            g.key("ret");tried_menu=True
            time.sleep(3);continue
        if distro=="ubuntu" and ubuntu_shell_visible(path):
            result.setdefault("visible_desktop_seconds",t)
            result.setdefault("visible_desktop_frame",path.name)
        if distro=="ubuntu" and ubuntu_close_attempted and not launched:
            quit_button=ubuntu_quit_confirmation(text,lines)
            if quit_button:
                g.capture("ubuntu-quit-confirmation")
                g.click(*quit_button)
                row["action"]="explicit non-destructive quit of initial welcome"
                time.sleep(3);continue
        if not launched and blocking_setup(distro,text):
            # A stock setup/installer foreground is not a clean Live desktop.
            g.reference=None; reference_candidate=None
            if distro=="ubuntu" and not ubuntu_close_attempted:
                close=ubuntu_initial_close(path,text)
                if close:
                    g.capture("ubuntu-initial-welcome-before-close")
                    g.click(*close);ubuntu_close_attempted=True
                    row["action"]="close verified initial Ubuntu Welcome language page (no installation)"
                    time.sleep(3);continue
            button=safe_try_button(distro,text,lines)
            if t>20 and button and try_attempts<2 and t-last_try>=10:
                g.capture("try-before-"+str(try_attempts))
                g.click(*button);try_attempts+=1;last_try=t
                row["action"]="non-destructive stock Try desktop choice"
                result["try_action_verified"]=True
                time.sleep(2)
                g.capture("try-after-"+str(try_attempts))
            time.sleep(3);continue
        point=terminal_title(lines)
        if not launched and g.reference is None and point is None:
            ready_choice=(distro not in ("ming","lubuntu","ubuntu") or try_attempts>0
                          or (distro=="ubuntu" and ubuntu_close_attempted))
            hint=desktop_hint(distro,text,try_attempts>0) or (distro=="ubuntu" and ubuntu_shell_visible(path))
            if ready_choice and hint and populated_scene(path):
                if reference_candidate and same_desktop(reference_candidate,path):
                    g.reference=g.out/"desktop-before-terminal.png"
                    shutil.copyfile(path,g.reference)
                    result["desktop_reference"]=g.reference.name
                    result["desktop_reference_seconds"]=t
                    result.setdefault("visible_desktop_seconds",t)
                    result.setdefault("visible_desktop_frame",path.name)
                else:
                    reference_candidate=path
            else:
                reference_candidate=None
        if not launched and g.reference is not None and point and terminal_surface(path,point):
            g.capture("launcher-terminal")
            if not prove_terminal(g,point,result):
                result["status"]="terminal title visible but actual shell marker unconfirmed; no probe launched"
                write(g.out/"boot-observation.json",result)
                break
            if not prepare_terminal(g,point,result):
                result["status"]="read-only lab media preparation not confirmed; no guest probe started"
                write(g.out/"boot-observation.json",result)
                break
            # Type without Return first, then record the launch boundary before
            # the explicit final key; the actual guest starts only afterwards.
            g.type_line(LAUNCH,submit=False)
            g.launch_epoch_ns=time.time_ns();g.launch_t=g.elapsed()
            g.key("ret");launched=True;launch_t=g.launch_t
            row["action"]="read-only prepared real shell; start detached and verify terminal closed"
            if not confirm_terminal_closed(g,result):
                result["status"]="terminal/setup not visually closed within 15s; guest stopped before idle"
                write(g.out/"boot-observation.json",result)
                return result
            result["status"]="clean desktop verified before idle; awaiting unprivileged guest FAT evidence"
            result["instrument_ready_seconds"]=g.elapsed()
            write(g.out/"boot-observation.json",result)
            return result
        if (not launched and g.reference is not None and point is None
                and t-last_attempt>=22 and terminal_attempts<3 and same_desktop(g.reference,path)):
            # Only open a terminal from a previously verified clean desktop.
            if distro=="ming" and terminal_attempts==2:
                g.key("meta_l+spc")
                time.sleep(2)
                search=g.capture("ming-launcher-search")
                observed,_=ocr(search)
                if "搜索" in observed or "search" in observed.lower():
                    g.type_line("terminal")
            else:
                g.key("ctrl+alt+t")
            last_attempt=t;terminal_attempts+=1
        names={e["event"] for e in g.events()}
        if "desktop_session_verified" in names:
            result.update(status="stock Live desktop instrumented",instrument_ready_seconds=g.elapsed())
            write(g.out/"boot-observation.json",result)
            g.capture("desktop-instrument-ready")
            return result
        if launched and "instrumentation_error" in names:
            result["status"]="instrumentation error (not a product boot failure)";break
        if launched and launch_t is not None and g.elapsed()-launch_t>=17:
            result["status"]="launcher submitted without live gate channel; no idle authorization";break
        time.sleep(3)
    write(g.out/"boot-observation.json",result)
    try:g.capture("final-boot-observation")
    except (OSError,RuntimeError):pass
    return result


def collect(g,result,distro):
    # Optional virtio events may be unavailable to an unprivileged Live user.
    # Full screenshots timed against host UTC are still captured; guest FAT
    # records are aligned only *after* the guest has stopped.
    require(result.get("idle_gate",{}).get("authorized") is True,"unclean desktop cannot proceed")
    deadline=g.launch_t+190
    seen=set()
    last_capture=-100
    phases={"idle_start":"idle-start","idle_end":"idle-end","browser_start":"browser-before",
            "browser_observed":"browser-observed","file_manager_start":"file-manager-before",
            "file_manager_observed":"file-manager-observed","complete":"complete"}
    while g.elapsed()<deadline and g.proc.poll() is None:
        for event in g.events():
            name=event["event"]
            if name not in phases or name in seen:continue
            seen.add(name)
            try:
                row=host_frame(g,phases[name]);row["phase"]=name
                result.setdefault("phase_screens",[]).append(row)
            except (RuntimeError,OSError):pass
        if "complete" in seen:break
        if g.elapsed()-last_capture>=4:
            try:
                row=host_frame(g,"timed-%03d"%int(g.elapsed()))
                result.setdefault("timed_screens",[]).append(row)
            except (RuntimeError,OSError):pass
            last_capture=g.elapsed()
        write(g.out/"boot-observation.json",result)
        time.sleep(.5)
    result["status"]="host observation complete; await guest FAT readback"
    write(g.out/"boot-observation.json",result)


def align_guest_events(result,guest,events,token):
    """Map host/guest UTC only when the guest start matches real launch time."""
    gate=result.get("idle_gate",{})
    if not gate.get("authorized") or not guest.get("complete") or guest.get("gate_nonce")!=token:
        return {"eligible":False,"reason":"guest proof or clean desktop gate unavailable"}
    event={e.get("event"):e for e in events if e.get("gate_nonce")==token}
    begin=event.get("desktop_session_verified",{}).get("guest_epoch_ns")
    start=event.get("idle_start",{}).get("guest_epoch_ns")
    end=event.get("idle_end",{}).get("guest_epoch_ns")
    launch=gate.get("launch_epoch_ns")
    if not all(type(v) is int for v in (begin,start,end,launch)):
        return {"eligible":False,"reason":"missing guest UTC phase markers"}
    if not (-2_000_000_000<=begin-launch<=15_000_000_000
            and 19_000_000_000<=start-begin<=23_000_000_000
            and 59_900_000_000<=end-start<=62_000_000_000):
        return {"eligible":False,"reason":"clock/settle/idle boundaries not comparable"}
    frames=sorted([*result.get("timed_screens",[]),*result.get("phase_screens",[])],
                  key=lambda s:s.get("wall_ns_before",0))
    match=lambda f:f.get("resolution")==[1280,800] or tuple(f.get("resolution",()))==(1280,800)
    consistent=lambda f:f.get("same_desktop_reference") is True and match(f)
    inside=[r for r in frames if r["wall_ns_before"]>=start and r["wall_ns_after"]<=end]
    initial=[r for r in frames if abs(r["wall_ns_before"]-start)<=5_000_000_000]
    final=[r for r in frames if abs(r["wall_ns_before"]-end)<=5_000_000_000]
    ok=(len(inside)>=10 and all(map(consistent,inside)) and any(map(consistent,initial)) and any(map(consistent,final)))
    phase_candidates={}
    for name in ("browser_start","browser_observed","file_manager_start","file_manager_observed"):
        epoch=event.get(name,{}).get("guest_epoch_ns")
        if type(epoch) is int:
            phase_candidates[name]=[r["png"] for r in frames if abs(r["wall_ns_before"]-epoch)<=6_000_000_000]
    return {"eligible":bool(ok),"requires_manual_visual_review":True,
            "start":start,"end":end,"inside_frames":[r["png"] for r in inside],
            "initial_candidates":[r["png"] for r in initial],"final_candidates":[r["png"] for r in final],
            "phase_candidates":phase_candidates,
            "reason":"clean reference/timing evidence" if ok else "insufficient or contaminated matched screenshots"}

def selected_lanes(config, distro):
    allowed=config["configuration"]["memory_mib"]
    require(allowed==[2048,4096],"unchanged low-memory configuration required")
    subset=config.get("case_memory_mib")
    if subset is None:return allowed
    require(isinstance(subset,dict) and set(subset)<=set(config["media"]),"unrecognized target lanes")
    for values in subset.values():
        require(isinstance(values,list) and values and len(values)==len(set(values))
                and all(type(v) is int and v in allowed for v in values),"invalid target memory lane")
    return subset.get(distro,[])


def main():
    require(os.geteuid()==0 and os.environ.get("CI")=="true" and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("GITHUB_REPOSITORY")==REPO and os.environ.get("GITHUB_REF")==BRANCH,
            "only the isolated hosted benchmark branch may run")
    require(Path("/dev/kvm").exists() and len(sys.argv)==3 and sys.argv[1] in CFG["media"], "bad invocation")
    distro=sys.argv[1]; root=Path(sys.argv[2]).resolve(strict=True)
    require(root.name=="distro-benchmark" and root.parent.name=="_temp", "unexpected benchmark root")
    require(CFG.get("instrument_medium")=="usb-removable", "targeted repair requires approved removable lab medium")
    out=root/distro
    out.mkdir()
    record=CFG["media"][distro]
    selected=selected_lanes(CFG,distro)
    write(out/"request.json",{"media":record,"configuration":CFG["configuration"],"selected_memory_mib":selected,"instrument_medium":CFG["instrument_medium"]})
    if not selected:
        write(out/"not-requested.json",{"status":"omitted: previous complete result retained; no ISO download or VM"})
        return
    with tempfile.TemporaryDirectory(prefix="ming-bench-media-") as media_dir:
        acquire_started=time.monotonic()
        try:
            iso, proof=media(record,Path(media_dir))
            write(out/"media-verification.json",{**proof,"acquisition_seconds":round(time.monotonic()-acquire_started,2)})
        except (RuntimeError,OSError,subprocess.SubprocessError,ValueError) as error:
            partial=Path(media_dir)/record["file"]
            write(out/"download-failure.json",{"status":"media acquisition/verification incomplete","class":type(error).__name__,"detail":str(error)[:200],
                  "acquisition_seconds":round(time.monotonic()-acquire_started,2),
                  "partial_unverified_bytes":partial.stat().st_size if partial.is_file() else 0,
                  "media_source":record.get("image_url",record.get("base","")+record["file"])})
            return
        for memory in selected:
            evidence=out/f"{memory}MiB"; evidence.mkdir()
            with tempfile.TemporaryDirectory(prefix="ming-bench-vm-") as temporary:
                g=None
                try:
                    g=Guest(Path(temporary),evidence,iso,memory)
                    g.boot()
                    result=boot_live(g,distro)
                    if result["status"]=="clean desktop verified before idle; awaiting unprivileged guest FAT evidence":
                        collect(g,result,distro)
                except (RuntimeError,OSError,subprocess.SubprocessError,ValueError) as error:
                    write(evidence/"observation-error.json",{"status":"VM or harness observation incomplete",
                                                              "class":type(error).__name__,"detail":str(error)[:200]})
                finally:
                    if g:
                        g.stop()
                        guest_result=evidence/"guest-result.json"
                        observation=evidence/"boot-observation.json"
                        if guest_result.is_file() and observation.is_file():
                            try:
                                parsed=json.loads(guest_result.read_text())
                                current=json.loads(observation.read_text())
                                if parsed.get("phase")=="stock live" and parsed.get("complete") is True and parsed.get("gate_nonce")==g.gate_token:
                                    current["guest_fat_complete"]=True
                                    events_path=evidence/"guest-events.jsonl"
                                    events=[json.loads(row) for row in events_path.read_text().splitlines()] if events_path.is_file() else []
                                    current["guest_host_alignment"]=align_guest_events(current,parsed,events,g.gate_token)
                                    current["status"]="guest completed (FAT readback); matched screenshots require independent review"
                                    write(observation,current)
                            except (ValueError,OSError):
                                pass
                    # End each guest before starting another identical cold machine.
    for path in out.rglob("*"):
        if path.is_file():
            path.chmod(0o644)
    print("retained stock Live evidence",distro,flush=True)


if __name__=="__main__":
    main()
