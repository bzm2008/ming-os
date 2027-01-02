"""Offline, same-disk A → B → A → B with an independent health-failure overlay."""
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
from types import SimpleNamespace

from PIL import Image
from continuity_checks import (BASELINES, FAULT_FILES, baselines, compare_edits, first_run_proof,
                               incompatible_fixture, session_evidence, stage_events, verify_home)
from candidate_identity import match
import previous_guest as guest
import run
from update_gui import color


# Never replace an installed engine. Beta 3 added the pre-write compatibility gate.
ENGINE = {
    "ming-ota-ab": "837e835210f8bce4793e2ea72df4ff4bceef5bada0f7fd4069cebc085641979a",
    "ming-ota-ab-stage": "f5b37bdd2c47c1b3de7d43f020bc8d81aadfbc32d927ed01c5e48266b25a5066",
}
BETA3_ENGINE = {
    **ENGINE,
    "ming-ota-ab-stage": "d24211324fb4f9bcc1cb8110d58f2cc0b0bffa4b7919681da517b5669c5b4f5a",
    "ming-slot-users": "60546d7fe1e72f11050ac066ce00ac4306625c6eaddf6c1e7d8c6d0ba88764e8",
    "ming-state-compat": "3e3fa70eec0dc842dd345f734a815910b6f8132a10cb604aa1ffa16ff9c6db36",
}
RC1_ENGINE = {
    **BETA3_ENGINE,
    "ming-slot-users": "9410cc92c0adcc66dbe8a45f9e9c7700cc695c9512f2c3a930fcb612a608e43d",
}
PROTECTED = {BASELINES[key][0] for key in ("beta3", "rc1")}
SENTINEL = "/.ming-qa-inactive"
SLOTS = "/etc/ming-update/slots.json"
IDENTITY = "/etc/ming-os-build.json"
TRANSACTION = "/.ming-ota/ab-transaction.json"
ENTRY = "Ming OS 高级启动>Ming OS slot "


def target_version():
    version = (Path(__file__).resolve().parents[1] / "iso27/version").read_text().strip()
    assert version in ("27.0.0-beta.3", "27.0.0-rc.1", "27.0.0-rc.2", "27.0.0-rc.3")
    return version


def media(folder, pin, version):
    number, commit, digest = pin.split()
    assert number.isdigit() and re.fullmatch("[a-f0-9]{40}", commit)
    assert re.fullmatch("[a-f0-9]{64}", digest)
    assert folder.is_dir() and folder.resolve() == folder
    assert not (folder / "build.json").is_symlink()
    os.environ["CANDIDATE_SHA"] = commit
    iso = run.verified_iso(folder)
    receipt = json.loads((folder / "build.json").read_text())
    channel = version.split("-")[1].replace(".", "")
    assert receipt["version"] == version and match(receipt, commit)
    assert iso.name == f"ming-os-{version}-amd64.iso" and receipt["iso_sha256"] == digest
    assert re.fullmatch(f"2700-{channel}-{commit[:12]}-" + r"[0-9]{8}T[0-9]{6}Z", receipt["build_id"])
    identity = {key: receipt[key] for key in ("version", "source_commit", "build_id", "iso_sha256")}
    return iso, dict(identity, run=number)


def check_disk(vm, *, gib=48):
    assert gib in (48, 64)
    work = vm.work
    assert os.environ.get("GITHUB_ACTIONS") == "true" and sys.platform == "linux"
    assert work.parent == Path("/tmp") and re.fullmatch(r"ming-previous-[a-z0-9_]{8}", work.name)
    assert work.resolve() == work and work.stat().st_uid == 0 and work.stat().st_mode & 0o777 == 0o700
    assert vm.proc is None or vm.proc.poll() == 0
    base = work / "disposable.qcow2"
    assert vm.disk in (base, work / "failure.qcow2", work / "incompatible.qcow2",
                       work / "preflight-notes.qcow2", work / "preflight-settings.qcow2")
    for disk in {base, vm.disk}:
        assert disk.is_file() and not disk.is_symlink() and disk.stat().st_nlink == 1
        assert disk.stat().st_uid == os.geteuid() == 0
        info = json.loads(subprocess.check_output(
            ["qemu-img", "info", "-f", "qcow2", "--output=json", disk], timeout=15))
        assert info["format"] == "qcow2" and info["virtual-size"] == gib * 1024**3
        assert not info.get("snapshots") and not info["format-specific"]["data"].get("data-file")
        assert info.get("backing-filename") == (None if disk == base else str(base))


