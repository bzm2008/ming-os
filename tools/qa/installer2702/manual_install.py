"""Complete isolated UEFI installation into an explicitly formatted ext4 fixture.

The old EFI boot files and unrelated partitions are seeded by this process.
No host disk, credentials, personal files, network or publication is used.
"""
import hashlib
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
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manual import Lab, GIB, PINS, editor, find, fixture, forward_button, host, image, require, run, show_manual_table, guestfs, ocr
import ab_probe

OLD = b"MING2702_FRESH_FIXTURE_OLD_LINUX_OK"


def old_os(g, volumes, work, iso):
    src = work/"old-payload"
    src.mkdir()
    for name in ("vmlinuz","initrd.img"):
        host(["xorriso","-osirrox","on","-indev",str(iso),"-extract","/live/"+name,str(src/name)],50)
    p_efi, p_old, *_ = volumes
    identifier = g.vfs_uuid(p_old)
    require(bool(re.fullmatch("[a-f0-9-]{36}",identifier)), "invalid old UUID")
    config = src/"grub.cfg"
    config.write_text(f'search --no-floppy --fs-uuid --set=root {identifier}\n'
                      f'linux /boot/vmlinuz root=UUID={identifier} ro rootflags=noload console=ttyS0 quiet\n'
                      'initrd /boot/initrd.img\nboot\n')
    boot = src/"BOOTX64.EFI"
    host(["grub-mkstandalone","-O","x86_64-efi","-o",str(boot),f"boot/grub/grub.cfg={config}"],60)
    g.mount(p_old,"/")
    for path in ("/bin","/sbin","/boot","/dev","/proc","/sys","/run","/tmp"):
        g.mkdir(path)
    g.upload("/bin/busybox","/bin/busybox")
    g.chmod(0o755,"/bin/busybox")
    g.write("/sbin/init",b'#!/bin/busybox sh\n'
            b'test "$(/bin/busybox cat /never-touch-old-os)" = "offline partition probe old-os" || exit 1\n'
            b'echo '+OLD+b'\nexec /bin/busybox poweroff -f\n')
    g.chmod(0o755,"/sbin/init")
    for name in ("vmlinuz","initrd.img"):
        g.upload(str(src/name),"/boot/"+name)
    g.umount_all()
    g.mount(p_efi,"/")
    g.mkdir_p("/EFI/BOOT")
    g.mkdir_p("/EFI/Old_Linux")
    g.upload(str(boot),"/EFI/BOOT/BOOTX64.EFI")
    g.upload(str(boot),"/EFI/Old_Linux/Old.efi")
    g.umount_all()


def verify_old_boot(vm, name):
    # New empty NVRAM runs the preserved EFI fallback on the same disk
    # after a separate test of Ming's NVRAM-based installed boot.
    nvram = vm.work/"nvram.fd"
    require(nvram.resolve()==nvram and nvram.stat().st_nlink==1,"wrong firmware image")
    shutil.copyfile("/usr/share/OVMF/OVMF_VARS_4M.fd",nvram)
    vm.boot(name)
    try:
        code = vm.proc.wait(timeout=95)
        data = (vm.work/(name+".serial")).read_bytes()
        require(code==0 and OLD in data,"old Linux did not boot from its own preserved EFI fallback and ext4 root")
        vm.report[name+"_root_started"] = True
    finally:
        vm.stop()
        vm.sock.close()
        vm.stream.close()


def text(vm, chars):
    for c in chars:
        vm.key({"-":"minus","/":"slash"}.get(c,c))


