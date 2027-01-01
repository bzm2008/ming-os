"""Networkless 27.0.1 CLI rehearsal. Nothing here is a publication or production signature."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import subprocess
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
VM27 = HERE.parents[1] / "vm27"
sys.path.insert(0, str(VM27))
import beta_stage_pin
import continuity_checks
import initial_owner
import owner_probe
import preservation2701
import preservation_checks
import preservation_guest as guest
import previous_transition as prev
import run

BASE = ("52952548523", "5669ed59e2f33d0004cc076e3dfb1892e824be9c",
        "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488)
BRANCH = "refs/heads/codex/ming-os-27-0-2"
TEMP = Path("/home/runner/work/_temp")
REPORT = TEMP / "signedab2702"
MIGRATION = "/etc/ming-update/account-migration.json"
WRITERS = {
    "/usr/local/lib/ming-os/ming-tools/journal.py": "0f1ceaa20e90c2864bd6be4fc77c0b40612f2cf9c074abdd85a6fa0f49f9eeef",
    "/usr/lib/ming-os/ming_shell/desktop_grid.py": "bb1d84a926dfb5dd9ff3539045a0372cb443b5fd9f303272053a7946a1403fef",
    "/usr/lib/ming-os/ming_shell/dock_settings27.py": "9a4ecf94ec25836a50ddc1ee2e856176cefa05df32b0c469183aeaf638a87f2b",
}
# Pinned bytes from 5669ed59, including the exact OTACLI heredoc.
ENGINE = {
    "/usr/local/bin/ming-update": "17063a2a819af1716d37bf442107e64eefb8b7e9857be98df8bdda949a8d8a60",
    "/usr/lib/ming-os/ming-ota-bundle.py": "c47a6ad6e1f526bb77d69539cf36a9343a479dac32a5330193f339e3408dc329",
    "/usr/local/sbin/ming-ota-ab": "950dad9223ca06e313c50d1eed4a920b27fba9d71e8c13862615c4e7bb19435e",
    "/usr/local/sbin/ming-ota-ab-stage": "e763efe312dce0c33326175f0b7282a66bb8d2c5dcc0420d90989aef573f9cef",
    "/usr/local/sbin/ming-slot-users": "9410cc92c0adcc66dbe8a45f9e9c7700cc695c9512f2c3a930fcb612a608e43d",
    "/usr/local/sbin/ming-state-compat": "3e3fa70eec0dc842dd345f734a815910b6f8132a10cb604aa1ffa16ff9c6db36",
}


def writer_preflight(root):
    for path, expected in WRITERS.items():
        source = ("apps/ming-tools/" if path.endswith("/journal.py") else "desktop/shell/ming_shell/") + Path(path).name
        assert hashlib.sha256((root / source).read_bytes()).hexdigest() == expected, source


def media(folder, version, sha, number):
    assert folder.resolve(strict=True) == folder and folder.is_dir()
    assert re.fullmatch("[0-9a-f]{40}", sha) and re.fullmatch("[1-9][0-9]{5,15}", number)
    for name in ("build.json", "live-efi.json", "sources/boot-payloads.json", "profile.json"):
        file = folder / name
        assert file.resolve(strict=True) == file and file.is_file()
    os.environ["CANDIDATE_SHA"] = sha
    image = run.verified_iso(folder)
    receipt = json.loads((folder / "build.json").read_bytes())
    assert receipt["version"] == version and receipt["architecture"] == "amd64"
    assert receipt["profile"] == "release-candidate" and receipt["source_commit"] == sha
    assert 1024**3 <= receipt["iso_size"] <= 4*1024**3 and receipt["release_eligible"] is True
    assert re.fullmatch(r"[0-9a-f]{64}", receipt["iso_sha256"])
    if version == "27.0.1":
        assert (number, sha, receipt["iso_sha256"], receipt["iso_size"]) == BASE
    else:
        assert version == "27.0.2" and number != BASE[0] and sha != BASE[1] and receipt["iso_sha256"] != BASE[2]
    info = dict(receipt, run=number)
    beta_stage_pin.provenance(folder, info)
    return image, info


def check_slot(g, info, slot):
    prev.verify_root(g, info, slot)
    files = {**WRITERS, beta_stage_pin.KEY: beta_stage_pin.KEY_SHA}
    if slot == "A":
        files.update(ENGINE)
    for path, expected in files.items():
        assert g.realpath(path) == path and g.lstatns(path)["st_uid"] == 0
        assert g.checksum("sha256", path) == expected, path


def account(g):
    users = [line.split(b":") for line in g.read_file("/etc/passwd").splitlines()
             if 1000 <= int(line.split(b":")[2]) < 60000]
    user, = users
    assert user[0] == b"ming" and user[2] == b"1000" and user[5] == b"/home/ming"
    groups = {row[0] for row in (s.split(b":") for s in g.read_file("/etc/group").splitlines())
              if b"ming" in row[3].split(b",")}
    assert b"sudo" in groups and not groups.intersection({b"nopasswdlogin", b"autologin"})
    password, = [s.split(b":")[1] for s in g.read_file("/etc/shadow").splitlines() if s.startswith(b"ming:")]
    assert password and not password.startswith((b"*", b"!"))
    # Never serialize or log this in-memory equality witness.
    return user, groups, hashlib.sha256(password).digest()


class OwnerHome:
    """Adapt only the previous fixture's synthetic home prefix for read-only assertions."""
    def __init__(self, fs):
        self.fs = fs

    def __getattr__(self, name):
        if name not in ("lstatns", "read_file", "ls", "realpath", "checksum"):
            raise AttributeError(name)

        def read(*args):
            path = Path(args[-1])
            old = Path("/mingtester")
            if path == old or old in path.parents:
                assert ".." not in path.parts
                actual = str(Path("/ming") / path.relative_to(old))
                result = getattr(self.fs, name)(*args[:-1], actual)
                if name == "realpath":
                    assert result == actual
                    return str(path)
                return result
            assert path.parent == Path("/.ming-first-run")
            return getattr(self.fs, name)(*args)
        return read


