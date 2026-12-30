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

from PIL import Image
from ui_guard import (blocking_setup, safe_try_button, desktop_hint, same_desktop,
                      ubuntu_initial_close, ubuntu_shell_visible, ubuntu_quit_confirmation,
                      desktop_signature_matches, structured_desktop, changed_window,
                      COLOR_CODES, color_marker_command, new_color_marker,
                      deepin_try_selected, deepin_menu_visible, desktop_edge_panel,
                      ming_terminal_dock_point, ubuntu_terminal_focus_point)


HERE = Path(__file__).resolve().parent
REPO = "bzm2008/ming-os"
FIRMWARE = Path("/usr/share/OVMF")
CFG = json.loads((HERE / "request.json").read_text())
DESKTOP_SIGNATURES = json.loads((HERE / "desktop-reference-signatures.json").read_text())
DEEPIN_TRY_REFERENCE = json.loads((HERE / "deepin-graphical-try-reference.json").read_text())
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


def published_checksum_matches(record, sums):
    if not sums.is_file() or sums.stat().st_size>1024*1024:return False
    lines=[]
    for line in sums.read_text(encoding="utf-8").splitlines():
        match=re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?([^/\\]+)",line.strip())
        if match and match.group(2)==record["file"]:lines.append(match.group(1).lower())
    return lines==[record["sha256"]]


# Deepin's official release mirror list explicitly includes the US CICKU host.
# Accept only the already audited exact edition/size/hash and exact URL, not
# an arbitrary redirect or third-party substitute. The primary official list
# AND the mirror's own published list must agree before full ISO validation.
DEEPIN_US_MIRROR="https://mirrors.cicku.me/deepin-cd/27.0.0/amd64/"
def approved_image_source(record):
    primary=record["base"]+record["file"]
    image=record.get("image_url",primary)
    if image==primary:return primary
    require(record["base"]=="https://cdimage.deepin.com/releases/27.0.0/amd64/"
            and record["file"]=="deepin-desktop-community-27.0.0-amd64.iso"
            and record["size"]==7265964032
            and record["sha256"]=="b502e80bee1f0ba2933445e625bb97887559f55aeece60d98171095b14e6e935"
            and image==DEEPIN_US_MIRROR+record["file"],"unapproved ISO mirror or edition")
    return image


def signed_checksums(record, work):
    base, name, fingerprint = record["base"], record["checksums"], record["fingerprint"]
    sums = work / "official-checksums"
    curl(base + name, sums, 60)
    require(published_checksum_matches(record,sums), "official checksum changed or ambiguous")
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
        source=approved_image_source(record)
        auth=signed_checksums(record,work)
        if source!=record["base"]+record["file"]:
            mirror_sums=work/"mirror-checksums"
            curl(DEEPIN_US_MIRROR+"SHA256SUMS",mirror_sums,60,retries=0)
            require(published_checksum_matches(record,mirror_sums),"official and listed mirror checksum mismatch")
            auth += "; official-list CICKU mirror checksum agrees; exact full ISO SHA required"
        download_seconds=record.get("download_timeout_seconds",600)
        require(download_seconds in (600,1200),"unapproved media download limit")
        curl(source, iso,download_seconds,retries=0 if download_seconds==1200 else 2)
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
# Each command is independently confirmed by a fresh visual color challenge.
# A malformed/missing command cannot silently advance to the next stage.
PREPARE_STEPS = [
    ("locate", 'dev=$(readlink -f /dev/disk/by-label/BENCHDATA) && test -b "$dev"'),
    ("size", 'sizeok() { test "$(lsblk -dnbo SIZE "$dev")" = 33554432; }; sizeok'),
    ("identity", 'serialok() { test "$(lsblk -dnro SERIAL "$dev")" = BENCHDATA || udevadm info -q property -n "$dev" | grep -qx ID_SERIAL_SHORT=BENCHDATA; }; serialok'),
    ("unmount", 'sizeok && serialok && { test -z "$(findmnt -nro TARGET "$dev")" || udisksctl unmount -b "$dev"; }'),
    ("readonly", 'sizeok && serialok && udisksctl mount -o ro -b "$dev"'),
    ("mountpoint", 'd=$(findmnt -nro TARGET "$dev") && test -n "$d"'),
    ("prepare", 'sizeok && serialok && test -n "$d" && (cd "$d" && sha256sum -c bench.sha256) && cp "$d/prepare.sh" /tmp/ming-bench-prepare.sh && . /tmp/ming-bench-prepare.sh'),
]
PREPARE = " ; ".join(command for _,command in PREPARE_STEPS)  # audit contract, never injected as one line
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
            except (OSError,RuntimeError,ValueError):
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
        # Read the FAT only after the guest stopped. Preserve each individual
        # extraction outcome; absence of a guest file is not a zero measurement.
        receipts=[]
        for name in ("result.json","events.jsonl","launcher-status.txt","launcher-output.txt"):
            target=self.out/("guest-"+name)
            try:
                r=subprocess.run(["mcopy","-i",str(self.evidence),"::"+name,str(target)],
                                 stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=15,check=False)
                copied=r.returncode==0 and target.is_file()
                receipts.append({"member":name,"copied":copied,"returncode":r.returncode,
                    "bytes":target.stat().st_size if copied else None,
                    "error":r.stderr.decode("utf-8",errors="replace")[:180] if r.stderr else ""})
            except (OSError,subprocess.TimeoutExpired) as error:
                receipts.append({"member":name,"copied":False,"error":type(error).__name__})
        write(self.out/"fat-readback.json",{"only_after_guest_stop":True,"members":receipts})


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


