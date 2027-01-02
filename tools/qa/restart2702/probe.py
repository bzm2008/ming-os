"""Watch Calamares Finish -> guest reset -> default boot. No host disks or network."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]/'vm27'))
sys.path.insert(0, str(HERE))
from PIL import Image
import initial_owner
import run
from update_fixture import appliance, require

BASE = ("52952548523", "5669ed59e2f33d0004cc076e3dfb1892e824be9c",
        "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488)
NEW_PATCH = os.environ.get("TEST_BUILT_2703") == "1"
BRANCH = "refs/heads/codex/ming-os-27-0-3" if NEW_PATCH else "refs/heads/codex/ming-os-27-0-2"
EMPTY = "26cc429fa5bf6b75edc29fb751102225edc24e36088f6a9589abfb8fd0be71a9"
CHECKBOX = (685,416,782,442)


def crop_hash(im, bounds):
    return hashlib.sha256(im.convert("RGB").crop(bounds).tobytes()).hexdigest()


def save(vm, stage):
    vm.report["stage"] = stage
    with (vm.out/"restart-report.tmp").open("w") as f:
        json.dump(vm.report, f, indent=2)
    (vm.out/"restart-report.tmp").replace(vm.out/"restart-report.json")
    print("Observed restart stage", stage, flush=True)


def firmware_order(vm):
    if vm.firmware != "uefi":
        return None
    from virt.firmware.varstore import autodetect
    path=vm.work/"nvram.fd"
    require(path.resolve(strict=True)==path and path.is_file() and vm.proc.poll()==0,"bad variable store")
    slots=autodetect.open_varstore(str(path)).get_varlist()
    raw=bytes(slots["BootOrder"].data)
    require(2<=len(raw)<=1024 and len(raw)%2==0,"misaligned boot order")
    order=list(struct.unpack("<"+"H"*(len(raw)//2),raw))
    paths={int(k[4:],16):bytes(slots[k].data) for k in slots if re.fullmatch("Boot[0-9A-F]{4}",k)}
    shim=r"\EFI\Ming_OS\shimx64.efi".encode("utf-16le").lower()
    matches=sorted(key for key,entry in paths.items() if shim in entry.lower() and
                   len(entry)>8 and struct.unpack_from("<I",entry)[0]&1)
    return dict(boot_order=order,active_shim_entries=matches,shim_first=order[0] in matches,
                missing_entries=[k for k in order if k not in paths],
                pending_once="BootNext" in slots)


class Machine(run.VM):
    def boot(self, name, iso=None):
        require((name in ("live","installed") or
                 name=="session-2702" and os.environ.get("TEST_BUILT_2702")=="1")
                and (name=="live")==bool(iso)
                and self.disk==self.work/"disposable.qcow2" and self.work.parent==Path("/tmp"),
                "unexpected test VM")
        popen=run.subprocess.Popen
        def launch(cmd, *args, **kw):
            require(cmd[0]=="qemu-system-x86_64" and cmd[cmd.index("-nic")+1]=="none"
                    and cmd[-2:]==["-boot","order=d" if iso else "order=c"]
                    and "-no-reboot" in cmd and not any("bootindex=" in a for a in cmd),
                    "wrong boot parameters")
            # Never set BootOrder on behalf of the installer. The Live ISO
            # gets one optical boot. The installed disk has no firmware override.
            extra = []
            if name == "session-2702":
                require(not iso and "-smbios" not in cmd and self.memory == 2048,
                        "wrong session VM")
                extra = ["-smbios", "type=1,manufacturer=QEMU,product=Ming2702QA,version=desktop"]
            return popen(cmd[:-2]+extra+(["-boot","once=d"] if iso else []), *args, **kw)
        with patch.object(run.subprocess,"Popen",launch):
            super().boot(name,iso)
        require(self.call("query-kvm")["enabled"] and self.proc.args.count("-cdrom")==int(bool(iso)),
                "KVM or media mismatch")
        if not iso:
            require("-boot" not in self.proc.args and "-kernel" not in self.proc.args,
                    "unexpected boot selection")


def finish(vm,secret,cycles):
    require(cycles==1 and vm.fresh_owner and vm.size==(1280,800)
            and not (vm.out/"account.png").exists(), "non-guided path")
    save(vm,"success-page")
    time.sleep(1)
    with Image.open(vm.capture("restart-empty")) as raw:
        im=raw.convert("RGB")
    require(crop_hash(im,CHECKBOX)==EMPTY,"unreviewed restart checkbox")
    vm.click(698,430)
    from interaction_gui import move
    move(vm,930,526)
    time.sleep(.9)
    with Image.open(vm.capture("restart-selected")) as raw:
        after=raw.convert("RGB")
    changes=sum(a!=b for a,b in zip(im.crop((692,424,705,437)).getdata(),
                                    after.crop((692,424,705,437)).getdata()))
    require(changes>=10 and crop_hash(im,(705,416,783,444))==crop_hash(after,(705,416,783,444)),
            "unchecked restart")
    vm.report.update(checkbox_delta=changes,checked_restart=True,extra_keys=0)
    save(vm,"restart-selected")
    start=time.monotonic()
    vm.click(1103,633)
    for due in (1,4,10,20,45,75,110,148):
        try:
            vm.proc.wait(timeout=max(.1,start+due-time.monotonic()))
            break
        except run.subprocess.TimeoutExpired:
            if vm.proc.poll() is None:
                try:
                    vm.capture("pending-"+str(due))
                except (RuntimeError, OSError):
                    if vm.proc.poll() is None:
                        vm.proc.wait(timeout=2)
    vm.report["seconds"]=round(time.monotonic()-start,3)
    save(vm,"reset-observation")
    require(vm.proc.poll()==0,"no guest reset")
    events=list(vm.terminal_events)
    for line in vm.stream:
        event=json.loads(line)
        if event.get("event") in ("RESET","SHUTDOWN"):
            events.append(event)
    vm.report["events"]=events
    run.finish_power_monitor(vm,"reboot",events)
    vm.report["guest_reset"]=True
    vm.report["after_install"]=firmware_order(vm)
    save(vm,"boot-without-override")
    vm.boot("installed")
    require(json.loads((vm.out/"installed-media.json").read_bytes())["drives"]==
            [dict(name="disposable.qcow2",type="qcow2",readonly=False)],"not disk only")
    run.signin(vm,secret,True)
    vm.report.update(disk_only_login=True,no_firmware_keys=True)
    save(vm,"default-login")
    run.normal_power(vm,"shutdown")
    vm.report["after_cold_boot"]=firmware_order(vm)
    with appliance(vm,True) as (g,identity):
        device,=g.list_devices()
        sector=g.pread_device(device,512,0)
        require(len(sector)==512 and sector[510:]==b"\x55\xaa","sector zero")
        entries=[dict(active=sector[n],kind=sector[n+4],lba=struct.unpack_from("<I",sector,n+8)[0])
                 for n in range(446,510,16)]
        mode=json.loads(g.read_file("/etc/ming-update/install-mode.json"))["mode"]
        table=g.part_get_parttype(device)
        require(identity==vm.report["build"],"disk identity")
        starts = [row['part_start'] for row in g.part_list(device)]
        aligned = bool(starts) and all(start > 0 and start % 4096 == 0 for start in starts)
        vm.report.update(partition_starts_bytes=starts, aligned_4k=aligned,
                         installer_mode=mode,table=table,sector0=entries,
                         mbr_grub=b"GRUB" in sector[:446])
        save(vm,"boot-path")
        if os.environ.get("TEST_BUILT_2702") == "1":
            require(aligned, "unaligned fresh layout")
        if vm.firmware=="bios":
            require(mode=="legacy_mbr" and table=="msdos" and all(row["kind"]==131 for row in entries)
                    and vm.report["mbr_grub"],"unexpected MBR path")
        else:
            require(mode=="blank_ab" and table=="gpt" and entries[0]["kind"]==238
                    and vm.report["after_install"]["active_shim_entries"],"unexpected UEFI path")
    vm.report["passed"]=True
    save(vm,"verified")
    # Keep the old-image restart witness and the first boot evidence intact.
    if os.environ.get("TEST_BUILT_2702")=="1":
        import session_host
        try:
            session_host.exercise(vm,secret)
        except Exception:
            # The separate runner already wrote the bounded session report.
            raise SystemExit(1) from None


def main():
    temp=Path("/home/runner/work/_temp")
    require(sys.flags.isolated and __debug__ and os.geteuid()==0 and sys.platform=="linux"
            and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("GITHUB_REF")==BRANCH
            and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and socket.if_nameindex()==[(1,"lo")] and Path("/dev/kvm").is_char_device(),"CI guest only")
    fw=sys.argv[1]
    require(fw in ("bios","uefi") and temp.resolve(strict=True)==temp,"wrong scope")
    media=temp/"media"
    build=json.loads((media/"build.json").read_bytes())
    profile=json.loads((media/"profile.json").read_bytes())
    row=(str(profile["run"]),build["source_commit"],build["iso_sha256"],build["iso_size"])
    if os.environ.get("TEST_BUILT_2702")=="1":
        require(row[:2]==(os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"])
                and build["version"]==("27.0.3" if NEW_PATCH else "27.0.2"),"unbound development build")
    else:
        require(row==BASE and build["version"]=="27.0.1","wrong stock image")
    os.environ["CANDIDATE_SHA"]=row[1]
    iso=run.verified_iso(media)
    require(initial_owner.detect(iso),"old wizard")
    out=temp/("restart-"+fw)
    out.mkdir()
    shutil.copyfile(media/"build.json",out/"build.json")
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="ming27-") as d:
        vm=Machine(Path(d),out,fw,2048)
        vm.metrics=vm.extended=vm.interaction_check=vm.observe_display=False
        vm.performance_check=None
        vm.report=dict(build=build,firmware=fw,image_run=row[0],test_commit=os.environ["GITHUB_SHA"],
                       test_run=os.environ["GITHUB_RUN_ID"],network=False,physical=False,passed=False)
        save(vm,"install")
        try:
            with patch.object(run,"cold_boot",finish):
                run.exercise(vm,iso,1)
        except Exception as error:
            vm.report["error"]=dict(kind=type(error).__name__,
                trace=[[Path(f.filename).name,f.lineno] for f in traceback.extract_tb(error.__traceback__)[-6:]])
            save(vm,vm.report["stage"])
            raise SystemExit(1) from None
        finally:
            vm.stop()


if __name__=="__main__":
    main()
