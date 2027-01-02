"""Exact-floor disposable replay of the real offline A/B stage and rollback."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import time

import guestfs

import run
from update_fixture import require

STAGE = "/var/lib/ming-update/ab-staging"
IMAGE = STAGE + "/ming-qa-28-stage.iso"
FILENAME = "Ming QA exact-floor personal note.txt"
NOTE = b"Only this disposable guest owns this synthetic personal note.\n"
TX = "/.ming-ota/ab-transaction.json"
STAGER = "/usr/libexec/ming-qa-28-stage"
UNIT = "/etc/systemd/system/ming-qa-28-stage.service"
SERVICE = b"""[Unit]
Description=Isolated 28 GiB installer regression fixture
After=local-fs.target
ConditionPathExists=/var/lib/ming-update/ab-staging/ming-qa-28-stage.iso
[Service]
Type=oneshot
ExecStart=/usr/libexec/ming-qa-28-stage
[Install]
WantedBy=multi-user.target
"""

# No production OTA binary is changed or bypassed. The same published version
# is staged because a published future 27.0.2 artifact does not yet exist.
SCRIPT = r"""#!/bin/bash
set -Eeuo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
[[ "$(cat /sys/class/dmi/id/sys_vendor)" == QEMU && "$(ls /sys/class/net)" == lo &&
   ! -e /run/live/medium && "$(cat /sys/class/block/vda/size)" == 58720256 &&
   "$(cat /etc/ming-ota-slot)" == A ]]