class PreviousVM(run.VM):
    def boot(self, name, iso=None):
        check_disk(self)
        phases = {
            "disposable.qcow2": ("live", "installed", "stage", "upgraded", "returned", "persisted"),
            "preflight-notes.qcow2": ("preflight-notes",),
            "preflight-settings.qcow2": ("preflight-settings",),
            "failure.qcow2": ("rejected", "recovered"),
            "incompatible.qcow2": ("incompatible-rejected", "incompatible-recovered"),
        }
        assert name in phases[self.disk.name]
        assert (name == "live") == (iso is not None)
        self.phase = name
        super().boot(name, iso)
        state = json.loads((self.out / f"{name}-media.json").read_text())
        assert state["network"] == "none" and state["firmware"] == "uefi"
        assert [d["name"] for d in state["drives"] if not d["readonly"]] == [self.disk.name]


@contextmanager
def appliance(vm, old, *, readonly=True, preservation=False):
    """Attach only the stopped, private QCOW2 via a networkless appliance."""
    gib = 64 if preservation else 48
    check_disk(vm, gib=gib)
    assert vm.proc is not None
    import guestfs
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.set_backend("direct")
        g.set_network(False)
        g.add_drive_opts(str(vm.disk), format="qcow2", readonly=readonly)
        g.launch()
        device, = g.list_devices()
        assert g.blockdev_getsize64(device) == gib * 1024**3
        volumes = {}
        layout = None
        for dev in g.list_partitions():
            if g.vfs_type(dev) != "ext4":
                continue
            uuid = g.vfs_uuid(dev)
            assert uuid and uuid not in volumes
            volumes[uuid] = dev
            g.mount_ro(dev, "/")
            if g.is_file("/etc/ming-ota-slot") and g.read_file("/etc/ming-ota-slot").strip() == b"A":
                assert layout is None
                if preservation:
                    from preservation_pin import verify_installed
                    verify_installed(g, old, "A")
                else:
                    verify_root(g, old, "A")
                    engine = {BASELINES["rc1"][0]:RC1_ENGINE, BASELINES["beta3"][0]:BETA3_ENGINE}.get(old["version"],ENGINE)
                    for name, digest in engine.items():
                        assert g.checksum("sha256", "/usr/local/sbin/" + name) == digest
                layout = json.loads(g.read_file(SLOTS))
                assert layout["slots"]["A"]["uuid"] == uuid
            g.umount_all()
        assert len(volumes) == 4 and layout and layout["layout"] == "ming-ab-v1"
        roles = {**layout["slots"], "boot": layout["boot"], "home": layout["home"]}
        assert set(roles) == {"A", "B", "home", "boot"}
        assert all(v["device"] == "/dev/disk/by-uuid/" + v["uuid"] for v in roles.values())
        parts = {key: volumes[item["uuid"]] for key, item in roles.items()}
        assert len(set(parts.values())) == 4
        if hasattr(vm, "enrollment"):
            g.mount_ro(parts["home"], "/")
            assert first_run_proof(g, old) == vm.enrollment
            g.umount_all()
        yield g, layout, parts
        g.umount_all()
        g.shutdown()
    finally:
        g.close()


def verify_root(g, receipt, slot):
    build = json.loads(g.read_file(IDENTITY))
    assert all(build[k] == receipt[k] for k in ("version", "source_commit", "build_id"))
    assert match(build, receipt["source_commit"])
    assert slot in ("A", "B") and (build["version"] != "27.0.0-rc.3" or slot == "B")
    assert g.read_file("/etc/ming-version").strip().decode() == receipt["version"]
    assert g.read_file("/etc/ming-ota-slot").strip().decode() == slot


