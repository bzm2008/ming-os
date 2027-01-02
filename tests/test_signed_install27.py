"""Directory-only Calamares EFI tests. No block devices or firmware access."""
import os
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
api = runpy.run_path(str(ROOT/"tools/iso27/signed_install.py"),run_name="test_installed_chain")
UUID = "12345678-0123-4567-8901-000000000000"
FILES = api["FILES"]
EXTRA = api["EXTRA"]
CFG = ("search.fs_uuid " + UUID + " root\nset prefix=($root)/grub\nconfigfile $prefix/grub.cfg\n").encode()


@pytest.fixture
def tree(tmp_path):
    root = tmp_path.resolve()
    live, installed = root/"live", root/"target"
    esp = installed/"boot/efi"
    esp.mkdir(parents=True)
    (esp/"EFI").mkdir()
    expected = {}
    for file, relative in FILES.items():
        expected[file] = b"MZ" + file.encode()
        for base in (installed, live):
            p = base/relative
            p.parent.mkdir(exist_ok=True,parents=True)
            p.write_bytes(expected[file])
    return SimpleNamespace(esp=esp, root=installed, live=live, vendor=esp/"EFI/Ming_OS",
                           extra=esp/"EFI/BOOT", expected=expected)


def installed_files(tree):
    tree.vendor.mkdir()
    for name,data in dict(tree.expected, **{"grub.cfg":CFG}).items():
        (tree.vendor/name).write_bytes(data)
    return api["vendor_files"](tree.esp, tree.expected, UUID)


@pytest.mark.parametrize("existing",[True,False])
def test_publish_only_verified_boot_chain_last(tree,existing,monkeypatch):
    before=api["witness"](tree.esp,"blank_ab")
    assert api["original_files"](tree.root,tree.live)==tree.expected
    data=installed_files(tree)
    if existing:
        tree.extra.mkdir()
    made = []
    original=os.open
    def watch(path,flags,*args,**kwargs):
        if flags & os.O_CREAT:
            assert flags & os.O_EXCL and flags & os.O_NOFOLLOW and not flags & os.O_TRUNC
            made.append(path)
        return original(path,flags,*args,**kwargs)
    monkeypatch.setattr(os,"open",watch)
    api["publish"](tree.esp,data,before)
    assert made == ["grubx64.efi","mmx64.efi","grub.cfg","BOOTX64.EFI"]
    assert all((tree.extra/target).read_bytes()==data[name] for name,target in EXTRA)
    assert (tree.extra/"BOOTX64.EFI").read_bytes()!=data["grubx64.efi"]
    with pytest.raises(ValueError):
        api["publish"](tree.esp,data,before)


@pytest.mark.parametrize("name",[*FILES,"grub.cfg"])
def test_reject_altered_vendor_and_wrong_uuid(tree,name):
    installed_files(tree)
    (tree.vendor/name).write_bytes(b"MZ-other")
    with pytest.raises(ValueError):
        api["vendor_files"](tree.esp,tree.expected,UUID)


@pytest.mark.parametrize("change",["config","symlink","source","uuid","moved","preexisting","legacy"])
def test_reject_incomplete_or_conflicting_esp_before_publication(tree, change):
    before=api["witness"](tree.esp,"blank_ab")
    files=installed_files(tree)
    with pytest.raises((ValueError,OSError)):
        if change=="config":
            (tree.vendor/"grub.cfg").write_bytes(CFG+b"boot=live")
            api["vendor_files"](tree.esp,tree.expected,UUID)
        elif change=="symlink":
            tree.extra.symlink_to(tree.live)
            api["publish"](tree.esp,files,before)
        elif change=="source":
            (tree.root/FILES["shimx64.efi"]).write_bytes(b"MZ-other")
            api["original_files"](tree.root,tree.live)
        elif change=="uuid":
            api["vendor_files"](tree.esp,tree.expected,"87654321"+UUID[8:])
        elif change=="moved":
            api["publish"](tree.esp,files,dict(before,dev=before["dev"]+1))
        elif change=="preexisting":
            tree.extra.mkdir()
            (tree.extra/"bootx64.efi").write_bytes(b"original")
            api["publish"](tree.esp,files,before)
        else:
            api["publish"](tree.esp,files,dict(before,policy="legacy_mbr"))
    if change=="preexisting":
        assert (tree.extra/"bootx64.efi").read_bytes()==b"original"
    else:
        assert not (tree.extra/"BOOTX64.EFI").exists()


def test_interrupted_publish_never_exposes_the_initial_loader(tree, monkeypatch):
    before = api["witness"](tree.esp,"blank_ab")
    data = installed_files(tree)
    sync=Mock(side_effect=[None,OSError("simulated power loss")])
    monkeypatch.setattr(os,"fsync",sync)
    with pytest.raises(OSError):
        api["publish"](tree.esp,data,before)
    assert (tree.extra/"grubx64.efi").is_file()
    assert not (tree.extra/"BOOTX64.EFI").exists()


def test_dual_boot_preserves_existing_files(tree):
    tree.extra.mkdir()
    foreign=tree.esp/"EFI/Microsoft"
    foreign.mkdir()
    for path in (tree.extra/"BOOTX64.EFI",foreign/"bootmgfw.efi"):
        path.write_bytes(b"user existing boot file")
    before=api["witness"](tree.esp,"dual_boot_preserve")
    files=installed_files(tree)
    with pytest.raises(ValueError):
        api["publish"](tree.esp,files,before)
    assert before == api["witness"](tree.esp,"dual_boot_preserve")
    assert all(path.read_bytes()==b"user existing boot file"
               for path in (tree.extra/"BOOTX64.EFI",foreign/"bootmgfw.efi"))


def test_no_direct_entry_and_explicit_install_policy():
    path=ROOT/"tools/iso27"
    text=(path/"calamares-config").read_text()
    for checked in ("efiBootloaderId: \"Ming_OS\"","installEFIFallback: false","signedChain: true",
                    "stage: before", "stage: after",'release != (config.get("signedChain") is True)'):
        assert checked in text
    code=(path/"signed_install.py").read_text()
    for never in ("__main__", "efibootmgr", "os.system(", "shell=True", "grub-install --"):
        assert never not in code
