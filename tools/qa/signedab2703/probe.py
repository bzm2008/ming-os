"""Disposable KVM only. See README for real candidate versus synthetic update boundaries."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
VM27 = HERE.parents[1]/"vm27"
sys.path[:0] = [str(HERE),str(VM27),str(HERE.parent)]
from signedab2703 import fixtures, meter
from signedab2702 import probe as previous
import beta_stage_pin
import candidate_identity
import continuity_checks
import initial_owner
import owner_probe
import preservation2701
import preservation_guest as guest
import previous_transition as prev
import run

TEMP = Path("/home/runner/work/_temp")
REPORT = TEMP/"signedab2703"
BRANCH = "refs/heads/codex/qa-2703-fault02"
GiB = fixtures.GIB
CASES = {"26":26*GiB, "retail28":28_000_000_000, "legacy":48*GiB}
LOCAL = "/ming/本地更新"


def serial_events(raw):
    # The guest also emits boot logs. Reject every unrecognised line or suffix,
    # even when it starts with a recognised event prefix.
    fixed = re.compile(
        r"PREVIOUS_(?:(?:BOOT|DESKTOP)_[AB]_(?:seed|accepted1|upgraded|returned|persisted|recovered|rejected)"
        r"|OOBE_OPEN|WATCH_READY|WATCH_END)"
        r"|PRESERVE_(?:DISPLAY_MANAGER|GREETER_PROCESS|USER_SESSION|PROFILE_BEGIN|STAGE_FINISHED"
        r"|WRONG_KEY_REJECTED|PRESSURE_REJECTED|VERIFIED|REMOVE_USB|(?:ERROR|METER_LINE)_[0-9]{1,4}"
        r"|DIAG_(?:SPACE|ACCOUNT|SIGNATURE|CAPACITY|TOO_SMALL|GRUB))")
    detail = re.compile(r"PRESERVE_CLI_(SCAN|STAGE|STATUS)_RC_(SIG[1-9][0-9]{0,2}|[0-9]{1,3})_REASON_([A-Z0-9_]+)")
    safe = []
    for line in raw.splitlines():
        if len(line)>120 or not line.isascii():
            continue
        label = line.strip().decode("ascii")
        if fixed.fullmatch(label):
            safe.append(label)
            continue
        match = detail.fullmatch(label)
        if match:
            op,code,reason = match.groups()
            rc = -int(code[3:]) if code.startswith("SIG") else int(code)
            if -127<=rc<=255 and reason.lower() in meter.REASONS:
                canonical_code = str(rc) if rc>=0 else "SIG"+str(-rc)
                safe.append(f"PRESERVE_CLI_{op}_RC_{canonical_code}_REASON_{reason}")
    return safe[-32:]


def candidate():
    folder = TEMP/"media"
    assert folder.resolve(strict=True)==folder
    source = "dee7a0cad109c962638297949df17babd016f52e"
    os.environ["CANDIDATE_SHA"] = source
    image = run.verified_iso(folder)
    info = json.loads((folder/"build.json").read_bytes())
    assert info["version"]=="27.0.3" and info["profile"]=="release-candidate"
    assert info["release_eligible"] and info["architecture"]=="amd64"
    assert GiB <= info["iso_size"] <= 4*GiB and info["iso_sha256"]!=fixtures.OLD["iso_sha256"]
    assert info["iso_sha256"]=="a5d5e6a205a872cc6cdf5bcb38dcb6bebe18f1afc3b0f281324f3dde1a51aa81"
    info["run"] = "53284040819"
    beta_stage_pin.provenance(folder,info)
    assert initial_owner.detect(image) and image.name in run.INSTALLER_ISOS
    return image,info


def observer(role,slot,legacy):
    # Only the test observer maps phases to the pre-existing synthetic data fixture.
    # The real health service, GRUB, public key, owner and account migration are untouched.
    assert role in ("seed","intermediate","final") and slot in "AB"
    rules = {"seed":'fresh) phase=seed; required=fresh ;;\n    rollback_required|rolled_back) phase=recovered; required=rolled_back ;;\n    confirmed) phase=returned; required=confirmed ;;',
             "intermediate":'pending) phase=accepted1; required=confirmed ;;\n    confirmed) phase=returned; required=confirmed ;;',
             "final":'pending) phase=upgraded; required=confirmed ;;\n    confirmed) phase=persisted; required=confirmed ;;'}
    source = guest.OBSERVE
    state_start = source.index("case '@SLOT@'")
    state_end = source.index("xfce=false")
    state = 'case "$state" in\n    '+rules[role]+'\n    *) exit 2 ;;\nesac\n'
    state += 'action=$phase\necho PREVIOUS_BOOT_@SLOT@_$phase >/dev/ttyS0\n'
    if role!="seed":
        state += """jq -e '.build_id=="@BUILD@"' /etc/ming-update/account-migration.json >/dev/null