source="$(findmnt -nro SOURCE -T /home)"
[[ "$source" =~ ^/dev/vda[0-9]+$ && "$(findmnt -nro SOURCE -T /)" != "$source" ]]
trap 'echo MING2800_STAGE_ERROR >/dev/ttyS0; systemctl poweroff --no-block' ERR
record="$(mktemp "/run/ming-qa-stage.XXXXXX")"
sampler() {
    while :; do
        readarray -t rows < <(df -B1 --output=avail / /boot /home)
        printf '%s %s %s\n' "${rows[1]}" "${rows[2]}" "${rows[3]}" >>"$record"
        sleep .35
    done
}
sampler &
sample=$!
/usr/local/sbin/ming-ota-ab-stage --iso '@IMAGE@' --version 27.0.1 --build-id '@BUILD@' --checksum '@DIGEST@'
kill "$sample" || true
wait "$sample" || true
readarray -t m < <(awk 'NF==3 {for(i=1;i<=3;i++) if(min[i]==""||$i<min[i]) min[i]=$i} END {for(i=1;i<=3;i++) print min[i]}' "$record")
[[ "${m[0]}" =~ ^[1-9][0-9]+$ && "${m[1]}" =~ ^[1-9][0-9]+$ && "${m[2]}" =~ ^[1-9][0-9]+$ ]]
rm -f -- '@IMAGE@' "$record"
echo "MING2800_STAGE_OK ${m[0]} ${m[1]} ${m[2]}" >/dev/ttyS0
sync
systemctl poweroff --no-block
"""


@contextmanager
def mounted(vm, w=False):
    require(vm.proc.poll() is not None and vm.capacity == 28*1024**3
            and vm.disk == vm.work/"disposable.qcow2" and vm.disk.resolve()==vm.disk and vm.disk.stat().st_nlink==1,
            "OTA QA refuses any other disk")
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.add_drive_opts(str(vm.disk),readonly=int(not w),format="qcow2")
        g.launch()
        [disk] = g.list_devices()
        require(g.blockdev_getsize64(disk)==vm.capacity,"wrong block geometry")
        layout = vm.report["layout"]
        parts = {key:g.findfs_uuid(layout[key]["uuid"]) for key in ("root_a","root_b","boot","home")}
        require(len(set(parts.values()))==4 and all(g.part_to_dev(p)==disk for p in parts.values()),"slot layout changed")
        yield g,parts
        if w:
            g.sync()
        g.umount_all()
    finally:
        g.close()


def detail(g):
    fs = g.statvfs("/")
    return {"size_bytes":fs["frsize"]*fs["blocks"],"used_bytes":fs["frsize"]*(fs["blocks"]-fs["bfree"]),
            "free_nonroot_bytes":fs["frsize"]*fs["bavail"],"free_root_bytes":fs["frsize"]*fs["bfree"]}


def home(g, parts, seed=False, user="ming"):
    require(user in ("ming","mingtester"), "not a QA account")
    marker = "/"+user+"/"+FILENAME
    g.mount(parts["home"],"/") if seed else g.mount_ro(parts["home"],"/")
    if seed:
        ident = g.lstatns("/"+user)
        require(1000 <= ident["st_uid"] < 60000 and ident["st_uid"] == ident["st_gid"],"unexpected owner")
        require(not g.exists(marker),"fixture note already exists")
        g.write(marker,NOTE)
        g.chown(ident["st_uid"],ident["st_gid"],marker)
        g.chmod(0o600,marker)
    ident = g.lstatns(marker)
    require(g.read_file(marker)==NOTE and ident["st_mode"] & 0o777 == 0o600,"personal note changed")
    key = dict(sha256=g.checksum("sha256",marker), uid=ident["st_uid"], gid=ident["st_gid"], inode=ident["st_ino"])
    tx = json.loads(g.read_file(TX)) if g.is_file(TX) else None
    free = detail(g)
    g.umount_all()
    return key,tx,free


def arm(vm, iso, build, first):
    with mounted(vm, True) as (g,p):
        if first:
            key, tx, _ = home(g,p,True,user=vm.qa_owner)
            require(tx is None,"unexpected prior update")
            vm.report["ota"]["home_before"] = key
        g.mount(p["root_a"],"/")
        require(g.read_file("/etc/ming-ota-slot").strip()==b"A" and not g.exists(IMAGE), "unsafe active slot")
        root = detail(g)
        if first:
            g.mkdir_p(STAGE)
            g.chmod(0o700,STAGE)
            g.write(STAGER,SCRIPT.replace("@IMAGE@",IMAGE).replace("@BUILD@",build["build_id"])
                    .replace("@DIGEST@",build["iso_sha256"]).encode())
            g.chmod(0o755,STAGER)
            g.write(UNIT,SERVICE)
            g.ln_s(UNIT,"/etc/systemd/system/multi-user.target.wants/"+Path(UNIT).name)
        g.upload(str(iso),IMAGE)
        g.chmod(0o600,IMAGE)
        require(g.checksum("sha256",IMAGE)==build["iso_sha256"],"staged image mismatch")
        packed = detail(g)
        g.umount_all()
    return dict(before=root, after_trusted_iso_copy=packed, bytes_reserved=root["free_root_bytes"]-packed["free_root_bytes"])


def finished(vm, phase, timeout):
    try:
        require(vm.proc.wait(timeout=timeout)==0,"QEMU exit failure")
        file = vm.work/(phase+".serial")
        require(file.stat().st_size < 8*1024**2, "oversize serial")
        return file.read_bytes()
    finally:
        vm.stop()
        vm.stream.close()
        vm.sock.close()


def stage(vm, phase, expected):
    vm.boot(phase)
    raw = finished(vm,phase,240)
    mm = re.findall(rb"MING2800_STAGE_OK ([0-9]+) ([0-9]+) ([0-9]+)",raw)
    require(b"MING2800_STAGE_ERROR" not in raw and len(mm)==1,"real stager did not complete")
    with mounted(vm) as (g,p):
        note,tx,home_bytes = home(g,p,user=vm.qa_owner)
        require(note==expected and tx["status"]=="pending" and tx["previous_slot"]=="A"
                and tx["target_slot"]=="B","stage failed to preserve data or choose inactive slot")
        g.mount_ro(p["root_b"],"/")
        b = detail(g)
        require(g.read_file("/etc/ming-ota-slot").strip()==b"B","B was not staged")
        g.umount_all()
    return dict(minimum_free_during_stager=dict(zip(("active_root","boot","home"),map(int,mm[0]))),
                staged_inactive_fs=b, post_stage_home=home_bytes)


def proof(vm, media, source_version="27.0.1", user="ming"):
    require((source_version,user) in (("27.0.1","ming"),("27.0.0-rc.3","mingtester")), "unexpected source fixture")
    vm.qa_owner = user
    iso = media/"ming-os-27.0.1-amd64.iso"
    build = json.loads((media/"build.json").read_bytes())
    require(vm.capacity==28*1024**3 and iso.resolve()==iso and iso.is_file() and not iso.is_symlink()
            and iso.stat().st_size==build["iso_size"]==1860415488 and build["iso_sha256"]==vm.report["lab"]["base_iso_sha256"]
            and build["version"]=="27.0.1" and re.fullmatch(r"2701-release-[a-f0-9]{12}-[0-9]{8}T[0-9]{6}Z",build["build_id"]),
            "wrong OTA test input")
    with iso.open("rb") as f:
        require(hashlib.file_digest(f,"sha256").hexdigest()==build["iso_sha256"],"original ISO checksum")
    report = vm.report["ota"] = dict(passed=False, guest_scope="normal offline stager; disposable exact release artifacts",
                                    from_version=source_version, to_version=build["version"], production_online=False,
                                    cross_version=source_version!=build["version"])
    report["copy_first"] = arm(vm,iso,build,True)
    expected = report["home_before"]
    report["first_stage"] = stage(vm,"floor-stage-one",expected)
    with mounted(vm, True) as (g,p):
        g.mount(p["root_b"],"/")
        g.write("/etc/ming-version",b"deliberate-health-failure\n")
        receipt = json.loads(g.read_file("/etc/ming-os-build.json"))
        receipt["build_id"] += "-deliberate-qa-health-failure"
        g.write("/etc/ming-os-build.json",json.dumps(receipt).encode())
    vm.boot("floor-deliberate-unhealthy-b")
    finished(vm,"floor-deliberate-unhealthy-b",140)
    vm.boot("floor-back-to-a")
    run.signin(vm,vm.test_secret,False)
    time.sleep(52)  # The production retry interval is 45 seconds.
    run.normal_power(vm,"shutdown")
    with mounted(vm) as (g,p):
        note,tx,_ = home(g,p,user=vm.qa_owner)
        require(note==expected and tx["status"]=="rolled_back", "failed health rollback or personal data")
        g.mount_ro(p["root_a"],"/")
        require(g.read_file("/etc/ming-version").strip()==source_version.encode("ascii"),"rollback A was altered")
        g.umount_all()
    report["automatic_rollback_a"] = True
    report["copy_second"] = arm(vm,iso,build,False)
    report["successful_retry"] = stage(vm,"floor-stage-two",expected)
    vm.boot("floor-healthy-b")
    run.signin(vm,vm.test_secret,False)
    # Let the normal health marker/transaction be committed; no test script on B.
    time.sleep(53)
    run.normal_power(vm,"shutdown")
    with mounted(vm) as (g,p):
        note,tx,_ = home(g,p,user=vm.qa_owner)
        require(note==expected and tx["status"]=="confirmed", "healthy B did not preserve data or commit")
        g.mount_ro(p["root_b"],"/")
        require(g.is_file("/etc/ming-update/account-migration.json") and
                g.read_file("/etc/ming-version").strip()==b"27.0.1", "mistook A for healthy B")
    report["healthy_b_login"] = True
    report["personal_note_unchanged"] = True
    report["passed"] = True
