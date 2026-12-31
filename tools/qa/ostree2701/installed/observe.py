"""Fresh install of the exact candidate, isolated A→native B→A→B desktop exercise."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from contract import FILES, PIN, require, volumes

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "vm27"))
import ab_probe
import continuity_checks
import owner_probe
import preservation_checks
import preservation_pin
import run
from update_fixture import identity

BASE = Path("/home/runner/work/_temp")
TOOLS = BASE / "native-tools"
OUT = BASE / "native-evidence"
BEFORE = b"Original Ming document\n"
AFTER = b"New Ming document\n"
FOLDER = "/mingtester/MingTreeCheck"


def save(vm, step):
    vm.report["stage"] = step
    temp = OUT / "report.tmp"
    temp.write_text(json.dumps(vm.report, indent=2) + "\n")
    temp.replace(OUT / "report.json")
    print("Native installed desktop:", step, flush=True)


def valid_disk(vm):
    require(identity(vm)["iso_sha256"] == PIN[2] and vm.proc.poll() == 0, "guest not stopped")
    info = json.loads(subprocess.check_output(["qemu-img", "info", "-f", "qcow2", "--output=json", vm.disk]))
    require(info["virtual-size"] == 48 * 1024**3 and not info.get("backing-filename")
            and not info.get("snapshots") and not info["format-specific"]["data"].get("data-file"),
            "not a single fresh test image")


@contextmanager
def appliance(vm, write=False):
    import guestfs
    valid_disk(vm)
    g = guestfs.GuestFS(python_return_dict=True)
    g.set_backend("direct")
    g.set_network(False)
    g.add_drive_opts(str(vm.disk), format="qcow2", readonly=not write)
    g.launch()
    try:
        device, = g.list_devices()
        require(g.blockdev_getsize64(device) == 48 * 1024**3, "size changed")
        found = {}
        layout = None
        for dev in g.list_partitions():
            if g.vfs_type(dev) != "ext4":
                continue
            uid = g.vfs_uuid(dev)
            require(uid and uid not in found, "ambiguous layout")
            found[uid] = dev
            g.mount_ro(dev, "/")
            if g.is_file("/etc/ming-ota-slot") and g.read_file("/etc/ming-ota-slot").strip() == b"A":
                require(layout is None, "two slot As")
                layout = volumes(json.loads(g.read_file("/etc/ming-update/slots.json")))
                require(uid == layout["A"] and json.loads(g.read_file("/etc/ming-os-build.json"))["source_commit"]
                        == PIN[1], "wrong original")
            g.umount_all()
        require(layout and set(layout.values()) == set(found), "unexpected partitions")
        if write:
            vm.ids = layout
        require(vm.ids == layout, "volume identities changed")
        yield g, {key: found[value] for key, value in layout.items()}
    finally:
        g.umount_all()
        g.shutdown()
        g.close()


def inspect(vm, stage):
    first = stage == "installed"
    upgrade = getattr(vm, "upgrade", None)
    changed = stage not in ("installed", "baseline", "fallback")
    with appliance(vm, write=first) as (g, parts):
        boot = preservation_checks.boot_guard(g, parts)
        g.mount_ro(parts["A"], "/")
        files = {path: g.checksum("sha256", path) for path in FILES}
        credentials = preservation_checks.account_guard(g)
        g.umount_all()
        if first:
            vm.original = (boot, files, credentials)
            vm.report.update(boot=boot, files=files)
        require((boot, files, credentials) == vm.original, "original slot or owner changed")
        g.mount_ro(parts["B"], "/")
        if first or stage == "baseline":
            require(set(g.ls("/")) <= {"lost+found"}, "standby not empty")
        else:
            root = "/ostree/deploy/ming/deploy/" + vm.commit + ".0"
            if upgrade:
                upgrade.verify_tree(vm, g, root)
                files = vm.patch_files
            require(g.realpath(root) == root and g.is_dir(root)
                    and all(g.checksum("sha256", root + name) == digest for name, digest in files.items()),
                    "deployment mismatch")
            token = b"qa_next=\n" if upgrade else b"next_entry=\n"
            require(token in g.read_file("/boot/grub/grubenv"), "trial not consumed")
        g.umount_all()
        (g.mount if first else g.mount_ro)(parts["home"], "/")
        receipt = continuity_checks.first_run_proof(g, vm.report["media"])
        if first:
            vm.first_run = receipt
        require(receipt == vm.first_run and json.loads(g.read_file("/mingtester/.config/ming/settings.json"))
                ["oobe"]["completed"] is True, "setup result changed")
        owner = g.lstatns("/mingtester")
        uid, gid = owner["st_uid"], owner["st_gid"]
        if first:
            require(not g.exists(FOLDER) and not g.is_symlink(FOLDER), "unexpected fixture")
            g.mkdir_mode(FOLDER, 0o700)
            g.chown(uid, gid, FOLDER)
            for filename, data in (("before.txt", BEFORE), ("state.json", b'{"page":1}\n')):
                path = FOLDER + "/" + filename
                g.write(path, data)
                g.chown(uid, gid, path)
                g.chmod(0o600, path)
        preservation_checks.entry(g, FOLDER, uid, gid, 0o700, folder=True)
        expected = {"before.txt": BEFORE, "state.json": b'{"page":1}\n'}
        if changed:
            expected.update({"after.txt": AFTER, "state.json": b'{"page":2}\n'})
        require(set(g.ls(FOLDER)) == set(expected), "unexpected user files")
        actual = {}
        for name, data in expected.items():
            proof = preservation_checks.entry(g, FOLDER + "/" + name, uid, gid, 0o600)
            require(proof["sha256"] == hashlib.sha256(data).hexdigest(), "lost user state")
            actual[name] = proof
        vm.report["reads"][stage] = dict(uid=uid, gid=gid, profile_inode=owner["st_ino"],
                                          files=actual, first_setup_unchanged=True, boot_unchanged=True)
        if upgrade:
            upgrade.profile(vm, g, stage, uid, gid)
    save(vm, stage + "-readback")


def control(vm, phase):
    valid_disk(vm)
    save(vm, "maintenance-" + phase)
    cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "4096",
           "-smp", "4", "-nodefaults", "-no-reboot", "-nic", "none", "-display", "none", "-serial", "stdio",
           "-smbios", "type=1,manufacturer=QEMU,product=MingTreeInstalled",
           "-kernel", TOOLS / "kernel", "-initrd", TOOLS / "initrd",
           "-drive", f"if=none,id=control,file={TOOLS / 'controller.img'},format=raw",
           "-device", "virtio-blk-pci,drive=control,serial=MINGQA-MAINT",
           "-drive", f"if=none,id=installed,file={vm.disk},format=qcow2",
           "-device", "virtio-blk-pci,drive=installed,serial=MINGQA-INSTALLED",
           "-append", "root=/dev/vda rootfstype=ext4 rw quiet console=ttyS0 panic=1 init=/init "
                      + "ming.phase=" + phase + " ming.ids=" + ",".join(vm.ids.values())]
    upgrade = getattr(vm, "upgrade", None)
    if upgrade:
        upgrade.controller_args(vm, phase, cmd)
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=1150)
    rows = result.stdout.decode(errors="replace").splitlines()
    for row in rows:
        if row.startswith("MING_CTRL "):
            detail = json.loads(row[10:])
            vm.report["events"].append(detail)
            save(vm, "maintenance-" + detail["stage"])
    if result.returncode != 0 or "MING_CTRL_DONE" not in rows:
        for line in rows[-48:]:
            if line.startswith(("MING_CTRL_FAIL", "ValueError:", "OSError:", "FileNotFoundError:",
                                "error:", "subprocess.CalledProcessError:", "mount:", "cp:", "  File ",
                                "mkinitramfs:", "RuntimeError:", "PermissionError:", "E:", "W:")):
                print(line[:300], flush=True)
        raise RuntimeError("guest maintenance failed")
    if phase == "seed":
        entries = {e["stage"]: e for e in vm.report["events"]}
        vm.commit = entries["deployed"]["commit"]
        kernel = vm.report["boot"]["/ming-slots/A/vmlinuz"]
        if upgrade:
            kernel = upgrade.deployed(vm, entries)
        require(entries["signature"]["commit"] == vm.commit and entries["signature"]["wrong_key_rejected"]
                and entries["deployed"]["fsck"]
                and entries["boot-assets"]["linux"] == kernel, "identity")


def firmware(vm, stage):
    valid_disk(vm)
    vm.monitor.unlink(missing_ok=True)
    vm.terminal_events = []
    vm.virgl_phase = None
    serial = vm.work / (stage + ".serial")
    upgrade = getattr(vm, "upgrade", None)
    media_args = ["-boot", "order=c,strict=on"] if upgrade else [
        "-cdrom", TOOLS / "selector.iso", "-boot", "order=d,strict=on"]
    secure = getattr(vm, "secure_module", None)
    if secure:
        secure.check_enrollment(vm)
    machine = "q35,accel=kvm,smm=on" if secure else "q35,accel=kvm"
    vm.proc = subprocess.Popen([
        "qemu-system-x86_64", "-machine", machine, "-cpu", "host", "-m", "4096",
        "-smp", "4", "-vga", "std", "-display", "none", "-nic", "none",
        "-device", "qemu-xhci", "-device", "usb-tablet", "-qmp", f"unix:{vm.monitor},server=on,wait=off",
        "-serial", f"file:{serial}", "-smbios", "type=1,manufacturer=QEMU,product=MingTreeInstalled",
        "-drive", f"if=none,id=target,file={vm.disk},format=qcow2",
        "-device", "virtio-blk-pci,drive=target,serial=MINGQA-INSTALLED",
        *vm.flags, *media_args], stdin=subprocess.DEVNULL)
    for _ in range(150):
        vm.alive()
        if vm.monitor.exists():
            break
        time.sleep(.1)
    vm.sock = socket.socket(socket.AF_UNIX)
    vm.sock.settimeout(15)
    vm.sock.connect(str(vm.monitor))
    vm.stream = vm.sock.makefile("rwb")
    require("QMP" in json.loads(vm.stream.readline()), "missing monitor")
    vm.call("qmp_capabilities")
    disks = [d["inserted"] for d in vm.call("query-block") if "inserted" in d]
    if secure:
        pflash = {str(secure.CODE): True, str(vm.nvram): False}
        for item in disks:
            if item["file"].endswith(".fd"):
                require(item["file"] in pflash and item["ro"] == pflash[item["file"]],
                        "unverified enrolled flash")
        disks = [item for item in disks if not item["file"].endswith(".fd")]
    expected_media = {(str(vm.disk), False)}
    if not upgrade:
        expected_media.add((str(TOOLS / "selector.iso"), True))
    require(vm.call("query-kvm")["enabled"] is True and len(disks) == len(expected_media)
            and {(d["file"], d["ro"]) for d in disks} == expected_media, "wrong media")
    deadline = time.monotonic() + 125
    final = "MING_TREE_PICK_A" if stage == "fallback" else "MING_TREE_OK"
    while time.monotonic() < deadline:
        vm.alive()
        text = serial.read_text(errors="replace")
        if final in text or "MING_TREE_CHECK_FAILED" in text or "MING_TREE_STOP" in text:
            break
        time.sleep(.5)
    labels = re.findall(r"MING_TREE_[A-Z_]+", text)
    vm.report["firmware"][stage] = labels[:25]
    vm.report.setdefault("var", {})[stage] = {
        "bound_by_lab": "QA_VAR_BOUND" in text, "matched_by_inode": "QA_VAR_OK" in text}
    save(vm, stage + ("-uefi" if secure else "-bios"))
    expected = ["MING_TREE_BIOS", "MING_TREE_CONSUMED", "MING_TREE_PICK_B", "MING_TREE_PREPARED",
                "MING_TREE_ROOT", "MING_TREE_FILE", "MING_TREE_FILE", "MING_TREE_FILE"]
    expected += ["MING_TREE_REJECT", "MING_TREE_BIOS", "MING_TREE_PICK_A"] if stage == "fallback" else ["MING_TREE_OK"]
    require(labels == expected and "MING_TREE_ROOT " + vm.commit in text, "firmware did not enter selected tree")
    records = {path: value for value, path in re.findall(r"MING_TREE_FILE ([0-9a-f]{64}) +(/[^\s]+)", text)}
    if secure:
        secure_lines = re.findall(r"^QA_SECURE_NATIVE (1) (0) (integrity|confidentiality)$", text, re.M)
        require(len(secure_lines) == 1, "native B did not prove EFI runtime Secure Boot and lockdown")
        vm.report.setdefault("native_secure", {})[stage] = dict(
            SecureBoot=1, SetupMode=0, lockdown=secure_lines[0][2])
    if upgrade:
        upgrade.live(vm, stage, records, text)
    else:
        require(records == vm.report["files"], "booted programs differ")


def exercise(vm, secret):
    save(vm, "initial-desktop")
    run.normal_power(vm, "shutdown")
    inspect(vm, "installed")
    secure = getattr(vm, "secure_module", None)
    if secure:
        secure.pressure(vm)
    free = shutil.disk_usage(vm.work).free
    vm.report["free_before_deploy"] = free
    require(free >= 9 * 1024**3, "insufficient disposable runner space")
    upgrade = getattr(vm, "upgrade", None)
    stages = ("fallback", "trial", "rollback", "return")
    if upgrade:
        stages = ("baseline", *stages, "restored")
    for stage in stages:
        if stage == "fallback":
            control(vm, "seed")
            if upgrade:
                upgrade.addon(vm, remove=False)
        if stage == "restored":
            upgrade.addon(vm, remove=True)
        if stage in ("trial", "return"):
            control(vm, stage)
        save(vm, "boot-" + stage)
        if stage in ("baseline", "rollback", "restored"):
            vm.boot(stage)
            require(vm.call("query-kvm")["enabled"], "missing KVM")
            if upgrade:
                upgrade.plain_boot(vm, stage)
        else:
            firmware(vm, stage)
        save(vm, "greeter-" + stage)
        try:
            owner_probe.login(vm, secret)
        finally:
            if stage in ("trial", "return"):
                data = (vm.work / (stage + ".serial")).read_text(errors="replace")
                vm.report.setdefault("diagnostics", {})[stage] = re.findall(
                    r"QA_(?:UNIT (?:lightdm|dbus|ming-slot-users|systemd-logind|systemd-user-sessions) "
                    r"(?:active|inactive|failed|activating|deactivating)|PROCESS (?:Xorg|lightdm)|"
                    r"FAULT (?:Read-only|Permission|Failed|No)|GREETER_LOG|X11_READY)", data)[:36]
        visible = vm.wait(stage + "-desktop", r"我的存储|应用商店|若蘅浏览器|铭荼", 65)
        require(not re.search("欢迎使用MingOS|稍后设置|选择桌面外观", visible), "unexpected setup")
        time.sleep(3)
        vm.click(74, 65)
        vm.wait(stage + "-files", "最近使用|新建文件夹|管理空间|所有文件", 30, 1)
        shutil.copyfile(vm.out / (stage + "-files.png"), OUT / (stage + "-files.png"))
        vm.key("alt+f4")
        time.sleep(2)
        run.ready_after_close(vm, "files")
        run.normal_power(vm, "shutdown")
        events = json.loads((vm.out / "shutdown-events.json").read_bytes())
        if stage == "fallback":
            require(any(e["event"] == "RESET" and e["data"].get("guest") for e in events), "no guest reset")
            vm.report["same_process_fallback"] = True
        inspect(vm, stage)
        if secure:
            secure.audit(vm, stage, remove=(stage == "restored"))
    if secure:
        require(set(vm.report["native_secure"]) == {"fallback", "trial", "return"}
                and set(vm.report["esp_lab"]["checks"]) == set(stages)
                and vm.report["esp_lab"]["test_file_removed"], "incomplete enrolled EFI pressure lab")
        vm.report["secure_boot"] = True
    if upgrade:
        upgrade.finish(vm)
    vm.report["passed"] = True
    save(vm, "complete")


def main(upgrade=None):
    secure = getattr(upgrade, "SECURE", None)
    ref = secure.BRANCH if secure else "refs/heads/codex/ming-os-27-0-1"
    require(__debug__ and sys.platform == "linux" and os.geteuid() == 0 and owner_probe.private_network()
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REF") == ref
            and os.environ.get("GITHUB_ACTIONS") == "true" and Path("/dev/kvm").is_char_device()
            and BASE.resolve() == BASE, "requires isolated hosted CI")
    for name in ("kernel", "initrd", "controller.img", "selector.iso", "versions"):
        p = TOOLS / name
        require(p.resolve() == p and p.is_file() and p.stat().st_nlink == 1, "invalid maintenance media")
    os.environ["CANDIDATE_SHA"] = PIN[1]
    iso, info = preservation_pin.media(BASE / "installed-source", " ".join(map(str, PIN)))
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as folder:
        work = Path(folder)
        private = work / "private"
        private.mkdir(mode=0o700)
        shutil.copyfile(iso.parent / "build.json", private / "build.json")
        vm = run.VM(work, private, "uefi" if secure else "bios", 4096)
        vm.ab_check = "native-tree"
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.performance_check = None
        vm.report = dict(passed=False, qa_run=os.environ["GITHUB_RUN_ID"], qa_source=os.environ["GITHUB_SHA"],
                         scope="Ming 27 installed pilot, one local tree on disposable B, Debian GRUB optical bootstrap",
                         media=info, tools=(TOOLS / "versions").read_text(), events=[], reads={}, firmware={},
                         public_update=False, physically_installed=False, production_grub_replaced=False,
                         secure_boot=False, network=False)
        if secure:
            secure.setup(vm)
        if upgrade:
            vm.upgrade = upgrade
            upgrade.prepare(vm)
        save(vm, "install")
        try:
            with patch.object(ab_probe, "exercise_apps", exercise):
                run.exercise(vm, iso, 1)
            require(vm.report["passed"], "unfinished")
        except Exception as exc:
            vm.report["error"] = type(exc).__name__
            save(vm, vm.report["stage"])
            raise
        finally:
            vm.stop()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        print("Stopped:", type(exc).__name__, [(Path(f.filename).name, f.lineno) for f in
                                             traceback.extract_tb(exc.__traceback__)[-8:]], flush=True)
        raise SystemExit(1) from None