"""
    if not legacy:
        state += """if [[ $phase == accepted1 ]]; then action=upgraded; fi
if [[ $phase == upgraded ]]; then action=persisted; fi
"""
    source = '[[ ! -e /etc/ming-update/owner-pending.json ]]\n'+source[:state_start]+state+source[state_end:]
    assert source.count(' - "$phase"')==1 and source.count('${entry}B')==1 and source.count('${entry}A')==2
    source = source.replace(' - "$phase"', ' - "$action"')
    prior = "B" if slot=="A" else "A"
    return source.replace('${entry}B','${entry}@SLOT@').replace('${entry}A','${entry}'+prior)


def install_observer(vm,g,slot,role,info):
    assert not g.exists(guest.ROOT) and not g.is_symlink(guest.ROOT)
    g.mkdir_mode(guest.ROOT,0o700)
    for name in ("continuity.py","user.py"):
        g.write(guest.ROOT+"/"+name,initial_owner.bind_fixture(vm,(VM27/"continuity_guest.py").read_bytes()))
    script = guest.render(observer(role,slot,vm.legacy),info,slot,"patch2701",info,"")
    guest.install_unit(g,"observe",initial_owner.bind_fixture(vm,script),
        "After=ming-slot-users.service ming-owner-setup.service\nBefore=ming-preserve-stage.service\n"
        "ConditionPathExists=!"+guest.ROOT+"/armed")
    if role!="final":
        g.write(guest.ROOT+"/meter.py",(HERE/"meter.py").read_bytes())
        script = guest.render((HERE/"stage.sh").read_text(),info,slot,"patch2701",info,"")
        guest.install_unit(g,"stage",script,"After=ming-slot-users.service\nConditionPathExists="+guest.ROOT+"/armed")


class Machine(previous.Machine):
    def check_disk(self):
        assert self.work.parent==Path("/tmp") and self.work.resolve()==self.work
        assert self.work.stat().st_uid==0 and self.work.stat().st_mode & 0o777 == 0o700
        assert self.disk==self.work/"disposable.qcow2" and self.disk.resolve()==self.disk
        assert self.disk.is_file() and self.disk.stat().st_nlink==1 and self.disk.stat().st_uid==0
        assert self.proc is None or self.proc.poll()==0
        info = json.loads(subprocess.check_output(["qemu-img","info","-f","qcow2","--output=json",self.disk],timeout=15))
        assert info["virtual-size"]==self.capacity==CASES[self.case] and info["format"]=="qcow2"
        assert not info.get("snapshots") and not info.get("backing-filename")
        assert not info["format-specific"]["data"].get("data-file")

    def boot(self,name,iso=None):
        self.check_disk()
        self.phase = name
        assert name in ("live","seed","first","accepted1","unplug","second","upgraded","returned","persisted") or (
            self.fault and name in ("rejected","recovered"))
        assert (iso==self.baseline_image if name=="live" else iso is None) and not self.serial.exists()
        if name in ("second","unplug"):
            assert self.usb==self.work/"readonly-usb.raw" and self.usb.resolve(strict=True)==self.usb
            assert fixtures.digest(self.usb)==self.usb_sha
        run.VM.boot(self,name,iso)
        assert self.call("query-kvm")["enabled"] and self.proc.args[self.proc.args.index("-nic")+1]=="none"
        data = json.loads((self.out/(name+"-media.json")).read_bytes())
        assert data["network"]=="none" and data["memory_mib"]==self.memory and data["firmware"]==self.firmware
        if name in ("second","unplug"):
            self.call("blockdev-add",driver="raw",file={"driver":"file","filename":str(self.usb),"read-only":True},
                      **{"node-name":"qadisk","read-only":True})
            self.call("device_add",driver="usb-storage",drive="qadisk",id="qausb",serial="MingOfflineQA",removable=True)
        drives = [d["inserted"] for d in self.call("query-block") if "inserted" in d]
        actual = [(d["file"],d["image"]["virtual-size"],d["ro"]) for d in drives if not d["file"].endswith(".fd")]
        want = [(str(self.disk),self.capacity,False)]
        if iso:
            want.append((str(iso),iso.stat().st_size,True))
        if name in ("second","unplug"):
            want.append((str(self.usb),self.usb.stat().st_size,True))
            data.update(usb_readonly=True,usb_sha256=self.usb_sha,usb_size=self.usb.stat().st_size)
        assert sorted(actual)==sorted(want)
        self.record("boot-"+name,dict(data,kvm=True,capacity_bytes=self.capacity))

    def wait(self,name,pattern,timeout=100,interval=3):
        if name=="partition" and self.case=="retail28":
            # Calamares rounds decimal 28 GB to 26.08 GiB. Require a visible
            # erase option and exact logical capacity independently via QMP.
            from PIL import Image
            from installer_view import disk_option
            seen = super().wait(name,r"/dev/vda|抹除磁盘|26[.,]08GiB",timeout,interval)
            assert self.report["boot-live"]["capacity_bytes"]==28_000_000_000
            with Image.open(self.capture("size-selector")) as image:
                disk_option(image.convert("RGB"))
            return seen+" QMP:/dev/vda 26GiB"
        return super().wait(name,pattern,timeout,interval)

    @contextmanager
    def mounted(self,write=False):
        import guestfs
        self.check_disk()
        assert self.proc.poll()==0
        g = guestfs.GuestFS(python_return_dict=True)
        try:
            g.set_backend("direct")
            g.set_network(False)
            g.add_drive_opts(str(self.disk),format="qcow2",readonly=not write)
            g.launch()
            disk, = g.list_devices()
            table = g.part_get_parttype(disk)
            assert g.blockdev_getsize64(disk)==self.capacity and table==("gpt" if self.firmware=="uefi" else "msdos")
            volumes = {g.vfs_uuid(p):p for p in g.list_partitions() if g.vfs_type(p)=="ext4"}
            assert len(volumes)==4
            if not hasattr(self,"layout"):
                for uuid,part in volumes.items():
                    g.mount_ro(part,"/")
                    if g.is_file(prev.SLOTS):
                        assert not hasattr(self,"layout")
                        self.layout = json.loads(g.read_file(prev.SLOTS))
                        assert self.layout["layout"]=="ming-ab-v1" and self.layout["slots"]["A"]["uuid"]==uuid
                    g.umount_all()
            roles = {**self.layout["slots"],"boot":self.layout["boot"],"home":self.layout["home"]}
            parts = {name:volumes[value["uuid"]] for name,value in roles.items()}
            assert set(parts)=={"A","B","boot","home"} and len(set(parts.values()))==4
            assert all(v["device"]=="/dev/disk/by-uuid/"+v["uuid"] for v in roles.values())
            sizes = {name:g.blockdev_getsize64(part) for name,part in parts.items()}
            assert min(sizes["A"],sizes["B"])>=10*GiB
            if "layout" not in self.report:
                self.record("layout",dict(bytes=sizes,table=table))
            yield g,parts
            g.umount_all()
            g.shutdown()
        finally:
            g.close()

    def verify_root(self,g,slot,identity=True):
        desired = self.slots[slot]
        build = json.loads(g.read_file(prev.IDENTITY))
        assert all(build[k]==desired[k] for k in ("version","build_id","source_commit","profile","release_eligible"))
        assert g.read_file("/etc/ming-ota-slot").strip().decode()==slot
        assert g.read_file("/etc/ming-version").strip().decode()==build["version"]
        assert json.loads(g.read_file(prev.SLOTS))==self.layout
        assert g.checksum("sha256",beta_stage_pin.KEY)==beta_stage_pin.KEY_SHA
        pin="/etc/ming-update/scallion-recovery-pin.json"
        if build["version"]=="27.0.2" or build["source_commit"]=="dee7a0cad109c962638297949df17babd016f52e":
            assert not g.exists(pin) and not g.is_symlink(pin)
        else:
            assert g.realpath(pin)==pin and g.is_file(pin)
            st=g.lstatns(pin)
            assert st["st_uid"]==st["st_gid"]==0 and st["st_mode"]&0o7777==0o644 and st["st_nlink"]==1
            assert g.checksum("sha256",pin)=="2f005d2e94e277d7f4ccd3938534a8bb7a3b3f64add9555c115c122cb7f31683"
            if "recovery-pin-"+slot not in self.report:
                self.record("recovery-pin-"+slot,dict(public_key_verified=True,mode="0644",uid=0,gid=0))
        if identity:
            assert previous.account(g)==self.identity
            if desired!=self.old:
                assert json.loads(g.read_file(previous.MIGRATION))["build_id"]==build["build_id"]
        programs = {name:g.checksum("sha256",name) for name in previous.ENGINE}
        version = "legacy" if build["version"]=="27.0.2" else "candidate"
        if version=="legacy":
            assert programs==dict(previous.ENGINE, **{"/usr/local/bin/ming-update":
                "1d39303e9efe7126ae72d245fd00c700078264ce2567a1a7d38ab037a1696ef9"})
        if "engine-"+version not in self.report:
            self.record("engine-"+version,programs)
        assert self.report["engine-"+version]==programs

    def installed(self,machine,secret,cycles):
        assert machine is self and self.fresh_owner and cycles==1
        self.test_secret = secret
        self.click(1103,633)
        time.sleep(1.5)
        self.call("system_powerdown")
        for _ in range(12):
            try:
                self.finish(12)
                break
            except subprocess.TimeoutExpired:
                self.key("ret")
        else:
            raise TimeoutError("live shutdown")
        self.flags.extend(["-smbios","type=1,manufacturer=QEMU,product=MingQAPrevious"])
        with self.mounted(write=True) as (g,parts):
            g.mount_ro(parts["B"],"/")
            assert set(g.ls("/")) <= {"lost+found"}
            g.umount_all()
            g.mount(parts["A"],"/")
            self.verify_root(g,"A",False)
            assert g.is_file("/etc/ming-update/owner-pending.json")
            install_observer(self,g,"A","seed",self.old)
        self.desktop("seed","A")
        with self.mounted() as (g,parts):
            g.mount_ro(parts["A"],"/")
            assert g.is_file("/etc/ming-update/owner-claimed.json") and not g.exists("/etc/ming-update/owner-pending.json")
            self.identity = previous.account(g)
            g.umount_all()
            g.mount_ro(parts["home"],"/")
            assert not g.exists(prev.TRANSACTION)
            self.before = self.read_home(g,False)
        self.record("before",self.before)

    def arm(self,attempt,base,update,key,bundle,fingerprint):
        active = "A" if attempt=="first" else "B"
        assert self.slots[active]==base and hashlib.sha256(key).hexdigest()!=beta_stage_pin.KEY_SHA
        spec = dict(update,base=base["version"],fingerprint=fingerprint)
        with self.mounted(write=True) as (g,parts):
            g.mount(parts[active],"/")
            self.verify_root(g,active)
            assert g.realpath(guest.ROOT)==guest.ROOT and not g.exists(guest.ROOT+"/armed")
            if attempt!="second":
                assert not g.exists(guest.ROOT+"/spec.json")
                g.write(guest.ROOT+"/spec.json",json.dumps(spec).encode())
                g.write(guest.ROOT+"/lab.pub",key)
                g.chmod(0o644,guest.ROOT+"/lab.pub")
            else:
                assert json.loads(g.read_file(guest.ROOT+"/spec.json"))==spec
                assert g.read_file(guest.ROOT+"/lab.pub")==key
            g.write(guest.ROOT+"/armed",attempt.encode())
            g.umount_all()
            if attempt=="first":
                g.mount(parts["home"],"/")
                assert not g.exists(LOCAL) and g.realpath("/ming")=="/ming"
                g.mkdir_mode(LOCAL,0o700)
                name = LOCAL+"/"+bundle.name
                g.upload(str(bundle),name)
                assert g.checksum("sha256",name)==fingerprint
                g.chmod(0o600,name)
                for path in (LOCAL,name):
                    g.chown(self.before["uid"],self.before["gid"],path)
                self.local_bundle = name,fingerprint
                self.record("source-folder",dict(bundle_bytes=g.filesize(name),bundle_sha256=fingerprint,
                                                source_device=parts["home"],remaining_bytes=free(g)))

    def examine(self,phase,slot,update,pending=False,arm_role=None):
        target = "B" if self.legacy or phase in ("first","accepted1","unplug") else "A"
        prior = "A" if target=="B" else "B"
        default = prior if pending else target
        once = target if pending else prior if phase=="upgraded" else None
        result = dict(slot=slot,version=self.slots[slot]["version"],target_slot=target,remaining_bytes={})
        with self.mounted(write=bool(arm_role)) as (g,parts):
            for name in ("A","B"):
                if arm_role and name==target:
                    g.mount(parts[name],"/")
                else:
                    g.mount_ro(parts[name],"/")
                self.verify_root(g,name,not (pending and name==target))
                result["remaining_bytes"][name]=free(g)
                if arm_role and name==target:
                    assert not g.exists(previous.MIGRATION)
                    if not self.fault:
                        install_observer(self,g,name,arm_role,self.slots[name])
                g.umount_all()
            g.mount_ro(parts["home"],"/")
            assert not g.exists("/.ming-first-run/scallion-recovery-v1.json")
            tx = json.loads(g.read_file(prev.TRANSACTION))
            assert tx["status"]==("pending" if pending else "confirmed")
            assert tx["previous_slot"]==prior and tx["target_slot"]==target
            assert tx["version"]==update["version"] and tx["build_id"]==update["build_id"]
            assert tx["checksum"]==update["iso_sha256"]
            result["transaction"] = tx["status"]
            result["remaining_bytes"]["home"] = free(g)
            home = self.read_home(g,phase!="first")
            if phase=="first":
                assert home==self.before
            elif not hasattr(self,"edited"):
                continuity_checks.compare_edits(self.before,home)
                self.edited = home
            else:
                assert self.edited==home
            result["home"] = home
            path,expected = self.local_bundle
            assert g.checksum("sha256",path)==expected
            assert g.lstatns(path)["st_uid"]==self.before["uid"]
            g.umount_all()
            g.mount_ro(parts["boot"],"/")
            env = g.read_file("/grub/grubenv").decode().splitlines()
            saved = [row[12:] for row in env if row.startswith("saved_entry=")]
            next_values = [row[11:] for row in env if row.startswith("next_entry=")]
            if pending and target=="B":
                assert saved in ([],[""],[prev.ENTRY+"A"])
            else:
                assert saved==[prev.ENTRY+default]
            assert next_values==[prev.ENTRY+once] if once else next_values in ([],[""])
            for path,digest in self.expected_boot.items():
                assert g.checksum("sha256",path.replace("/B/","/"+target+"/"))==digest
            result.update(saved=saved,next_entry=next_values,boot_payload_matches_candidate=True,
                          original_bundle_preserved=True,identity_preserved=True)
        self.record(phase+"-pending" if pending else phase+"-state" if phase=="unplug" else phase,result)

    def apply(self,attempt,base,update,key,bundle,fingerprint):
        self.arm(attempt,base,update,key,bundle,fingerprint)
        self.boot(attempt)
        if attempt=="unplug":
            self.await_label(b"PRESERVE_REMOVE_USB",400)
            self.call("device_del",id="qausb")
        raw = self.finish(895)
        assert raw.count(b"PRESERVE_STAGE_FINISHED")==1 and raw.count(b"PRESERVE_VERIFIED")==1
        active = "A" if attempt=="first" else "B"
        target = "A" if active=="B" else "B"
        with self.mounted() as (g,parts):
            g.mount_ro(parts[active],"/")
            output = guest.ROOT+"/"+attempt+".metrics"
            assert g.is_file(output) and g.filesize(output)<16*1024
            metric = json.loads(g.read_file(output))
            assert metric["bundle_sha256"]==fingerprint and metric["payload_sha256"]==update["iso_sha256"]
            assert metric["active"]==active and metric["target"]==target
            assert metric["scan_only_no_writes_to_inactive"] and metric["samples"]>0
        if attempt=="first":
            assert raw.count(b"PRESERVE_WRONG_KEY_REJECTED")==1
            metric["wrong_key_rejected"] = True
            if not self.legacy:
                assert metric["near_full_rejected"]
        if attempt=="unplug":
            assert metric["partial_cleaned"] and metric["no_inactive_write"] and metric["transaction_unchanged"]
            self.record(attempt,metric)
            self.examine("unplug",active,base)
        else:
            assert metric["staged"] and metric["status_readback"] and (self.legacy or metric["staging_reclaimed"])
            self.record(attempt,metric)
            self.slots[target]=update
            kind = "final" if self.legacy or attempt=="second" else "intermediate"
            self.examine(attempt,active,update,True,kind)

    def update(self,base,index):
        with tempfile.TemporaryDirectory(dir=self.work) as directory:
            tmp = Path(directory)
            image = self.image if self.legacy else tmp/"synthetic.iso"
            info = self.candidate if self.legacy else fixtures.repack(self.image,image,self.candidate,index)
            self.record("payload-"+str(index),dict(info,synthetic=not self.legacy))
            key,bundle,fingerprint = fixtures.pack(tmp/"payload",base["version"],info,image)
            if index==1:
                self.apply("first",base,info,key,bundle,fingerprint)
            else:
                self.usb = self.work/"readonly-usb.raw"
                # The parent temp directory remains 0700 on the host. Inside the
                # optical filesystem the ordinary user must be able to scan.
                bundle.parent.chmod(0o755)
                bundle.chmod(0o644)
                fixtures.optical(bundle.parent,self.usb)
                self.usb_sha = fixtures.digest(self.usb)
                self.apply("unplug",base,info,key,bundle,fingerprint)
                self.apply("second",base,info,key,bundle,fingerprint)
                assert fixtures.digest(self.usb)==self.usb_sha
            return info

    def exercise_fault(self):
        """Only a stopped disposable B loses execute access. No test-driven rollback."""
        assert self.legacy and self.fault and self.firmware=="uefi" and self.case=="legacy"
        assert self.report["first-pending"]["transaction"]=="pending"
        assert self.report["first"]["payload_sha256"]==self.candidate["iso_sha256"]
        wm="/usr/bin/ming-wm"
        with self.mounted(write=True) as (g,parts):
            g.mount(parts["B"],"/")
            self.verify_root(g,"B",False)
            assert not g.exists(previous.MIGRATION)
            assert not g.exists(guest.ROOT) and not g.is_symlink(guest.ROOT)
            g.mkdir_mode(guest.ROOT,0o700)
            assert g.realpath(wm)==wm and g.is_file(wm)
            mode=g.lstatns(wm)["st_mode"]&0o7777
            assert mode&0o111 and not mode&0o7000
            digest=g.checksum("sha256",wm)
            g.chmod(mode & ~0o111,wm)
            witness = """[[ ! -x /usr/bin/ming-wm ]]