def wait_exit(vm, seconds, reason):
    assert vm.proc.wait(timeout=seconds) == 0
    events = [json.loads(line) for line in vm.stream]
    vm.stream.close()
    vm.sock.close()
    assert any(e.get("event") == "SHUTDOWN" and e["data"]["guest"]
               and e["data"]["reason"] == reason for e in events)


def login(vm, secret, first=False):
    page = vm.wait("greeter", r"mingtester|切换用户|登录帮助|欢迎回来|选择登录账户|输入用户名", 120)
    if "mingtester" not in page.lower():
        vm.key("f2")
        vm.wait("switch", r"选择登录账户|输入用户名", 20, 1)
        vm.key("ctrl+a")
        for key in "mingtester":
            vm.key(key)
        vm.key("ret")
    vm.wait("account", "mingtester", 35, 1)
    assert vm.size == (1280, 800)
    for _ in range(15):
        vm.click(608, 482)
        time.sleep(.75)
        with Image.open(vm.capture("challenge")) as im:
            if (color(im, (474, 468, 477, 496), (114, 180, 159), 12)[1] >= 22
                    and color(im, (747, 455, 804, 504), (8, 115, 88), 7)[1] > 900
                    and color(im, (525, 468, 628, 495), (132, 148, 146), 20)[1] > 120
                    and color(im, (640, 468, 720, 495), (255, 255, 255), 3)[1] > 2080):
                break
    else:
        raise RuntimeError("missing active empty password field")
    for key in secret:
        vm.key(key)
    vm.key("ret")
    if first:
        vm.wait("welcome", r"欢迎使用MingOS|稍后设置|认识.*存储|选择桌面外观", 75)
        vm.key("esc")
    vm.wait("desktop", r"我的存储|应用商店|若蘅浏览器|铭荼", 75)
    time.sleep(3)


def shutdown_beta1(vm):
    # The original Beta 1 menu sits higher. Keep run.normal_power's full
    # confirmation, timing and QMP event checks with the original coordinates.
    assert vm.size == (1280, 800)
    geometry = run.layout
    try:
        run.layout = lambda _: SimpleNamespace(start=(56, 746), power=(520, 659))
        run.normal_power(vm, "shutdown")
    finally:
        run.layout = geometry


def install_baseline(vm, iso, old):
    # Reuse the complete installer and its private random credential. Change
    # only the post-install continuation in this single-process test runner.
    def installed(machine, secret, cycles):
        assert machine is vm and cycles == 1
        vm.click(1103, 633)
        time.sleep(1.5)
        vm.call("system_powerdown")
        for _ in range(12):
            try:
                wait_exit(vm, 12, "guest-shutdown")
                break
            except subprocess.TimeoutExpired:
                vm.key("ret")
        else:
            raise RuntimeError("live shutdown timeout")
        with appliance(vm, old, readonly=False) as (g, layout, parts):
            g.mount(parts["A"], "/")
            assert not g.exists(guest.ROOT)
            g.mkdir_mode(guest.ROOT, 0o700)
            guest.install(g, old, "A")
            vm.initial_layout = layout
        vm.flags.extend(["-smbios", "type=1,manufacturer=QEMU,product=MingQAPrevious"])
        vm.test_secret = secret
        desktop(vm, "installed", "A", old)

    continuation = run.cold_boot
    try:
        run.cold_boot = installed
        os.environ["CANDIDATE_SHA"] = old["source_commit"]
        run.exercise(vm, iso, 1)
    finally:
        run.cold_boot = continuation


