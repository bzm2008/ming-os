"""Pin, failure and state checks for the completely disconnected release upgrade lab."""
import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from test_settings_beta27 import load_module

ROOT = Path(__file__).resolve().parents[1]
VM = ROOT / "tools/vm27"
NEW = "52300000001 " + "a"*40 + " " + "f"*64 + " 1940134912"
RECEIPT = dict(version="27.0.0", architecture="amd64", profile="release-candidate", release_eligible=True,
               build_id="2700-release-aaaaaaaaaaaa-20261229T101500Z", xiahai_included=False, source_commit="a"*40,
               iso_sha256="f"*64, iso_size=1940134912)


@pytest.fixture
def qa(monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    monkeypatch.syspath_prepend(str(ROOT / "desktop/shell"))
    monkeypatch.syspath_prepend(str(ROOT / "apps/ming-tools"))
    monkeypatch.syspath_prepend(str(ROOT / "assets"))
    monkeypatch.setitem(sys.modules, "guestfs", SimpleNamespace())
    monkeypatch.delitem(sys.modules, "transition", raising=False)
    monkeypatch.delitem(sys.modules, "journal", raising=False)
    import preservation as qa
    return qa


def test_release_only_and_fixed_c04_signature(qa, tmp_path):
    pin = qa.pin
    path = tmp_path / "request"
    path.write_text(NEW + "\n")
    assert pin.request(path) == NEW and pin.identity(RECEIPT, NEW)["run"] == "52300000001"
    doc = (VM / "preservation-c04.json").read_bytes()
    assert hashlib.sha256(doc).hexdigest() == "3c2ae4cd9a833d0cc4c1777237df10dfc3d34464fbc27790d84b17df137c0641"
    signed = json.loads(doc)
    _, source, digest, size = pin.C04.split()
    assert signed["checksum"] == digest and signed["size"] == int(size)
    c04 = dict(RECEIPT, source_commit=source, version=signed["version"], build_id=signed["build_id"],
               iso_sha256=digest, iso_size=int(size), profile="beta-candidate")
    assert pin.identity(c04, pin.C04)["build_id"] == pin.C04_BUILD
    for invalid in (pin.C04, NEW + "\n" + NEW, NEW.replace("f"*64, digest), NEW.replace("a"*40, source),
                    NEW.replace("1940134912", "97"), NEW.replace("52300000001", "052300000001")):
        path.write_text(invalid)
        with pytest.raises(ValueError):
            pin.request(path)
    for key, value in dict(version=c04["version"], source_commit=source, build_id=c04["build_id"],
                           profile="beta-candidate", iso_size=int(size), iso_sha256=digest, architecture="arm64",
                           xiahai_included=True, release_eligible=False).items():
        with pytest.raises(ValueError):
            pin.identity(dict(RECEIPT, **{key: value}), NEW)
    assert not qa.guard()


@pytest.mark.parametrize("source", ("c04", "preview1"))
def test_guest_scripts_bind_the_real_staging_parent_and_never_authorize_a_release(qa, source):
    old = dict(version=qa.pin.LEGACY if source == "preview1" else "27.0.0-rc.3", source_commit="b"*40)
    vm = SimpleNamespace(old=old, new=RECEIPT, baseline=source, test_secret="synthetic-only",
                         original_windows={"windows": "c"*64})
    for slot in ("A", "B"):
        g = MagicMock()
        g.exists.return_value = g.is_symlink.return_value = False
        qa.guest.install(g, vm, slot)
        files = {path: data for _, (path, data), _ in g.write.mock_calls}
        for path, raw in files.items():
            assert path.startswith(("/var/lib/ming-previous/", "/etc/systemd/system/ming-preserve-"))
            if raw.startswith(b"#!/bin/bash"):
                subprocess.run(["bash", "-n"], input=raw, check=True)
                assert b"synthetic-only" not in raw
                assert b"MingQAPrevious" in raw and b"ota-release.minisign.pub" in raw
            if path.endswith(".py"):
                compile(raw, path, "exec")
        if slot == "A":
            compiled = {"__name__": "test"}
            exec(files[qa.guest.ROOT + "/cut_watch.py"], compiled)
            parent = ["bash", "/usr/local/sbin/ming-ota-ab-stage", "--iso", qa.guest.MEDIA + "/next.iso",
                      "--version", RECEIPT["version"], "--build-id", RECEIPT["build_id"],
                      "--checksum", RECEIPT["iso_sha256"]]
            child = ["unsquashfs", "-f", "-d", "/run/ming-ota-inactive", "/run/ming-ota-iso.abc123/live/filesystem.squashfs"]
            doc = json.loads(files[qa.guest.ROOT + "/release.json"])
            assert compiled["verified_args"](child, parent, doc)
            for n in (1, 2, 3, 5, 7, 9):
                bad = parent.copy()
                bad[n] = "different"
                assert not compiled["verified_args"](child, bad, doc)
            assert (qa.guest.ROOT + "/account" in files) == (source == "preview1")
        else:
            assert qa.guest.ROOT + "/stage" not in files


def test_real_extraction_io_and_order_required(qa):
    stream = (b"PRESERVE_DAMAGED_REFUSED\nCUT_ARMED\nPRESERVE_STAGING\nCUT_EXTRACTOR\n"
              b"CUT_WRITING:134217728:4096:134217728:150;")
    assert qa.cut_proof(stream)["B_sectors"] == 4096
    for corrupt in (stream + b"CUT_MISSED", stream.replace(b":4096:", b":1:"),
                    stream.replace(b"CUT_EXTRACTOR", b"CUT_REFUSED"), stream + b"PRESERVE_STAGED",
                    stream.replace(b"CUT_ARMED\n", b"") + b"CUT_ARMED", stream.replace(b"DAMAGED", b"OTHER")):
        with pytest.raises(AssertionError):
            qa.cut_proof(corrupt)


class Stopped:
    def __init__(self, home):
        self.home = home

    def path(self, key):
        return self.home / Path(key).relative_to("/mingtester")

    def lstatns(self, key):
        info = self.path(key).lstat()
        return dict(st_mode=info.st_mode, st_uid=1000, st_gid=1000, st_nlink=info.st_nlink, st_ino=info.st_ino)

    def realpath(self, key):
        return str(Path("/mingtester") / self.path(key).resolve().relative_to(self.home))

    def ls(self, key):
        return [item.name for item in self.path(key).iterdir()]

    def read_file(self, key):
        raw = self.path(key).read_bytes()
        if key.endswith("/settings.json"):
            return raw.replace(str(self.home).encode(), b"/home/mingtester")
        return raw

    def checksum(self, algorithm, key):
        return hashlib.new(algorithm, self.read_file(key)).hexdigest()


def test_c04_to_new_profile_and_reread(qa, tmp_path, monkeypatch):
    # Offline host test of the shipping Journal, grid, settings and placement
    # readers/writers. Linux process and USB assertions stay in the VM job.
    import ming_storage_routes as routes
    import ming_storage_disks as disks
    from ming_shell import oobe_launch
    import preservation_user as user
    import os
    if os.getuid() == 0:
        pytest.skip("use an ordinary account for the personal migration probe")
    module = load_module(tmp_path.resolve(), monkeypatch)
    for variable in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(variable)
    home = Path.home()
    view = Stopped(home)
    for key in (qa.checks.ANSWER, user.SETTINGS, user.PORTABLE, user.FOLDER, user.PACKAGE_STATE):
        (home / key).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    (home / user.FOLDER).parent.chmod(0o750)
    (home / user.FOLDER).mkdir(mode=0o700)
    for name, body in ((qa.checks.ANSWER, b"configured\n"), (user.PACKAGE_STATE, b'{"view":"private"}\n'),
                       (user.SETTINGS, b'{"oobe":{"completed":true}}'), (user.SOURCE, user.picture()),
                       (user.STATE, b'{"document": "A"}'), (user.BEFORE, user.DOCUMENTS[0])):
        user.write(home / name, body, 0o600)
    user.write(home / user.PORTABLE, user.APP, 0o700)
    with Image.open(io.BytesIO(user.picture())) as image:
        assert image.getpixel((36, 75)) == (33, 88, 91)
    monkeypatch.setattr(user, "installed_settings", lambda: vars(module))
    monkeypatch.setattr(oobe_launch, "fresh_install_pending", lambda: False)
    monkeypatch.setattr(user.time, "sleep", lambda *_: None)
    save = module.save_native_appearance
    monkeypatch.setattr(module, "save_native_appearance",
                        lambda k, v: module.save_preference(home / user.SETTINGS, "appearance.wallpaper", v))
    user.native(home, "seed", False)
    user.native(home, "recovered", False)
    before = qa.checks.read_profile(view, False, xfce=False)
    monkeypatch.setattr(module, "save_native_appearance", save)
    assert module.migrate_previous_wallpaper()
    monkeypatch.setattr(disks, "snapshot", lambda: SimpleNamespace(
        disks=[dict(transport="usb", removable=True, size=128*1024**2, path="usb")],
        volumes=[dict(filesystem=fs, disk="usb") for fs in ("ntfs", "vfat")]))
    monkeypatch.setattr(routes, "targets", lambda *_: [])
    user.write(home / user.AFTER, user.DOCUMENTS[1], 0o640)
    (home / user.STATE).write_bytes(b'{"document":"B"}')
    user.native(home, "upgraded", False)
    current = qa.checks.read_profile(view, True, xfce=False)
    qa.checks.compare_edits(before, current)
    for phase in ("returned", "persisted"):
        user.native(home, phase, False)
        assert qa.checks.read_profile(view, True, xfce=False) == current
    stale = copy.deepcopy(current)
    stale["entries"][user.STATE] = before["entries"][user.STATE]
    with pytest.raises(AssertionError):
        qa.checks.compare_edits(before, stale)
    (home / user.AFTER).chmod(0o600)
    with pytest.raises(AssertionError):
        qa.checks.read_profile(view, True, xfce=False)


@pytest.mark.parametrize("scope,c04,preview1", [
    ("slots", (True, False), (True, False)),
    ("", (True, True), (True, False)), ("tree", (False, True), (False, False)),
    ("preview1", (False, False), (True, False)), ("c04", (True, False), (False, False))])
def test_retry_keeps_the_same_media_request(qa, scope, c04, preview1, tmp_path):
    request = tmp_path / "request"
    request.write_text(NEW + ("\n" + scope if scope else "") + "\n")
    pin, mode = qa.pin.selection(request)
    assert qa.pin.request(request) == pin == NEW
    assert qa.pin.plan("c04", mode) == c04 and qa.pin.plan("preview1", mode) == preview1


def test_signed_tree_requires_independent_boot_evidence(qa):
    import preservation_tree as tree
    reference = dict(alpha=dict(iso_sha256="old", kernel="A", root_sha256={"marker": "left"}),
                     beta=dict(iso_sha256="new", kernel="B", root_sha256={"marker": "right"}))
    sums = {"trees.iso": "lab", "alpha-kernel": "A", "beta-kernel": "B"}
    data = dict(scope="full-root", repo_mode="bare", production_ota=False, native_ostree_admin=False,
                verified=dict(signatures=True, fsck=True, parent=True, checkouts=True), shared_regular_paths=2)
    boots = dict(mode="isolated-direct-kernel-squashfs", same_physical_install=False, iso_replaced=False,
                 persistent_home=False, native_ostree_admin=False, transport_sha256="lab", starts=[])
    for label in ("alpha", "beta"):
        data[label] = dict(commit=label, parent=None if label == "alpha" else "alpha",
                           signature_verified=True, checkout_verified=True, identity=reference[label])
    for phase, label in tree.ORDER:
        boots["starts"].append(dict(phase=phase, deployment=label, commit=label, kvm=True,
                                    readonly=True, network=False, files_opened=True, disks=1, **reference[label]))
    assert tree.verify(data, boots, sums, reference)["passed"]
    for field, invalid in dict(network=True, disks=2, readonly=False, files_opened=False, root_sha256={},
                               commit="alpha", deployment="alpha", iso_sha256="old").items():
        broken = copy.deepcopy(boots)
        broken["starts"][-1][field] = invalid
        with pytest.raises(AssertionError):
            tree.verify(data, broken, sums, reference)
    data["alpha"]["signature_verified"] = False
    with pytest.raises(AssertionError):
        tree.verify(data, boots, sums, reference)


@pytest.mark.parametrize("failure", [None, "migration", "data", "reason", "entry"])
def test_legacy_unsafe_login_is_not_a_successful_migration(qa, monkeypatch, failure):
    from contextlib import contextmanager
    disk = MagicMock()
    disk.exists.return_value = disk.is_symlink.return_value = False
    tx = {"status": "rollback_required", "boot_target": "A", "checksum": RECEIPT["iso_sha256"],
          "build_id": RECEIPT["build_id"], "failure_reason": "自动登录" if failure != "reason" else "健康检测超时"}
    entries = [f"{key}={qa.prev.ENTRY}A" for key in ("saved_entry", "next_entry")]
    if failure == "entry":
        entries[0] = entries[0][:-1] + "B"
    disk.read_file.side_effect = [json.dumps(tx).encode(), "\n".join(entries).encode()]

    @contextmanager
    def mounted(**kw):
        yield disk, {"A": "A", "B": "B", "home": "profiles", "boot": "boot"}

    monkeypatch.setattr(qa.pin, "verify_installed", lambda *_: None)
    results = iter([{}, {"altered": True} if failure == "migration" else {}])
    monkeypatch.setattr(qa.prev, "account_digests", lambda _: next(results))
    vm = SimpleNamespace(baseline="preview1", disk=Path("incompatible.qcow2"), mounted=mounted,
                         new=RECEIPT, before={"valid": True}, read_home=lambda *_: {"valid": failure != "data"},
                         boot=MagicMock(), finish=MagicMock(), record=MagicMock())
    if failure:
        with pytest.raises(AssertionError):
            qa.unsafe_login(vm)
        vm.record.assert_not_called()
    else:
        qa.unsafe_login(vm)
        vm.record.assert_called_once()
    vm.boot.assert_called_once_with("unsafe-login")
    vm.finish.assert_called_once_with(225, "guest-reset")


def test_seed_directory_does_not_shadow_its_own_systemd_payload():
    guest = (Path(__file__).resolve().parents[1] / "tools/vm27/preservation_guest.py").read_text()
    body = guest.split('PACKAGE = r"""', 1)[1].split('"""', 1)[0]
    assert "mkdir -p package-root/DEBIAN package-root/usr/bin" in body
    assert "dpkg-deb --build package-root local.deb" in body
    assert "mkdir -p package/" not in body


def test_named_settings_import_has_valid_gtypes(qa, monkeypatch, tmp_path):
    """Exercise the shipping source, using a metadata-only GType stand-in on non-GTK hosts."""
    import re
    import stat
    import preservation_user as user
    load_module(tmp_path.resolve(), monkeypatch)
    gi = sys.modules["gi.repository"]

    class Window:
        def __init_subclass__(cls):
            name = cls.__module__.replace(".", "+") + "+" + cls.__name__
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_+-]+", name):
                raise RuntimeError("invalid GType")
            cls.__gtype__ = SimpleNamespace(name=name)

    gi.Adw.ApplicationWindow = gi.Adw.Application = Window
    path = ROOT / "assets/ming-settings.py"
    with pytest.raises(RuntimeError, match="invalid GType"):
        user.runpy.run_path(str(path))
    entry = MagicMock()
    entry.lstat.return_value = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o755)
    entry.resolve.return_value = entry
    entry.__str__.return_value = str(path)
    monkeypatch.setattr(user, "SETTINGS_ENTRY", entry)
    result = user.installed_settings()
    assert result["MingSettingsApp"].__module__ == user.SETTINGS_MODULE
    for uid, mode in [(0, 0o777), (1000, 0o755), (0, 0o644)]:
        entry.lstat.return_value = SimpleNamespace(st_uid=uid, st_mode=stat.S_IFREG | mode)
        with pytest.raises(AssertionError):
            user.installed_settings()


