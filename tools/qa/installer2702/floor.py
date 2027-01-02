"""Byte-exact offline fresh-install gates for a pinned remaster or the exact same-run ISO."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from unittest.mock import patch

import guestfs
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "vm27"))
sys.path.insert(0, str(HERE))
import ab_probe
from media import media, installed
import initial_owner
import run
from installer_view import disk_option
from update_fixture import require
from update_gui import ocr

GIB = 1024**3
MIB = 1024**2
CASES_2703 = {"25.99": (2599*GIB//(100*512)*512, "25"), "26": (26*GIB, "26"),
              "retail28": (28_000_000_000, "26")}
CASES = {"27.99": (2799*GIB//(100*512)*512, "27"), "28": (28*GIB, "28"),
         "retail32": (32_000_000_000, "29"), "32": (32*GIB, "32"), "48": (48*GIB, "48")}


class Refused(Exception):
    pass


class Lab(run.VM):
    ab_check = "floor-qa"
    resume_check = metrics = extended = False
    performance_check = compat_check = None

    def boot(self, name, iso=None):
        require(self.work.parent == Path("/tmp") and self.disk.resolve() == self.disk and self.disk.stat().st_nlink == 1,
                "unsafe disk")
        super().boot(name, iso)
        items = [v["inserted"] for v in self.call("query-block") if "inserted" in v]
        items = [d for d in items if not d["file"].endswith(".fd")]
        want = [(str(self.disk), self.capacity, False)] + ([(str(iso), iso.stat().st_size, True)] if iso else [])
        require(sorted((r["file"], r["image"]["virtual-size"], r["ro"]) for r in items)==sorted(want)
                and self.call("query-kvm")["enabled"], "incorrect virtual attachment")
        self.report["exact_capacity_checked_by_qmp"] = True
        self.report[name+"-media"] = dict(disk_bytes=self.capacity, live_iso=bool(iso), kvm=True, nic="none")

    def wait(self, name, pattern, timeout=100, interval=3):
        if name == "partition":
            if self.refused:
                super().wait(name, rf"扩容虚拟硬盘|尚未更改磁盘|目标磁盘太小|至少需要{self.minimum_gib}", 42, 1)
                with Image.open(self.capture("refused")) as frame:
                    text = "".join(ocr(frame, (284,48,1130,606), "chi_sim+eng", p, 3) for p in (6,11))
                    require(re.search(rf"(?<![0-9]){self.minimum_gib}Gi[B8]", text, re.I), "wrong floor displayed")
                    try:
                        disk_option(frame.convert("RGB"))
                    except RuntimeError:
                        self.report["erase_control_hidden"] = True
                    else:
                        raise RuntimeError("erase control visible on a blocked disk")
                self.report["refused_before_account"] = not (self.out/"account.png").exists()
                raise Refused()
            pattern = r"/dev/vda|抹除磁盘|" + self.disk_gib + r"[.,]\d\dGiB"
            baseline = super().wait(name, pattern, timeout, interval)
            # The VM has exactly one permitted writable disk, and boot()
            # already checked its virtual size byte-for-byte via QMP. Do
            # not infer a boundary from OCR of rounded/localized GiB text.
            require(self.report["live-media"]["disk_bytes"] == self.capacity, "capacity not bound")
            with Image.open(self.capture("size-selector")) as view:
                disk_option(view.convert("RGB"))
            # The existing install helper still validates /dev/vda again
            # on the actual graphical erase summary before confirming.
            # Pass the verified QMP identity as supplementary input to the
            # shared whole-disk helper. This is never recorded as OCR proof.
            return baseline + " QMP:/dev/vda " + self.disk_gib + "GiB"
        return super().wait(name, pattern, timeout, interval)


def check_no_writes(vm):
    # Blank-to-blank comparison cannot reveal a write of zeros. Freeze the
    # vCPUs first and check the attached guest disk's QMP counters as well.
    vm.call("stop")
    require(vm.call("query-status")["status"] == "paused", "could not freeze rejected VM")
    disk, = [d for d in vm.call("query-block") if d.get("inserted", {}).get("file") == str(vm.disk)]
    stats, = [row["stats"] for row in vm.call("query-blockstats") if row.get("device") == disk["device"]]
    counters = {key: stats[key] for key in ("wr_bytes", "wr_operations", "unmap_operations",
                                           "failed_wr_operations", "invalid_wr_operations")}
    vm.report["write_counters"] = counters
    require(all(type(n) is int and n == 0 for n in counters.values()), "unexpected writes to rejected disk")


def image_size(path):
    return json.loads(subprocess.check_output(["qemu-img","info","--output=json",str(path)], timeout=15))["virtual-size"]


def shutdown(vm, secret):
    vm.test_secret = secret
    vm.report["disk_only_login"] = True
    run.normal_power(vm, "shutdown")
    vm.report["shut_down_cleanly"] = vm.proc.poll()==0


def read_layout(vm, receipt):
    require(vm.proc.poll() is not None, "disk in use")
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.add_drive_opts(str(vm.disk),readonly=1,format="qcow2")
        g.launch()
        disk, = g.list_devices()
        require(g.blockdev_getsize64(disk) == vm.capacity, "guest disk size changed")
        table = g.part_get_parttype(disk)
        require(table == ("msdos" if vm.firmware=="bios" else "gpt"), "wrong partition table")
        raw = g.pread_device(disk, 512, 0)
        require(raw[510:] == b"\x55\xaa", "partition signature")
        begin = 0
        partitions = g.part_list(disk)
        vm.report["partition_alignment"] = [
            dict(start_bytes=item["part_start"], aligned_4k=item["part_start"] % 4096 == 0,
                 aligned_1m=item["part_start"] % MIB == 0) for item in partitions]
        inventory = {}
        for device, part in zip(g.list_partitions(), partitions, strict=True):
            begin_i, end = part["part_start"], part["part_end"]
            require(begin <= begin_i < end < vm.capacity and begin_i % 512 == 0, "overlap or non-sector boundary")
            begin = end+1
            kind = g.vfs_type(device)
            value = dict(part, fs=kind, device=device)
            if kind in ("ext4", "vfat"):
                uuid = g.vfs_uuid(device)
                require(uuid and uuid not in inventory, "duplicate filesystem ID")
                value["uuid"] = uuid
                inventory[uuid] = value
        volumes = [v for v in inventory.values() if v["fs"]=="ext4"]
        require(len(volumes)==4 and len(partitions)==(4 if table=="msdos" else 6), "missing filesystem")
        require((table != "msdos" or all(g.part_get_mbr_id(disk,n)==0x83 for n in range(1,5))), "invalid BIOS primaries")
        systems = []
        for vol in volumes:
            g.mount_ro(vol["device"],"/")
            props = g.statvfs("/")
            vol.update(fs_size=props["frsize"]*props["blocks"], fs_used=props["frsize"]*(props["blocks"]-props["bfree"]),
                       user_avail=props["frsize"]*props["bavail"], root_avail=props["frsize"]*props["bfree"])
            if g.is_file("/etc/ming-update/slots.json"):
                systems.append((vol, json.loads(g.read_file("/etc/ming-update/slots.json"))))
                expected = json.loads(g.read_file("/etc/ming-update/install-mode.json"))
                require(expected["mode"]==("legacy_mbr" if table=="msdos" else "blank_ab"), "wrong mode")
                require(f"整盘安装至少需要 {vm.minimum_gib} GiB".encode() in
                        g.read_file("/usr/local/lib/ming-os/ming_install27.py"), "wrong installed capacity label")
                vm.report["installed_build_id"] = installed(g, receipt)
            g.umount_all()
        (running, slots), = systems
        boot, a, b, home = [inventory[item["uuid"]] for item in (slots["boot"], slots["slots"]["A"], slots["slots"]["B"], slots["home"])]
        require(a is running and len({v["device"] for v in (boot,a,b,home)})==4, "slot bound incorrectly")
        require(boot["part_size"]>=GIB and a["part_size"]>=10*GIB and b["part_size"]>=10*GIB
                and home["part_size"]>=vm.home_minimum, "partition floors")
        g.mount_ro(a["device"], "/")
        g.mount_ro(boot["device"], "/boot")
        g.mount_ro(home["device"], "/home")
        require(g.is_file("/home/ming/.config/ming-os/oobe-account-done"), "independent home")
        cfg = g.read_file("/boot/grub/grub.cfg")
        require(b"boot=live" not in cfg and all(slots["slots"][ch]["uuid"].encode() in cfg for ch in "AB"),"GRUB binding")
        payload = []
        for name in ("vmlinuz", "initrd.img"):
            x,y = [f"/boot/ming-slots/{slot}/{name}" for slot in "AB"]
            require(g.checksum("sha256",x)==g.checksum("sha256",y), "unequal boot payload")
            payload.append(g.filesize(x))
        expanded = receipt["expanded_bytes"]
        expected_root = expanded + max(GIB,expanded//10)
        require(b["fs_size"]>expected_root, "inactive filesystem below actual image staging floor")
        staging = receipt["iso_bytes"]+512*MIB
        require(a["user_avail"] >= staging and boot["root_avail"] > sum(payload), "staging reserve absent")
        efi = None
        if table=="gpt":
            efi, = [v for v in inventory.values() if v["fs"] == "vfat"]
            require(efi["part_size"]>=512*MIB, "ESP smaller than 512 MiB")
            require(g.part_get_gpt_type(disk,efi["part_num"]).lower()=="c12a7328-f81f-11d2-ba4b-00a0c93ec93b", "wrong ESP")
            g.mount_ro(efi["device"], "/boot/efi")
            require(g.is_file("/boot/efi/EFI/BOOT/BOOTX64.EFI") and g.is_file("/boot/efi/EFI/Ming_OS/grubx64.efi"), "EFI boot chain missing")
        else:
            require(b"GRUB" in raw[:446], "wrong BIOS boot code")
        vm.report["layout"] = dict(table=table, boot=boot, root_a=a, root_b=b, home=home, esp=efi,
            root_headroom_after_staging_reserve=a["user_avail"]-staging, stage_guard_bytes=expected_root,
            boot_payload_bytes=sum(payload), boot_headroom_after_next_payload=boot["root_avail"]-sum(payload),
            tested_iso_bytes=receipt["iso_bytes"], inactive_post_upgrade_usage_measured=False, staging_observation="fresh free space; not OTA execution")
    finally:
        g.close()


def main():
    temp, firmware, case = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    require(len(sys.argv)==5 and firmware in ("bios","uefi"), "unknown firmware")
    scope = sys.argv[4]
    iso, receipt = media(temp, scope)
    modern = receipt["version"] == "27.0.3"
    cases = CASES_2703 if modern else CASES
    require(case in cases, "unexpected capacity for verified media")
    proof = temp/"floor-results"/firmware/case
    proof.mkdir(parents=True,mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="ming27-floor-") as folder:
        work = Path(folder)
        private = work/"private"
        private.mkdir(mode=0o700)
        vm = Lab(work,private,firmware)
        vm.capacity,vm.disk_gib = cases[case]
        vm.minimum_gib = 26 if modern else 28
        vm.home_minimum = (4 if modern else 6) * GIB
        vm.refused = vm.capacity < vm.minimum_gib * GIB
        vm.report = dict(passed=False, firmware=firmware, capacity_bytes=vm.capacity,
                         guided_minimum_bytes=vm.minimum_gib*GIB, home_minimum_bytes=vm.home_minimum,
                         virtual_only=True, geometry_assumption="512-byte sector QEMU virtio", lab=receipt)
        try:
            require(work.parent == Path("/tmp") and work.resolve()==work and vm.disk.parent==work
                    and vm.disk.is_file() and vm.disk.resolve()==vm.disk and vm.disk.stat().st_nlink==1,
                    "not a private regular image")
            vm.disk.unlink()
            subprocess.run(["qemu-img","create","-f","qcow2",str(vm.disk),str(vm.capacity)],check=True,timeout=15)
            require(image_size(vm.disk)==vm.capacity,"unintended rounding")
            # The QA remaster has no release manifest; independently verify
            # and use the immutable original's owner flow, which is unchanged.
            with patch.object(ab_probe,"exercise_apps",shutdown):
                if scope == "remaster":
                    with patch.object(initial_owner,"detect",lambda disc: disc==iso):
                        run.exercise(vm,iso,1)
                else:
                    run.exercise(vm,iso,1)
            require(not vm.refused and vm.report.get("disk_only_login") and vm.report.get("shut_down_cleanly"),"unexpected outcome")
            read_layout(vm,receipt)
            vm.report["functional_layout_passed"] = True
            # 1 MiB is reported independently. A sub-4-KiB start fails the
            # geometry gate without suppressing the actual login and layout.
            require(all(row["aligned_4k"] for row in vm.report["partition_alignment"]), "4KiB alignment")
            if case=="28" and scope=="remaster":
                from floor_ota import proof as ota_proof
                ota_proof(vm,temp/"media")
                require(vm.report["ota"]["passed"],"staging and recovery unavailable")
            vm.report["passed"] = True
        except Refused:
            if modern:
                check_no_writes(vm)
            vm.stop()
            blank = work/"blank.qcow2"
            subprocess.run(["qemu-img","create","-f","qcow2",str(blank),str(vm.capacity)],check=True,timeout=15)
            subprocess.run(["qemu-img","compare","-f","qcow2","-F","qcow2",str(blank),str(vm.disk)],check=True,timeout=95)
            require(vm.report["refused_before_account"] and vm.report["erase_control_hidden"], "early guard not proven")
            vm.report["passed"] = vm.report["disk_identical_to_blank"] = True
        except Exception as exc:
            vm.report["error"] = type(exc).__name__ + ": " + str(exc)
            raise
        finally:
            vm.stop()
            names = ("partition","size-selector","layout","summary","refused","finished","desktop")
            for name in names:
                f = private/(name+".png")
                if f.is_file():
                    (proof/f.name).write_bytes(f.read_bytes())
            (proof/"report.json").write_text(json.dumps(vm.report,indent=2)+"\n")


if __name__=="__main__":
    main()