def refusal_state(g, parts, kind):
    """Read back an offline refusal. Compare all of B, not only its top-level marker."""
    g.mount_ro(parts["B"], "/")
    assert set(g.ls("/")) <= {"lost+found", SENTINEL[1:]}
    assert g.read_file(SENTINEL) == ("standby-" + kind).encode()
    g.umount_all()
    inactive = g.checksum_device("sha256", parts["B"])
    g.mount_ro(parts["boot"], "/")
    boot = {path: g.checksum("sha256", path) for path in
            ("/grub/grubenv", "/grub/grub.cfg", "/ming-slots/B/vmlinuz", "/ming-slots/B/initrd.img")}
    g.umount_all()
    g.mount_ro(parts["home"], "/")
    assert not g.exists(TRANSACTION) and not g.is_symlink(TRANSACTION)
    home = verify_home(g, False)
    g.umount_all()
    return {"standby_sha256": inactive, "boot_sha256": boot, "home": home}


def refuse_before_write(vm, old, new, kind, before, record):
    """Inject only into a dedicated overlay on a stopped, private QA disk."""
    assert (old["version"], new["version"]) in {
        ("27.0.0-beta.3","27.0.0-rc.1"), ("27.0.0-beta.3","27.0.0-rc.2"),
        ("27.0.0-rc.1","27.0.0-rc.2"), ("27.0.0-beta.3","27.0.0-rc.3"),
        ("27.0.0-rc.1","27.0.0-rc.3")}
    assert kind in FAULT_FILES and vm.disk == vm.work / "disposable.qcow2"
    check_disk(vm)
    phase = "preflight-" + kind
    base, vm.disk = vm.disk, vm.work / (phase + ".qcow2")
    assert not vm.disk.exists()
    backup = vm.work / (phase + ".nvram")
    shutil.copyfile(vm.work / "nvram.fd", backup)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                    "-b", base, vm.disk], check=True, timeout=30)
    with appliance(vm, old, readonly=False) as (g, actual, parts):
        assert actual == vm.initial_layout and vm.disk != base
        g.mount(parts["A"], "/")
        assert g.is_file(guest.ROOT + "/pending")
        g.write(guest.ROOT + "/expect-refusal", kind.encode())
        g.umount_all()
        g.mount(parts["B"], "/")
        assert set(g.ls("/")) <= {"lost+found"}
        g.write(SENTINEL, ("standby-" + kind).encode())
        g.umount_all()
        g.mount(parts["home"], "/")
        assert verify_home(g, False) == before
        key = FAULT_FILES[kind]
        path = "/mingtester/" + key
        replacement = incompatible_fixture(kind, g.read_file(path))
        g.write(path, replacement)
        assert g.read_file(path) == replacement
        g.umount_all()
        g.sync()
        initial = refusal_state(g, parts, kind)
        assert initial["home"]["entries"][key]["sha256"] == hashlib.sha256(replacement).hexdigest()
        assert [name for name, value in before["entries"].items()
                if initial["home"]["entries"][name] != value] == [key]
    record(phase + "-armed", initial)
    vm.boot(phase)
    wait_exit(vm, 810, "guest-shutdown")
    markers = stage_events((vm.work / (phase + ".serial")).read_bytes())
    assert markers == ["STAGING", "STAGE_FAILURE_STATE", "PREFLIGHT_REFUSED"]
    with appliance(vm, old) as (g, actual, parts):
        assert actual == vm.initial_layout
        final = refusal_state(g, parts, kind)
        assert initial == final
    record(phase, dict(final, rejected_before_write=True, schema=2, inactive_sentinel=True,
                       transaction_absent=True, stage_exit=2, events=markers))
    vm.disk = base
    shutil.copyfile(backup, vm.work / "nvram.fd")


