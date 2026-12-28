"""Private RC2-04 → RC3 beta transport, authorization, failure, retry and continuity."""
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
from unittest.mock import patch

from beta_stage_pin import KEY, KEY_SHA, QA, media, pins, sign
from continuity_checks import compare_edits, first_run_proof, verify_home
import owner_probe
import previous_guest as guest
import previous_transition as prev
import run

LIB = "/usr/local/lib/ming-beta-qa"
ARMED = LIB + "/armed"
ISO = "/.ming-beta-qa/target.iso"
MIGRATION = "/etc/ming-update/account-migration.json"
# These hashes belong to the immutable *source* slot, independent of the runner checkout.
ENGINE = {**prev.RC1_ENGINE,
          "ming-ota-ab-stage": "e763efe312dce0c33326175f0b7282a66bb8d2c5dcc0420d90989aef573f9cef",
          "ming-beta-stage": "814c23dac4b99a786abaedca72bd1938130513c0ccdf1585ea2ee7056f0e1af6"}
CLIENT = {
    "ming_sca.py": "6def82197c4102df908d32bc6f3d28ef24aca6bbcc4403992d3d92cf57464c8a",
    "ming_beta.py": "a7ef9e131026ae179b5c24b3c0277df4ebd54611ae844df2385e89c25e7ccba3",
    "ming_beta_manifest.py": "4640c3521aca3422794c2dd29d99a169151df8101bdd54858ca258a9b63a0047",
    "ming_sca_settings.py": "f5e31a92e0e04ab460e26abe2d357de535c0112f1e15e5bd4a745c31028753ed",
    "ming-updates/beta.py": "cda5678cd060b2aaf5da3c3ab7bc686e2319e266c7ee47e39a5d9f1e744e0955",
}
ORDER = ("session", "unpaired", "wrong-user", "linked", "bad-signature", "revoked", "bad-sha",
         "partial", "resumed", "downloaded", "preauth", "challenge", "postauth", "staged", "clean")
RETRY = tuple(x for x in ORDER if x not in ("wrong-user", "bad-signature", "revoked", "bad-sha"))
ERRORS = ("failed", "no-focus", "no-user", "no-message", "no-entry", "no-dialog",
          "storage", "space", "offline", "denied", "stage", "integrity", "unverified")


class Machine(prev.PreviousVM):
    def boot(self, name, iso=None):
        prev.check_disk(self)
        if self.disk.name == "disposable.qcow2" and name in ("rejected", "recovered", "stage-retry"):
            # Unlike the older suite the health rejection and retry exercise the
            # original private disk. No backing image is restored after failure.
            assert iso is None
            self.phase = name
            run.VM.boot(self, name)
        else:
            super().boot(name, iso)
        info = json.loads((self.out / f"{name}-media.json").read_text())
        assert info["memory_mib"] == 4096 and info["firmware"] == "uefi" and info["network"] == "none"
        assert [d["name"] for d in info["drives"] if not d["readonly"]] == [self.disk.name]
        assert self.proc.args[self.proc.args.index("-nic")+1] == "none"
        assert self.call("query-kvm")["enabled"] is True


def login(vm, secret, first=False):
    owner_probe.login(vm, secret)
    if first:
        vm.wait("welcome", r"欢迎使用MingOS|稍后设置|认识.*存储|选择桌面外观", 75)
        vm.key("esc")
    vm.wait("desktop", r"我的存储|应用商店|若蘅浏览器|铭荼", 75)
    time.sleep(3)


