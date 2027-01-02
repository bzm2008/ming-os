"""Patch preservation tests use synthetic records. No real device or VM is opened."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import stat
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from test_preservation27 import qa, RECEIPT, NEW

ROOT = Path(__file__).resolve().parents[1]
PATCH = dict(RECEIPT, version="27.0.1", build_id=RECEIPT["build_id"].replace("2700-", "2701-"))


def test_patch_scope_and_old_requests_are_distinct(qa, tmp_path):
    pin = qa.pin
    sample = tmp_path / "pin"
    for scope in ("release23", "c04", "preview1", ""):
        sample.write_text(NEW + ("\n" + scope if scope else "") + "\n")
        assert pin.selection(sample, patch=True) == (NEW, scope or "all")
    for invalid in (pin.R23, pin.C04, NEW+"\ntree", NEW+"\nslots", NEW+"\nrelease23\npreview1",
                    NEW.replace("a"*40, pin.R23.split()[1]), NEW.replace("f"*64, pin.R23.split()[2])):
        sample.write_text(invalid + "\n")
        with pytest.raises(ValueError):
            pin.selection(sample, patch=True)
    sample.write_text(NEW + "\nrelease23\n")
    with pytest.raises(ValueError):
        pin.selection(sample)
    assert pin.identity(PATCH, NEW, patch_target=True)["run"] == NEW.split()[0]
    with pytest.raises(ValueError):
        pin.identity(PATCH, NEW)
    with pytest.raises(ValueError):
        pin.identity(RECEIPT, NEW, patch_target=True)


def test_release23_old_engine_is_never_substitutable(qa, monkeypatch):
    pin = qa.pin
    run, commit, checksum, size = pin.R23.split()
    old = dict(RECEIPT, build_id=pin.R23_BUILD, source_commit=commit, iso_size=int(size), iso_sha256=checksum)
    info = pin.identity(old, pin.R23)
    assert run == info["run"]
    with pytest.raises(ValueError):
        pin.identity(dict(old, build_id=pin.R23_BUILD.replace("152419", "152420")), pin.R23)
    g = MagicMock()
    files = {"/etc/ming-version": b"27.0.0", "/etc/ming-ota-slot": b"A",
             "/etc/ming-os-build.json": json.dumps(old).encode()}
    g.read_file.side_effect = files.__getitem__
    def sha(name):
        return hashlib.sha256((ROOT / "assets" / name).read_bytes()).hexdigest()
    # The old release23 engine is pinned independently of later writer changes.
    hashes = {"ming-ota-ab": "950dad9223ca06e313c50d1eed4a920b27fba9d71e8c13862615c4e7bb19435e",
              "ming-ota-ab-stage": "e763efe312dce0c33326175f0b7282a66bb8d2c5dcc0420d90989aef573f9cef",
              "ming-slot-users": sha("ming-slot-users.py"), "ming-state-compat": sha("ming-state-compat.py"),
              "ota-release.minisign.pub": pin.candidate_identity.KEY}
    g.checksum.side_effect = lambda _, path: hashes[Path(path).name]
    monkeypatch.setenv("GITHUB_REF", pin.candidate_identity.PATCH_REF)
    monkeypatch.delenv("MING_PRESERVE_2701", raising=False)
    with pytest.raises(AssertionError):
        pin.verify_installed(g, info, "A")
    monkeypatch.setenv("MING_PRESERVE_2701", "1")
    pin.verify_installed(g, info, "A")
    for name, value in hashes.items():
        hashes[name] = "0" * 64
        with pytest.raises(AssertionError):
            pin.verify_installed(g, info, "A")
        hashes[name] = value


@pytest.mark.parametrize("source,version", [("c04", "27.0.0-rc.3"), ("release23", "27.0.0"),
                                            ("preview1", "26.4.5-preview.1")])
def test_marker_observer_binds_the_actual_patch_and_old_system(qa, source, version):
    vm = SimpleNamespace(old=dict(version=version, source_commit="b"*40), new=PATCH,
                         baseline=source, test_secret="synthetic-only", original_windows={"windows": "c"*64})
    disk = MagicMock()
    disk.exists.return_value = disk.is_symlink.return_value = False
    qa.guest.install(disk, vm, "A")
    files = {path: data for _, (path, data), _ in disk.write.mock_calls}
    observer = files[qa.guest.ROOT + "/cut_watch.py"]
    assert b'doc["version"] == "27.0.1"' in observer
    assert b'Path("/etc/ming-version").read_text().strip() == "' + version.encode() + b'"' in observer
    script = files[qa.guest.ROOT + "/stage"]
    assert b"--version '27.0.1'" in script and PATCH["build_id"].encode() in script
    assert b"ming-ota-ab-stage --iso" in script and b"PRESERVE_ERROR_STAGE_" in script
    subprocess.run(["bash", "-n"], input=script, check=True, timeout=5)
    assert all(not path.startswith("/usr/") for path in files)


@pytest.mark.parametrize("baseline", ["release23", "c04", "preview1"])
def test_boot_flags_paths_and_menu_integrity(qa, baseline):
    witness = qa.witness
    layout = {"slots": {s: {"uuid": "root"+s} for s in "AB"}, "boot": {"uuid": "boot"}}
    graphical = baseline == "release23"
    g = MagicMock()
    g.is_file.return_value = True
    g.is_symlink.return_value = False
    g.realpath.side_effect = lambda p: p
    g.glob_expand.return_value = []
    menu = ""
    for slot in "AB":
        for text in ([False, True] if graphical else [False]):
            flags = ("nosplash systemd.show_status=true" if text else
                     (witness.NORMAL if graphical else witness.LEGACY).decode())
            title = "Ming OS slot " + slot + (" - Show startup messages" if text else "")
            menu += f"""    menuentry '{title}' --class ming {{
        search --no-floppy --fs-uuid --set=root boot
        linux /ming-slots/{slot}/vmlinuz root=UUID=root{slot} ro {flags}
        initrd /ming-slots/{slot}/initrd.img
    }}