def login_image(kind):
    from PIL import ImageDraw
    im = Image.new("RGB", (1280, 800))
    draw = ImageDraw.Draw(im)
    draw.rectangle((35, 25, 69, 60), fill=(8, 115, 88))
    if kind == "challenge":
        draw.rectangle((593, 297, 670, 331), fill=(15, 95, 85))
        draw.rectangle((758, 462, 793, 500), fill=(8, 115, 88))
        draw.rectangle((475, 468, 475, 495), fill=(114, 180, 159))
        draw.rectangle((530, 477, 613, 485), fill=(132, 148, 146))
        draw.rectangle((640, 468, 720, 495), fill="white")
    elif kind == "chooser":
        draw.rectangle((574, 270, 705, 285), fill=(28, 53, 51))
        draw.rectangle((475, 407, 805, 441), fill=(128, 165, 211))
        draw.rectangle((477, 409, 803, 439), fill="white")
        draw.rectangle((626, 461, 653, 476), fill=(8, 115, 88))
    return im


@pytest.mark.parametrize("switch,changed", [(False, False), (True, False), (True, True)])
def test_upgrade_never_submits_to_wrong_or_changing_identity(qa, monkeypatch, tmp_path, switch, changed):
    frame = login_image("challenge")
    chooser = login_image("chooser")
    assert qa.login_surface(frame) == "challenge" and qa.login_surface(chooser) == "chooser"
    assert qa.login_surface(login_image("other")) == "unknown"
    images = [frame, frame, chooser, chooser] if switch else []
    images += [frame, frame, frame]
    answers = ["other-mingtester"] * 3 if switch else []
    answers += ["mingtester"] + (["other"] * 3 if changed else ["mingtester"])
    probe, submit = MagicMock(side_effect=images), MagicMock()
    monkeypatch.setattr(qa.owner_probe, "frame", probe)
    monkeypatch.setattr(qa.owner_probe, "submit", submit)
    monkeypatch.setattr(qa.time, "sleep", lambda _: None)
    monkeypatch.setattr(qa, "ocr", MagicMock(side_effect=answers))
    vm = SimpleNamespace(baseline="preview1", phase="upgraded", work=tmp_path, memory=4096,
                         disk=tmp_path / "disposable.qcow2", test_secret=object(), record=MagicMock(),
                         click=MagicMock(), key=MagicMock())
    if changed:
        with pytest.raises(RuntimeError, match="challenge changed"):
            qa.upgraded_login(vm)
        submit.assert_not_called()
        vm.record.assert_not_called()
    else:
        qa.upgraded_login(vm)
        submit.assert_called_once_with(vm, vm.test_secret)
        assert vm.record.call_args.args[1]["switched"] is switch
    assert [c.args[0] for c in vm.key.call_args_list] == (["f2", "ctrl+a", *"mingtester", "ret"] if switch else [])


def test_bootsplash_wait_is_read_only_and_only_in_new_slot_observer(qa):
    obs = qa.guest.OBSERVE
    normal = dict(source_commit="a"*40, version="27.0.0")
    args = (obs, normal, "B", "c04", RECEIPT, "b"*64)
    before = qa.guest.render(*args)
    after = qa.guest.render(*args, splash=True)
    assert b"PRESERVE_BOOTSPLASH_CONFIRMED" not in before
    assert b"PRESERVE_BOOTSPLASH_CONFIRMED" in after
    assert after.count(b"PRESERVE_WINDOWS_VERIFIED") == 1
    assert after.count(b'grub-reboot "${entry}A"') == 1
    assert b"systemctl show -p Result --value" in after
    assert b"systemctl start ming-boot-splash-migrate" not in after
    assert b"update-grub" not in after and b'opportunistic migration' not in before
    subprocess.run(["bash", "-n"], input=after, check=True)
    args_a = (obs, normal, "A", "c04", RECEIPT, "b"*64)
    assert qa.guest.render(*args_a)==qa.guest.render(*args_a, splash=True)