def stage(vm, old, image, new, before, record):
    with appliance(vm, old, readonly=False) as (g, layout, parts):
        assert layout == vm.initial_layout
        g.mount_ro(parts["B"], "/")
        assert not set(g.ls("/")) - {"lost+found"}
        g.umount_all()
        g.mount(parts["A"], "/")
        g.mount(parts["home"], "/home")
        assert g.is_dir(guest.ROOT) and not g.exists("/home" + TRANSACTION)
        guest.install(g, old, "A", new)
        assert not g.exists(guest.MEDIA)
        g.mkdir_p(guest.MEDIA)
        g.chmod(0o700, "/home/.ming-ota")
        g.chmod(0o700, guest.MEDIA)
        dest = guest.MEDIA + "/next.iso"
        g.upload(str(image), dest)
        g.chmod(0o600, dest)
        assert g.checksum("sha256", dest) == new["iso_sha256"]
    if old["version"] in PROTECTED:
        for kind in FAULT_FILES:
            refuse_before_write(vm, old, new, kind, before, record)
        with appliance(vm, old) as (g, actual, parts):
            assert actual == layout
            g.mount_ro(parts["B"], "/")
            assert set(g.ls("/")) <= {"lost+found"}
            g.umount_all()
            g.mount_ro(parts["home"], "/")
            assert not g.exists(TRANSACTION) and verify_home(g, False) == before
    vm.boot("stage")
    wait_exit(vm, 810, "guest-shutdown")
    serial = (vm.work / "stage.serial").read_bytes()
    assert stage_events(serial) == ["STAGING", "STAGED"]
    return layout


def read_state(g, parts, new, phase, *, incompatible=False, home_reader=None):
    state, default, once = {
        "pending": ("pending", None, "B"),
        "rejected": ("rollback_required", "A", "A"),
        "recovered": ("rolled_back", "A", None),
        "upgraded": ("confirmed", "B", "A"),
        "returned": ("confirmed", "B", None),
        "persisted": ("confirmed", "B", None),
    }[phase]
    g.mount_ro(parts["home"], "/")
    tx = json.loads(g.read_file(TRANSACTION))
    assert tx["status"] == state and tx["checksum"] == new["iso_sha256"]
    assert tx["build_id"] == new["build_id"] and tx["version"] == new["version"]
    assert tx["previous_slot"] == "A" and tx["target_slot"] == "B"
    assert tx["previous_entry"] == ENTRY + "A" and tx["target_entry"] == ENTRY + "B"
    if default:
        assert tx["boot_target"] == default
    if phase in ("rejected", "recovered"):
        if incompatible:
            assert tx["failure_reason"].startswith("无法确认本地用户迁移，返回原系统")
            assert "应用资料格式" in tx["failure_reason"]
        else:
            assert tx["failure_reason"] == "Ming OS A/B health check failed"
    home = (home_reader or verify_home)(g, phase in ("upgraded", "returned", "persisted"))
    g.umount_all()
    g.mount_ro(parts["boot"], "/")
    env = g.read_file("/grub/grubenv").decode().splitlines()
    g.umount_all()
    saved = [row[12:] for row in env if row.startswith("saved_entry=")]
    upcoming = [row[11:] for row in env if row.startswith("next_entry=")]
    if default:
        assert saved == [ENTRY + default]
    else:
        assert saved in ([], [""], [ENTRY + "A"])
    if once:
        assert upcoming == [ENTRY + once]
    else:
        assert upcoming in ([], [""])
    return {"transaction": state, "saved": default, "next": once,
            "home": home}


def desktop(vm, phase, slot, old, *, prefix=""):
    vm.boot(prefix + phase)
    serial = vm.work / (prefix + phase + ".serial")
    action = "seed" if phase == "installed" else phase
    # Arm the kernel watch before sending login input, even on the clean
    # install. The latter is the positive control for short-lived launches.
    for _ in range(120):
        vm.alive()
        if b"PREVIOUS_WATCH_READY" in serial.read_bytes():
            break
        time.sleep(1)
    else:
        raise RuntimeError("OOBE observation not armed before login: " + phase)
    login(vm, vm.test_secret, first=phase == "installed")
    for _ in range(65):
        vm.alive()
        data = serial.read_bytes()
        if phase != "installed" and b"PREVIOUS_OOBE_OPEN" in data:
            raise RuntimeError("OOBE launched again: " + phase)
        if f"PREVIOUS_DESKTOP_{slot}_{action}".encode() in data:
            break
        time.sleep(2)
    else:
        failed = "app readback" if b"PREVIOUS_APP_CHECK_" in data else "desktop or transaction"
        raise RuntimeError(f"missing {failed} evidence: {phase}")
    if slot == "A" and old["version"] == "27.0.0-beta.1":
        shutdown_beta1(vm)
    else:
        run.normal_power(vm, "reboot" if phase == "upgraded" else "shutdown")
    session_evidence(serial.read_bytes(), phase, slot)


