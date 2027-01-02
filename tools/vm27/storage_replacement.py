"""Negative check for the Live pre-partition gate on synthetic disks only.

Swap a virtual disk for a different, same-capacity qcow2 *after* the summary.
Confirm the actual refusal and verify all writable files against their pristine
logical content without mounting any disk on the build machine.
"""
import json
import os
from pathlib import Path
import re
import stat
import time

from PIL import Image
from installer_view import summary_devices
from storage_cow import bounds, compare, tool
from update_fixture import require
from update_gui import ocr

PORT = "slot27"
OLD = "approved27"
NEW = "replaced27"
SIZE = 48*1024**3


def create(vm, name):
    require(name in ("empty","alternate"),"unrecognized disk")
    dest = vm.work / (name+".qcow2")
    require(not os.path.lexists(dest), "unoccupied private path required")
    tool("create", "-f", "qcow2", dest, str(SIZE))
    plain_image(vm,dest)
    return dest


def plain_image(vm, path):
    info=path.lstat()
    require(path.parent==vm.work and path.resolve(strict=True)==path
            and stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.geteuid(),
            "not a new isolated image")
    image=json.loads(tool("info","--output=json","-f","qcow2",path))
    require(image["virtual-size"]==SIZE and not image.get("backing-filename")
            and image["format"]=="qcow2" and not image.get("snapshots")
            and not image["format-specific"]["data"].get("data-file"),"unexpected storage layout")


def arm(vm,args):
    bounds(vm)
    require(vm.cow_prepared and vm.replacement_check and not hasattr(vm,"swap_disk"),"invalid test stage")
    plain_image(vm,vm.disk)
    vm.pristine = create(vm,"empty")
    vm.swap_disk = create(vm,"alternate")
    selector="virtio-blk-pci,drive=installed,serial=MingSystem"
    require(args.count(selector)==1,"ambiguous virtual target")
    index=args.index(selector)
    args[index]=selector+",id="+OLD+",bus="+PORT
    args[index-1:index-1]=["-device",f"pcie-root-port,id={PORT},chassis=27,slot=7"]


def attached(vm, name):
    return any(row.get("name")==name for row in vm.call("qom-list",path="/machine/peripheral"))


def matches_summary(frame,target):
    text = ocr(frame,(320,80,1140,527),mode=11,scale=2)
    return (summary_devices(text)=={target}
            and re.search("抹除磁盘|清空磁盘|全部数据|无法撤销|Erasedisk",text,re.I) is not None)


def exercise(vm,target):
    receipt=bounds(vm)
    require(vm.replacement_check and attached(vm,OLD) and not attached(vm,NEW)
            and vm.size==(1280,800) and target in ("/dev/vda","/dev/vdb"), "missing authorized live target")
    with Image.open(vm.out/'summary.png') as frame:
        require(matches_summary(frame,target),"initial selection not on summary")
    vm.call("device_del",id=OLD)
    until=time.monotonic()+25
    while time.monotonic()<until and attached(vm,OLD):
        time.sleep(.35)
    require(not attached(vm,OLD),"device removal incomplete")
    vm.call("blockdev-add", **{"node-name":"simulated-replacement","driver":"qcow2",
                "file":{"driver":"file","filename":str(vm.swap_disk)}})
    vm.call("device_add", driver="virtio-blk-pci",drive="simulated-replacement",
            serial="NewSystem",bus=PORT,id=NEW)
    require(replacement_connected(vm), "unexpected replacement device")
    time.sleep(5)
    with Image.open(vm.capture("storage-replaced-before-apply")) as frame:
        require(matches_summary(frame,target), "installer already left the summary page")
    vm.click(1010,632)
    refused=False
    for _ in range(12):
        time.sleep(1)
        with Image.open(vm.capture("storage-replacement-response")) as frame:
            text=ocr(frame,(180,110,1120,647),mode=11,scale=2)
            if ("无法确认安装磁盘" in text or "尚未分区" in text or "请检查所选磁盘" in text):
                refused=True
                break
            if "安装完成" in text:
                break
    vm.stop()
    compare(vm,"after-live")
    for path in (vm.disk,vm.swap_disk,vm.pristine):
        plain_image(vm,path)
    for path in (vm.disk,vm.swap_disk):
        tool("compare","-q","-f","qcow2","-F","qcow2",path,vm.pristine)
    (vm.out/"storage-replacement.json").write_text(json.dumps(dict(
        firmware=vm.firmware,iso_sha256=receipt['iso_sha256'],selection=target,
        original_serial="MingSystem", replacement_serial="NewSystem",
        replacement_bytes=SIZE, target_was_unplugged=True, confirmed_before_removal=True,
        confirmed_same_visible_summary=True, original_unchanged=True, replacement_unchanged=True,
        protected_data_disks=3, installation_preflight_refusal=refused, passed=refused,
        scope="pre-partition stale target, no firmware or physical-device claim"),indent=2))
    require(refused,"no verified disk-identity refusal")


def replacement_connected(vm):
    """Require the new controller and its unique writable block backend."""
    nodes = [d["inserted"] for d in vm.call("query-block") if "inserted" in d and
             d["inserted"].get("file")==str(vm.swap_disk)]
    return (not attached(vm, OLD) and attached(vm, NEW) and len(nodes)==1
            and nodes[0]["ro"] is False and nodes[0]["drv"]=="qcow2"
            and nodes[0]["image"]["virtual-size"]==SIZE)