def installed(g, receipt, slot):
    assert slot in ("A", "B")
    build = json.loads(g.read_file(prev.IDENTITY))
    for key in ("version", "source_commit", "build_id", "profile", "architecture"):
        assert build[key] == receipt[key]
    assert build["release_eligible"] is (slot == "B") and build["xiahai_included"] is False
    assert g.read_file("/etc/ming-version").strip().decode() == receipt["version"]
    assert g.read_file("/etc/ming-ota-slot").strip().decode() == slot
    assert g.realpath(KEY) == KEY and g.checksum("sha256", KEY) == KEY_SHA
    if slot == "A":
        for name, digest in CLIENT.items():
            assert g.checksum("sha256", "/usr/local/lib/ming-os/" + name) == digest
        assert g.checksum("sha256", "/usr/share/polkit-1/actions/org.mingos.beta-stage.policy") == (
            "b60c8c88546fd5c6766f57e36120c2b296cdd6448f6d0d80c230bf68c840d0bc")
        assert not g.exists("/etc/polkit-1/rules.d/47-ming-live.rules")


def observer(slot):
    # Specialize only the QA observer, never the image identity or installed code.
    code = guest.OBSERVE
    guard = '.profile=="vm-test" and .release_eligible==false'
    assert code.count(guard) == 1 and code.count("tx=/home") == 1
    if slot == "B":
        return code.replace(guard, '.profile=="beta-candidate" and .release_eligible==true')
    assert slot == "A"
    return code.replace("tx=/home", f"""if [[ -f {ARMED} ]]; then
    exec /usr/bin/python3 -IB continuity.py watch >/dev/ttyS0
fi
tx=/home""")


def write(g, path, data):
    assert not g.exists(path) and not g.is_symlink(path)
    assert g.realpath(str(Path(path).parent)) == str(Path(path).parent)
    g.write(path, data)
    g.chmod(0o644, path)


def setup(g, public, manifest):
    assert not g.exists(LIB)
    g.mkdir_mode(LIB, 0o755)
    for name, data in (("test.pub", public), ("release.json", manifest), ("arm", (QA/"arm").read_bytes()),
                       ("session.py", (QA/"session.py").read_bytes()),
                       ("owner_guest.py", Path(__file__).with_name("owner_guest.py").read_bytes())):
        write(g, LIB + "/" + name, data)
    cmd = f"/usr/bin/python3 -IB {LIB}/session.py"
    write(g, "/etc/xdg/autostart/ming-beta-qa.desktop",
          f"[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Offline OTA QA\nExec={cmd}\n".encode())
    for name, body in (("arm", f"""[Service]
Type=oneshot
ExecStart=/bin/bash {LIB}/arm
RemainAfterExit=yes
TimeoutStartSec=30
"""), ("relay", f"""Requires=ming-beta-qa-arm.service
After=ming-beta-qa-arm.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-beta-qa
RuntimeDirectoryMode=0700
NoNewPrivileges=yes
StandardOutput=file:/dev/ttyS0
StandardError=null
RuntimeMaxSec=900
ExecStart={cmd} relay
""")):
        unit = f"ming-beta-qa-{name}.service"
        prefix = "/etc/systemd/system/"
        write(g, prefix + unit, f"""[Unit]
Description=Disposable beta desktop {name}
ConditionVirtualization=vm
ConditionPathExists={ARMED}
After=local-fs.target
RequiresMountsFor=/home /boot
Before=display-manager.service
{body}""".encode())
        g.ln_s("../" + unit, prefix + "multi-user.target.wants/" + unit)


def events(raw):
    records = re.findall(rb"BETA_STAGE:([a-z-]{1,32});", raw)
    result = [code.decode("ascii") for code in records]
    assert len(result) <= 30 and all(x in ORDER + ERRORS for x in result)
    return result