def account_digests(g):
    # Compare only inside this process. Never log or export database digests.
    return {name: g.checksum("sha256", "/etc/" + name)
            for name in ("passwd", "group", "shadow", "gshadow", "subuid", "subgid")
            if g.exists("/etc/" + name)}


def rehearse(vm, old, image, new, record):
    with appliance(vm, old) as (g, layout, parts):
        assert layout == vm.initial_layout
        g.mount_ro(parts["home"], "/")
        assert not g.exists(TRANSACTION)
        before = verify_home(g, False)
        if old["version"] in PROTECTED:
            vm.enrollment = first_run_proof(g, old)
        record("installed", dict(slot="A", oobe_observed=True, home=before,
                                 shared_volume_sha256=hashlib.sha256(layout["home"]["uuid"].encode()).hexdigest()))
    staged_layout = stage(vm, old, image, new, before, record)
    assert staged_layout == layout

    def inspect(phase, *, prefix="", accounts=None):
        with appliance(vm, old) as (g, actual, parts):
            assert actual == layout
            result = read_state(g, parts, new, phase, incompatible=bool(prefix))
            if phase == "rejected":
                g.mount_ro(parts["B"], "/")
                marker = "/etc/ming-update/account-migration.json"
                if prefix:
                    assert not g.exists(marker) and account_digests(g) == accounts
                    data = (vm.work / (prefix + phase + ".serial")).read_bytes()
                    assert b"PREVIOUS_INCOMPATIBLE_BEFORE_LOGIN" in data
                    assert b"PREVIOUS_DESKTOP_" not in data
                    result.update(accounts_unchanged=True, migration_receipt=False,
                                  incompatible_before_login=True)
                else:
                    assert json.loads(g.read_file(marker))["build_id"] == new["build_id"]
                    result.update(migration_receipt=True)
                g.umount_all()
            if phase in ("pending", "rejected", "recovered"):
                assert result["home"] == before
            if phase in ("upgraded", "returned", "persisted"):
                compare_edits(before, result["home"])
            if phase in ("recovered", "upgraded", "returned", "persisted"):
                result.update(slot=("A" if phase in ("recovered", "returned") else "B"),
                              authenticated=True, oobe_opened=False, journal_read=True)
            record(prefix + phase, result)
            return result

    inspect("pending")
    with appliance(vm, old, readonly=False) as (g, actual, parts):
        assert actual == layout
        for slot, receipt in (("A", old), ("B", new)):
            g.mount(parts[slot], "/")
            verify_root(g, receipt, slot)
            assert json.loads(g.read_file(SLOTS)) == layout
            if slot == "B":
                assert not g.exists(guest.ROOT) and not g.exists("/etc/ming-update/account-migration.json")
                g.mkdir_mode(guest.ROOT, 0o700)
                guest.install(g, receipt, slot)
            g.umount_all()

    base = vm.disk
    backup = vm.work / "clean.nvram"
    shutil.copyfile(vm.work / "nvram.fd", backup)
    for fault in ("failure", "incompatible"):
        prefix = "incompatible-" if fault == "incompatible" else ""
        vm.disk = vm.work / (fault + ".qcow2")
        assert not vm.disk.exists()
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                        "-b", base, vm.disk], check=True, timeout=30)
        with appliance(vm, old, readonly=False) as (g, actual, parts):
            assert actual == layout and vm.disk != base
            g.mount(parts["B"], "/")
            verify_root(g, new, "B")
            accounts = account_digests(g)
            if fault == "failure":
                # Real migration completes. The shipped timer then rejects B.
                g.write("/etc/ming-version", b"rehearsal-fault\n")
            else:
                # Older stage engines cannot preflight new formats. Simulate
                # incompatible *target* notes, never damage shared user data.
                path = "/etc/ming-update/state-compat.json"
                assert g.realpath(path) == path and g.is_file(path)
                formats = json.loads(g.read_file(path))
                assert formats["formats"]["notes"] == "journal-entries-v1"
                formats["formats"]["notes"] = "journal-entries-v2"
                g.write(path, json.dumps(formats).encode())
        vm.boot(prefix + "rejected")
        wait_exit(vm, 210, "guest-reset")
        inspect("rejected", prefix=prefix, accounts=accounts)
        desktop(vm, "recovered", "A", old, prefix=prefix)
        inspect("recovered", prefix=prefix)

        vm.disk = base
        shutil.copyfile(backup, vm.work / "nvram.fd")
    with appliance(vm, old) as (g, actual, parts):
        assert actual == layout
        assert read_state(g, parts, new, "pending")["home"] == before
        g.mount_ro(parts["B"], "/")
        verify_root(g, new, "B")
    # From here on there is no overlay, restoration, guestfs write, or
    # redelivery of fixture files. The one-shot entry is set in B by GRUB.
    for phase, slot in (("upgraded", "B"), ("returned", "A"), ("persisted", "B")):
        assert vm.disk == base
        desktop(vm, phase, slot, old)
        result = inspect(phase)
        if phase == "upgraded":
            edited = result["home"]
        else:
            assert result["home"] == edited
    if old["version"] in PROTECTED:
        record("first_run", dict(installation_and_answer_preserved=True, pending=False))
    record("continuity", dict(sequence="A-B-A-B", confirmed_return="test-requested grub-reboot A",
                              reentry="saved B", automatic_failure_rollback=["health", "incompatible-format"]))


