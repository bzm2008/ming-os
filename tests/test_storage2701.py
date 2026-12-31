"""Synthetic receipts only. No media creation, devices or subprocesses except bash syntax checks."""
import copy
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
VM = ROOT/"tools/vm27"
QA = ROOT/"tools/qa/storage2701"
FLOW = ROOT/".github/workflows/ming-2701-storage.yml"
select = runpy.run_path(str(QA/"plan.py"))["select"]
PIN = "53100000000 "+"1"*40+" "+"f"*64+" 1850000000 01"


def test_retry_scope_cannot_change_the_image():
    entries = select(PIN+"\n")
    lanes = json.loads(entries["matrix"])["include"]
    assert len(lanes) == 4 and entries["image_run"] == "53100000000"
    for scope, size in (("cow",2),("routes",1),("files",1),("bios",1),("uefi",1)):
        row = select(PIN+" "+scope+"\n")
        assert row["digest"] == entries["digest"] and row["commit"] == entries["commit"]
        assert len(json.loads(row["matrix"])["include"]) == size
    for wrong in ("", PIN, PIN+" 01\n", PIN+"\n\n", PIN+" world\n", PIN.replace(" 01"," 00")+"\n",
                  PIN.replace("1850000000", "123456789")+"\n"):
        with pytest.raises(ValueError):
            select(wrong)


