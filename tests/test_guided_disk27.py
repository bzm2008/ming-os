"""Pure fixtures for the Live preflight. Never opens a disk or writes boot data."""
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
policy = runpy.run_path(str(ROOT / "tools/iso27/drive-policy.py"), run_name="ming_drive_test")
DEVICE = "/dev/vda"
SYSFS = "/sys/devices/virtual-fixture/block/vda"


def state(**values):
    data = dict(mingWriteDevices=DEVICE, mingChoice=DEVICE, mingSelected=DEVICE,
                mingErase=True, mingDiskSeq="33", mingPlannedLoader=DEVICE,
                bootLoader={"installPath": DEVICE}, rootMountPoint="/tmp/calamares",
                efiSystemPartition="/boot/efi")
    return SimpleNamespace(value=dict(data, **values).get)


def fixture(device):
    return dict(device=device, seq="33", dev=123, sectors=5000, node=SYSFS)


@pytest.mark.parametrize("overrides", [
    {"mingChoice": "/dev/sda"}, {"mingSelected": "/dev/vdb"}, {"mingWriteDevices": ""},
    {"mingWriteDevices": "/dev/vda,/dev/nvme0n1"}, {"mingWriteDevices": "/dev/vda1"},
    {"mingWriteDevices": "/dev/disk/by-id/alias"}, {"mingWriteDevices": "/dev/loop0"},
    {"mingDiskSeq": "34"}, {"mingErase": False}, {"mingErase": None}, {"mingErase": 1},
    {"mingPlannedLoader": "/dev/nvme0n1"}, {"mingPlannedLoader": ""},
    {"mingPlannedLoader": "/dev/vda3"}, {"mingPlannedLoader": None}])
def test_reject_before_any_write(overrides):
    with pytest.raises(ValueError):
        policy["planned"](state(**overrides), "legacy_mbr", fixture)


def test_disk_of_boot_and_efi_must_still_match():
    bios = policy["planned"](state(), "legacy_mbr", fixture)
    efi = policy["planned"](state(mingPlannedLoader=""), "blank_ab", fixture)
    assert bios["device"] == efi["device"] == DEVICE
    for info in (bios, efi):
        policy["verify_mounted"](state(), info, lambda _: SYSFS)
        for point in ("calamares", "home", "boot", "efi") if info == efi else ("calamares", "home", "boot"):
            with pytest.raises(ValueError):
                policy["verify_mounted"](state(), info, lambda p: "/other" if p.name == point else SYSFS)
    with pytest.raises(ValueError):
        policy["verify_mounted"](state(bootLoader={"installPath":"/dev/nvme0n1"}), bios, lambda _: SYSFS)
    with pytest.raises(ValueError):
        policy["verify_mounted"](state(efiSystemPartition="/boot"), efi, lambda _: SYSFS)
    with pytest.raises(ValueError):
        policy["planned"](state(), "dual_boot_preserve", fixture)


def test_changed_or_reused_device_number_rejected(monkeypatch):
    func = policy["recheck"]
    prior = dict(fixture(DEVICE), policy="legacy_mbr")
    monkeypatch.setitem(func.__globals__, "_read", lambda _: prior)
    monkeypatch.setitem(func.__globals__, "mode", lambda: "legacy_mbr")
    monkeypatch.setitem(func.__globals__, "fingerprint", fixture)
    assert func(DEVICE) == prior
    with pytest.raises(ValueError):
        func("/dev/nvme0n1")
    for altered in ({"seq":"34"}, {"sectors":5001}, {"dev":456}, {"node":"/different"}):
        monkeypatch.setitem(func.__globals__, "fingerprint", lambda d: dict(fixture(d), **altered))
        with pytest.raises(ValueError):
            func(DEVICE)


def test_build_installs_reviewed_module_and_both_guards():
    prefix = ROOT / "tools/iso27"
    steps = (prefix / "calamares-config").read_text().split("- exec:\n",1)[1].split("- show:",1)[0]
    names = [line.strip()[2:] for line in steps.strip().splitlines()]
    assert names[0:2] == ["ming-login-preflight@ming-login", "partition"]
    assert names[-4:] == ["ming-boot-preflight@ming-boot-check", "bootloader",
                          "ming-boot-preflight@ming-boot-finish", "umount"]
    assert "policy[\"record\"]" in (prefix/"login-preflight.py").read_text()
    assert "drive-policy.py" in (prefix/"install-assets.py").read_text()
    assert "/usr/local/lib/ming-os/calamares, local" in (prefix/"calamares-config").read_text()
    assert "build-partition-module" in (prefix/"stage-partition-module").read_text()
    with pytest.raises(ValueError):
        runpy.run_path(str(prefix/"partition-policy.py"))["policy"]("future upstream", "")