def main():
    from owner_probe import private_network
    if not (__debug__ and sys.platform == "linux" and os.geteuid() == 0
            and os.getenv("GITHUB_ACTIONS") == "true" and private_network()
            and os.getenv("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.getenv("GITHUB_REF") == "refs/heads/codex/ming-os-27-rc3"
            and Path("/dev/kvm").is_char_device() and os.getenv("LIBGUESTFS_BACKEND") == "direct"):
        raise SystemExit("requires an isolated RC3 GitHub Linux runner with checks enabled")
    assert target_version() == "27.0.0-rc.3"
    folder = Path(sys.argv[1])
    assert folder.resolve() == folder == Path("/home/runner/work/_temp")
    out = folder / "previous"
    out.mkdir()
    report = {}

    started = time.monotonic()

    def record(phase, result):
        report[phase] = result
        report.setdefault("resources", {})[phase] = {
            "elapsed_seconds": round(time.monotonic() - started, 1),
            "runner_free_mib": shutil.disk_usage("/tmp").free // 1024**2,
        }
        (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        print("Failed" if phase == "failure" else "Verified", phase, flush=True)

    baseline = os.environ["BASELINE"]
    assert baseline in baselines(target_version())
    old_version, old_pin = BASELINES[baseline]
    old_iso, old = media(folder / "baseline", old_pin, old_version)
    new_iso, new = media(folder / "candidate", os.environ["CANDIDATE"], target_version())
    record("media", {baseline: old, "candidate": new})
    # Lower bound: two compressed images are already on the runner. Each
    # expanded slot and the in-guest copy of the candidate require more space.
    if shutil.disk_usage("/tmp").free < old_iso.stat().st_size + 2 * new_iso.stat().st_size:
        raise RuntimeError("insufficient runner space even before slot expansion")
    with tempfile.TemporaryDirectory(prefix="ming-previous-", dir="/tmp") as tmp:
        work = Path(tmp)
        os.environ["HOME"] = str(work)
        vm = PreviousVM(work, work, "uefi")
        try:
            install_baseline(vm, old_iso, old)
            rehearse(vm, old, new_iso, new, record)
        except Exception as error:
            phase = getattr(vm, "phase", "prepare")
            log = work / (phase + ".serial")
            record("failure", dict(phase=phase, error=type(error).__name__,
                                   events=stage_events(log.read_bytes()) if log.is_file() else []))
            raise
        finally:
            vm.stop()
    record("passed", True)


if __name__ == "__main__":
    main()
