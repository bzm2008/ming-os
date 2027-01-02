"""Synthetic metadata and QMP replies only. Never create or attach VM storage."""
import copy
import hashlib
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/storage2702"
VM = ROOT / "tools/vm27"


@pytest.fixture
def suite(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "plan", raising=False)
    return SimpleNamespace(**runpy.run_path(str(HERE / "files.py")))


def records(suite):
    embedded = dict(source_commit="a"*40, version="27.0.2", architecture="amd64", profile="release-candidate",
                    release_eligible=True, xiahai_included=False, build_id="2702-release-aaaaaaaaaaaa-20270101T020304Z")
    build = dict(embedded, iso_sha256="b"*64, iso_size=1850000000)
    profile = dict(embedded=embedded, source_ref=suite.lab.REF, run=53100000001, run_attempt=1,
                   qa_hooks_installed=False, production_signed=False, ship_authorized=False, compressed_readback=True)
    env = dict(suite.lab.SCOPE, GITHUB_SHA="a"*40, CANDIDATE_SHA="a"*40, GITHUB_RUN_ID=str(profile["run"]),
               GITHUB_RUN_ATTEMPT="1", SEALED_MEDIA_HASH=build["iso_sha256"], SEALED_MEDIA_BYTES=str(build["iso_size"]))
    return build, profile, env


def test_version_seal_run_and_host_must_all_match(suite):
    build, profile, env = records(suite)
    suite.lab.binding(build, profile, env)
    for key in env:
        with pytest.raises(ValueError):
            suite.lab.binding(build, profile, dict(env, **{key:"wrong"}))
    with pytest.raises(ValueError):
        suite.lab.binding(build, profile, dict(env, MING_STORAGE_2701="files"))
    for key in profile:
        with pytest.raises(ValueError):
            suite.lab.binding(build, dict(profile, **{key:None}), env)
    with pytest.raises(ValueError):
        suite.lab.binding(dict(build, version="27.0.1"), profile, env)


def test_no_other_lane_or_legacy_storage_requests(suite, monkeypatch):
    build = records(suite)[0]
    monkeypatch.setattr(suite.lab, "host", lambda:build)
    vm = dict(firmware="bios", memory=4096, flags=[], disk_gib=48, storage_check=True, fresh_owner=True)
    for phase in ("setup","returned"):
        suite.lab.check_machine(SimpleNamespace(**vm), phase, build)
    for key, value in dict(cow_check=True, replacement_check=True, fresh_owner=False, firmware="uefi", online_check=True,
                           disk_gib=64, flags=["-drive"], storage_recovery_only=True, memory=2048).items():
        with pytest.raises(ValueError):
            suite.lab.check_machine(SimpleNamespace(**dict(vm, **{key:value})), "setup", build)
    for phase in ("absent", "joined", "cut"):
        with pytest.raises(ValueError):
            suite.lab.check_machine(SimpleNamespace(**vm), phase, build)
    import storage_media
    assert storage_media.extended_diagnostics(build)


def evidence(suite, build):
    original = {k:hashlib.sha256(k.encode()).hexdigest() for k in ("windows","legacy","blank")}
    target = "/dev/vdb"
    rows = {"build": build, "storage-gui-progress":list(suite.ORDER),
            "storage-summary":dict(match=True, system_target=target, observed=[target]),
            "storage-install-target":dict(device=target, size_gib=48, other_drives_readonly=True),
            "storage-boot-selection":dict(firmware="bios",system_target=target,loader_targets=[target],
                                           matched=True, matching_reads=2, reviewed_before_installation=True),
            "owner-handoff":dict(normal_login_card=True,no_install_account_form=True,issued_on_clean_boot=True,
                                 assigned_username="ming",entered_twice=True,offline=True),
            "storage-partition-fixtures":dict(assembled_readback=True,signature_only=True,real_encrypted_data=False,
                                              suspended_memory=False,clean_volume_flags=[0,0],dirty_volume_flags=[1,1]),
            "storage-nvme-guard":dict(qmp_read_only=True,whole_disk_hash_verified=True,exfat_vfs_read_only=True,
                                      after_hash_verified=True,guest_namespace_ro=False,physical_media=False,
                                      whole_disk_sha256=original["legacy"]),
            "storage-gui":dict(passed=True,files_desktop=True,ntfs=True,vfat=True,exfat=True,ext4=True,hotplug=True,
                               sata=True,bitlocker=True,hibernation=True,row_double_click=True,association_unchanged=True,
                               returned_to_files=True,text_verified_by_ocr=True,dirty_unmounted_unknown=True,
                               nvme_exfat_premounted_readonly=True,readonly_mount_dialogs=2,
                               content_sha256=hashlib.sha256(b"Ming storage synthetic data - original content\r\n").hexdigest())}
    for name in suite.HASH_PHASES:
        rows["storage-"+name+"-hashes"] = dict(original=original.copy(), actual=original.copy(), unchanged=True)
    for label,count in (("first",4), ("restart",5)):
        rows["storage-discovery-"+label] = dict(disks=count,sata_ext4=count==5,usb_gpt_parts=5,
             internal_nvme_mbr_parts=4,ntfs_count=3,fat=True,exfat=True,encrypted_signature=True,
             recovery_and_pool=True,empty_disk=True)
    for phase in ("live", "installed", "storage-returned"):
        drives=[dict(name="disposable.qcow2",type="qcow2",readonly=False)]
        drives.extend(dict(name=name+".raw",type="raw",readonly=True) for name in original)
        if phase=="live":
            drives.append(dict(name="ming-os-27.0.2-amd64.iso",type="raw",readonly=True))
        if phase=="storage-returned":
            drives.append(dict(name="data.raw",type="raw",readonly=False))
        rows[phase+"-media"]=dict(phase=phase, firmware="bios", network="none", memory_mib=4096, drives=drives)
    return rows


