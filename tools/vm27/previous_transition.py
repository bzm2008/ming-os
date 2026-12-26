"""CI-only installation and offline upgrade of a real Beta 1 VM to Beta 2."""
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
import previous_guest as guest
import run
from update_gui import color


# From 9c14c1adf7, installed verbatim by modules/06_ota_update.sh.
ENGINE = {
    "ming-ota-ab": "837e835210f8bce4793e2ea72df4ff4bceef5bada0f7fd4069cebc085641979a",
    "ming-ota-ab-stage": "f5b37bdd2c47c1b3de7d43f020bc8d81aadfbc32d927ed01c5e48266b25a5066",
}
SLOTS = "/etc/ming-update/slots.json"
IDENTITY = "/etc/ming-os-build.json"
TRANSACTION = "/.ming-ota/ab-transaction.json"
ENTRY = "Ming OS 高级启动>Ming OS slot "


def media(folder, pin, beta):
    number, commit, digest = pin.split()
    assert number.isdigit() and re.fullmatch("[a-f0-9]{40}", commit)
    assert re.fullmatch("[a-f0-9]{64}", digest)
    assert folder.is_dir() and folder.resolve() == folder
    assert not (folder / "build.json").is_symlink()
    os.environ["CANDIDATE_SHA"] = commit
    iso = run.verified_iso(folder)
    receipt = json.loads((folder / "build.json").read_text())
    version = f"27.0.0-beta.{beta}"
    assert receipt["version"] == version and receipt["architecture"] == "amd64"
    assert iso.name == f"ming-os-{version}-amd64.iso" and receipt["iso_sha256"] == digest
    assert re.fullmatch(f"2700-beta{beta}-{commit[:12]}-" + r"[0-9]{8}T[0-9]{6}Z", receipt["build_id"])
    return iso, {key: receipt[key] for key in ("version", "source_commit", "build_id", "iso_sha256")}


def check_disk(vm):
    work = vm.work
    assert os.environ.get("GITHUB_ACTIONS") == "true" and sys.platform == "linux"
    assert work.parent == Path("/tmp") and re.fullmatch(r"ming-previous-[a-z0-9_]{8}", work.name)
    assert work.resolve() == work and work.stat().st_uid == 0 and work.stat().st_mode & 0o777 == 0o700
    assert vm.proc is None or vm.proc.poll() == 0
    base = work / "disposable.qcow2"
    assert vm.disk in (base, work / "failure.qcow2")
    for disk in {base, vm.disk}:
        assert disk.is_file() and not disk.is_symlink() and disk.stat().st_nlink == 1
        assert disk.stat().st_uid == os.geteuid() == 0
        info = json.loads(subprocess.check_output(
            ["qemu-img", "info", "-f", "qcow2", "--output=json", disk], timeout=15))
        assert info["format"] == "qcow2" and info["virtual-size"] == 48 * 1024**3
        assert not info.get("snapshots") and not info["format-specific"]["data"].get("data-file")
        assert info.get("backing-filename") == (None if disk == base else str(base))


class PreviousVM(run.VM):
    def boot(self, name, iso=None):
        check_disk(self)
        assert name in ("live", "installed", "stage", "rejected", "recovered", "upgraded", "persisted")
        assert (name in ("rejected", "recovered")) == (self.disk.name == "failure.qcow2")
        assert (name == "live") == (iso is not None)
        super().boot(name, iso)
        state = json.loads((self.out / f"{name}-media.json").read_text())
        assert state["network"] == "none" and state["firmware"] == "uefi"
        assert [d["name"] for d in state["drives"] if not d["readonly"]] == [self.disk.name]


@contextmanager
def appliance(vm, old, *, readonly=True):
    """Attach only the stopped, private 48 GiB QCOW2 via a networkless appliance."""
    check_disk(vm)
    assert vm.proc is not None
    import guestfs
    g = guestfs.GuestFS(python_return_dict=True)
    try:
        g.set_backend("direct")
        g.set_network(False)
        g.add_drive_opts(str(vm.disk), format="qcow2", readonly=readonly)
        g.launch()
        device, = g.list_devices()
        assert g.blockdev_getsize64(device) == 48 * 1024**3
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
                verify_root(g, old, "A")
                for name, digest in ENGINE.items():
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
        yield g, layout, parts
        g.umount_all()
        g.shutdown()
    finally:
        g.close()


def verify_root(g, receipt, slot):
    build = json.loads(g.read_file(IDENTITY))
    assert all(build[k] == receipt[k] for k in ("version", "source_commit", "build_id"))
    assert build["release_eligible"] is False and build["profile"] == "vm-test"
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
    page = vm.wait("greeter", r"mingtester|切换用户|欢迎回来|选择登录账户|输入用户名", 120)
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


def install_beta1(vm, iso):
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
        vm.boot("installed")
        login(vm, secret, first=True)
        shutdown_beta1(vm)
        vm.test_secret = secret

    continuation = run.cold_boot
    try:
        run.cold_boot = installed
        run.exercise(vm, iso, 1)
    finally:
        run.cold_boot = continuation