def observe(vm, g, slot):
    info = vm.old if slot == "A" else vm.new
    assert initial_owner.fresh(vm) and not g.exists(guest.ROOT) and not g.is_symlink(guest.ROOT)
    g.mkdir_mode(guest.ROOT, 0o700)
    fixture = initial_owner.bind_fixture(vm, (VM27 / "continuity_guest.py").read_bytes())
    for name in ("continuity.py", "user.py"):
        g.write(guest.ROOT + "/" + name, fixture)
    # The previous preservation suite also attaches a USB disk. This test has
    # one disk only. The observer waits for the new owner claim before the PAM card.
    observer = '[[ ! -e /etc/ming-update/owner-pending.json ]]\n' + guest.OBSERVE
    script = guest.render(observer, info, slot, "patch2701", vm.new, "")
    guest.install_unit(g, "observe", initial_owner.bind_fixture(vm, script),
                       "After=ming-slot-users.service ming-owner-setup.service\n"
                       "Before=ming-preserve-stage.service\nConditionPathExists=!" + guest.ROOT + "/armed")
    if slot == "A":
        script = guest.render((HERE / "stage.sh").read_text(), info, slot, "patch2701", vm.new, "")
        guest.install_unit(g, "stage", script, "After=ming-slot-users.service\nConditionPathExists=" + guest.ROOT + "/armed")


def stage_result(raw, prior=None):
    assert raw.count(b"PRESERVE_VALID_SIGNATURE") == 1 and b"PRESERVE_ERROR" not in raw
    digest, = re.findall(rb"PRESERVE_STAGED ([0-9a-f]{64})\b", raw)
    assert raw.index(b"PRESERVE_VALID_SIGNATURE") < raw.index(b"PRESERVE_STAGED")
    status, = re.findall(rb"PRESERVE_STATUS_(OK|EMPTY_RECORD)\b", raw)
    result = dict(real_offline_stage=True, bundle_sha256=digest.decode(), offline_status=status.decode(),
                  offline_status_passed=status == b"OK", release_key_unchanged=True, signature="temporary Minisign")
    if prior is None:
        for event in (b"LAB_SIGNED", b"WRONG_KEY_REJECTED", b"PAYLOAD_REJECTED"):
            assert raw.count(b"PRESERVE_" + event) == 1
        result.update(wrong_key_rejected=True, payload_corruption_rejected=True)
    else:
        assert prior["bundle_sha256"] == result["bundle_sha256"] and b"PRESERVE_LAB_SIGNED" not in raw
    return result


