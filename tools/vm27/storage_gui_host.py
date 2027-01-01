"""Second login on an isolated, newly installed single-owner disk. No guest command channel."""
import hashlib
import json
from pathlib import Path
import re
import runpy
import time

import initial_owner
import storage_media
from run import normal_power, signin
from storage_probe import CONFIG, SERVICE, UNIT, WANT, checked, templates, verify_windows
from update_fixture import appliance, require

ORDER = ("desktop", "detach", "attach", "rejoined", "locked", "dirty", "ntfs", "vfat", "editor", "back", "exfat", "sata", "done")


def first_discovery(vm):
    # Before any guest fixture exists, use the existing independently
    # recognized blank terminal, never an unverified key-input surface.
    require(checked(vm, "setup")["version"] in ("27.0.1", "27.0.2") and initial_owner.fresh(vm)
            and vm.firmware=="bios" and vm.proc.poll() is None and vm.call("query-kvm")["enabled"]
            and (vm.out/"owner-handoff.json").is_file(), "unexpected first login")
    info = json.loads((vm.out/"installed-media.json").read_bytes())
    require(info["network"]=="none" and len(info["drives"])==4 and
            {r["name"] for r in info["drives"] if r["readonly"]} == {"windows.raw","blank.raw","legacy.raw"},
            "unexpected first disk list")
    terminal = runpy.run_path(str(Path(__file__).resolve().parents[1]/"qa/secure-boot27/terminal_view.py"))
    def record(name, values):
        require(name=="terminal-status", "unknown terminal record")
        (vm.out/"storage-terminal-status.json").write_text(json.dumps(values))
    guard = terminal["open_terminal"](vm,"ming",record)
    for command in ("/usr/local/bin/ming-storage-plan inventory > /home/ming/qastoragefirst", "exit"):
        terminal["guard"](vm,*guard)
        for char in command:
            vm.key(terminal["keycode"](char))
        vm.key("ret")
        time.sleep(4)


def inventory(data, restarted):
    require(data["schema"]==1 and not data.get("error"),"missing installed inventory")
    disks = data["disks"]
    volumes = data["volumes"]
    require(len(disks)==4+int(restarted) and len({d["path"] for d in disks})==len(disks),
            "wrong installed disk count")
    windows, = [d for d in disks if d["transport"]=="usb" and d["size"]==128*1024**2]
    nvme, = [d for d in disks if d["transport"]=="nvme" and d["size"]==216*1024**2]
    blank, = [d for d in disks if d["size"]==48*1024**2]
    system, = [d for d in disks if d["size"]==48*1024**3]
    require(windows["partition_table"]=="gpt" and windows["removable"] and nvme["partition_table"]=="mbr",
            "disk bus or table mismatch")
    def parts(disk):
        return [item for item in volumes if item["disk"]==disk["path"]]
    require(len(parts(windows))==5 and len(parts(nvme))==4
            and {v["filesystem"] for v in parts(windows)} >= {"ntfs","vfat"}
            and {v["state"] for v in parts(windows) if not v["can_mount"]} == {"system","recovery","pool"}
            and sorted(v["filesystem"] for v in parts(nvme))==["bitlocker","exfat","ntfs","ntfs"]
            and any(v["state"]=="encrypted" and not v["can_mount"] for v in parts(nvme))
            and any(v["state"]=="unknown" for v in parts(blank))
            and len(parts(system))==4 and all(v["state"]=="system" for v in parts(system)),
            "incomplete installed drive evidence")
    if restarted:
        sata, = [d for d in disks if d["transport"] in ("sata", "ata")]
        require(any(v["filesystem"]=="ext4" and v["mountpoint"]=="/mnt/rejoined" for v in parts(sata)),
                "missing SATA data")
    return dict(disks=len(disks), volumes=len(volumes), usb_gpt_parts=5, internal_nvme_mbr_parts=4,
                ntfs_count=3, fat=True, exfat=True, encrypted_signature=True, recovery_and_pool=True,
                empty_disk=True, sata_ext4=restarted, source="installed-user-inventory")


def read_inventory(vm, g, restarted):
    path = "/home/ming/.cache/storage-check/inventory.json" if restarted else "/home/ming/qastoragefirst"
    require(g.is_file(path) and g.realpath(path)==path and 0<g.filesize(path)<=65536
            and g.statns(path)["st_uid"]==1000 and g.statns(path)["st_nlink"]==1,
            "missing inventory readback")
    item = inventory(json.loads(g.read_file(path)), restarted)
    name = "storage-discovery-restart.json" if restarted else "storage-discovery-first.json"
    (vm.out/name).write_text(json.dumps(item,indent=2))