def assign_mount(vm, number, mount):
    require((number,mount) in ((1,"/boot/efi"),(3,"/")),"unexpected fixture mount")
    editor(vm,number)
    if number==3:
        formatting = find(vm,"target-format",r"^格式化$|^Format$", (414,190,862,480))
        vm.click(*formatting)
        warning = image(vm,"target-format-warning")
        seen = ocr(warning,(374,143,944,629),"chi_sim+eng",11,2)
        require(bool(re.search("会.*清除|将.*抹除|警告|Warning|删除", seen)), "no format warning")
    x,y = find(vm,"mountpoint",r"挂载[点點]|MountPoint", (400,210,870,571))
    vm.click(x+165,y)
    vm.key("ctrl+a")
    text(vm,mount)
    if number==1:
        im = image(vm,"esp-keep")
        require("/boot/efi" in ocr(im,(365,185,965,595),"eng",11,3), "EFI mount not proven")
    ok = find(vm,"edit-ok",r"^(?:确定|確定|好|OK)$", (600,430,1015,645))
    vm.click(*ok)
    vm.wait("selected-layout",r"挂载点|当前.*磁盘|/dev/vda3",25,1)


def install(vm,iso):
    vm.boot("live",iso)
    show_manual_table(vm)
    assign_mount(vm,1,"/boot/efi")
    assign_mount(vm,3,"/")
    vm.click(*forward_button(vm,"root-next"))
    form = vm.wait("account",r"姓名|名字|登录名|密码|全名|password",22,1)
    require(re.search("密码|password",form,re.I), "not the account form")
    secret = "".join(secrets.choice("abcdefghjkmnpqrstuvwx23456789") for _ in range(20))
    vm.key("ctrl+a")
    text(vm,"mingtester")
    for _ in range(3):
        vm.key("tab")
    text(vm,secret)
    vm.key("tab")
    text(vm,secret)
    time.sleep(1)
    # Do not copy user fields or their intermediate frames into evidence.
    vm.click(*forward_button(vm,"account-next"))
    vm.wait("manual-summary",r"手动设置分区|以下操作|准备安装|安装到|Summary",25,1)
    im = image(vm,"manual-summary")
    readings = [ocr(im,(310,80,1120,600),"chi_sim+eng",p,3) for p in (6,11)]
    require(any("/dev/vda3" in s and re.search("格式化|Format",s,re.I) for s in readings),"cannot verify explicit target format")
    require(all("/dev/vdb" not in s and not re.search("抹除磁盘|Erasedisk|删除分区|Deletepartition",s,re.I) for s in readings),
            "unexpected destructive summary")
    vm.report["summary_only_explicit_root"] = True
    vm.click(*forward_button(vm,"install-button", r"安装|Install"))
    vm.wait("finished",r"安装完成|安装完毕|安装成功|一切就绪|安装过程已结束|现在重启|AllDone",320,5)
    vm.ab_check = "manual-qa"
    vm.fresh_owner = False
    def logged_in(machine,password):
        require(not machine.report["installed_media"]["live_iso"],"booted installer, not installed disk")
        machine.report["new_linux_disk_only_login"] = True
        run.normal_power(machine,"shutdown")
    with patch.object(ab_probe,"exercise_apps",logged_in):
        run.cold_boot(vm,secret,1)