def test_missing_proof_and_unsafe_inputs_block_verdict(suite):
    build = records(suite)[0]
    rows = evidence(suite, build)
    assert suite.gate(rows.__getitem__, build) == "/dev/vdb"
    for name in rows:
        assert name in suite.JSON
        with pytest.raises((ValueError,KeyError)):
            suite.gate({k:v for k,v in rows.items() if k!=name}.__getitem__, build)
    for phase in suite.HASH_PHASES:
        damaged = copy.deepcopy(rows)
        damaged["storage-"+phase+"-hashes"]["actual"]["windows"] = "0"*64
        with pytest.raises(ValueError):
            suite.gate(damaged.__getitem__, build)
    for phase in ("live", "installed", "storage-returned"):
        damaged = copy.deepcopy(rows)
        damaged[phase+"-media"]["drives"][1]["readonly"] = False
        with pytest.raises(ValueError):
            suite.gate(damaged.__getitem__, build)
    for name, key, value in (("storage-boot-selection","loader_targets",["/dev/vda"]),
                             ("storage-gui","text_verified_by_ocr",False), ("storage-gui","hotplug",False),
                             ("storage-nvme-guard","whole_disk_hash_verified",False),
                             ("storage-nvme-guard","whole_disk_sha256","a"*64)):
        damaged = copy.deepcopy(rows)
        damaged[name][key] = value
        with pytest.raises(ValueError):
            suite.gate(damaged.__getitem__, build)


def test_host_entry_and_guest_bindings(suite):
    subprocess.run(["bash","-n",HERE/"files.sh"], check=True)
    assert not any(k in suite.JSON|suite.PNG for k in ("account","greeter","owner-first-empty","desktop","storage-gui-failure.png"))
    assert "storage-gui-failure" not in suite.PNG and "storage-gui-editor" in suite.PNG
    import initial_owner
    for name in ("storage_gui", "storage_guest"):
        body = initial_owner.bind_fixture(SimpleNamespace(fresh_owner=True), (VM / (name+".py")).read_bytes())
        assert b"27.0.2" in body and b"mingtester" not in body
        compile(body, name, "exec")
    code = (HERE/"files.sh").read_text()
    assert "unshare --net -- env -i" in code and "MING_STORAGE_2702=files" in code
    assert "GH_TOKEN" not in code and "gh run" not in code


def test_hotplug_2702_rejects_untrusted_drive_or_qmp_peer(suite, monkeypatch):
    import storage_gui_host as control
    build = records(suite)[0]
    monkeypatch.setattr(control, "checked", lambda *_:build)
    monkeypatch.setattr(control, "verify_windows", lambda *_:None)
    work = Path("/tmp/ming27-qa123456")
    source = dict(file=str(work/"windows.raw"), drv="raw", ro=True)
    devices = {"qa-old"}
    writes = []

    def qmp(command, **args):
        if command == "query-kvm":
            return {"enabled":True}
        if command == "query-block":
            return [{"inserted":source}]
        if command == "qom-list":
            return [{"name":key} for key in devices]
        writes.append((command, args))
        if command == "device_del":
            devices.remove(args["id"])
        elif command == "device_add":
            devices.add(args["id"])

    vm = SimpleNamespace(work=work, call=qmp, firmware="bios", fresh_owner=True,
                         proc=SimpleNamespace(poll=lambda:None),
                         sock=SimpleNamespace(getpeername=lambda:str(work/"qmp")))
    for key, value in (("ro",False),("drv","qcow2"),("file",str(work/"unexpected.raw"))):
        old = source[key]
        source[key] = value
        with pytest.raises((ValueError,RuntimeError)):
            control.hotplug(vm,True)
        source[key] = old
    with monkeypatch.context() as patch:
        patch.setattr(vm.sock,"getpeername",lambda:str(work/"other"))
        with pytest.raises(RuntimeError):
            control.hotplug(vm,True)
    assert not writes
    control.hotplug(vm,True)
    control.hotplug(vm,False)
    assert devices == {"qa-new"} and [command for command,_ in writes] == ["device_del","blockdev-add","device_add"]
    assert writes[1][1]["read-only"] and writes[1][1]["file"]["read-only"]
    assert writes[1][1]["file"]["filename"] == source["file"]
