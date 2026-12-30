#!/usr/bin/env python3
"""CI-only stock Live comparison, sequential on one hosted KVM runner."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from PIL import Image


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


def curl(url, target, timeout=600):
    require(url.startswith("https://"), "official HTTPS source required")
    # No credentials are available to downloads of foreign ISO media.
    env = {k:v for k,v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    command(["curl", "--silent", "--fail", "--location", "--proto", "=https",
             "--proto-redir", "=https", "--connect-timeout", "20", "--max-time", str(timeout),
             "--retry", "2", "--retry-max-time", str(timeout+40), "--output", str(target), url],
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
        curl(record["base"] + record["file"], iso)
    return iso, {**checksum(record, iso), "authentication": auth}


SYMBOL = {
    " ": "spc", "-": "minus", "=": "equal", "_": "shift+minus", "+": "shift+equal",
    "/": "slash", "?": "shift+slash", ".": "dot", ",": "comma", ";": "semicolon",
    ":": "shift+semicolon", "'": "apostrophe", '"': "shift+apostrophe", "$": "shift+4",
    "&": "shift+7", ">": "shift+dot", "<": "shift+comma", "|": "shift+backslash",
    "(": "shift+9", ")": "shift+0", "[": "bracket_left", "]": "bracket_right",
    "{": "shift+bracket_left", "}": "shift+bracket_right", "!": "shift+1",
    "*": "shift+8", "\\": "backslash", "~": "shift+grave_accent",
}
LAUNCH = ('udisksctl mount -b /dev/vdb >/dev/null 2>&1; '
          'd=$(findmnt -nro TARGET /dev/vdb); '
          'sudo -n chmod a+w /dev/virtio-ports/org.ming.bench; '
          'cd "$d" && test -f bench.py && nohup python3 -B bench.py >/tmp/bench.log 2>&1 &')


class Guest:
    def __init__(self, work, out, iso, memory):
        self.work, self.out, self.iso, self.memory = work, out, iso, memory
        self.monitor = work / "qmp"
        self.evidence = work / "evidence.fat"
        self.serial = out / "serial.txt"
        self.channel = out / "phase-events.jsonl"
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
            "-device", "virtio-blk-pci,drive=evidence,serial=BENCHDATA",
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
             "evidence_disk_mib": 32, "args": self.args})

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
        self.call("send-key", keys=keys, **{"hold-time": 55})
        time.sleep(.075)

    def type_line(self, line):
        for c in line:
            if c.isascii() and c.isalnum():
                code = "shift+"+c.lower() if c.isupper() else c
            else:
                code = SYMBOL[c]
            self.key(code)
        self.key("ret")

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
        if not self.channel.exists():
            return []
        lines = []
        with self.channel.open("rb") as f:
            for row in f.read(1024*1024).splitlines():
                try:
                    value = json.loads(row)
                    if isinstance(value, dict) and isinstance(value.get("event"), str):
                        lines.append(value)
                except (ValueError, UnicodeError):
                    continue
        return lines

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


def boot_live(g, distro):
    result = {"status": "desktop not instrumented within 180s",
              "boot_limit_seconds": 180, "timeline": [],
              "first_desktop_visual_timestamp_requires_review": True}
    tried_menu, clicked_try, terminal_attempts, launched = False, False, 0, False
    last_attempt = -100
    launch_t = None
    while g.elapsed() < 180:
        if g.proc.poll() is not None:
            result["status"] = "guest exited before desktop instrumentation"
            break
        name="boot-%03d"%int(g.elapsed())
        try:
            path=g.capture(name)
            text,lines=ocr(path)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            time.sleep(2); continue
        t=g.elapsed()
        row={"seconds":t, "capture":path.name, "resolution":g.size, "ocr":text}
        result["timeline"].append(row)
        write(g.out/"boot-observation.json",result)
        if not tried_menu and 6<t<40 and "grub" in text.lower() and re.search(r"start linux mint|try or install|try deepin desktop|live / install",text,re.I):
            g.key("ret");tried_menu=True
        if t>20 and not clicked_try and "grub" not in text.lower():
            button=try_button(lines)
            if button:
                g.click(*button); clicked_try=True
                row["action"]="non-destructive Try desktop selection"
                time.sleep(3);continue
        if not launched and terminal_visible(text):
            g.capture("launcher-terminal")
            g.type_line(LAUNCH)
            time.sleep(2)
            g.type_line("exit")
            launched=True
            launch_t=g.elapsed()
            row["action"]="launch local guest instrumentation in verified desktop terminal"
        if not launched and t>=32 and t-last_attempt>=22 and terminal_attempts<6:
            if distro == "ming" and terminal_attempts == 2:
                # Ming stock launcher exposes a documented Super+Space search.
                # Confirm the launcher before supplying its non-destructive query.
                g.key("meta_l+spc")
                time.sleep(2)
                search = g.capture("ming-launcher-search")
                observed,_ = ocr(search)
                if "搜索" in observed or "search" in observed.lower():
                    g.type_line("terminal")
            else:
                g.key("ctrl+alt+t")
            last_attempt=t; terminal_attempts+=1
        # Never type unknown commands into an installer/welcome screen.
        names={e["event"] for e in g.events()}
        if "desktop_session_verified" in names:
            result.update(status="stock Live desktop instrumented", instrument_ready_seconds=g.elapsed())
            write(g.out/"boot-observation.json",result)
            g.capture("desktop-instrument-ready")
            return result
        if launched and "instrumentation_error" in names:
            result["status"]="instrumentation error (not a product boot failure)"
            break
        if launched and launch_t is not None and g.elapsed()-launch_t>=15:
            result["status"]="launcher submitted; awaiting guest disk proof (serial unavailable)"
            write(g.out/"boot-observation.json",result)
            return result
        time.sleep(3)
    write(g.out/"boot-observation.json",result)
    try:g.capture("final-boot-observation")
    except (OSError,RuntimeError):pass
    return result


def collect(g, result):
    seen=set()
    last_fallback=-100
    deadline=time.monotonic()+190
    phases={"idle_start":"idle-start","idle_end":"idle-end",
            "browser_start":"browser-before","browser_observed":"browser-observed",
            "file_manager_start":"file-manager-before","file_manager_observed":"file-manager-observed",
            "complete":"complete"}
    while time.monotonic()<deadline and g.proc.poll() is None:
        for e in g.events():
            name=e["event"]
            if name not in phases or name in seen:continue
            seen.add(name)
            try:
                p=g.capture(phases[name])
                t,_=ocr(p)
                result.setdefault("phase_screens",[]).append({"phase":name,"host_seconds":g.elapsed(),"png":p.name,"resolution":g.size,"ocr":t})
            except (OSError,RuntimeError,subprocess.TimeoutExpired):pass
        if not seen and g.elapsed()-last_fallback>=12:
            try:
                p=g.capture("fallback-%03d"%int(g.elapsed()))
                result.setdefault("fallback_screens",[]).append({"host_seconds":g.elapsed(),"png":p.name,"resolution":g.size})
            except (OSError,RuntimeError):pass
            last_fallback=g.elapsed()
        if "complete" in seen:
            result["status"]="guest completed; compare screenshots and guest measurements"
            break
        time.sleep(.5)
    if "complete" not in seen:
        result["status"]="instrumented desktop; guest phases incomplete within 190s"
    write(g.out/"boot-observation.json",result)


def main():
    require(os.geteuid()==0 and os.environ.get("CI")=="true" and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("GITHUB_REPOSITORY")==REPO and os.environ.get("GITHUB_REF")==BRANCH,
            "only the isolated hosted benchmark branch may run")
    require(Path("/dev/kvm").exists() and len(sys.argv)==3 and sys.argv[1] in CFG["media"], "bad invocation")
    distro=sys.argv[1]; root=Path(sys.argv[2]).resolve(strict=True)
    require(root.name=="distro-benchmark" and root.parent.name=="_temp", "unexpected benchmark root")
    out=root/distro
    out.mkdir()
    record=CFG["media"][distro]
    write(out/"request.json",{"media":record,"configuration":CFG["configuration"]})
    with tempfile.TemporaryDirectory(prefix="ming-bench-media-") as media_dir:
        try:
            iso, proof=media(record,Path(media_dir))
            write(out/"media-verification.json",proof)
        except (RuntimeError,OSError,subprocess.SubprocessError,ValueError) as error:
            write(out/"download-failure.json",{"status":"media acquisition/verification incomplete","class":type(error).__name__,"detail":str(error)[:200]})
            return
        for memory in CFG["configuration"]["memory_mib"]:
            evidence=out/f"{memory}MiB"; evidence.mkdir()
            with tempfile.TemporaryDirectory(prefix="ming-bench-vm-") as temporary:
                g=None
                try:
                    g=Guest(Path(temporary),evidence,iso,memory)
                    g.boot()
                    result=boot_live(g,distro)
                    if result["status"] in ("stock Live desktop instrumented", "launcher submitted; awaiting guest disk proof (serial unavailable)"):
                        collect(g,result)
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
                                if parsed.get("phase")=="stock live" and parsed.get("complete") is True:
                                    current["guest_fat_complete"]=True
                                    if current["status"]!="guest completed; compare screenshots and guest measurements":
                                        current["status"]="guest completed (FAT readback); phase screenshots/timing require independent review"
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