class Machine(run.VM):
    phase = "prepare"

    @property
    def serial(self):
        return self.work / (self.phase + ".serial")

    def record(self, key, value):
        self.report[key] = value
        self.report["checkpoint"] = dict(phase=self.phase, event=key, elapsed_s=round(time.monotonic()-self.start, 2),
                                         free_mib=shutil.disk_usage("/tmp").free // 1024**2)
        tmp = REPORT / "report.tmp"
        with tmp.open("x") as stream:
            json.dump(self.report, stream, ensure_ascii=False, indent=2)
        tmp.replace(REPORT / "report.json")
        print("Signed offline A/B:", self.phase, key, flush=True)

    def boot(self, name, iso=None):
        prev.check_disk(self, gib=64)
        assert name in ("live", "seed", "first", "rejected", "recovered", "retry", "upgraded", "returned", "persisted")
        assert (iso == self.baseline_image if name == "live" else iso is None)
        self.phase = name
        assert self.disk == self.work / "disposable.qcow2" and not self.serial.exists()
        super().boot(name, iso)
        assert self.call("query-kvm")["enabled"] and self.proc.args[self.proc.args.index("-nic")+1] == "none"
        data = json.loads((self.out / (name + "-media.json")).read_bytes())
        assert data["network"] == "none" and data["memory_mib"] == 4096 and data["firmware"] == "uefi"
        assert [d["name"] for d in data["drives"] if not d["readonly"]] == ["disposable.qcow2"]
        assert [d["name"] for d in data["drives"] if d["readonly"]] == ([iso.name] if iso else [])
        self.record("boot-" + name, dict(data, kvm=True))

    @contextmanager
    def mounted(self, write=False):
        import guestfs
        prev.check_disk(self, gib=64)
        assert self.proc.poll() == 0 and self.disk == self.work / "disposable.qcow2"
        g = guestfs.GuestFS(python_return_dict=True)
        try:
            g.set_backend("direct")
            g.set_network(False)
            g.add_drive_opts(str(self.disk), format="qcow2", readonly=not write)
            g.launch()
            device, = g.list_devices()
            assert g.blockdev_getsize64(device) == 64*1024**3 and g.part_get_parttype(device) == "gpt"
            volumes = {g.vfs_uuid(p): p for p in g.list_partitions() if g.vfs_type(p) == "ext4"}
            assert len(volumes) == 4
            if not hasattr(self, "layout"):
                for uuid, part in volumes.items():
                    g.mount_ro(part, "/")
                    if g.is_file(prev.SLOTS):
                        assert not hasattr(self, "layout")
                        self.layout = json.loads(g.read_file(prev.SLOTS))
                        assert self.layout["layout"] == "ming-ab-v1" and self.layout["slots"]["A"]["uuid"] == uuid
                    g.umount_all()
            roles = {**self.layout["slots"], "boot": self.layout["boot"], "home": self.layout["home"]}
            parts = {name: volumes[value["uuid"]] for name, value in roles.items()}
            assert set(parts) == {"A", "B", "boot", "home"} and len(set(parts.values())) == 4
            assert all(v["device"] == "/dev/disk/by-uuid/" + v["uuid"] for v in roles.values())
            g.mount_ro(parts["A"], "/")
            check_slot(g, self.old, "A")
            assert json.loads(g.read_file(prev.SLOTS)) == self.layout
            if hasattr(self, "identity"):
                assert account(g) == self.identity
            g.umount_all()
            guard = preservation_checks.boot_guard(g, parts)
            if hasattr(self, "original_boot"):
                assert guard == self.original_boot
            else:
                self.original_boot = guard
            yield g, parts
            g.umount_all()
            g.shutdown()
        finally:
            g.close()

    def await_label(self, label, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self.serial.read_bytes()
            assert b"PRESERVE_ERROR" not in raw and len(raw) < 8*1024**2
            if label in raw:
                return
            self.alive()
            time.sleep(.25)
        raise TimeoutError("missing QA event")

    def finish(self, seconds=180, reason="guest-shutdown"):
        prev.wait_exit(self, seconds, reason)
        raw = self.serial.read_bytes()
        assert len(raw) < 8*1024**2 and b"PRESERVE_ERROR" not in raw
        return raw

    def desktop(self, phase, slot):
        self.boot(phase)
        if phase == "seed":
            initial_owner.provision(self, self.test_secret)
        else:
            initial_owner.inspect_screen(self, False)
        self.await_label(b"PREVIOUS_WATCH_READY", 55)
        initial_owner.typed(self, self.test_secret)
        if phase == "seed":
            self.wait("welcome", r"欢迎使用MingOS|稍后设置|认识.*存储|选择桌面外观", 75)
            self.key("esc")
        self.await_label(f"PREVIOUS_DESKTOP_{slot}_{phase}".encode(), 175)
        time.sleep(2)
        image = self.capture("session-" + phase)
        assert self.size == (1280, 800)
        raw = self.finish(reason="guest-reset" if phase == "upgraded" else "guest-shutdown")
        continuity_checks.session_evidence(raw, "installed" if phase == "seed" else phase, slot)
        shutil.copyfile(image, REPORT / image.name)
        self.report["sessions"][phase] = dict(slot=slot, pam_login=True, oobe_opened=b"PREVIOUS_OOBE_OPEN" in raw,
                                            desktop_sha256=hashlib.sha256(image.read_bytes()).hexdigest())
        self.record("sessions", self.report["sessions"])

    def read_home(self, g, edited):
        home = OwnerHome(g)
        enrollment = continuity_checks.first_run_proof(home, self.old)
        if hasattr(self, "enrollment"):
            assert enrollment == self.enrollment
        else:
            self.enrollment = enrollment
        result = continuity_checks.verify_home(home, edited)
        assert result["uid"] == int(self.identity[0][2]) and result["gid"] == int(self.identity[0][3])
        assert result["mode"] == "0o700"
        return dict(result, enrollment_preserved=True)

    def inspect(self, phase, key=None):
        with self.mounted() as (g, parts):
            result = prev.read_state(g, parts, self.new, phase, home_reader=self.read_home)
            if phase == "upgraded":
                continuity_checks.compare_edits(self.before, result["home"])
                self.edited = result["home"]
            elif phase in ("returned", "persisted"):
                assert result["home"] == self.edited
            else:
                assert result["home"] == self.before
            g.mount_ro(parts["B"], "/")
            if phase not in ("rejected", "recovered"):
                check_slot(g, self.new, "B")
            else:
                assert g.read_file("/etc/ming-version") == b"deliberate-health-failure\n"
            assert json.loads(g.read_file(prev.SLOTS)) == self.layout
            if phase == "pending":
                assert not g.exists(MIGRATION)
            else:
                assert json.loads(g.read_file(MIGRATION))["build_id"] == self.new["build_id"]
                assert account(g) == self.identity
                result.update(credentials_preserved=True, migration_receipt=True)
            g.umount_all()
            g.mount_ro(parts["boot"], "/")
            hashes = {path: g.checksum("sha256", path) for path in self.expected}
            assert hashes == self.expected
            result.update(candidate_boot=hashes, original_boot_unchanged=True)
        self.record(key or phase, result)

    def installed(self, machine, secret, cycles):
        assert machine is self and self.fresh_owner and cycles == 1
        self.test_secret = secret
        self.click(1103, 633)
        time.sleep(1.5)
        self.call("system_powerdown")
        for _ in range(12):
            try:
                self.finish(12)
                break
            except subprocess.TimeoutExpired:
                self.key("ret")
        else:
            raise TimeoutError("live shutdown")
        self.flags.extend(["-smbios", "type=1,manufacturer=QEMU,product=MingQAPrevious"])
        with self.mounted(write=True) as (g, parts):
            g.mount_ro(parts["B"], "/")
            assert set(g.ls("/")) <= {"lost+found"}
            g.umount_all()
            g.mount(parts["A"], "/")
            assert g.is_file("/etc/ming-update/owner-pending.json")
            observe(self, g, "A")
        self.record("installed", dict(original_engine=ENGINE, shared_writers=WRITERS, boot=self.original_boot))
        self.desktop("seed", "A")
        with self.mounted() as (g, parts):
            g.mount_ro(parts["A"], "/")
            assert g.is_file("/etc/ming-update/owner-claimed.json") and not g.exists("/etc/ming-update/owner-pending.json")
            self.identity = account(g)
            g.umount_all()
            g.mount_ro(parts["home"], "/")
            assert not g.exists(prev.TRANSACTION)
            self.before = self.read_home(g, False)
        self.record("before", self.before)

    def stage(self, attempt, iso):
        assert attempt in ("first", "retry")
        with self.mounted(write=True) as (g, parts):
            g.mount(parts["A"], "/")
            assert not g.exists(guest.ROOT + "/armed") and not g.is_symlink(guest.ROOT + "/armed")
            g.write(guest.ROOT + "/armed", attempt.encode())
            if attempt == "first":
                # Do not write anything to HOME before the real owner has claimed it.
                g.mount(parts["home"], "/home")
                assert not g.exists(guest.MEDIA) and not g.is_symlink(guest.MEDIA)
                assert not g.is_symlink("/home/.ming-ota")
                g.mkdir_p(guest.MEDIA)
                for directory in ("/home/.ming-ota", guest.MEDIA):
                    assert g.realpath(directory) == directory and g.lstatns(directory)["st_uid"] == 0
                    g.chmod(0o700, directory)
                path = guest.MEDIA + "/candidate.iso"
                g.upload(str(iso), path)
                g.chmod(0o600, path)
                assert g.checksum("sha256", path) == self.new["iso_sha256"]
        self.boot(attempt)
        raw = self.finish(905)
        self.record(attempt, stage_result(raw, self.report.get("first")))
        self.inspect("pending", attempt + "-pending")
        with self.mounted(write=True) as (g, parts):
            g.mount(parts["B"], "/")
            check_slot(g, self.new, "B")
            if attempt == "first":
                assert g.realpath("/etc/ming-version") == "/etc/ming-version"
                g.write("/etc/ming-version", b"deliberate-health-failure\n")
            else:
                observe(self, g, "B")

    def rehearse(self, iso):
        # Only the host test's post-install continuation changes. No product
        # updater, migration, PAM, health or GRUB logic is stubbed.
        os.environ["CANDIDATE_SHA"] = self.old["source_commit"]
        with patch.object(run, "cold_boot", self.installed):
            run.exercise(self, self.baseline_image, 1)
        os.environ["CANDIDATE_SHA"] = self.new["source_commit"]
        self.stage("first", iso)
        self.boot("rejected")
        self.finish(230, "guest-reset")
        self.inspect("rejected")
        self.desktop("recovered", "A")
        self.inspect("recovered")
        self.stage("retry", iso)
        for phase, slot in (("upgraded", "B"), ("returned", "A"), ("persisted", "B")):
            self.desktop(phase, slot)
            self.inspect(phase)
        self.record("continuity", dict(sequence="A-B(rejected)-A-B-A-B", same_disk=True,
                    automatic_health_rollback=True, deliberate_fault="first B version file only",
                    manual_return="grub-reboot A once", reentry="saved B",
                    same_owner_password=True, original_public_key_unchanged=True,
                    shared_data_and_application_state=True, oobe_repeated=False))
        self.record("offline_status_passed", all(self.report[key]["offline_status_passed"] for key in ("first", "retry")))
        self.record("passed", True)


def main():
    if not (__debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform == "linux"
            and os.geteuid() == 0 and owner_probe.private_network() and Path("/dev/kvm").is_char_device()
            and os.environ.get("GITHUB_ACTIONS") == os.environ.get("CI") == "true"
            and os.environ.get("GITHUB_REF") == BRANCH and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("LIBGUESTFS_BACKEND") == "direct" and TEMP.resolve(strict=True) == TEMP):
        raise SystemExit("Requires an isolated hosted CI runner")
    REPORT.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ming-previous-") as root:
        os.environ["HOME"] = root
        vm = Machine(Path(root), Path(root), "uefi", disk_gib=64)
        vm.report = dict(passed=False, sessions={}, scope="Offline CLI signature, A/B and data continuity",
                         production_signed=False, online_ota=False, physical_device=False, secure_boot_test=False,
                         offline_status_separate=True, power_cut_test=False)
        vm.start = time.monotonic()
        try:
            vm.record("started", True)
            writer_preflight(HERE.parents[2])
            vm.record("compatible_writers", WRITERS)
            vm.baseline_image, vm.old = media(TEMP / "old2701", "27.0.1", BASE[1], BASE[0])
            vm.record("baseline", vm.old)
            target, vm.new = media(TEMP / "media", "27.0.2", os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"])
            vm.record("candidate", vm.new)
            vm.expected = preservation2701.candidate_boot(target)
            vm.record("candidate_boot", vm.expected)
            vm.rehearse(target)
        except Exception as exc:
            frames = traceback.extract_tb(exc.__traceback__)
            raw = vm.serial.read_bytes() if vm.serial.is_file() and vm.serial.stat().st_size < 8*1024**2 else b""
            # No raw messages, OCR, authentication material, disks, keys or serial logs.
            events = re.findall(rb"\b(?:PREVIOUS|PRESERVE)_[A-Z0-9_]{1,60}(?:[a-z]+)?\b", raw)
            vm.record("failure", dict(error=type(exc).__name__, phase=vm.phase,
                      frames=[f"{Path(f.filename).name}:{f.lineno}" for f in frames],
                      events=[s.decode("ascii") for s in events[:32]]))
            raise SystemExit("Offline rehearsal failed; inspect the redacted report") from None
        finally:
            vm.stop()


if __name__ == "__main__":
    if sys.argv[1:] == ["--preflight"] and __debug__:
        writer_preflight(HERE.parents[2])
    else:
        main()
