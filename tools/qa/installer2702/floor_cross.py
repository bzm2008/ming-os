"""Old RC3 → trusted official 27.0.1, real A/B at 28 GiB. Private test only."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from floor import Lab, GIB, BASE, ab_probe, guestfs, image_size, run, require, shutdown
from floor_ota import proof
from manual import PINS


def old_layout(vm):
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.add_drive_opts(str(vm.disk),readonly=1,format="qcow2")
        g.launch()
        [disk] = g.list_devices()
        want = "msdos" if vm.firmware=="bios" else "gpt"
        require(g.blockdev_getsize64(disk)==28*GIB and g.part_get_parttype(disk)==want,"bad source installation")
        system = []
        for part in g.list_partitions():
            if g.vfs_type(part)!="ext4":
                continue
            g.mount_ro(part,"/")
            if g.is_file("/etc/ming-update/slots.json"):
                system.append(json.loads(g.read_file("/etc/ming-update/slots.json")))
                require(g.read_file("/etc/ming-ota-slot").strip()==b"A","wrong active slot")
                require(g.read_file("/etc/ming-version").strip()==b"27.0.0-rc.3","wrong source release")
            g.umount_all()
        [slots] = system
        rows = {part["part_num"]:part for part in g.part_list(disk)}
        out = {}
        for label, spec in (("boot",slots["boot"]),("root_a",slots["slots"]["A"]),("root_b",slots["slots"]["B"]),("home",slots["home"])):
            part = g.findfs_uuid(spec["uuid"])
            size = rows[g.part_to_partnum(part)]["part_size"]
            minsize = {"boot":1,"root_a":10,"root_b":10,"home":6}[label]*GIB
            require(g.part_to_dev(part)==disk and size>=minsize,"unsafe source layout")
            out[label] = dict(uuid=spec["uuid"], part_size=size, min_size=minsize)
        return out
    finally:
        g.close()


def main():
    temp, firmware = Path(sys.argv[1]), sys.argv[2]
    require(__debug__ and sys.flags.isolated and os.geteuid()==0 and sys.platform=="linux"
            and socket.if_nameindex()==[(1,"lo")] and Path("/dev/kvm").is_char_device()
            and temp==Path("/home/runner/work/_temp") and temp.resolve()==temp and os.environ.get("CI")=="true"
            and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("GITHUB_REF")=="refs/heads/dot/2702-installer-20261231" and firmware in ("bios","uefi"),
            "host boundary")
    tag= PINS["rc3"]
    os.environ["CANDIDATE_SHA"]=tag[1]
    iso=run.verified_iso(temp/"rc3")
    src=json.loads((iso.parent/"build.json").read_bytes())
    require(src["iso_sha256"]==tag[2] and iso.stat().st_size==tag[3] and src["version"]=="27.0.0-rc.3","unexpected RC3")
    out=temp/"floor-cross-results"
    out.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="ming27-cross-floor-") as tmp:
        work=Path(tmp)
        private=work/"private"
        private.mkdir(mode=0o700)
        vm=Lab(work,private,firmware)
        vm.capacity,vm.disk_gib,vm.refused=28*GIB,"28",False
        vm.report=dict(passed=False,firmware=firmware,active_a_source=src,capacity_bytes=vm.capacity,
                       lab=dict(qa_only=True,base_iso_sha256=BASE), scope="exact RC3 into exact 27.0.1; no network")
        try:
            vm.disk.unlink()
            subprocess.run(["qemu-img","create","-f","qcow2",str(vm.disk),str(vm.capacity)],check=True,timeout=15)
            require(image_size(vm.disk)==vm.capacity,"unintended rounding")
            with patch.object(ab_probe,"exercise_apps",shutdown):
                run.exercise(vm,iso,1)
            require(vm.report.get("disk_only_login") and vm.report.get("shut_down_cleanly"),"missing installed source boot")
            vm.report["layout"]=old_layout(vm)
            proof(vm,temp/"media",source_version=src["version"],user="mingtester")
            vm.report["passed"]=vm.report["ota"]["passed"]
        except Exception as err:
            vm.report["error"]=str(err)
            raise
        finally:
            vm.stop()
            for item in ("partition","layout","summary","finished","desktop"):
                f=private/(item+".png")
                if f.is_file():
                    (out/f.name).write_bytes(f.read_bytes())
            (out/"report.json").write_text(json.dumps(vm.report,indent=2)+"\n")


if __name__=="__main__":
    main()