"""
    def read(value):
        g.lstatns.return_value = dict(st_uid=0, st_mode=stat.S_IFREG | 0o644, st_nlink=1, st_size=len(value))
        g.read_file.return_value = value.encode()
        return witness.verify_menu(g, "/grub/grub.cfg", layout, baseline)
    assert read(menu) == witness.digest(menu.encode())
    for bad in (menu.replace("rootA", "rootB"), menu.replace("B/initrd.img", "A/initrd.img"),
                menu.replace("quiet", "nosplash"), menu + menu):
        with pytest.raises((AssertionError, ValueError)):
            read(bad)
    g.glob_expand.return_value = ["old"]
    with pytest.raises(AssertionError):
        read(menu)


@pytest.mark.skipif(not shutil.which("jq"), reason="jq not installed")
@pytest.mark.parametrize("baseline", ["release23", "c04", "preview1"])
def test_gate_rejects_missing_and_crossed_checkpoints(qa, baseline):
    old = {"release23": ("27.0.0", qa.pin.R23.split()[2]), "c04": ("27.0.0-rc.3", qa.pin.C04.split()[2]),
           "preview1": (qa.pin.LEGACY, qa.pin.LEGACY_SHA)}[baseline]
    boot = {"/ming-slots/B/"+name: "d"*64 for name in qa.witness.BOOT}
    readback = dict(menu_sha256="a"*64, slot_B_boot_sha256=boot, graphical_entries=baseline=="release23")
    final = dict(transaction="confirmed", saved="B", credential_records_identical=True, migration_receipt=True,
                 original_boot_files_unchanged=True, shared_volume_unchanged=True, home=dict(profile_edited=True),
                 boot_readback=readback)
    report = dict(passed=True, baseline=baseline, production_signed_candidate=False, candidate_boot=boot,
                  media=dict(source=dict(version=old[0], iso_sha256=old[1], run="52780378400"),
                             source_minisign_checked=baseline!="release23", source_pinned_ci_archive=baseline!="preview1",
                             candidate=PATCH),
                  continuity=dict(sequence="A-cut-A-B(rejected)-A-B-A-B", same_disk=True, production_ota_test=False,
                                  automatic_health_rollback=True, user_app_and_settings_preserved=True),
                  cut=dict(damaged_iso_refused=True, guest_power_lost=True, transaction_absent=True, incomplete_B=True),
                  installed=dict(boot={"/grub/grub.cfg": "a"*64}),
                  rejected=dict(transaction="rollback_required"), recovered=dict(transaction="rolled_back"))
    report["interrupted-recovered"] = dict(profile_unchanged=True)
    report["first-pending"] = report["retry-pending"] = dict(transaction="pending")
    report["unsafe-login-refused"] = dict(no_account_write=True, rollback_required=True)
    report["incompatible-refused"] = dict(boot_and_profile_unchanged=True, transaction_absent=True)
    for step in ("seed", "after-cut", "recovered", "upgraded", "returned", "persisted"):
        report["login-"+step] = dict(authenticated=True, personal_application_ran=True,
            slot="B" if step in ("upgraded","persisted") else "A", oobe_opened=step=="seed" and baseline!="preview1")
        if step in ("upgraded", "returned", "persisted"):
            report[step] = copy.deepcopy(final)
    def accepted(data):
        return subprocess.run(["jq","-e","--arg","baseline",baseline,"-f",ROOT/"tools/qa/preserve2701/gate.jq"],
                              input=json.dumps(data).encode(), capture_output=True, timeout=5).returncode == 0
    assert accepted(report)
    for key in ("login-returned", "rejected", "cut", "persisted", "retry-pending"):
        assert not accepted({k:v for k,v in report.items() if k != key})
    report["login-returned"]["oobe_opened"] = True
    assert not accepted(report)
    report["login-returned"]["oobe_opened"] = False
    report["returned"]["boot_readback"]["slot_B_boot_sha256"]["/ming-slots/B/vmlinuz"] = "f"*64
    assert not accepted(report)


def test_boot_payload_hashes_follow_the_selected_iso(qa, tmp_path, monkeypatch):
    # Simulate xorriso with ordinary fixture bytes only. Never open media.
    witness = qa.witness
    image = tmp_path.resolve() / "sample.iso"
    image.write_bytes(b"sample")
    hashes = {name: hashlib.sha256(name.encode()).hexdigest()
              for name in ("filesystem.size", "filesystem.squashfs", *witness.BOOT)}
    sums = image.parent / "live.sha256"
    sums.write_text("".join(f"{digest}  {name}\n" for name, digest in hashes.items()))
    def extract(args, **kwargs):
        assert args[:6] == ["xorriso", "-osirrox", "on", "-indev", image, "-extract"]
        assert args[-2] == "/live/" + args[-1].name
        args[-1].write_bytes(args[-1].name.encode())
    monkeypatch.setattr(witness.subprocess, "run", extract)
    monkeypatch.setattr(witness, "tempfile", SimpleNamespace(
        TemporaryDirectory=lambda **_: __import__("tempfile").TemporaryDirectory(dir=image.parent)))
    assert witness.candidate_boot(image) == {"/ming-slots/B/" + name: hashes[name] for name in witness.BOOT}
    sums.write_text(sums.read_text().replace(hashes["initrd.img"], "0"*64))
    with pytest.raises(AssertionError):
        witness.candidate_boot(image)
