"""Offline Calamares helper for the synthetic two-Linux preservation test."""
import csv
import io
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

import guestfs
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "vm27"))
import run
from installer_view import location, mode
from update_fixture import require
from update_gui import color, ocr

GIB = 1024**3
MIB = 1024**2


def host(args, timeout=120):
    return subprocess.run(args, check=True, stdin=subprocess.DEVNULL, timeout=timeout)


class Lab(run.VM):
    def boot(self, name, iso=None):
        require(self.proc is None or self.proc.poll() is not None, "already running")
        self.monitor.unlink(missing_ok=True)
        self.terminal_events = []
        require((name == "live" and iso is not None and iso == self.bound_iso)
                or (name == "installed" and iso is None), "unbound boot request")
        disks = [self.disk, self.disposable_other] if iso else [self.disk]
        for disk in disks:
            require(disk.parent == self.work and disk.resolve() == disk and disk.is_file()
                    and disk.stat().st_nlink == 1, "unsafe virtual disk")
            meta = json.loads(subprocess.check_output(["qemu-img","info","--output=json","-f","qcow2",str(disk)],
                                                      timeout=12))
            require(meta["format"] == "qcow2" and "backing-filename" not in meta
                    and meta["virtual-size"] == (48*GIB if disk == self.disk else self.secondary_bytes),
                    "unexpected image or backing chain")
        require(self.work.parent == Path("/tmp") and all(d.resolve() == d and d.parent == self.work and
                d.is_file() and d.stat().st_nlink == 1 for d in disks), "unsafe disk")
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", str(self.memory),
               "-smp", "4", "-vga", "std", "-display", "none", "-nic", "none", "-no-reboot",
               "-device", "qemu-xhci", "-device", "usb-tablet", "-qmp", f"unix:{self.monitor},server=on,wait=off",
               "-drive", f"file={disks[0]},if=none,format=qcow2,id=prepart",
               "-device", "virtio-blk-pci,drive=prepart,serial=MINGPREPART",
               *self.flags,
               "-serial", f"file:{self.work}/{name}.serial"]
        if getattr(self,"input_probe",False):
            require(name=="live" and iso is not None and self.report["source"]["input_probe_sha256"],
                    "input diagnostics only on bound live remaster")
            cmd[cmd.index("qemu-xhci")] = "qemu-xhci,id=qa-ctrl"
            cmd.extend(["-smbios", "type=1,manufacturer=QEMU,product=MingQAForm",
                        "-chardev", f"socket,id=qa-form,path={self.work}/focus.sock,server=on,wait=off",
                        "-device", "isa-serial,index=1,chardev=qa-form"])
        if iso is not None:
            cmd.extend(["-drive", f"file={disks[1]},if=none,format=qcow2,id=secondary",
                        "-device", "virtio-blk-pci,drive=secondary,serial=MINGSECOND",
                        "-cdrom",str(iso),"-boot","order=d"])
        else:
            cmd.extend(["-boot","order=c"])
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
        for _ in range(100):
            if self.monitor.exists():
                break
            self.alive()
            time.sleep(.1)
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(15)
        self.alive()
        self.sock.connect(str(self.monitor))
        self.stream = self.sock.makefile("rwb")
        require("QMP" in json.loads(self.stream.readline()), "unexpected monitor")
        self.call("qmp_capabilities")
        attached = [v["inserted"] for v in self.call("query-block") if "inserted" in v]
        writable = {Path(d["file"]): d["image"]["virtual-size"] for d in attached if not d["ro"] and d["drv"]=="qcow2"}
        wanted = {self.disk: 48*GIB}
        if iso:
            wanted[self.disposable_other] = self.secondary_bytes
        require(len(attached) == 2 + len(wanted) + int(iso is not None) and writable == wanted
                and (iso is None or any(d["file"] == str(iso) and d["ro"] for d in attached))
                and self.call("query-kvm")["enabled"], "unexpected attachment")
        self.report[name + "_media"] = dict(primary_bytes=writable[self.disk],
                                            secondary_bytes=writable.get(self.disposable_other),
                                            writable_secondary=bool(iso), kvm=True, firmware=self.firmware,
                                            nic="none", live_iso=iso is not None)

    def key(self, chord):
        # Explicit release avoids QEMU's send-key timer merging adjacent identical keys.
        keys = [dict(type="qcode",data=key) for key in chord.split("+")]
        for state, sequence in ((True,keys),(False,reversed(keys))):
            self.call("input-send-event",events=[dict(type="key",data=dict(down=state,key=key)) for key in sequence])
            time.sleep(.09)