def transfer(vm, attempt, record):
    expected = ORDER if attempt == "first" else RETRY
    name = "stage" if attempt == "first" else "stage-retry"
    vm.boot(name)
    serial = vm.work / (name + ".serial")
    for _ in range(100):
        vm.alive()
        raw = serial.read_bytes()
        if b"BETA_ARMED" in raw and b"PREVIOUS_WATCH_READY" in raw:
            break
        time.sleep(1)
    else:
        raise TimeoutError("offline key or OOBE watch unavailable")
    owner_probe.login(vm, vm.test_secret)
    cursor = 0
    end = time.monotonic() + 780
    while time.monotonic() < end:
        vm.alive()
        raw = serial.read_bytes()
        assert b"PREVIOUS_OOBE_OPEN" not in raw
        seen = events(raw)
        if len(seen) > cursor:
            record(attempt + "-client", seen)
            assert tuple(seen) == expected[:len(seen)]
            if "challenge" in seen[cursor:]:
                assert seen[-1] == "challenge"
                owner_probe.submit(vm, vm.test_secret)
            cursor = len(seen)
            if tuple(seen) == expected:
                break
        time.sleep(.25)
    else:
        raise TimeoutError("client did not finish")
    run.normal_power(vm, "shutdown")
    raw = serial.read_bytes()
    assert tuple(events(raw)) == expected and b"PREVIOUS_OOBE_OPEN" not in raw
    for label in (b"BETA_ARMED", b"PREVIOUS_WATCH_READY", b"PREVIOUS_WATCH_END"):
        assert raw.count(label) == 1
    assert raw.index(b"PREVIOUS_WATCH_READY") < raw.index(b"BETA_STAGE:session;")
    assert raw.index(b"BETA_STAGE:clean;") < raw.index(b"PREVIOUS_WATCH_END")


def stage(vm, old, new, source, before, attempt, record):
    assert attempt in ("first", "retry") and vm.disk.name == "disposable.qcow2"
    with prev.appliance(vm, old, readonly=False) as (g, layout, parts):
        assert layout == vm.initial_layout
        g.mount(parts["A"], "/")
        installed(g, old, "A")
        if attempt == "first":
            public, manifest = sign(vm.work, new)
            setup(g, public, manifest)
            record("test-signature", dict(temporary=True, private_key_discarded=True,
                    public_sha256=hashlib.sha256(public).hexdigest(),
                    manifest_sha256=hashlib.sha256(manifest).hexdigest()))
        write(g, ARMED, attempt.encode())
        g.umount_all()
        if attempt == "first":
            g.mount_ro(parts["B"], "/")
            assert set(g.ls("/")) <= {"lost+found"}
            g.umount_all()
            g.mount(parts["home"], "/")
            assert not g.exists(prev.TRANSACTION) and not g.exists("/.ming-beta-qa")
            g.mkdir_mode("/.ming-beta-qa", 0o755)
            g.upload(str(source), ISO)
            g.chmod(0o644, ISO)
        else:
            g.mount_ro(parts["home"], "/")
            assert json.loads(g.read_file(prev.TRANSACTION))["status"] == "rolled_back"
        assert g.checksum("sha256", ISO) == new["iso_sha256"] and verify_home(g, False) == before
    transfer(vm, attempt, record)
    with prev.appliance(vm, old, readonly=False) as (g, layout, parts):
        assert layout == vm.initial_layout
        # RC2 starts a repeating health timer when an earlier transaction
        # exists. Preserve a same-boot erroneous rollback as a test failure.
        g.mount_ro(parts["home"], "/")
        tx = json.loads(g.read_file(prev.TRANSACTION))
        g.umount_all()
        g.mount_ro(parts["boot"], "/")
        grub = g.read_file("/grub/grubenv").decode().splitlines()
        g.umount_all()
        state = tx.get("status")
        assert state in ("pending", "rolled_back", "rollback_required", "confirmed")
        record(attempt + "-staged-on-A", dict(status=state,
                next_B="next_entry=" + prev.ENTRY + "B" in grub,
                observed_on_source=bool(tx.get("observed_at")),
                same_boot_rollback=state == "rolled_back" and bool(tx.get("observed_at")),
                matching_build=tx.get("build_id") == new["build_id"]))
        result = prev.read_state(g, parts, new, "pending")
        assert result["home"] == before
        g.mount(parts["A"], "/")
        installed(g, old, "A")  # The key bind was temporary.
        assert g.read_file(ARMED) == attempt.encode()
        g.mv(ARMED, LIB + "/" + attempt + "-completed")
        g.umount_all()
        g.mount(parts["B"], "/")
        installed(g, new, "B")
        assert json.loads(g.read_file(prev.SLOTS)) == layout
        assert not g.exists(guest.ROOT) and not g.exists(MIGRATION)
        g.mkdir_mode(guest.ROOT, 0o700)
        with patch.object(guest, "OBSERVE", observer("B")):
            guest.install(g, new, "B")
        record(attempt + "-pending", dict(result, key_restored=True, profile_checked=True,
                                          user_authenticated=True, oobe_opened=False))