jq -e '.build_id=="@BUILD@"' /etc/ming-update/account-migration.json >/dev/null
jq -e '.status=="pending" and .checksum=="@DIGEST@"' "$tx" >/dev/null
echo PREVIOUS_BOOT_B_rejected >/dev/ttyS0
"""
            script=guest.render(witness,self.candidate,"B","patch2701",self.candidate,"")
            guest.install_unit(g,"witness",script,"After=ming-slot-users.service")
        self.record("fault",dict(slot="B",file=wm,sha256=digest,mode_before=oct(mode),
                                mode_after=oct(mode & ~0o111),version_unchanged=True))
        self.boot("rejected")
        started=time.monotonic()
        self.await_label(b"PREVIOUS_BOOT_B_rejected",85)
        # No key events, login or power commands. QEMU -no-reboot records a guest reset.
        initial_owner.inspect_screen(self,False,export_blank=True,timeout=70)
        raw=self.finish(240,"guest-reset")
        assert raw.count(b"PREVIOUS_BOOT_B_rejected")==1 and b"PREVIOUS_DESKTOP_B_" not in raw
        shutil.copyfile(self.out/"greeter.png",REPORT/"session-rejected.png")
        self.record("reset",dict(guest_reset=True,actual_slot="B",no_login=True,
                                 elapsed_seconds=round(time.monotonic()-started,3)))
        for phase in ("rejected","recovered"):
            if phase=="recovered":
                self.desktop("recovered","A")
            with self.mounted() as (g,parts):
                state=prev.read_state(g,parts,self.candidate,phase,home_reader=self.read_home)
                assert state["home"]==self.before
                g.mount_ro(parts["A"],"/")
                self.verify_root(g,"A")
                assert g.lstatns(wm)["st_mode"]&0o111
                g.umount_all()
                g.mount_ro(parts["B"],"/")
                self.verify_root(g,"B")
                assert g.checksum("sha256",wm)==digest and not g.lstatns(wm)["st_mode"]&0o111
                g.umount_all()
                g.mount_ro(parts["boot"],"/")
                assert all(g.checksum("sha256",k)==v for k,v in self.expected_boot.items())
            state.update(migration_receipt=True,identity_preserved=True,boot_payload_intact=True,
                         failure_reason="Ming OS A/B health check failed")
            self.record(phase,state)
        assert set(self.report["sessions"])=={"seed","recovered"}
        self.record("continuity",dict(sequence="A-B(rejected)-A",automatic_health_rollback=True,
                    manual_grub_selection=False,original_public_key_unchanged=True,
                    owner_password_same=True,application_readback=True,oobe_repeated=False))
        self.record("passed",True)

    def exercise(self):
        self.slots = {"A":self.old}
        os.environ["CANDIDATE_SHA"] = self.old["source_commit"]
        with patch.object(run,"cold_boot",self.installed):
            if self.legacy:
                # No companion profile on public downloads. This one exact old ISO
                # has already passed whole-image, embedded receipt and owner hashes.
                with patch.object(initial_owner,"detect",lambda path:path==self.baseline_image):
                    run.exercise(self,self.baseline_image,1)
            else:
                run.exercise(self,self.baseline_image,1)
        os.environ["CANDIDATE_SHA"] = self.candidate["source_commit"]
        first = self.update(self.old,1)
        if self.fault:
            return self.exercise_fault()
        if self.legacy:
            final,target,prior = first,"B","A"
        else:
            self.desktop("accepted1","B")
            self.examine("accepted1","B",first)
            final,target,prior = self.update(first,2),"A","B"
        for phase,slot in (("upgraded",target),("returned",prior),("persisted",target)):
            self.desktop(phase,slot)
            self.examine(phase,slot,final)
        self.record("continuity",dict(sequence="A-B-A-B" if self.legacy else "A-B-A-B-A",
            signed_updates=1 if self.legacy else 2,manual_return="grub-reboot previous once",
            reboot_saved_default=True,production_signed=False,automatic_health_failure_test=False,
            owner_password_same=True,application_readback=True,oobe_repeated=False))
        self.record("passed",True)


def free(g):
    stats = g.statvfs("/")
    return stats["bavail"]*stats["frsize"]


def main(firmware,case,mode="normal"):
    if not (__debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform=="linux"
            and os.geteuid()==0 and owner_probe.private_network() and Path("/dev/kvm").is_char_device()
            and os.environ.get("GITHUB_ACTIONS")==os.environ.get("CI")=="true"
            and os.environ.get("GITHUB_REF")==BRANCH and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("LIBGUESTFS_BACKEND")=="direct" and TEMP.resolve(strict=True)==TEMP
            and firmware in ("bios","uefi") and case in CASES
            and (mode=="normal" or (mode=="fault" and firmware=="uefi" and case=="legacy"))):
        raise SystemExit("requires private hosted CI KVM and approved test case")
    previous.REPORT = REPORT
    REPORT.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="ming-previous-") as directory:
        os.environ["HOME"] = directory
        vm = Machine(Path(directory),Path(directory),firmware,memory=2048)
        vm.start = time.monotonic()
        vm.fault=mode=="fault"
        vm.case,vm.capacity,vm.legacy = case,CASES[case],case=="legacy"
        vm.report = dict(qa_run=os.environ["GITHUB_RUN_ID"],qa_source=os.environ["GITHUB_SHA"],case=case,firmware=firmware,mode=mode,passed=False,sessions={},kvm_only=True,
                         production_signing=False,settings_ui=False,real_usb=False,synthetic_updates=not vm.legacy)
        try:
            vm.record("started",True)
            vm.image,vm.candidate = candidate()
            vm.expected_boot = preservation2701.candidate_boot(vm.image)
            vm.record("candidate",vm.candidate)
            if vm.legacy:
                vm.baseline_image = TEMP/"old2702/ming-os-27.0.2-amd64.iso"
                vm.old = fixtures.legacy_media(vm.baseline_image,vm.work)
                assert candidate_identity.match(vm.old,fixtures.OLD["source_commit"])
            else:
                vm.baseline_image,vm.old = vm.image,vm.candidate
            vm.record("baseline",vm.old)
            # The base VM creates an empty private 48 GiB virtual drive.
            # Resize only that never-booted QCOW2, before the first attachment.
            assert vm.disk==vm.work/"disposable.qcow2" and vm.disk.resolve()==vm.disk
            assert vm.proc is None and vm.disk.is_file() and vm.disk.stat().st_nlink==1
            if not vm.legacy:
                fixtures.command("qemu-img","resize","-f","qcow2","--shrink",vm.disk,str(vm.capacity))
            vm.disk_gib = vm.capacity//GiB
            vm.exercise()
        except Exception as exc:
            raw = vm.serial.read_bytes() if vm.serial.is_file() and vm.serial.stat().st_size<8*1024**2 else b""
            events = serial_events(raw)
            frames = traceback.extract_tb(exc.__traceback__)
            vm.record("failure",dict(phase=vm.phase,error=type(exc).__name__,
                      frames=[f"{Path(f.filename).name}:{f.lineno}" for f in frames],
                      events=events))
            raise SystemExit("Offline rehearsal failed; inspect the redacted report") from None
        finally:
            vm.stop()


if __name__=="__main__":
    main(*sys.argv[1:])
