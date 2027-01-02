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
    return dict(device=device, seq="33", dev=123, sectors=26 * 1024**3 // 512, node=SYSFS)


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


@pytest.mark.parametrize("mode,loader", [("legacy_mbr", DEVICE), ("blank_ab", "")])
def test_preflight_capacity_before_partition_and_no_minimum_for_manual(mode, loader):
    minimum = 26 * 1024**3 // 512
    requested = state(mingPlannedLoader=loader)
    for count in (20 * 1024**3 // 512, 24 * 1024**3 // 512, (2599 * 1024**3) // (100 * 512), minimum - 1):
        identified = lambda disk: dict(fixture(disk), sectors=count)
        with pytest.raises(policy["InsufficientCapacity"]):
            policy["planned"](requested, mode, identified)
    for count in (minimum, minimum+1, 28_000_000_000 // 512, 28 * 1024**3 // 512,
                  32_000_000_000 // 512, 32 * 1024**3 // 512, 48 * 1024**3 // 512):
        identified = lambda disk: dict(fixture(disk), sectors=count)
        assert policy["planned"](requested, mode, identified)["sectors"] == count
    for invalid in (None, True, 0, "67108864", -1):
        with pytest.raises(ValueError):
            policy["planned"](requested, mode, lambda disk: dict(fixture(disk), sectors=invalid))
    old_layout_size = 20 * 1024**3 // 512
    assert policy["planned"](manual_state(), "dual_boot_preserve", lambda disk:
                             dict(fixture(disk), sectors=old_layout_size))["sectors"] == old_layout_size


def test_insufficient_disk_shows_actionable_message_before_partition(monkeypatch):
    import sys
    gate = runpy.run_path(str(ROOT/"tools/iso27/login-preflight.py"))["run"]
    monkeypatch.setitem(sys.modules, "libcalamares", SimpleNamespace(globalstorage=state(username="fixture")))
    def reject(storage):
        raise policy["InsufficientCapacity"]()
    monkeypatch.setattr(runpy, "run_path", lambda *a, **kw: dict(policy, record=reject))
    title, hint = gate()
    assert "目标磁盘太小" in title and "26 GiB" in hint and "尚未更改磁盘" in hint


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


def test_candidate_capacity_label_and_compiled_precheck_use_same_binary_units():
    image = ROOT / "tools/iso27"
    partition = (image / "partition-policy.py").read_text()
    wizard = (ROOT / "assets/ming_install27.py").read_text()
    assert f"{policy['GUIDED_MIN_BYTES']//1024**3}ULL * 1024 * 1024 * 1024 / 512" in partition
    for text in (partition, wizard):
        assert f"整盘安装至少需要 {policy['GUIDED_MIN_BYTES']//1024**3} GiB" in text



def manual_state(**kwargs):
    inputs = dict(mingErase=False, mingManual=True, mingManualRootDisk=DEVICE,
                  mingManualRootExt4=True, mingManualRootBytes=str(16*1024**3),
                  mingManualEspDisk=DEVICE, mingManualEspSafe=True)
    return state(**(inputs | kwargs))


@pytest.mark.parametrize("edit", [
    {"mingManual": False}, {"mingManual": None}, {"mingErase": True},
    {"mingManualRootDisk": "/dev/vdb"}, {"mingManualRootExt4": False},
    {"mingManualRootBytes": str(16*1024**3-1)}, {"mingManualRootBytes": True},
    {"mingManualRootBytes": str(32*1024**3)}, {"mingPlannedLoader": "/dev/vdb"},
    {"mingPlannedLoader": ""}, {"mingPlannedLoader": None},
])
def test_manual_bios_requires_explicit_ext4_root_and_same_disk_loader(edit):
    with pytest.raises(ValueError):
        policy["planned"](manual_state(**edit), "dual_boot_preserve", fixture)


def test_manual_uefi_binds_unformatted_esp_before_writes(monkeypatch):
    plan = policy["planned"]
    monkeypatch.setitem(plan.__globals__, "Path", lambda _: SimpleNamespace(is_dir=lambda: True))
    assert plan(manual_state(mingPlannedLoader=""), "dual_boot_preserve", fixture)["device"] == DEVICE
    for edit in ({"mingManualEspDisk": "/dev/vdb"}, {"mingManualEspSafe": False},
                 {"mingManualEspDisk": ""}, {"mingManualEspSafe": None}):
        with pytest.raises(ValueError):
            plan(manual_state(mingPlannedLoader="", **edit), "dual_boot_preserve", fixture)


def test_keep_or_erase_cannot_select_automatic_replacement_or_alongside():
    text = (ROOT/"tools/iso27/partition-policy.py").read_text()
    assert "force_uncheck( m_grp, m_eraseButton ); // Ming preserve mode" in text
    assert "force_uncheck( m_grp, m_replaceButton ); // Ming uses manual only" in text
    assert "force_uncheck( m_grp, m_alongsideButton ); // Ming uses manual only" in text


def test_installer_explains_existing_root_selection_without_suggesting_erasing_esp():
    wizard = (ROOT/"assets/ming_install27.py").read_text()
    assert "已有 ext4 分区" in wizard and "挂载点设为 /" in wizard
    assert "/boot/efi" in wizard and "不要格式化 EFI" in wizard
