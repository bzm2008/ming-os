"""Second login on an isolated, newly installed single-owner disk. No guest command channel."""
import hashlib
import json
import os
from pathlib import Path
import re
import time

import initial_owner
import storage_media
from run import normal_power, signin
from storage_probe import CONFIG, SERVICE, UNIT, WANT, checked, templates, verify_windows
from update_fixture import appliance, require

ORDER = ("desktop", "detach", "attach", "rejoined", "locked", "dirty", "ntfs", "vfat", "exfat", "sata", "done")


def prepare(vm, build):
    with appliance(vm, True) as (g, original):
        require(build == original, "unexpected installed media")
        slots = json.loads(g.read_file("/etc/ming-update/slots.json"))
        disk, = g.list_devices()
        part, = [v for v in g.list_partitions() if g.vfs_type(v)=="ext4"
                 and g.vfs_uuid(v)==slots["slots"]["B"]["uuid"]]
        item, = [row for row in g.part_list(disk) if row["part_num"]==g.part_to_partnum(part)]
    identities = templates(vm, item["part_start"], item["part_size"])
    require(not set(identities.values()).intersection(
        [slots[k]["uuid"] for k in ("home","boot")]+[slots["slots"][k]["uuid"] for k in ("A","B")]),
        "ambiguous mounted disk")
    payload = dict(identities, build=build["build_id"], commit=build["source_commit"], version=build["version"],
                   files=True, extent=item["part_size"])
    files = {
        CONFIG: json.dumps(payload).encode(),
        UNIT: SERVICE.replace(b"Type=oneshot", b"Type=simple\nRuntimeMaxSec=330"),
        "/usr/lib/ming-os/storage-gui.py": Path(__file__).with_name("storage_gui.py").read_bytes(),
        "/usr/lib/ming-os/storage-guest.py": initial_owner.bind_fixture(vm, Path(__file__).with_name("storage_guest.py").read_bytes()),
        "/usr/lib/ming-os/ab_guest.py": Path(__file__).with_name("ab_guest.py").read_bytes(),
        "/etc/xdg/autostart/ming-storage-gui.desktop": b"""[Desktop Entry]
Type=Application
Name=Offline file manager check
OnlyShowIn=Ming;
Exec=/usr/bin/python3 -IB /usr/lib/ming-os/storage-gui.py
"""}
    with appliance(vm, False) as (g, original):
        require(build == original and not g.exists(WANT) and not g.is_symlink(WANT), "stale fixture")
        for name, value in files.items():
            require(not g.exists(name) and not g.is_symlink(name), "unexpected guest path")
            g.write(name, value)
            g.chmod(0o644, name)
        g.ln_s(UNIT, WANT)


def hotplug(vm, remove):
    """QMP changes only a USB front-end backed by one verified read-only raw file."""
    require(checked(vm, "returned")["version"]=="27.0.1" and initial_owner.fresh(vm)
            and vm.firmware == "bios" and vm.proc.poll() is None
            and vm.sock.getpeername() == str(vm.work/"qmp") and vm.call("query-kvm")["enabled"],
            "unexpected hotplug context")
    raw = vm.work/"windows.raw"
    verify_windows(vm, "hot-unplug" if remove else "hot-replug")
    def active():
        return {entry["name"] for entry in vm.call("qom-list", path="/machine/peripheral")}

    def sources():
        return [device["inserted"] for device in vm.call("query-block")
                if device.get("inserted", {}).get("file") == str(raw)]
    if remove:
        source, = sources()
        require("qa-old" in active() and source["ro"] is True and source["drv"]=="raw", "wrong USB target")
        vm.call("device_del", id="qa-old")
        for _ in range(100):
            if "qa-old" not in active():
                return
            time.sleep(.1)
        raise TimeoutError("USB removal not observed")
    require(not active().intersection({"qa-old","qa-new"}), "old USB still connected")
    vm.call("blockdev-add", **{"node-name":"qa-raw", "driver":"raw", "read-only":True,
                              "file":{"driver":"file","filename":str(raw),"read-only":True}})
    vm.call("device_add", driver="usb-storage", drive="qa-raw", serial="WinTest", id="qa-new", removable=True)
    require("qa-new" in active() and sources() and all(s["ro"] and s["drv"]=="raw" for s in sources()),
            "reattached source not read only")


def exercise_files(vm, build, secret):
    require(vm.firmware == "bios" and initial_owner.fresh(vm) and build["version"]=="27.0.1"
            and os.environ["MING_STORAGE_2701"]=="files", "wrong Files test scope")
    prepare(vm, build)
    vm.boot("storage-returned")
    serial = vm.work/"storage-returned.serial"
    signin(vm, secret, False)
    seen = []
    deadline = time.monotonic()+255
    while time.monotonic() < deadline and len(seen) < len(ORDER):
        vm.alive()
        raw = serial.read_bytes()
        events = [item.decode() for item in re.findall(rb"MING_DRIVE_STAGE=([a-z]{1,12})\r?\n", raw)]
        if "failed" in events or b'MING_STORAGE:{"phase":"returned","passed":false' in raw:
            vm.call("system_powerdown")
            require(vm.proc.wait(timeout=100)==0, "GUI failure shutdown")
            vm.stream.close()
            vm.sock.close()
            lines = []
            with appliance(vm, True) as (g, current):
                path = "/home/ming/.cache/storage-check/error.json"
                if current == build and g.is_file(path) and g.realpath(path)==path and g.filesize(path)<256:
                    lines = json.loads(g.read_file(path))["line"]
                    require(isinstance(lines,list) and len(lines)<=4 and
                            all(type(n) is int and 0<n<1000 for n in lines),"unexpected diagnostic")
            (vm.out/"storage-gui-failure.json").write_text(json.dumps(dict(seen=seen, guest_lines=lines)))
            raise RuntimeError("guest file manager check failed")
        if ORDER[len(seen)] in events:
            name = ORDER[len(seen)]
            seen.append(name)
            (vm.out/"storage-gui-progress.json").write_text(json.dumps(seen))
            if name in ("detach", "attach"):
                hotplug(vm, name == "detach")
            elif name != "done":
                vm.capture("storage-gui-"+name)
        time.sleep(.15)
    require(tuple(seen)==ORDER, "incomplete Files observation")
    normal_power(vm, "shutdown")
    verify_windows(vm, "gui")
    with appliance(vm, True) as (g, current):
        path = "/home/ming/.cache/storage-check/result.json"
        require(current == build and g.is_file(path) and g.realpath(path)==path and 0 < g.filesize(path) <= 2048
                and g.statns(path)["st_uid"] == 1000, "unsafe Files evidence")
        doc = json.loads(g.read_file(path))
    require(doc == dict(passed=True, files_desktop=True, ntfs=True, vfat=True, exfat=True, ext4=True,
                        hotplug=True, sata=True, bitlocker=True, hibernation=True, dirty_unmounted_unknown=True,
                        readonly_mount_dialogs=2, nvme_exfat_premounted_readonly=True,
                        content_sha256=hashlib.sha256(storage_media.TEXT).hexdigest()),
            "invalid Files result")
    (vm.out/"storage-gui.json").write_text(json.dumps(doc, indent=2))
    (vm.out/"passed.txt").write_text("Installed Ming Files, physical sidebar actions, hotplug and volume content\n")