def test_new_owner_binds_only_qa_payload(monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    import storage_media, initial_owner
    assert storage_media.extended_diagnostics(dict(profile="release-candidate",version="27.0.1",source_commit="1"*40))
    for flag, expected in ((True,"ming"),(False,"mingtester")):
        vm = SimpleNamespace(fresh_owner=flag)
        for name in ("guest","readonly","browser","user","app_probe"):
            source = (VM/("storage_"+name+".py")).read_bytes()
            result = initial_owner.bind_fixture(vm, source)
            compile(result, name, "exec")
            assert result.count(b"127.0.0.1") == source.count(b"127.0.0.1")
            assert ("/home/"+expected).encode() in result
            if flag:
                assert b"mingtester" not in result
            else:
                assert source == result


def base():
    hashes = {k:"b"*64 for k in ("windows","blank","legacy")}
    data = {"build":{"iso_sha256":"f"*64}, "owner-handoff":dict(assigned_username="ming",
            no_install_account_form=True, normal_login_card=True, issued_on_clean_boot=True, entered_twice=True, offline=True),
            "storage-install-target":{"device":"/dev/vdb"}, "storage-summary":dict(system_target="/dev/vdb",match=True),
            "storage-boot-selection":dict(system_target="/dev/vdb",matched=True)}
    for phase in ("before","after-live","final"):
        data["storage-"+phase+"-hashes"] = dict(original=hashes,actual=hashes,unchanged=True)
    return data


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.syspath_prepend(str(QA))
    monkeypatch.delitem(sys.modules, "plan", raising=False)
    return runpy.run_path(str(QA/"verify.py"))["gate"]


def test_writable_requires_logical_comparison_and_disk_only_boot(gate):
    data=base()
    data["storage-independent-boot"]=dict(iso_sha256="f"*64, passed=True, disk_only_login=True,
        firmware="bios",system_target="/dev/vdb",secondary_disks_detached=True,installer_detached=True)
    for phase in ("after-live","final"):
        data["storage-logical-"+phase] = {name:dict(unchanged=True, entire_device=True, includes_sector_zero=True,
            includes_partition_table_and_gaps=True, compare_exit=0,original_sha256="b"*64)
            for name in ("windows","blank","legacy")}
    assert gate(data.__getitem__, "cow","bios")=="/dev/vdb"
    for name in ("windows","blank","legacy"):
        wrong = copy.deepcopy(data)
        wrong["storage-logical-final"][name]["compare_exit"]=1
        with pytest.raises(ValueError):
            gate(wrong.__getitem__,"cow","bios")
    data["storage-independent-boot"]["secondary_disks_detached"]=False
    with pytest.raises(ValueError):
        gate(data.__getitem__,"cow","bios")


def test_routes_do_not_accept_a_download_instead_of_installed_payload(gate):
    data=base()
    data.update({"storage-joined":dict(passed=True,reserve_rejected=True,usb_rejected=True,
        managed_path_verified=True,system_package_unchanged=True,app_noexec_refused=True,directory_bound=True,
        gpt_usb=True,mbr_nvme=True,ntfs_fat_exfat=True,extra_delta_bytes=8000,package_copy_blocks=4096,
        target_device=45,home_device=7,cache_sha256=hashlib.sha256(bytes(range(256))*8192+b"ming-qa-storage").hexdigest()),
        "storage-cut":dict(midwrite=True,qemu_terminated=True),
        "storage-absent":dict(passed=True,no_naked_mount_writes=True,app_offline_refused=True,offline_rejected=True,
            pending_preserved=True),
        "storage-returned":dict(passed=True,package_copy_rejoined=True,sata=True,crash_recovered=True,
            uuid_rejoined=True,app_confirmed=True,app_watermark_refused=True,app_enospc_observed=True,app_upgraded=True,app_reconnected=True,
            app_rollback=True,app_uninstall=True,app_preferences_preserved=True,app_no_home_copy=True,
            app_v1_sha256="a"*64,app_v2_sha256="b"*64,app_free_delta=8192,app_bytes_allocated=8192,
            app_bytes_released=8192,app_disk_dev=12),
        "storage-readonly":dict(passed=True,existing_directory=True,synthetic_hibr_header=True,signature_locked=True),
        "storage-firefox":dict(tested=True,loopback=True,firefox_get=True,secondary_device=True),
        "storage-application-mount":dict(device=12)})
    assert gate(data.__getitem__,"storage","uefi")=="/dev/vdb"
    for key in ("app_no_home_copy","app_upgraded","app_bytes_allocated","app_watermark_refused"):
        wrong=copy.deepcopy(data)
        wrong["storage-returned"][key]=False
        with pytest.raises(ValueError):
            gate(wrong.__getitem__,"storage","uefi")


def test_workflow_only_runs_an_exact_disconnected_guest():
    text=FLOW.read_text()
    for part in ("paths: ['tools/qa/storage2701/request']", "codex/ming-os-27-0-1", "ming-2701-iso.yml",
                 "sudo timeout --kill-after=15s 1950s unshare --net -- env -i", ".head_sha==$sha",
                 ".version==\"27.0.1\"", ".iso_size==$bytes", "guestfs", "ming-owner-init"):
        assert part in text
    for block in text.split("run: |\n")[1:]:
        subprocess.run(["bash", "-n"], input=textwrap.dedent(block.split("\n      - ",1)[0]).encode(), check=True)
    assert not any(x in text for x in ("secrets.", "mkfs", "dd if=", "contents: write", "workflow_dispatch"))


def test_gui_gate_requires_real_side_effects(gate):
    data = base()
    data["storage-gui"] = dict(passed=True,files_desktop=True, ntfs=True, vfat=True, exfat=True, ext4=True,
                               hotplug=True, sata=True, bitlocker=True, hibernation=True)
    data["storage-gui"].update(dirty_unmounted_unknown=True,nvme_exfat_premounted_readonly=True,
                               readonly_mount_dialogs=2,content_sha256=hashlib.sha256(
                                   b"Ming storage synthetic data - original content\r\n").hexdigest())
    assert gate(data.__getitem__, "files", "bios")=="/dev/vdb"
    for key in data["storage-gui"]:
        wrong=copy.deepcopy(data)
        wrong["storage-gui"][key]=False
        with pytest.raises(ValueError):
            gate(wrong.__getitem__, "files", "bios")


def test_gui_only_attaches_the_approved_readonly_usb_backend(monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    import storage_gui_host as control
    import storage_gui as guest
    assert control.ORDER == guest.EVENTS
    monkeypatch.setattr(control, "checked", lambda *_: {"version":"27.0.1"})
    monkeypatch.setattr(control, "verify_windows", lambda *_: None)
    disk = Path("/tmp/ming27-abc12345")
    devices = {"qa-old"}
    writable = False
    calls = []
    def query(command, **opts):
        calls.append((command, opts))
        if command == "query-kvm":
            return dict(enabled=True)
        if command == "qom-list":
            return [dict(name=n) for n in devices]
        if command == "query-block":
            return [dict(inserted=dict(file=str(disk/"windows.raw"),drv="raw",ro=not writable))]
        if command == "device_del":
            devices.remove(opts["id"])
        if command == "device_add":
            devices.add(opts["id"])
    vm = SimpleNamespace(firmware="bios", fresh_owner=True, work=disk, call=query,
                         sock=SimpleNamespace(getpeername=lambda:str(disk/"qmp")),
                         proc=SimpleNamespace(poll=lambda:None))
    writable=True
    with pytest.raises(RuntimeError):
        control.hotplug(vm,True)
    assert not any(name=="device_del" for name,opts in calls)
    writable=False
    control.hotplug(vm,True)
    control.hotplug(vm,False)
    assert devices=={"qa-new"}
    raw, = [opts for name,opts in calls if name=="blockdev-add"]
    assert raw["read-only"] and raw["file"]["read-only"] and raw["file"]["filename"]==str(disk/"windows.raw")
    assert not any(name=="device_del" and opts["id"]!="qa-old" for name,opts in calls)


def test_guest_rejects_real_environment_and_unknown_marker(tmp_path,monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    import storage_gui as guest
    monkeypatch.setattr(guest,"WORK",tmp_path)
    with pytest.raises(RuntimeError):
        guest.guard()
    with pytest.raises(RuntimeError):
        guest.signal("../forbidden")
    assert not list(tmp_path.iterdir())


def test_drive_list_waits_for_complete_snapshot(monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    import storage_gui as guest
    disk = SimpleNamespace(disk_entry={"path":"/dev/vdb"},get_next_sibling=lambda:None)
    win = SimpleNamespace(_disk_loading=True,_disk_again=False,_disk_snapshot=object(),
                          sidebar=SimpleNamespace(get_first_child=lambda:disk))
    assert not guest.row_for(win,"/dev/vdb")
    win._disk_loading=False
    assert guest.row_for(win,"/dev/vdb")==disk
    assert not guest.row_for(win,"/dev/sda")
