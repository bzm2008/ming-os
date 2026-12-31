"""Black-box prepartitioned ext4 discovery. Deliberately stops before any writes."""
import csv
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import traceback

import guestfs
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "vm27"))
import run
from installer_view import location, mode
from update_fixture import require
from update_gui import color, ocr

PINS = {
    "rc3": ("52245909844", "840c035ac465630abb3e45ed395cd2292239c8bb", "83c3a882c04bce82d7240f577bceb927eeb97e04679dba4ba6710244879ad3ad", 1859053568),
    "release": ("52952548523", "5669ed59e2f33d0004cc076e3dfb1892e824be9c", "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488),
}
GIB = 1024**3
MIB = 1024**2


def host(args, timeout=120):
    return subprocess.run(args, check=True, stdin=subprocess.DEVNULL, timeout=timeout)


def fixture(vm, populate=None):
    # Deactivate all guestfs mounts before launch. Only files in our own
    # freshly created 0700 lab directory can be opened as block devices.
    base, other = vm.work / "base.qcow2", vm.work / "other-base.qcow2"
    host(["qemu-img", "create", "-f", "qcow2", str(base), "48G"])
    host(["qemu-img", "create", "-f", "qcow2", str(other), "64M"])
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.add_drive_opts(str(base), format="qcow2")
        g.add_drive_opts(str(other), format="qcow2")
        g.launch()
        disk, data = g.list_devices()
        require([g.blockdev_getsize64(dev) for dev in (disk, data)] == [48*GIB, 64*MIB], "fixture capacity")
        sector = g.blockdev_getss(disk)
        boundary = [x*MIB//sector for x in (1, 513, 6657, 27137, 35329)]
        g.part_init(disk, "gpt")
        for start, end in zip(boundary, boundary[1:]):
            g.part_add(disk, "p", start, end-1)
        g.part_set_gpt_type(disk, 1, "C12A7328-F81F-11D2-BA4B-00A0C93EC93B")
        g.part_disk(data, "mbr")
        volumes = g.list_partitions()
        require(len(volumes) == 5, "fixture partition count")
        for i, (kind, label, name) in enumerate([
            ("vfat", "OLDBOOT", "firmware"), ("ext4", "OLDLINUX2702", "old-os"),
            ("ext4", "ROOTQA2702", "destination"), ("ext4", "OLDDATA2702", "same-disk-data"),
            ("ext4", "SECONDARYQA", "other-disk-data"),
        ]):
            p = volumes[i]
            if i < 4:
                g.part_set_name(disk, i+1, label)
            g.mkfs(kind, p)
            g.set_label(p, label)
            g.mount(p, "/")
            g.write("/never-touch-" + name, ("offline partition probe " + name + "\n").encode())
            if i == 1:
                g.mkdir("/etc")
                g.write("/etc/os-release", b'NAME="Fixture Linux"\nID=fixture\nPRETTY_NAME="Fixture Linux 1"\n')
            g.umount_all()
        if populate is not None:
            populate(g,volumes,vm.work)
    finally:
        g.close()
    vm.disposable_other = vm.work/"other.qcow2"
    for src, dst in [(base, vm.disk), (other, vm.disposable_other)]:
        require(src.parent == dst.parent == vm.work and not src.is_symlink() and not dst.is_symlink(), "fixture path")
        host(["qemu-img", "convert", "-f", "qcow2", "-O", "qcow2", str(src), str(dst)])
    return base, other


class Lab(run.VM):
    def boot(self, name, iso=None):
        require(self.proc is None or self.proc.poll() is not None, "already running")
        self.monitor.unlink(missing_ok=True)
        self.terminal_events = []
        disks = [self.disk, self.disposable_other]
        require(self.work.parent == Path("/tmp") and all(d.resolve() == d and d.parent == self.work and
                d.is_file() and d.stat().st_nlink == 1 for d in disks), "unsafe disk")
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", str(self.memory),
               "-smp", "4", "-vga", "std", "-display", "none", "-nic", "none", "-no-reboot",
               "-device", "qemu-xhci", "-device", "usb-tablet", "-qmp", f"unix:{self.monitor},server=on,wait=off",
               "-drive", f"file={disks[0]},if=none,format=qcow2,id=prepart",
               "-device", "virtio-blk-pci,drive=prepart,serial=MINGPREPART",
               "-drive", f"file={disks[1]},if=none,format=qcow2,id=secondary",
               "-device", "virtio-blk-pci,drive=secondary,serial=MINGSECOND", *self.flags,
               "-serial", f"file:{self.work}/{name}.serial"]
        if iso is not None:
            cmd.extend(["-cdrom",str(iso),"-boot","order=d"])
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
        require(len(attached)==4+int(iso is not None) and writable == {disks[0]:48*GIB, disks[1]:64*MIB}
                and (iso is None or any(d["file"] == str(iso) and d["ro"] for d in attached))
                and self.call("query-kvm")["enabled"], "unexpected attachment")
        self.report[name + "_media"] = dict(primary_bytes=writable[self.disk], secondary_bytes=writable[self.disposable_other],
                                            writable_secondary=True, kvm=True, firmware=self.firmware, nic="none", live_iso=iso is not None)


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


def guided(vm):
    go(vm, "clean")
    point = find(vm, "guided-existing", r"/dev/vda\b",
                 (470,65,1140,111), "eng")
    require(point is not None, "prepartitioned test disk missing from guided view")
    im = image(vm, "guided-existing")
    words = "".join(ocr(im, (320,110,1130,601), "chi_sim+eng", psm, 2) for psm in (6,11))
    vm.report.update(guided_entered=True,
                     guided_manual_option_visible="手动分区" in words,
                     guided_replace_option_visible=bool(re.search("取代一个分区|替换.*分区|Replaceapartition",words)))
    require(not vm.report["guided_manual_option_visible"], "guided mode unexpectedly exposed manual partitioning")


def show_manual_table(vm):
    go(vm, "preserve")
    item = find(vm, "manual-action", r"手动分区|Manualpartitioning", (325,105,1010,555))
    vm.click(*item)
    button = forward_button(vm, "manual-next")
    vm.click(*button)


def editor(vm, part):
    require(part in (1, 3), "fixture may only open the ESP or synthetic destination")
    root = find(vm, "manual-target", rf"(?:/dev/)?vda{part}", (346,215,448,299), "eng")
    vm.click(*root)
    selected = image(vm, "manual-edit")
    y = {1:225,3:265}[part]
    require(all(r < 100 and 95 < g < 175 and b > 155
                for r,g,b in (selected.getpixel((480,y)),selected.getpixel((760,y)))),
            "target row was not highlighted")
    if part==3:
        vm.report["existing_root_detected"] = True
    # The native tree binds double-click to EditExistingPartitionDialog.
    # Don't depend on OCR of the small translated button beside Delete.
    # The pointer is still on the identified row and two clicks separated
    # by 90 ms fit Qt's native double-click threshold.
    time.sleep(.5)
    for _ in range(2):
        for down in (True,False):
            vm.call("input-send-event",events=[
                {"type":"btn","data":{"button":"left","down":down}}])
            time.sleep(.09)
    vm.wait("existing-root-editor", r"编辑已有分区|编辑现有分区|EditExistingPartition", 20, 1)
    im = image(vm, "existing-root-editor")
    words = "".join(ocr(im, (370,180,910,600), "chi_sim+eng", psm, 2) for psm in (6,11))
    require(bool(re.search("挂载点|MountPoint", words)) and ("ext4" if part==3 else "fat32") in words.lower(),
            "wrong partition editor")
    if part==3:
        vm.report["manual_editor_available"] = True


def manual(vm):
    show_manual_table(vm)
    editor(vm, 3)
    vm.key("esc")


def main():
    output, key = Path(sys.argv[1]), sys.argv[2]
    require(__debug__ and sys.platform=="linux" and os.geteuid()==0 and sys.flags.isolated and key in PINS
            and output==Path("/home/runner/work/_temp") and output.resolve()==output and socket.if_nameindex()==[(1,"lo")]
            and Path("/dev/kvm").is_char_device() and os.environ.get("CI")=="true"
            and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("GITHUB_REF")=="refs/heads/dot/2702-installer-20261231", "host boundary")
    run_id, commit, digest, size = PINS[key]
    os.environ["CANDIDATE_SHA"] = commit
    iso = run.verified_iso(output/"media")
    build = json.loads((output/"media/build.json").read_bytes())
    require((build["source_commit"], build["iso_sha256"], build["iso_size"]) == (commit,digest,size), "not pinned media")
    proof = output/"manual-results"
    proof.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ming27-prepartitioned-") as directory:
        vm = Lab(Path(directory), proof, "uefi")
        vm.report = dict(passed=False, qa_only=True, source=build, source_run=run_id, no_confirmation=True)
        base = other = None
        try:
            base, other = fixture(vm)
            for name, exercise in (("guided", guided), ("manual", manual)):
                vm.boot(name, iso)
                try:
                    exercise(vm)
                finally:
                    vm.stop()
                    vm.stream.close()
                    vm.sock.close()
            vm.report["passed"] = vm.report.get("guided_entered", False) and vm.report.get("manual_editor_available", False)
        except Exception as exc:
            vm.report["error"] = str(exc)
            traceback.print_exc()
        finally:
            vm.stop()
            if base is None or other is None:
                (proof/"report.json").write_text(json.dumps(vm.report,ensure_ascii=False,indent=2)+"\n")
                raise RuntimeError("fixture creation failed")
            for field, blank, disk in (("whole_primary_identical", base, vm.disk), ("non_target_identical", other, vm.disposable_other)):
                check = subprocess.run(["qemu-img", "compare", "-f", "qcow2", "-F", "qcow2", str(blank), str(disk)],
                                       timeout=120, stdin=subprocess.DEVNULL)
                vm.report[field] = check.returncode == 0
            vm.report["passed"] = (vm.report["passed"] and vm.report["whole_primary_identical"]
                                   and vm.report["non_target_identical"])
            (proof/"report.json").write_text(json.dumps(vm.report,ensure_ascii=False,indent=2)+"\n")
    require(vm.report["passed"], "prepartitioned route observation incomplete")


if __name__ == "__main__":
    main()