def reject(vm, old, new, before, record, *, incompatible):
    """Exercise the real health timer. Change B only, never the shared profile."""
    prefix = "incompatible-" if incompatible else ""
    assert vm.disk.name == ("incompatible.qcow2" if incompatible else "disposable.qcow2")
    with prev.appliance(vm, old, readonly=False) as (g, layout, parts):
        assert layout == vm.initial_layout
        assert prev.read_state(g, parts, new, "pending")["home"] == before
        g.mount(parts["B"], "/")
        installed(g, new, "B")
        accounts = prev.account_digests(g)
        if incompatible:
            path = "/etc/ming-update/state-compat.json"
            assert g.is_file(path) and g.realpath(path) == path
            data = json.loads(g.read_file(path))
            assert data["formats"]["notes"] == "journal-entries-v1"
            data["formats"]["notes"] = "journal-entries-v2"
            g.write(path, json.dumps(data).encode())
        else:
            assert g.realpath("/etc/ming-version") == "/etc/ming-version"
            g.write("/etc/ming-version", b"rehearsal-fault\n")
    vm.boot(prefix + "rejected")
    prev.wait_exit(vm, 210, "guest-reset")
    with prev.appliance(vm, old) as (g, layout, parts):
        assert layout == vm.initial_layout
        result = prev.read_state(g, parts, new, "rejected", incompatible=incompatible)
        assert result["home"] == before
        g.mount_ro(parts["B"], "/")
        if incompatible:
            raw = (vm.work / "incompatible-rejected.serial").read_bytes()
            assert b"PREVIOUS_INCOMPATIBLE_BEFORE_LOGIN" in raw and b"PREVIOUS_DESKTOP_" not in raw
            assert not g.exists(MIGRATION) and prev.account_digests(g) == accounts
            result.update(migration_receipt=False, before_login=True, accounts_unchanged=True)
        else:
            assert json.loads(g.read_file(MIGRATION))["build_id"] == new["build_id"]
            result.update(migration_receipt=True)
        record(prefix + "rejected", result)
    prev.desktop(vm, "recovered", "A", old, prefix=prefix)
    with prev.appliance(vm, old) as (g, layout, parts):
        assert layout == vm.initial_layout
        result = prev.read_state(g, parts, new, "recovered", incompatible=incompatible)
        assert result["home"] == before
        record(prefix + "recovered", dict(result, authenticated=True, slot="A", oobe_opened=False,
                                          journal_read=True))