def observed_desktop(distro,path,text,tried):
    signature=DESKTOP_SIGNATURES.get(distro)
    if signature is not None:
        return desktop_signature_matches(distro,path,signature)
    # No template can be invented for an unobserved stock release. Require
    # affirmative real desktop semantics AND structure; never use brightness.
    return (desktop_hint(distro,text,tried) or (distro=="deepin" and tried and desktop_edge_panel(path))) and structured_desktop(path)


def color_challenge(g,box,result,label,command=None,define=False,deadline=None):
    if not hasattr(g,"used_colors"):g.used_colors=set()
    for _ in range(100):
        order=tuple(secrets.SystemRandom().sample(COLOR_CODES,len(COLOR_CODES)))
        if order not in g.used_colors:break
    else:raise RuntimeError("unable to generate a fresh visual marker")
    g.used_colors.add(order)
    prefix=(command+" && ") if command else ""
    sent=prefix+color_marker_command(order,define=define)
    if deadline is not None and g.elapsed()+len(sent)*.16+15>deadline:return False
    before=g.capture("visual-"+label+"-before")
    # Focus comes from the known terminal shortcut. Do not click an unknown
    # candidate window; only the first harmless bmark command is attempted.
    g.type_line(sent)
    observations=[]
    for i in range(3):
        time.sleep(.7)
        if deadline is not None and g.elapsed()>=deadline:break
        try:
            path=g.capture("visual-"+label+"-"+str(i))
            marker=new_color_marker(before,path,order,box)
        except (OSError,RuntimeError,subprocess.TimeoutExpired) as error:
            observations.append({"capture_failure":type(error).__name__});break
        row={"png":path.name,"marker_bounds":marker}
        observations.append(row)
        if marker:
            result.setdefault("visual_challenges",[]).append({"step":label,"order":list(order),
                "window_bounds":list(box),"before":before.name,"actual_new_color_band":True,"observations":observations})
            write(g.out/"boot-observation.json",result)
            return True
    result.setdefault("visual_challenges",[]).append({"step":label,"order":list(order),
        "window_bounds":list(box),"before":before.name,"actual_new_color_band":False,"observations":observations})
    write(g.out/"boot-observation.json",result)
    return False


def prove_terminal_colors(g,box,result,deadline):
    # A real ANSI color band cannot appear merely because the command line or
    # terminal title was OCR'd. No destructive or privileged input precedes it.
    return color_challenge(g,box,result,"shell",define=True,deadline=deadline)


