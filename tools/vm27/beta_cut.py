"""Power-loss rehearsal on one unbacked CI guest. No external hypervisor or guest signal."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

import beta_stage as stage
import beta_stage_pin as gate
from beta_cut_pin import requested
from continuity_checks import compare_edits, first_run_proof, verify_home
import owner_probe
import previous_guest as guest
import previous_transition as prev

sys.path.insert(0, str(gate.QA))
import cut_watch

EXPECTED = stage.RETRY[:stage.RETRY.index("postauth")+1]
MARKER = re.compile(rb"CUT_WRITING:([0-9]{1,12}):([0-9]{1,12}):([0-9]{1,12}):([0-9]{1,9});")
BOOT = ("/grub/grub.cfg", "/ming-slots/A/vmlinuz", "/ming-slots/A/initrd.img",
        "/ming-slots/B/vmlinuz", "/ming-slots/B/initrd.img")
UNIT = "ming-beta-cut-watch.service"
WATCH = f"""[Unit]
Description=Observe the inactive filesystem and original desktop in the disposable guest
ConditionVirtualization=vm
ConditionPathExists={stage.ARMED}
Requires=ming-beta-qa-arm.service
After=local-fs.target ming-beta-qa-arm.service
Before=display-manager.service
RequiresMountsFor=/boot /home
[Service]
Type=simple
ExecStart=/usr/bin/python3 -IB {stage.LIB}/cut_watch.py
RuntimeMaxSec=850
NoNewPrivileges=yes
StandardOutput=file:/dev/ttyS0
StandardError=null
"""
# The original login fixture's tokens lived only in RAM. On the second A
# login use the original unlink route before obtaining a new synthetic grant.
# No user data, partial B contents or privileged staging files are repaired.
GATE = '''            ready = Path("/run/ming-beta-cut-ready")
            for _ in range(180):
                if ready.is_file() and ready.read_text() in ("first", "retry"):
                    break
                await asyncio.sleep(.5)
            else:
                raise TimeoutError()
            if ready.read_text() == "retry":
                assert (await call("unlink"))["status"] == "unlinked"
                assert not any(broker.beta.folder(True).iterdir())
            offer = await transfer(site, broker, False)'''


def session():
    source = (gate.QA/"session.py").read_text()
    line = '            offer = await transfer(site, broker, (HERE / "armed").read_text() == "first")'
    assert source.count(line) == 1
    return source.replace(line, GATE).encode()


def boot_record(g, parts):
    g.mount_ro(parts["boot"], "/")
    result = {name: g.checksum("sha256", name) for name in BOOT}
    env = g.read_file("/grub/grubenv").decode().splitlines()
    g.umount_all()
    saved = [line[12:] for line in env if line.startswith("saved_entry=")]
    once = [line[11:] for line in env if line.startswith("next_entry=")]
    assert saved in ([], [""], [prev.ENTRY+"A"]) and once in ([], [""])
    return dict(files=result, saved=saved, once=once)


def arrange(vm, old, new, image, record):
    # Only provision the QA observers and signed test source after a clean
    # shutdown. These are the last offline writes until the real retry succeeds.
    with prev.appliance(vm, old, readonly=False) as (g, layout, parts):
        assert layout == vm.initial_layout
        g.mount_ro(parts["B"], "/")
        assert set(g.ls("/")) <= {"lost+found"}
        g.umount_all()
        pristine = g.checksum_device("sha256", parts["B"])
        boot = boot_record(g, parts)
        g.mount(parts["home"], "/")
        assert not g.exists(prev.TRANSACTION) and not g.exists("/.ming-beta-qa")
        before = verify_home(g, False)
        vm.enrollment = first_run_proof(g, old)
        g.mkdir_mode("/.ming-beta-qa", 0o755)
        g.upload(str(image), stage.ISO)
        g.chmod(0o644, stage.ISO)
        assert g.checksum("sha256", stage.ISO) == new["iso_sha256"]
        g.umount_all()
        g.mount(parts["A"], "/")
        stage.installed(g, old, "A")
        # Change only the task-file selector in the isolated signing harness.
        # Both the original pin parser and the independent receipt check run.
        with patch.object(gate, "pins", requested):
            public, manifest = gate.sign(vm.work, new)
        stage.setup(g, public, manifest)
        stage.write(g, stage.ARMED, b"first")
        stage.write(g, stage.LIB+"/cut_watch.py", (gate.QA/"cut_watch.py").read_bytes())
        assert g.read_file(stage.LIB+"/session.py") == (gate.QA/"session.py").read_bytes()
        g.write(stage.LIB+"/session.py", session())
        directory = "/etc/systemd/system/"
        stage.write(g, directory+UNIT, WATCH.encode())
        g.ln_s("../"+UNIT, directory+"multi-user.target.wants/"+UNIT)
        record("installed", dict(home=before, slot="A", oobe_observed=True,
                boot=boot, empty_B_sha256=pristine, test_key_sha256=hashlib.sha256(public).hexdigest()))
    return before, pristine, boot


def proof(raw):
    assert b"CUT_MISSED" not in raw and b"CUT_REFUSED" not in raw
    assert b"PREVIOUS_OOBE_OPEN" not in raw and b"PREVIOUS_WATCH_END" not in raw
    assert tuple(stage.events(raw)) == EXPECTED
    rows = MARKER.findall(raw)
    assert len(rows) == 1 and raw.count(b"CUT_WRITING:") == 1
    sequence = (b"CUT_ARMED", b"BETA_STAGE:session;", b"BETA_STAGE:postauth;", b"CUT_EXTRACTOR", b"CUT_WRITING:")
    assert all(raw.count(item) == 1 for item in sequence)
    positions = [raw.index(item) for item in sequence]
    assert positions == sorted(positions) and raw.index(b"PREVIOUS_WATCH_READY") < positions[1]
    progress = tuple(map(int, rows[0]))
    assert cut_watch.io_ready(*progress)
    return dict(zip(("extractor_write_bytes", "new_B_sectors", "B_allocated_bytes", "B_inodes"), progress))


def finish_cut_monitor(vm):
    """A confirmed QMP quit may reset the transport after QEMU exits.

    Retain every complete event received before EOF/reset. Never accept a
    guest-initiated shutdown or stall in place of a confirmed host cut.
    """
    assert vm.proc.returncode == 0
    terminal = list(vm.terminal_events)
    reset = False
    try:
        while True:
            try:
                raw = vm.stream.readline()
            except ConnectionResetError:
                reset = True
                break
            if not raw:
                break
            terminal.append(json.loads(raw))
    finally:
        vm.stream.close()
        vm.sock.close()
    observed = 0
    for event in terminal:
        if event.get("event") in ("SHUTDOWN", "RESET"):
            assert event["event"] == "SHUTDOWN" and event["data"]["guest"] is False
            assert event["data"]["reason"] == "host-qmp-quit"
            observed += 1
    assert observed <= 1
    return {"reset_after_confirmed_exit": reset, "host_shutdown_events": observed,
            "quit_acknowledged": True, "exit_code": vm.proc.returncode}


def stop_guest(vm, serial):
    # Check all authorities before pausing. Only QMP on this runner's
    # freshly created client connection can act. No pid lookup or host signals.
    assert __debug__ and type(vm) is stage.Machine and vm.phase == "stage"
    assert vm.disk == vm.work/"disposable.qcow2" and serial == vm.work/"stage.serial"
    assert vm.work.parent == Path("/tmp") and vm.work.stat().st_uid == 0
    assert vm.sock.getpeername() == str(vm.monitor) and vm.monitor == vm.work/"qmp"
    assert vm.proc.args[0] == "qemu-system-x86_64" and vm.proc.poll() is None
    assert vm.proc.args[vm.proc.args.index("-nic")+1] == "none"
    assert f"file={vm.disk},if=virtio,format=qcow2" in vm.proc.args
    measured = proof(serial.read_bytes())
    vm.call("stop")
    state = vm.call("query-status")
    assert state["running"] is False and state["status"] == "paused"
    assert proof(serial.read_bytes()) == measured
    # This discards the running guest and all guest page cache without a
    # shutdown, ACPI action, reboot, guest flush, snapshot or restore. QEMU
    # closes its own image normally; host storage failure is not simulated.
    vm.call("quit")
    assert vm.proc.wait(timeout=30) == 0
    transport = finish_cut_monitor(vm)
    assert proof(serial.read_bytes()) == measured
    return dict(measured, transport=transport, operation="QMP stop, paused, quit", guest_shutdown=False,
                guest_ram_discarded=True, host_storage_failure=False, extractor_parent_checked=True)


def cut(vm, record):
    vm.boot("stage")
    serial = vm.work/"stage.serial"
    for _ in range(110):
        raw = serial.read_bytes()
        assert b"CUT_REFUSED" not in raw
        if all(name in raw for name in (b"CUT_ARMED", b"PREVIOUS_WATCH_READY", b"BETA_ARMED")):
            break
        vm.alive()
        time.sleep(.4)
    else:
        raise TimeoutError("offline cut observation did not arm")
    owner_probe.login(vm, vm.test_secret)
    cursor = 0
    end = time.monotonic()+710
    while time.monotonic() < end:
        vm.alive()
        raw = serial.read_bytes()
        assert not any(token in raw for token in (b"CUT_REFUSED", b"CUT_MISSED", b"PREVIOUS_OOBE_OPEN"))
        seen = stage.events(raw)
        assert tuple(seen) == EXPECTED[:len(seen)]
        if len(seen) > cursor:
            record("initial-client", seen)
            if "challenge" in seen[cursor:]:
                assert seen[-1] == "challenge"
                owner_probe.submit(vm, vm.test_secret)
            cursor = len(seen)
        if MARKER.search(raw):
            record("power-cut", stop_guest(vm, serial))
            return
        time.sleep(.015 if cursor == len(EXPECTED) else .2)
    raise TimeoutError("no verified partial extraction")


def inspect_crash(vm, old, new, before, pristine, boot, record):
    # Read-only libguestfs uses a disposable appliance overlay. Its journal
    # recovery cannot change the disk that QEMU will next boot.
    with prev.appliance(vm, old) as (g, layout, parts):
        assert layout == vm.initial_layout
        now = boot_record(g, parts)
        assert now == boot
        g.mount_ro(parts["A"], "/")
        stage.installed(g, old, "A")
        assert g.read_file(str(cut_watch.MARK)) == b"armed\n"
        leftover = staging_bytes(g)
        g.umount_all()
        g.mount_ro(parts["home"], "/")
        assert not g.exists(prev.TRANSACTION) and not g.is_symlink(prev.TRANSACTION)
        assert g.checksum("sha256", stage.ISO) == new["iso_sha256"]
        assert verify_home(g, False) == before
        g.umount_all()
        partial = g.checksum_device("sha256", parts["B"])
        assert partial != pristine
        g.mount_ro(parts["B"], "/")
        assert not g.exists("/etc/ming-ota-slot") and not g.exists(stage.MIGRATION)
        count = len(set(g.ls("/")) - {"lost+found"})
        record("post-cut", dict(unchanged_boot=now, partial_B_sha256=partial,
                visible_B_top_level_entries=count, leftover_A_staging_bytes=leftover, prepared_B=False, transaction_absent=True,
                unchanged_home=True, original_key=True, original_enrollment=True))


def staging_bytes(g):
    path = "/var/lib/ming-update/ab-staging"
    if not g.is_dir(path):
        return 0
    assert g.realpath(path) == path
    return sum(g.filesize(path+"/"+name) for name in g.ls(path)
               if re.fullmatch(r"beta-[a-zA-Z0-9_-]+\.iso", name))


def retry(vm, old, new, before, record):
    # QEMU reboots the very same disk and NVRAM. No offline write has been
    # made after the power cut. A's own desktop must read the original app
    # records before the fixture lets the client unlink, pair and retry.
    stage.transfer(vm, "retry", record)
    raw = (vm.work/"stage-retry.serial").read_bytes()
    assert b"CUT_REFUSED" not in raw and b"CUT_ARMED" not in raw and b"CUT_WRITING" not in raw
    labels = (b"CUT_A_BOOT", b"CUT_A_READBACK", b"BETA_STAGE:unpaired;", b"BETA_STAGE:staged;")
    assert all(raw.count(label) == 1 for label in labels)
    ordered = [raw.index(label) for label in labels]
    assert ordered == sorted(ordered) and raw.index(b"PREVIOUS_WATCH_READY") < ordered[1]
    record("recovered", dict(slot="A", authenticated=True, oobe_opened=False,
            original_settings_and_journal_read_before_retry=True, offline_repair=False))
    with prev.appliance(vm, old, readonly=False) as (g, layout, parts):
        assert layout == vm.initial_layout
        result = prev.read_state(g, parts, new, "pending")
        assert result["home"] == before
        g.mount(parts["A"], "/")
        stage.installed(g, old, "A")
        retained = staging_bytes(g)
        assert g.read_file(stage.ARMED) == b"first"
        g.mv(stage.ARMED, stage.LIB + "/cut-completed")
        g.umount_all()
        g.mount(parts["B"], "/")
        stage.installed(g, new, "B")
        assert json.loads(g.read_file(prev.SLOTS)) == layout
        assert not g.exists(guest.ROOT) and not g.exists(stage.MIGRATION)
        g.mkdir_mode(guest.ROOT, 0o700)
        with patch.object(guest, "OBSERVE", stage.observer("B")):
            guest.install(g, new, "B")
        record("pending", dict(result, remaining_A_staging_bytes=retained,
                original_key=True, original_enrollment=True))
    for phase, slot in (("upgraded", "B"), ("returned", "A"), ("persisted", "B")):
        prev.desktop(vm, phase, slot, old)
        with prev.appliance(vm, old) as (g, actual, parts):
            assert actual == layout
            result = prev.read_state(g, parts, new, phase)
            compare_edits(before, result["home"])
            if phase == "upgraded":
                edited = result["home"]
            else:
                assert result["home"] == edited
            g.mount_ro(parts[slot], "/")
            stage.installed(g, new if slot == "B" else old, slot)
            record(phase, dict(result, slot=slot, authenticated=True, oobe_opened=False, journal_read=True))
    record("continuity", dict(sequence="A-(power cut during B extraction)-A-B-A-B",
                same_disk=True, restored_snapshot=False, repeated_setup=False,
                return_to_A="test requested one-shot grub-reboot", saved_default="B"))


def diagnostics(vm):
    name = getattr(vm, "phase", "prepare")
    path = vm.work / (name+".serial")
    raw = path.read_bytes() if path.is_file() else b""
    watch = re.findall(rb"\bCUT_(ARMED|A_BOOT|A_READBACK|EXTRACTOR|WRITING|MISSED|REFUSED:[0-9]{1,4})\b", raw)
    labels = re.findall(rb"BETA_STAGE:([a-z-]{1,32});", raw)
    allowed = {s.encode() for s in stage.ORDER + stage.ERRORS}
    return dict(phase=name, watch=[x.decode() for x in watch[:10]], observation=prev.stage_events(raw),
                client=[x.decode() for x in labels[:30] if x in allowed])


def main():
    if not (__debug__ and sys.platform == "linux" and os.geteuid() == 0
            and os.getenv("GITHUB_ACTIONS") == "true" and owner_probe.private_network()
            and os.getenv("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.getenv("GITHUB_REF") == "refs/heads/codex/ming-os-27-rc3"
            and Path("/dev/kvm").is_char_device() and os.getenv("LIBGUESTFS_BACKEND") == "direct"):
        raise SystemExit("requires an isolated disposable RC3 GitHub runner")
    folder = Path(sys.argv[1])
    assert folder.resolve() == folder == Path("/home/runner/work/_temp")
    out = folder/"beta-cut"
    out.mkdir()
    report = dict(passed=False, run=os.environ["GITHUB_RUN_ID"], test_source=os.environ["GITHUB_SHA"],
                  scope="UEFI 4096 MiB, isolated KVM, original signed beta path using an ephemeral test key, "
                        "in-memory account, loopback HTTP, no NIC, no production authorization",
                  production_signed=False, host_power_failure=False)
    start = time.monotonic()

    def record(phase, result):
        report[phase] = result
        report.setdefault("resources", {})[phase] = dict(elapsed_seconds=round(time.monotonic()-start, 2),
                free_mib=shutil.disk_usage("/tmp").free // 1024**2)
        tmp = out/"report.tmp"
        tmp.write_text(json.dumps(report, indent=2)+"\n")
        tmp.replace(out/"report.json")
        print("Checkpoint", phase, result[-1] if phase.endswith("-client") else "", flush=True)

    record("started", True)
    old_pin, new_pin = requested()
    iso, old = gate.media(folder/"baseline", old_pin)
    image, new = gate.media(folder/"candidate", new_pin)
    record("media", dict(source=old, target=new))
    assert shutil.disk_usage("/tmp").free >= 24*1024**3
    with tempfile.TemporaryDirectory(prefix="ming-previous-", dir="/tmp") as tmp:
        work = Path(tmp)
        os.environ["HOME"] = str(work)
        vm = stage.Machine(work, work, "uefi")
        try:
            with patch.object(prev, "ENGINE", stage.ENGINE), patch.object(prev, "login", stage.login):
                with patch.object(guest, "OBSERVE", stage.observer("A")):
                    prev.install_baseline(vm, iso, old)
                inode = vm.disk.stat().st_ino
                before, pristine, boot = arrange(vm, old, new, image, record)
                cut(vm, record)
                inspect_crash(vm, old, new, before, pristine, boot, record)
                assert vm.disk.stat().st_ino == inode and vm.disk == work/"disposable.qcow2"
                retry(vm, old, new, before, record)
                assert vm.disk.stat().st_ino == inode and vm.disk == work/"disposable.qcow2"
        except Exception as exc:
            record("failure", dict(diagnostics(vm), error=type(exc).__name__))
            raise
        finally:
            vm.stop()
    record("passed", True)


if __name__ == "__main__":
    main()