def stage(vm, old, image, new):
    with appliance(vm, old, readonly=False) as (g, layout, parts):
        g.mount_ro(parts["B"], "/")
        assert not set(g.ls("/")) - {"lost+found"}
        g.umount_all()
        g.mount(parts["A"], "/")
        g.mount(parts["home"], "/home")
        assert not g.exists(guest.ROOT) and not g.exists("/home" + TRANSACTION)
        g.mkdir_mode(guest.ROOT, 0o700)
        guest.install(g, old, new)
        assert not g.exists(guest.MEDIA)
        g.mkdir_p(guest.MEDIA)
        g.chmod(0o700, "/home/.ming-ota")
        g.chmod(0o700, guest.MEDIA)
        dest = guest.MEDIA + "/next.iso"
        g.upload(str(image), dest)
        g.chmod(0o600, dest)
        assert g.checksum("sha256", dest) == new["iso_sha256"]
    vm.flags.extend(["-smbios", "type=1,manufacturer=QEMU,product=MingQAPrevious"])
    vm.boot("stage")
    wait_exit(vm, 810, "guest-shutdown")
    serial = (vm.work / "stage.serial").read_bytes()
    assert b"PREVIOUS_STAGING" in serial and b"PREVIOUS_STAGED" in serial
    return layout


def read_state(g, parts, new, phase):
    state, default, once = {
        "pending": ("pending", None, "B"),
        "rejected": ("rollback_required", "A", "A"),
        "recovered": ("rolled_back", "A", None),
        "upgraded": ("confirmed", "B", None),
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
        assert tx["failure_reason"] == "Ming OS A/B health check failed"
    assert g.read_file("/mingtester/previous.txt") == guest.DOC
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
            "document_sha256": hashlib.sha256(guest.DOC).hexdigest()}


def desktop(vm, phase, slot):
    vm.boot(phase)
    login(vm, vm.test_secret)
    for _ in range(65):
        vm.alive()
        data = (vm.work / (phase + ".serial")).read_bytes()
        if ("PREVIOUS_DESKTOP_" + slot).encode() in data:
            assert ("PREVIOUS_BOOT_" + slot).encode() in data
            break
        time.sleep(2)
    else:
        raise RuntimeError("missing desktop and transaction evidence")
    if slot == "A":
        shutdown_beta1(vm)
    else:
        run.normal_power(vm, "reboot" if phase == "upgraded" else "shutdown")


def rehearse(vm, old, image, new, record):
    layout = stage(vm, old, image, new)

    def inspect(phase):
        with appliance(vm, old) as (g, actual, parts):
            assert actual == layout
            result = read_state(g, parts, new, phase)
            record(phase, result)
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
            guest.install(g, receipt)
            g.umount_all()

    base = vm.disk
    backup = vm.work / "clean.nvram"
    shutil.copyfile(vm.work / "nvram.fd", backup)
    vm.disk = vm.work / "failure.qcow2"
    assert not vm.disk.exists()
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                    "-b", base, vm.disk], check=True)
    with appliance(vm, old, readonly=False) as (g, actual, parts):
        assert actual == layout and vm.disk == vm.work / "failure.qcow2"
        g.mount(parts["B"], "/")
        verify_root(g, new, "B")
        # This single fault preserves the build receipt and lets normal
        # account migration complete before the real health timer rejects B.
        g.write("/etc/ming-version", b"rehearsal-fault\n")
    vm.boot("rejected")
    wait_exit(vm, 210, "guest-reset")
    inspect("rejected")
    desktop(vm, "recovered", "A")
    inspect("recovered")

    vm.disk = base
    shutil.copyfile(backup, vm.work / "nvram.fd")
    with appliance(vm, old) as (g, actual, parts):
        assert actual == layout
        read_state(g, parts, new, "pending")
        g.mount_ro(parts["B"], "/")
        verify_root(g, new, "B")
    desktop(vm, "upgraded", "B")
    result = inspect("upgraded")
    desktop(vm, "persisted", "B")
    assert inspect("persisted") == result


def main():
    if not __debug__ or sys.platform != "linux" or os.geteuid() != 0 or os.getenv("GITHUB_ACTIONS") != "true":
        raise SystemExit("requires an isolated GitHub Linux runner with checks enabled")
    folder = Path(sys.argv[1])
    assert folder.resolve() == folder == Path("/home/runner/work/_temp")
    out = folder / "previous"
    out.mkdir()
    report = {}

    def record(phase, result):
        report[phase] = result
        (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        print("Verified", phase, flush=True)

    old_iso, old = media(folder / "beta1", os.environ["BASELINE"], 1)
    pin = Path(__file__).with_name("previous-candidate").read_text().splitlines()[0]
    new_iso, new = media(folder / "beta2", pin, 2)
    record("media", {"beta1": old, "beta2": new})
    with tempfile.TemporaryDirectory(prefix="ming-previous-", dir="/tmp") as tmp:
        work = Path(tmp)
        os.environ["HOME"] = str(work)
        vm = PreviousVM(work, work, "uefi")
        try:
            install_beta1(vm, old_iso)
            record("installed", {"beta1_desktop": True})
            rehearse(vm, old, new_iso, new, record)
        finally:
            vm.stop()
    record("passed", True)


if __name__ == "__main__":
    main()