def prepare_terminal_colors(g,box,result,deadline):
    for label,command in PREPARE_STEPS:
        if not color_challenge(g,box,result,label,command=command,deadline=deadline):
            result["media_preparation"]={"confirmed":False,"failed_step":label}
            return False
    result["media_preparation"]={"confirmed":True,"stages":[label for label,_ in PREPARE_STEPS]}
    return True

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
    observations=[];consecutive=0;capture_failure=None
    while g.elapsed()<deadline and g.proc.poll() is None:
        original_timeout=g.sock.gettimeout()
        try:
            g.sock.settimeout(max(.2,min(2,deadline-g.elapsed())))
            row=host_frame(g,"idle-gate-"+str(len(observations)))
            observations.append(row)
            consecutive=consecutive+1 if row["same_desktop_reference"] else 0
        except (RuntimeError,OSError,subprocess.TimeoutExpired) as error:
            # A timed-out buffered QMP makefile may never be usable again.
            # Stop rather than treating a later stale/unmatched reply as clean.
            capture_failure=type(error).__name__
            break
        finally:
            try:g.sock.settimeout(original_timeout)
            except OSError:pass
        if consecutive>=2 and g.elapsed()<deadline:
            result["idle_gate"]={"authorized":True,"observations":observations,"launch_t":g.launch_t,
                                 "launch_epoch_ns":g.launch_epoch_ns,"deadline_seconds":15}
            write(g.out/"boot-observation.json",result)
            return True
        time.sleep(.7)
    result["idle_gate"]={"authorized":False,"observations":observations,"launch_t":g.launch_t,
                         "launch_epoch_ns":g.launch_epoch_ns,"deadline_seconds":15,"capture_failure":capture_failure}
    write(g.out/"boot-observation.json",result)
    # This is the isolated disposable test process, not an installed user VM.
    if g.proc.poll() is None:g.proc.terminate()
    return False