def image(vm, name):
    with Image.open(vm.capture(name)) as f:
        require(f.size == (1280, 800), "unexpected display geometry")
        return f.convert("RGB")


def find(vm, name, expression, bounds=(325, 110, 1050, 650), lang="chi_sim+eng", wait=22):
    # Recognize the actual visible row. A missing or ambiguous control
    # fails without sending any GUI input.
    t = time.monotonic() + wait
    while time.monotonic() < t:
        im = image(vm, name)
        for psm in (11, 6):
            raw = ocr(im, bounds, lang, psm, 3, True)
            lines = {}
            for row in csv.DictReader(io.StringIO(raw), delimiter="\t", quoting=csv.QUOTE_NONE):
                if row.get("text"):
                    lines.setdefault(tuple(row[key] for key in ("block_num", "par_num", "line_num")), []).append(row)
            found = []
            for line in lines.values():
                chars = [(c, row) for row in line for c in row["text"] if not c.isspace()]
                text = "".join(c for c, _ in chars)
                hit = re.search(expression, text, flags=re.I)
                if hit:
                    rows = [row for c, row in chars[hit.start():hit.end()]]
                    l = min(int(row["left"]) for row in rows)
                    z = max(int(row["left"])+int(row["width"]) for row in rows)
                    top = min(int(row["top"]) for row in rows)
                    b = max(int(row["top"])+int(row["height"]) for row in rows)
                    found.append((bounds[0]+(l+z)//6, bounds[1]+(top+b)//6))
            if len(found) == 1:
                return found[0]
        time.sleep(.8)
    raise RuntimeError("visible control not identified: " + name)


def forward_button(vm, name, expression=r"Next|Nex|下一步", wait=22):
    deadline = time.monotonic()+wait
    while time.monotonic()<deadline:
        img = image(vm,name)
        bounds, count = color(img,(944,611,1046,656),(8,115,88),4)
        if 2100 < count < 3100 and 78 <= bounds[2]-bounds[0] <= 87 and 28 <= bounds[3]-bounds[1] <= 35:
            for lang in ("eng","chi_sim+eng"):
                label = ocr(img,bounds,lang,7,5)
                if re.search(expression,label,re.I):
                    return (bounds[0]+bounds[2])//2,(bounds[1]+bounds[3])//2
        time.sleep(.8)
    raise RuntimeError("enabled forward button not identified: "+name)


def go(vm, wanted):
    vm.wait("live-" + wanted, r"选择安装方式|选择安装位置", 120)
    origin = location(image(vm, "live-" + wanted))
    require(mode(image(vm, "live-" + wanted), origin) == "empty", "initial mode preselected")
    x,y = origin
    vm.click(x+495, y+(267 if wanted == "preserve" else 364))
    for _ in range(8):
        time.sleep(.55)
        current = mode(image(vm, "mode-" + wanted), origin)
        if current == wanted:
            break
    else:
        raise RuntimeError("wrong installer card")
    vm.click(x+828,y+548)
    vm.wait("choice-" + wanted, r"选择存储|选择储存|引导加载程序|抹除磁盘|手动分区|设备|/dev/vd", 45, 1)


def show_manual_table(vm):
    go(vm, "preserve")
    item = find(vm, "manual-action", r"手动分区|Manualpartitioning", (325,105,1010,555))
    vm.click(*item)
    button = forward_button(vm, "manual-next")
    vm.click(*button)