def witness_text(image, recognize):
    require(image.size==(1280,800), "unexpected editor desktop")
    expected = re.sub("[^a-z]", "", storage_media.TEXT.decode().lower())
    for box in ((240,210,978,262),(256,227,960,251),(205,153,997,390)):
        for scale,mode in ((3,7),(4,6)):
            text=recognize(image,box,lang="eng",mode=mode,scale=scale)
            if expected in re.sub("[^a-z]", "", text.lower()):
                return True
    for scale, mode in ((2,11),(2,6),(3,11),(1,3)):
        text = recognize(image, (0,0,*image.size), lang="eng", mode=mode, scale=scale)
        if expected in re.sub("[^a-z]", "", text.lower()):
            return True
    return False


def prepare(vm, build):
    with appliance(vm, True) as (g, original):
        require(build == original, "unexpected installed media")
        read_inventory(vm, g, False)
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
                   files=True, extent=item["part_size"], legacy_sha256=vm.original_windows["legacy"])
    files = {
        CONFIG: json.dumps(payload).encode(),
        UNIT: SERVICE.replace(b"Type=oneshot", b"Type=simple\nRuntimeMaxSec=330"),
        "/usr/lib/ming-os/storage-gui.py": Path(__file__).with_name("storage_gui.py").read_bytes(),
        "/usr/lib/ming-os/storage-guest.py": initial_owner.bind_fixture(vm, Path(__file__).with_name("storage_guest.py").read_bytes()),
        "/usr/lib/ming-os/ab_guest.py": Path(__file__).with_name("ab_guest.py").read_bytes(),
        "/usr/lib/ming-os/owner_guest.py": Path(__file__).with_name("owner_guest.py").read_bytes(),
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
    require(checked(vm, "returned")["version"] in ("27.0.1", "27.0.2") and initial_owner.fresh(vm)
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


# Reproducible screenshots from 52960479374 and 52961687351. Require
# the exact open test document, read-only banner and first-launch dialog.
WELCOME = {
    (0,0,260,26): "23ca99f601ad64a9b55b8c93170391b4fc6656628b0a948b2d26a8c60b4644e5",
    (6,92,200,139): "3a577a1f21e280f68e6098c662ae78e788fc2e3187b439fd98f5851101ad8431",
    (318,158,959,186): "c3b4e9d64f4d0b59428b16d8602dba9920e0d47f8f91fca501c2c96dd43f4f09",
    (329,195,951,510): "cd4b7e603bb4248a1cd86634902a99d132e7565305795a015d01f1f5d9f771c8",
    (698,519,953,558): "2c6f9ead7989184954a5f38aa8cfacdcb7ee455720956ac0eb7efcc96d0610f7",
}


def writer_welcome(image):
    import hashlib
    return image.size==(1280,800) and all(
        hashlib.sha256(image.crop(box).convert("RGB").tobytes()).hexdigest()==digest
        for box,digest in WELCOME.items())


def writer_document(image):
    """Actual 52963572075 pixels of read-only title, warning, sample text and close button."""
    expected={
        (0,0,260,26):WELCOME[(0,0,260,26)],
        (6,92,200,139):WELCOME[(6,92,200,139)],
        (255,219,782,253):"135ea1293eb9074e8c776479b79eca4624fcaf8c082af2d2a9e2b0117e14e324",
        (1247,3,1274,26):"3d158ec8d801e3a2f6b463af21ee56ff191d9be1ec21c6300b81a188d01ed831",
    }
    return image.size==(1280,800) and all(
        hashlib.sha256(image.crop(box).convert("RGB").tobytes()).hexdigest()==digest
        for box,digest in expected.items())


def exercise_files(vm, build, secret):
    require(vm.firmware == "bios" and initial_owner.fresh(vm) and build["version"] in ("27.0.1", "27.0.2")
            and storage_media.files_lane() and checked(vm, "setup") == build, "wrong Files test scope")
    prepare(vm, build)
    vm.boot("storage-returned")
    # Guest NVMe namespace flags do not prove host-side protection.
    # Identify every backend at QMP, then independently verify an in-guest
    # full-drive digest against the synthetic image before mounting exFAT.
    block=[row["inserted"] for row in vm.call("query-block") if "inserted" in row]
    for key in ("legacy", "windows", "blank"):
        path=vm.work/(key+".raw")
        volume,=[v for v in block if v.get("file")==str(path)]
        require(volume["ro"] is True and volume["drv"]=="raw" and path.resolve(strict=True)==path
                and path.is_file() and path.stat().st_size==volume["image"]["virtual-size"],
                "unexpected non-read-only storage backend")
    serial = vm.work/"storage-returned.serial"
    signin(vm, secret, False)
    seen = []
    from owner_probe import frame as current_frame
    watched = 0
    dismissed = False
    deadline = time.monotonic()+255
    while time.monotonic() < deadline and len(seen) < len(ORDER):
        vm.alive()
        raw = serial.read_bytes()
        events = [item.decode() for item in re.findall(rb"MING_DRIVE_STAGE=([a-z]{1,12})\r?\n", raw)]
        if "failed" in events or b'MING_STORAGE:{"phase":"returned","passed":false' in raw:
            # Offline synthetic data only. No credential or user payload.
            vm.capture("storage-gui-failure")
            codes = re.findall(rb"MING_DRIVE_ERROR=([0-9,]{1,40})\r?\n", raw)
            info = dict(seen=seen, markers=[e for e in events if e in ("started","verified","nvme","nsrw","nsro","hashok","ready","failed")],
                        helper=[int(i) for i in codes[-1].split(b",")] if codes else [])
            (vm.out/"storage-gui-stages.json").write_text(json.dumps(info))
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
        if seen and seen[-1]=="vfat" and not dismissed:
            frame=current_frame(vm)
            watched=(watched+1 if writer_welcome(frame) else 0)
            if watched==3:
                require(vm.call("query-kvm")["enabled"] and vm.sock.getpeername()==str(vm.work/"qmp"),
                        "wrong VM before dismissing welcome")
                frame.save(vm.out/"storage-gui-writer-welcome.png")
                require(writer_welcome(current_frame(vm)), "welcome moved")
                vm.click(945,172)
                dismissed=True
                time.sleep(1.2)
                vm.capture("storage-gui-writer-after-welcome")
        if ORDER[len(seen)] in events:
            name = ORDER[len(seen)]
            seen.append(name)
            (vm.out/"storage-gui-progress.json").write_text(json.dumps(seen))
            if name=="editor":
                # After the guest verifies the launched Writer X client, check
                # actual content in QMP before the normal title-bar close.
                until=time.monotonic()+10
                while time.monotonic()<until:
                    frame=current_frame(vm)
                    if writer_document(frame):
                        break
                    time.sleep(.2)
                frame.save(vm.out/"storage-gui-editor.png")
                require(writer_document(frame) and writer_document(current_frame(vm)),
                        "test document was not visibly open")
                vm.click(1262,14)
            elif name in ("detach", "attach"):
                hotplug(vm, name == "detach")
            elif name != "done":
                vm.capture("storage-gui-"+name)
        time.sleep(.15)
    if tuple(seen)!=ORDER:
        vm.capture("storage-gui-timeout")
        (vm.out/"storage-gui-stages.json").write_text(json.dumps(dict(seen=seen,
            markers=[e for e in events if e in ("started","verified","nvme","nsrw","nsro","hashok","ready","failed")])))
    require(tuple(seen)==ORDER, "incomplete Files observation")
    normal_power(vm, "shutdown")
    verify_windows(vm, "gui")
    markers=[e for e in events if e in ("nsro","nsrw")]
    require(len(markers)==1 and "hashok" in events and "ready" in events, "unverified exFAT input")
    (vm.out/"storage-nvme-guard.json").write_text(json.dumps(dict(
        qmp_read_only=True, guest_namespace_ro=markers[0]=="nsro", whole_disk_hash_verified=True,
        whole_disk_sha256=vm.original_windows["legacy"], exfat_vfs_read_only=True,
        after_hash_verified=True, physical_media=False)))
    with appliance(vm, True) as (g, current):
        read_inventory(vm, g, True)
        path = "/home/ming/.cache/storage-check/result.json"
        require(current == build and g.is_file(path) and g.realpath(path)==path and 0 < g.filesize(path) <= 2048
                and g.statns(path)["st_uid"] == 1000, "unsafe Files evidence")
        doc = json.loads(g.read_file(path))
    from PIL import Image
    from update_gui import ocr
    from storage_gui import HANDLERS
    with Image.open(vm.out/"storage-gui-editor.png") as frame:
        displayed = witness_text(frame, ocr)
    require(displayed and doc.get("handler") in HANDLERS, "controlled document was not visible in default handler")
    require(doc == dict(passed=True, files_desktop=True, handler=doc["handler"], row_double_click=True,
                        association_unchanged=True, returned_to_files=True, ntfs=True, vfat=True, exfat=True, ext4=True,
                        hotplug=True, sata=True, bitlocker=True, hibernation=True, dirty_unmounted_unknown=True,
                        readonly_mount_dialogs=2, nvme_exfat_premounted_readonly=True,
                        content_sha256=hashlib.sha256(storage_media.TEXT).hexdigest()),
            "invalid Files result")
    doc.update(text_verified_by_ocr=True)
    (vm.out/"storage-gui.json").write_text(json.dumps(doc, indent=2))
    (vm.out/"passed.txt").write_text("Installed Ming Files, physical sidebar actions, hotplug and volume content\n")