def measure(path,other,installed):
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.add_drive_opts(str(path),readonly=1,format="qcow2")
        g.add_drive_opts(str(other),readonly=1,format="qcow2")
        g.launch()
        disk, secondary = g.list_devices()
        efi, old, root, data, extra = g.list_partitions()
        old_volumes = dict(old_os=g.checksum_device("sha256",old), data=g.checksum_device("sha256",data),
                           secondary=g.checksum_device("sha256",secondary))
        old_files = {}
        for vol,file in ((old,"/never-touch-old-os"),(data,"/never-touch-same-disk-data"),(extra,"/never-touch-other-disk-data")):
            g.mount_ro(vol,"/")
            old_files[file] = g.checksum("sha256",file)
            g.umount_all()
        g.mount_ro(efi,"/")
        efiles = {f:g.checksum("sha256",f) for f in ("/EFI/BOOT/BOOTX64.EFI","/EFI/Old_Linux/Old.efi","/never-touch-firmware")}
        vendor = g.is_file("/EFI/Ming_OS/grubx64.efi") or g.is_file("/EFI/MingOS/grubx64.efi")
        g.umount_all()
        g.mount_ro(root,"/")
        data = dict(old_volumes=old_volumes,old_files=old_files,old_efi_files=efiles, vendor_loader=vendor,
                    root_uuid=g.vfs_uuid(root), gpt=g.part_list(disk), original_marker=g.is_file("/never-touch-destination"))
        if installed:
            mode = json.loads(g.read_file("/etc/ming-update/install-mode.json"))
            require(mode["mode"]=="dual_boot_preserve" and mode["major_ota"]=="disabled_dual_boot"
                    and not g.is_file("/etc/ming-update/slots.json"), "wrong install mode")
            require((f"root=UUID={data['root_uuid']}").encode() in g.read_file("/boot/grub/grub.cfg"),"wrong root UUID in GRUB")
            require(("/boot/efi").encode() in g.read_file("/etc/fstab"), "ESP not mounted")
            data["installed_mode"] = mode["mode"]
        return data
    finally:
        g.close()


def main():
    temp = Path(sys.argv[1])
    require(temp==Path("/home/runner/work/_temp") and temp.resolve()==temp
            and __debug__ and sys.flags.isolated and sys.platform=="linux" and os.geteuid()==0
            and os.environ.get("CI")=="true" and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("GITHUB_REF")=="refs/heads/dot/2702-installer-20261231"
            and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and socket.if_nameindex()==[(1,"lo")]
            and Path("/dev/kvm").is_char_device(),"host boundary")
    src = temp/"floor-remaster"
    iso = src/"ming-os-27.0.1-amd64.iso"
    record = json.loads((src/"receipt.json").read_bytes())
    require(record["qa_only"] and not record["release_authorized"] and
            record["base_iso_sha256"]==PINS["release"][2] and record["qa_source"]==os.environ.get("GITHUB_SHA"),
            "not the bound remix")
    with iso.open("rb") as fd:
        require(hashlib.file_digest(fd,"sha256").hexdigest()==record["remastered_sha256"],"media hash")
    out = temp/"manual-install"
    out.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="ming27-prepart-install-") as tmp:
        work = Path(tmp)
        private = work/"private"
        private.mkdir(mode=0o700)
        vm = Lab(work, private, "uefi")
        vm.report = dict(passed=False, source=record, physical_hardware=False)
        vm.interaction_check = False
        try:
            base, secondary = fixture(vm,populate=lambda g,p,w:old_os(g,p,w,iso))
            vm.report["before"] = before = measure(base,secondary,False)
            verify_old_boot(vm,"old-before")
            install(vm,iso)
            vm.report["after"] = after = measure(vm.disk,vm.disposable_other,True)
            require(all(before[k]==after[k] for k in ("old_volumes","old_files","old_efi_files","gpt")) and
                    before["original_marker"] and not after["original_marker"] and
                    before["root_uuid"]!=after["root_uuid"] and after["vendor_loader"],
                    "existing volumes, partition map, EFI files or explicit target changed incorrectly")
            vm.report["data_protection"] = True
            verify_old_boot(vm,"old-after")
            vm.report["passed"] = vm.report.get("new_linux_disk_only_login") is True
        except Exception as err:
            vm.report["error"] = str(err)
            raise
        finally:
            vm.stop()
            for item in ("choice-preserve","manual-action","manual-target","manual-edit","existing-root-editor","esp-keep",
                         "target-format-warning","selected-layout","manual-summary","finished"):
                f = private/(item+".png")
                if f.is_file():
                    (out/f.name).write_bytes(f.read_bytes())
            (out/"report.json").write_text(json.dumps(vm.report,indent=2)+"\n")
    require(vm.report["passed"],"manual installation proof incomplete")


if __name__=="__main__":
    main()