def rehearse(vm, old, new, source, record):
    with prev.appliance(vm, old) as (g, layout, parts):
        assert layout == vm.initial_layout
        g.mount_ro(parts["home"], "/")
        assert not g.exists(prev.TRANSACTION)
        before = verify_home(g, False)
        vm.enrollment = first_run_proof(g, old)
        record("installed", dict(slot="A", oobe_observed=True, authenticated=True, home=before,
                shared_volume_sha256=hashlib.sha256(layout["home"]["uuid"].encode()).hexdigest()))
    base = vm.disk
    stage(vm, old, new, source, before, "first", record)
    # Separate negative case: reject an incompatible target before the
    # greeter. Its overlay is discarded before the main health fault.
    backup = vm.work / "before-negative.nvram"
    shutil.copyfile(vm.work / "nvram.fd", backup)
    vm.disk = vm.work / "incompatible.qcow2"
    assert not vm.disk.exists()
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                    "-b", base, vm.disk], check=True, timeout=30)
    reject(vm, old, new, before, record, incompatible=True)
    vm.disk = base
    shutil.copyfile(backup, vm.work / "nvram.fd")
    # No overlay, disk restoration, or user data reseeding from here on.
    reject(vm, old, new, before, record, incompatible=False)
    stage(vm, old, new, source, before, "retry", record)
    for phase, slot in (("upgraded", "B"), ("returned", "A"), ("persisted", "B")):
        assert vm.disk == base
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
            installed(g, new if slot == "B" else old, slot)
            record(phase, dict(result, slot=slot, authenticated=True, oobe_opened=False, journal_read=True))
    record("continuity", dict(sequence="A-B(rejected)-A-B-A-B", authenticated_retry=True,
            health_failure="same base disk", incompatible_format="independent overlay",
            confirmed_return="test-requested grub-reboot A", reentry="saved B",
            original_enrollment_preserved=True, first_setup_repeated=False))


def main():
    if not (__debug__ and sys.platform == "linux" and os.geteuid() == 0
            and os.getenv("GITHUB_ACTIONS") == "true" and owner_probe.private_network()
            and os.getenv("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.getenv("GITHUB_REF") == "refs/heads/codex/ming-os-27-rc3"
            and Path("/dev/kvm").is_char_device() and os.getenv("LIBGUESTFS_BACKEND") == "direct"):
        raise SystemExit("requires a networkless disposable RC3 GitHub runner with checks enabled")
    folder = Path(sys.argv[1])
    assert folder.resolve() == folder == Path("/home/runner/work/_temp")
    out = folder / "beta-stage"
    out.mkdir()
    report = dict(passed=False, run=os.environ["GITHUB_RUN_ID"], test_source=os.environ["GITHUB_SHA"],
                  scope="UEFI KVM 4096 MiB, private QCOW2, no NIC, synthetic account and memory grant, "
                        "loopback delivery, ephemeral Minisign key, real installed broker, pkexec and A/B",
                  production_signed=False, website_test=False)
    started = time.monotonic()

    def record(phase, result):
        report[phase] = result
        report.setdefault("resources", {})[phase] = dict(elapsed_seconds=round(time.monotonic()-started, 2),
                free_mib=shutil.disk_usage("/tmp").free // 1024**2)
        tmp = out / "report.tmp"
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        tmp.replace(out / "report.json")
        print("Checkpoint", phase, result[-1] if phase.endswith("-client") else "", flush=True)

    record("started", True)
    baseline, candidate = pins()
    iso, old = media(folder / "baseline", baseline)
    source, new = media(folder / "candidate", candidate)
    record("media", dict(source=old, target=new))
    assert shutil.disk_usage("/tmp").free >= 22 * 1024**3
    with tempfile.TemporaryDirectory(prefix="ming-previous-", dir="/tmp") as tmp:
        work = Path(tmp)
        os.environ["HOME"] = str(work)
        vm = Machine(work, work, "uefi")
        try:
            # Select the pinned RC2 QA engine hashes and the sole-owner login
            # detector. No changes to software inside the ISO.
            with patch.object(prev, "ENGINE", ENGINE), patch.object(prev, "login", login):
                with patch.object(guest, "OBSERVE", observer("A")):
                    prev.install_baseline(vm, iso, old)
                rehearse(vm, old, new, source, record)
        except Exception as error:
            phase = getattr(vm, "phase", "prepare")
            serial = work / (phase + ".serial")
            raw = serial.read_bytes() if serial.is_file() else b""
            record("failure", dict(phase=phase, error=type(error).__name__,
                                   events=prev.stage_events(raw)))
            raise
        finally:
            vm.stop()
    record("passed", True)


if __name__ == "__main__":
    main()