def boot_live(g, distro):
    result = {"status": "desktop not instrumented within the bounded stock Live observation",
              "boot_limit_seconds":240,"instrumentation_limit_seconds":480,"timeline":[],
              "first_desktop_visual_timestamp_requires_review":True}
    tried_menu=False; try_attempts=0; last_try=-100; terminal_attempts=0
    launched=False; last_attempt=-100; launch_t=None; reference_candidate=None
    ubuntu_close_attempted=False
    while g.elapsed()<240 or ((g.reference is not None or tried_menu or try_attempts>0 or result.get("visible_desktop_seconds") is not None) and g.elapsed()<300):
        if g.proc.poll() is not None:
            result["status"]="guest exited before desktop instrumentation";break
        name="boot-%03d"%int(g.elapsed())
        try:
            path=g.capture(name)
        except (OSError,RuntimeError,subprocess.TimeoutExpired) as error:
            result["status"]="QMP/frame acquisition failed; no additional GUI commands"
            result["capture_failure"]=type(error).__name__
            break
        if distro=="deepin" and deepin_menu_visible(path,DEEPIN_TRY_REFERENCE):
            t=g.elapsed()
            selected_try=deepin_try_selected(path,DEEPIN_TRY_REFERENCE)
            row={"seconds":t,"capture":path.name,"resolution":g.size,
                 "stock_menu_visual_verified":True,"selected_entry":"Try Deepin Desktop 27" if selected_try else "unproven/other"}
            result["timeline"].append(row)
            if selected_try and not tried_menu:
                # Exact actual selected label pixels and relative highlight of
                # the first Try row were verified. Never navigate to Install.
                g.key("ret");tried_menu=True
                row["action"]="verified deepin first graphical Try entry; Return once"
                result["deepin_graphical_try_confirmed"]=True
            else:row["action"]="verified menu still visible or wrong selection; no additional selection"
            write(g.out/"boot-observation.json",result)
            time.sleep(3);continue
        # OCR assists only known non-destructive stock welcome controls. A
        # failure cannot prevent reference matching or terminal geometry/color
        # proof, and after the shortcut it is entirely unnecessary.
        text,lines="",[]
        ocr_state="not requested for post-shortcut visual proof"
        if g.reference is None or terminal_attempts==0:
            try:
                text,lines=ocr(path)
                ocr_state="observed" if lines else "no readable text"
            except (OSError,RuntimeError,subprocess.TimeoutExpired):
                ocr_state="unavailable; verified reference may still be tested"
        t=g.elapsed()
        row={"seconds":t,"capture":path.name,"resolution":g.size,"ocr":text,"ocr_state":ocr_state}
        result["timeline"].append(row)
        write(g.out/"boot-observation.json",result)
        if distro!="deepin" and not tried_menu and 6<t<40 and "grub" in text.lower() and re.search(r"start linux mint|try or install|try deepin desktop|live / install",text,re.I):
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
        if not launched and g.reference is None:
            ready_choice=(distro not in ("ming","lubuntu","ubuntu","deepin") or try_attempts>0
                          or (distro=="ubuntu" and ubuntu_close_attempted) or (distro=="deepin" and tried_menu))
            visual_desktop=ready_choice and observed_desktop(distro,path,text,try_attempts>0 or tried_menu)
            if visual_desktop and g.size!=(1280,800):
                # Firmware and stock desktop resolutions can differ. Do not
                # run performance tasks at a different actual desktop size.
                result.setdefault("visible_desktop_seconds",t)
                result.setdefault("visible_desktop_frame",path.name)
                result.setdefault("desktop_resolution_mismatch",list(g.size))
                row["action"]="desktop candidate at other actual resolution; retain for review only"
                write(g.out/"boot-observation.json",result)
                reference_candidate=None
                time.sleep(3);continue
            if visual_desktop:
                if reference_candidate and same_desktop(reference_candidate,path):
                    g.reference=g.out/"desktop-before-terminal.png"
                    shutil.copyfile(path,g.reference)
                    result["desktop_reference"]=g.reference.name
                    result["desktop_reference_seconds"]=t
                    result["desktop_reference_method"]=("verified stock scene signature" if distro in DESKTOP_SIGNATURES
                                                       else "desktop semantics plus spatial structure")
                    result.setdefault("visible_desktop_seconds",t)
                    result.setdefault("visible_desktop_frame",path.name)
                else:
                    reference_candidate=path
            else:
                reference_candidate=None
        if not launched and g.reference is not None and terminal_attempts>0:
            box=changed_window(g.reference,path,distro)
            if box:
                live_candidate=g.capture("launcher-candidate-window")
                # Ubuntu's asynchronous desktop file-icon update can steal
                # focus after Ctrl+Alt+T. A proven exact terminal titlebar
                # permits a safe click to activate it. No unknown click.
                if distro=="ubuntu":
                    focus=ubuntu_terminal_focus_point(live_candidate)
                    if focus:
                        g.click(*focus)
                        result["ubuntu_verified_focus"]={"frame":live_candidate.name,"point":focus}
                        time.sleep(.8)
                        # Re-check real rendered terminal after deferred icon
                        # loading; only click a guarded title, never a dialog.
                        focused=g.capture("ubuntu-after-focus")
                        again=ubuntu_terminal_focus_point(focused)
                        if again:
                            g.click(*again)
                            time.sleep(.8)
                            g.capture("ubuntu-after-refocus")
                result["terminal_window_geometry"]={"frame":path.name,"bounds":list(box)}
                # Capture/mount preparation has its own bounded interval. All
                # guests have identical limits and the same fixed measurement.
                deadline=min(480,g.elapsed()+180)
                if not prove_terminal_colors(g,box,result,deadline):
                    result["status"]="new graphical window visible but actual ANSI shell proof unconfirmed; no probe launched"
                    write(g.out/"boot-observation.json",result)
                    break
                if not prepare_terminal_colors(g,box,result,deadline):
                    result["status"]="serial-guarded read-only media preparation not proven; no guest probe started"
                    write(g.out/"boot-observation.json",result)
                    break
                if g.elapsed()+8>=deadline:
                    result["status"]="bounded preparation deadline reached; no guest probe started"
                    write(g.out/"boot-observation.json",result)
                    break
                g.type_line(LAUNCH,submit=False)
                g.launch_epoch_ns=time.time_ns();g.launch_t=g.elapsed()
                g.key("ret");launched=True;launch_t=g.launch_t
                row["action"]="verified real color-marked shell prepared lab medium; start detached and verify terminal closed"
                if not confirm_terminal_closed(g,result):
                    result["status"]="terminal/setup not visually closed within 15s; guest stopped before idle"
                    write(g.out/"boot-observation.json",result)
                    return result
                result["status"]="clean desktop verified before idle; awaiting unprivileged guest FAT evidence"
                result["instrument_ready_seconds"]=g.elapsed()
                write(g.out/"boot-observation.json",result)
                return result
        if (not launched and g.reference is not None and t-last_attempt>=22
                and terminal_attempts<3 and same_desktop(g.reference,path)):
            # Genuine stock keyboard shortcut from a known clean desktop.
            # No OCR-dependent launcher search, title or shell prompt.
            dock=ming_terminal_dock_point(path) if distro=="ming" else None
            if dock:
                g.click(*dock)
                row["action"]="verified exact Ming terminal dock icon"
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
    last_capture=-100;capture_usable=True
    phases={"probe_started":"guest-probe-started","idle_start":"idle-start","idle_end":"idle-end","browser_start":"browser-before",
            "browser_observed":"browser-observed","file_manager_start":"file-manager-before",
            "file_manager_observed":"file-manager-observed","complete":"complete"}
    while g.elapsed()<deadline and g.proc.poll() is None:
        for event in g.events():
            name=event["event"]
            if name not in phases or name in seen:continue
            seen.add(name)
            if capture_usable:
                try:
                    row=host_frame(g,phases[name]);row["phase"]=name
                    result.setdefault("phase_screens",[]).append(row)
                except (RuntimeError,OSError,subprocess.TimeoutExpired) as error:
                    capture_usable=False;result["capture_failure"]=type(error).__name__
        if "complete" in seen:break
        if capture_usable and g.elapsed()-last_capture>=4:
            try:
                row=host_frame(g,"timed-%03d"%int(g.elapsed()))
                result.setdefault("timed_screens",[]).append(row)
            except (RuntimeError,OSError,subprocess.TimeoutExpired) as error:
                capture_usable=False;result["capture_failure"]=type(error).__name__
            last_capture=g.elapsed()
        write(g.out/"boot-observation.json",result)
        time.sleep(.5)
    result["status"]="host observation complete; await guest FAT readback"
    write(g.out/"boot-observation.json",result)


