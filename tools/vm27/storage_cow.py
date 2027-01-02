"""Writable secondary-disk acceptance. Only newly minted CI image files.

The installer sees writable data drives with their own private qcow2 overlays.
After guest power-off we check the complete logical address space of each one,
including the MBR, post-MBR gap and GPT backup, before cold booting alone.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

import storage_media
from storage_probe import checked, verify_windows
from update_fixture import appliance, require

DEVICES = {
    "blank": "virtio-blk-pci,drive=blank,serial=BlankTest",
    "legacy": "nvme,drive=legacy,serial=ExTest",
    "windows": "usb-storage,drive=windows,serial=WinTest,removable=on",
}


def bounds(vm):
    build = checked(vm, "setup")
    require(vm.cow_check and vm.disk_gib==48 and vm.memory==4096
            and build["profile"]=="release-candidate" and storage_media.extended_diagnostics(build)
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("GITHUB_REF")==("refs/heads/codex/ming-os-27-0-1" if build["version"]=="27.0.1"
                                                 else "refs/heads/codex/ming-os-27-release")
            and not vm.c04_layout_only and not getattr(vm, "compat_check", None),
            "writable exercise requires exact offline release lab")
    return build


def tool(*args):
    return subprocess.check_output(["qemu-img", *map(str,args)], timeout=80,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)


def backing(vm, name):
    require(name in DEVICES, "unexpected test drive")
    path = vm.work/(name+".raw")
    size = (storage_media.EXTENDED_MIB if name=="legacy" else storage_media.SIZES[name])*storage_media.MIB
    storage_media._regular(path, size)
    return path, size


def checked_overlay(vm, name):
    raw, size = backing(vm, name)
    path = vm.work/(name+".qcow2")
    f = path.lstat()
    require(stat.S_ISREG(f.st_mode) and f.st_nlink==1 and f.st_uid==os.geteuid()
            and path.resolve(strict=True)==path, "non-file overlay")
    data = json.loads(tool("info", "--output=json", "-f", "qcow2", path))
    require(data["virtual-size"]==size and data.get("format")=="qcow2"
            and data.get("full-backing-filename")==str(raw)
            and data.get("backing-filename")==str(raw) and data.get("backing-filename-format")=="raw"
            and not data.get("snapshots") and not data["format-specific"]["data"].get("data-file"),
            "ambiguous backing store")
    return path, raw, size


def prepare(vm, args, at):
    bounds(vm)
    require(not hasattr(vm,"original_windows") and not getattr(vm, "cow_prepared", False)
            and args[at:at+4]==["-drive",f"file={vm.disk},if=none,format=qcow2,id=installed",
                               "-device","virtio-blk-pci,drive=installed,serial=MingSystem"],
            "one live boot and an explicitly bound system drive required")
    facts = {}
    vm.original_windows = storage_media.create(vm.work, diagnostic=facts)
    verify_windows(vm,"before")
    (vm.out/"storage-partition-fixtures.json").write_text(json.dumps(facts,indent=2))
    order = ("blank","windows","legacy") if vm.firmware=="bios" else ("legacy","blank","windows")
    media = []
    for name in order:
        raw, size = backing(vm,name)
        layer = vm.work/(name+".qcow2")
        require(not os.path.lexists(layer),"unexpected overlay")
        raw.chmod(0o400)
        tool("create", "-f","qcow2","-F","raw","-b", raw,layer)
        checked_overlay(vm,name)
        media.extend(["-drive",f"file={layer},if=none,format=qcow2,readonly=off,id={name}",
                      "-device",DEVICES[name]])
    # The target is last in the explicit disk list, never assumed to be vda.
    args[at:at] = media
    vm.cow_order = list(order)+["installed"]
    vm.cow_prepared = True


def connected(vm, disks, iso):
    bounds(vm)
    require(vm.cow_prepared and iso and vm.cow_order[-1]=="installed", "invalid disk topology")
    expected = {str(vm.work/(key+".qcow2")): backing(vm,key)[1] for key in DEVICES}
    expected[str(vm.disk)] = 48*1024**3
    require(len(disks)==5 and [d["file"] for d in disks if d["ro"]]==[str(iso)]
            and {d["file"]:d["image"]["virtual-size"] for d in disks if not d["ro"] and d["drv"]=="qcow2"}
            == expected, "unexpected writable disk")
    # Check drive IDs against QMP, not only command-line intent.
    ids = {d["device"]: d["inserted"]["file"] for d in vm.call("query-block")
           if "inserted" in d and d["device"] in vm.cow_order}
    require(ids == {key: str(vm.disk if key=="installed" else vm.work/(key+".qcow2"))
                    for key in vm.cow_order}, "unexpected QMP drive order or identity")
    record = dict(firmware=vm.firmware, installation_disk="disposable.qcow2", serial="MingSystem",
                  size_bytes=expected[str(vm.disk)], qemu_order=vm.cow_order,
                  qmp_map={key:Path(file).name for key,file in ids.items()}, writable_layers=3,
                  extra_hardware={k:DEVICES[k] for k in sorted(DEVICES)}, network="none")
    (vm.out/"storage-cow-devices.json").write_text(json.dumps(record,indent=2))


def validate_selection(vm, media):
    bounds(vm)
    require(vm.cow_prepared and media['network']=='none' and len(media['drives'])==5
            and (vm.out/"storage-cow-devices.json").is_file()
            and {d["name"] for d in media['drives'] if not d["readonly"] and d['type']=="qcow2"}
            == {"disposable.qcow2", "windows.qcow2", "blank.qcow2", "legacy.qcow2"},
            "no unrelated media allowed")


def compare(vm, stage):
    bounds(vm)
    require(vm.proc.poll() is not None and stage in ("after-live","final"), "power off before comparison")
    verify_windows(vm,stage)
    rows = {}
    for name in DEVICES:
        layer, raw, size = checked_overlay(vm,name)
        result = subprocess.run(["qemu-img","compare","-q","-f","qcow2","-F","raw",str(layer),str(raw)],
                                timeout=95, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        rows[name] = dict(guest_visible_bytes=size, entire_device=True, format="qcow2 vs raw",
                          compare_exit=result.returncode, unchanged=result.returncode==0,
                          includes_sector_zero=True, includes_partition_table_and_gaps=True,
                          original_sha256=vm.original_windows[name])
    (vm.out/("storage-logical-"+stage+".json")).write_text(json.dumps(rows,indent=2))
    require(all(row["unchanged"] for row in rows.values()),"installer changed a writable data drive")


def efi_readback(g, folder):
    """Read only the new fixture ESP. libguestfs find() paths may start with '/'."""
    root = "/boot/efi"
    trees = []
    for vendor in g.ls(root+"/EFI"):
        if not re.fullmatch(r"[A-Za-z0-9_. -]{1,48}",vendor) or vendor in (".",".."):
            continue
        directory = root + "/EFI/" + vendor
        if not g.is_dir(directory):
            continue
        for file in g.ls(directory):
            if re.fullmatch(r"(?i)[a-z0-9_.-]{1,64}\.efi",file):
                trees.append("EFI/"+vendor+"/"+file)
    (folder/"storage-efi-tree.json").write_text(json.dumps(sorted(trees)))
    images = {}
    for key in trees:
        if not re.fullmatch(r"(?i)EFI/(?:Ming[_ -]?OS|BOOT|debian|grub)/(?:grubx64|bootx64|shimx64)\.efi",key):
            continue
        path = root+"/"+key
        require(g.is_file(path) and not g.is_symlink(path) and 1024 < g.filesize(path) < 32*1024**2,
                "bad loader file type")
        blob = g.read_file(path)
        pos = int.from_bytes(blob[60:64],"little")
        require(blob[:2]==b"MZ" and 64 <= pos <= len(blob)-96 and
                blob[pos:pos+6]==b"PE\x00\x00\x64\x86" and blob[pos+24:pos+26]==b"\x0b\x02" and
                int.from_bytes(blob[pos+24+68:pos+24+70],"little")==10,"expected amd64 EFI application")
        images[key]=hashlib.sha256(blob).hexdigest()
    require(any(key.lower().endswith(("/grubx64.efi", "/bootx64.efi")) for key in images),
            "missing system ESP boot file")
    return images


def verify_alone(vm):
    build=bounds(vm)
    media=json.loads((vm.out/'installed-media.json').read_bytes())
    require(media['network']=='none' and media['drives']==[
        dict(name="disposable.qcow2",type="qcow2",readonly=False)], "installed session must boot alone")
    from run import normal_power
    normal_power(vm,"shutdown")
    target = json.loads((vm.out/"storage-install-target.json").read_bytes())
    boot = json.loads((vm.out/"storage-boot-selection.json").read_bytes())
    summary = json.loads((vm.out/"storage-summary.json").read_bytes())
    require(target['device']==boot['system_target']==summary['system_target']
            and boot['matched'] and summary['match'] and target['selection_attempt']>0,
            'installer choices disagree')
    result=dict(iso_sha256=build['iso_sha256'], firmware=vm.firmware, system_serial='MingSystem',
                system_target=target["device"], secondary_disks_detached=True, installer_detached=True,
                disk_only_login=True, physical_hardware=False, secure_boot_tested=False)
    with appliance(vm, True) as (g, installed):
        require(installed==build,"installed media changed")
        disk,=g.list_devices()
        slot=json.loads(g.read_file('/etc/ming-update/slots.json'))
        parts=g.list_partitions()
        bootpart,=[p for p in parts if g.vfs_type(p)=="ext4" and g.vfs_uuid(p)==slot["boot"]["uuid"]]
        g.mount_ro(bootpart,"/boot")
        config=g.read_file("/boot/grub/grub.cfg")
        require(b"boot=live" not in config and slot["slots"]["A"]["uuid"].encode() in config, "wrong GRUB root")
        result.update(grub_config_sha256=hashlib.sha256(config).hexdigest(),
                      boot_uuid=slot["boot"]["uuid"], boot_partition=g.part_to_partnum(bootpart))
        if vm.firmware=="bios":
            first=g.pread_device(disk,512,0)
            require(len(first)==512 and first[510:]==b"\x55\xaa" and b'GRUB' in first[:446],
                    "system MBR does not contain GRUB")
            result["boot_sector_sha256"]=hashlib.sha256(first).hexdigest()
        else:
            esp,=[p for p in parts if g.vfs_type(p)=="vfat"]
            g.mount_ro(esp,"/boot/efi")
            result["efi_objects"]=efi_readback(g,vm.out)
            result["efi_partition"]=g.part_to_partnum(esp)
    compare(vm, "final")
    (vm.out/"storage-independent-boot.json").write_text(json.dumps(dict(result,passed=True),indent=2))
    (vm.out/"passed.txt").write_text("Three writable COW drives unchanged and installed system alone booted\n")