def align_guest_events(result,guest,events,token):
    """Map host/guest UTC only when the guest start matches real launch time."""
    gate=result.get("idle_gate",{})
    if not gate.get("authorized") or guest.get("gate_nonce")!=token:
        return {"eligible":False,"reason":"guest proof or clean desktop gate unavailable"}
    # A successful later browser/file task is not a precondition for a full,
    # separately proven idle window. Incomplete idle samples remain a hard
    # rejection even if another stage reports complete.
    idle=guest.get("idle",{}).get("samples",[])
    if not isinstance(idle,list) or len(idle)!=31:
        return {"eligible":False,"reason":"idle sample series incomplete"}
    elapsed=[r.get("elapsed_ms") if isinstance(r,dict) else None for r in idle]
    if not (all(type(v) is int for v in elapsed) and 0<=elapsed[0]<=1000 and
            59900<=elapsed[-1]<=62000 and all(a<b for a,b in zip(elapsed,elapsed[1:]))):
        return {"eligible":False,"reason":"idle sample series timing invalid"}
    for sample in idle:
        m=sample.get("memory_kib",{})
        total,available=m.get("MemTotal"),m.get("MemAvailable")
        if type(total) is not int or type(available) is not int or not 0<=available<=total:
            return {"eligible":False,"reason":"invalid actual guest memory sample"}
    event={e.get("event"):e for e in events if e.get("gate_nonce")==token}
    probe=event.get("probe_started",{}).get("guest_epoch_ns")
    begin=event.get("desktop_session_verified",{}).get("guest_epoch_ns")
    start=event.get("idle_start",{}).get("guest_epoch_ns")
    end=event.get("idle_end",{}).get("guest_epoch_ns")
    launch=gate.get("launch_epoch_ns")
    if not all(type(v) is int for v in (probe,begin,start,end,launch)):
        return {"eligible":False,"reason":"missing guest UTC phase markers"}
    if not (-2_000_000_000<=probe-launch<=15_000_000_000
            and 0<=begin-probe<=30_000_000_000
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
    require(CFG.get("instrument_medium")=="usb-removable" and CFG.get("harness_revision")==5,
            "the visual-proof repair requires a separately approved revision-5 request")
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
                                if parsed.get("phase")=="stock live" and parsed.get("gate_nonce")==g.gate_token:
                                    current["guest_fat_complete"]=parsed.get("complete") is True
                                    events_path=evidence/"guest-events.jsonl"
                                    events=[json.loads(row) for row in events_path.read_text().splitlines()] if events_path.is_file() else []
                                    current["guest_host_alignment"]=align_guest_events(current,parsed,events,g.gate_token)
                                    current["status"]=("guest completed (FAT readback); matched screenshots require independent review"
                                                       if current["guest_fat_complete"] else "guest returned partial/diagnostic FAT record; evaluate each proven phase separately")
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
