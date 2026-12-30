"""Two genuine old installs → power cut → health rollback → release → one-shot A → release."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from PIL import Image
import beta_cut
import continuity_checks
import legacy
import owner_probe
import preservation_checks as checks
import preservation_bootsplash as splash
import preservation_guest as guest
import preservation_pin as pin
import previous_transition as prev
import run
import storage_media
from update_gui import color, ocr

MIGRATION = "/etc/ming-update/account-migration.json"
EVENTS = rb"\b(?:PREVIOUS_[A-Za-z0-9_]+|PRESERVE_[A-Za-z0-9_]+|CUT_[A-Z_]+|MING_QA:[a-z-]+)\b"


def guard():
    return (__debug__ and sys.platform == "linux" and os.geteuid() == 0 and owner_probe.private_network()
            and os.getenv("GITHUB_ACTIONS") == os.getenv("CI") == "true"
            and os.getenv("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.getenv("GITHUB_REF") == "refs/heads/dot/qa23-boot-archive"
            and os.getenv("MING_BOOT_SPLASH_WITNESS") == "1"
            and Path("/dev/kvm").is_char_device() and os.getenv("LIBGUESTFS_BACKEND") == "direct")


def labels(raw):
    return [s.decode("ascii") for s in re.findall(EVENTS, raw)[:36]]


def guard_diagnostic(before_layout, after_layout, before_boot, after_boot):
    """Expose only synthetic fixture layout role digests and three boot-file SHA256s."""
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def pair(before, after):
        return dict(before=digest(before), after=digest(after), same=before == after)

    roles = {role: pair(before_layout.get("slots", {}).get(role), after_layout.get("slots", {}).get(role))
             for role in ("A", "B")}
    roles.update({role: pair(before_layout.get(role), after_layout.get(role)) for role in ("boot", "home")})
    paths = ("/grub/grub.cfg", "/ming-slots/A/vmlinuz", "/ming-slots/A/initrd.img")
    assert set(before_boot) == set(after_boot) == set(paths)
    files = {path: dict(before=before_boot[path], after=after_boot[path], same=before_boot[path] == after_boot[path])
             for path in paths}
    assert all(re.fullmatch(r"[0-9a-f]{64}", item[key]) for item in files.values() for key in ("before", "after"))
    return dict(layout=pair(before_layout, after_layout), roles=roles, protected_boot_files=files)


class Machine(run.VM):
    phase = "prepare"
    preservation_media = None
    splash_expected = False

    @property
    def serial(self):
        return self.work / (self.phase + ".serial")

    def boot(self, name, iso=None):
        assert guard()
        prev.check_disk(self, gib=64)
        assert name in ("live", "preview", "legacy-installed", "provision", "seed", "incompatible",
                        "cut", "after-cut", "first", "unsafe-login", "rejected", "recovered", "retry",
                        "upgraded", "returned", "persisted")
        assert (name in ("live", "preview")) == (iso is not None)
        assert (self.preservation_media is None) == (name in ("live", "preview", "legacy-installed"))
        overlays = {"incompatible": "preflight-settings.qcow2", "unsafe-login": "incompatible.qcow2"}
        assert self.disk.name == overlays.get(name, "disposable.qcow2")
        self.phase = name
        assert not self.serial.exists()
        super().boot(name, iso)
        info = json.loads((self.out / (name + "-media.json")).read_bytes())
        assert info["firmware"] == "uefi" and info["network"] == "none" and info["memory_mib"] == 4096
        assert self.proc.args[self.proc.args.index("-nic")+1] == "none"
        assert self.call("query-kvm")["enabled"] is True
        assert [d["name"] for d in info["drives"] if not d["readonly"]] == [self.disk.name]
        if self.preservation_media:
            assert [d["name"] for d in info["drives"] if d["readonly"]] == ["windows.raw"]
        self.record("boot-" + name, dict(info, kvm=True))

    def await_label(self, marker, limit=135):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            raw = self.serial.read_bytes()
            if b"PRESERVE_ERROR_" in raw or b"PRESERVE_USER_FAILURE_" in raw or b"CUT_REFUSED" in raw:
                raise RuntimeError("guest reported a failed assertion")
            if marker in raw:
                return
            self.alive()
            time.sleep(.25)
        raise TimeoutError("missing guest event " + marker.decode())

    def finish(self, timeout=180, reason="guest-shutdown"):
        prev.wait_exit(self, timeout, reason)
        self.verify_media()
        raw = self.serial.read_bytes()
        assert not any(k in raw for k in (b"PRESERVE_ERROR_", b"PRESERVE_USER_FAILURE_", b"CUT_REFUSED"))
        self.record("exit-" + self.phase, dict(events=labels(raw), qmp=reason,
                    windows_sha256=self.original_windows["windows"]))
        return raw

    def verify_media(self):
        assert self.proc.poll() == 0 and storage_media.digests(self.preservation_media) == self.original_windows

    @contextmanager
    def mounted(self, *, write=False):
        assert guard()
        with prev.appliance(self, self.old, readonly=not write, preservation=True) as (g, layout, parts):
            if not hasattr(self, "initial_layout"):
                self.initial_layout = layout
                self.boot_files = checks.boot_guard(g, parts)
                if self.splash_expected:
                    self.splash_original_menu = splash.read_shared(g, parts)
                    assert splash.digest(self.splash_original_menu) == self.boot_files[splash.BOOT_MENU]
            else:
                actual = checks.boot_guard(g, parts)
                if layout != self.initial_layout or any(actual.get(k) != self.boot_files[k] for k in self.boot_files if k != splash.BOOT_MENU):
                    diagnostic = guard_diagnostic(self.initial_layout, layout, self.boot_files, actual)
                    self.record("boot_guard_diagnostic", diagnostic)
                    print("BOOT_GUARD_DIAGNOSTIC", json.dumps(diagnostic, sort_keys=True), flush=True)
                assert layout == self.initial_layout
                if self.splash_expected:
                    # Keep the original strict kernel/initramfs check.
                    # Only the known successful phase may differ at one path.
                    assert actual.keys() == self.boot_files.keys()
                    assert all(actual[k] == self.boot_files[k] for k in actual if k != splash.BOOT_MENU)
                    promoted = self.phase in splash.PHASES
                    try:
                        delta = splash.read_shared(g, parts, self.splash_original_menu,
                                                   promoted=promoted, layout=layout)
                    except AssertionError:
                        diagnostic = guard_diagnostic(self.initial_layout, layout, self.boot_files, actual)
                        self.record("boot_guard_diagnostic", diagnostic)
                        print("BOOT_GUARD_DIAGNOSTIC", json.dumps(diagnostic, sort_keys=True), flush=True)
                        raise
                    if promoted:
                        assert actual[splash.BOOT_MENU] == delta["new_sha256"]
                        assert delta["old_sha256"] == self.boot_files[splash.BOOT_MENU]
                        if hasattr(self, "splash_shared_proof"):
                            assert self.splash_shared_proof == delta
                        else:
                            self.splash_shared_proof = delta
                    else:
                        assert actual == self.boot_files
                else:
                    assert actual == self.boot_files
            yield g, parts

    def read_home(self, g, edited):
        return checks.read_profile(g, edited, xfce=self.baseline == "preview1")

    def inspect(self, phase, *, key=None):
        with self.mounted() as (g, parts):
            result = prev.read_state(g, parts, self.new, phase, home_reader=self.read_home)
            if phase in ("pending", "rejected", "recovered"):
                assert result["home"] == self.before
            else:
                checks.compare_edits(self.before, result["home"])
                if phase == "upgraded":
                    self.edited = result["home"]
                else:
                    assert result["home"] == self.edited
            for slot in ("A", "B"):
                g.mount_ro(parts[slot], "/")
                if slot == "A":
                    assert checks.account_guard(g) == self.accounts
                elif phase != "pending":
                    assert json.loads(g.read_file(MIGRATION))["build_id"] == self.new["build_id"]
                    assert checks.account_guard(g) == self.accounts
                    result.update(migration_receipt=True, credential_records_identical=True)
                else:
                    assert not g.exists(MIGRATION)
                if not (slot == "B" and phase in ("rejected", "recovered")):
                    pin.verify_installed(g, self.old if slot == "A" else self.new, slot)
                if self.splash_expected and slot == "B":
                    if phase == "pending":
                        helper = "/usr/libexec/ming-boot-splash-migrate"
                        assert g.is_file(helper) and not g.is_symlink(helper)
                        reviewed = Path(__file__).resolve().parents[1]/"iso27/bootsplash/migrate-menu.py"
                        assert g.read_file(helper) == reviewed.read_bytes()
                        self.splash_pending_template = splash.read_template(g)
                    else:
                        template = splash.read_template(g, self.splash_pending_template,
                                                        promoted=phase in splash.PHASES,
                                                        layout=self.initial_layout)
                        if phase in splash.PHASES:
                            if hasattr(self, "splash_template_proof"):
                                assert self.splash_template_proof == template
                            else:
                                self.splash_template_proof = template
                assert json.loads(g.read_file(prev.SLOTS)) == self.initial_layout
                assert g.is_file("/usr/bin/ming-preservation-local") == (slot == "A")
                g.umount_all()
            # Exact23 inventory/readback pinned once; the same active ISO is
            # independently byte-compared before any A/B exercise. B must
            # carry its actual versioned payload, not merely report a version.
            g.mount_ro(parts["boot"], "/")
            try:
                new_boot = {path: g.checksum("sha256", path) for path in
                            ("/ming-slots/B/vmlinuz", "/ming-slots/B/initrd.img")}
            finally:
                g.umount_all()
            assert new_boot == {
                "/ming-slots/B/vmlinuz":"13ded5fca1b02fa7d147024193ada49840330bbd75383be2559ad0d68a49a04b",
                "/ming-slots/B/initrd.img":"f26df0ce83e6fdfcd661d39776c1f1fc1fa8256cc987bec2d1745ea885651c0d"}
            result["slot_B_boot_bytes_match_exact23"] = new_boot
            promoted = self.splash_expected and phase in splash.PHASES
            result.update(slot_local_deb={"A": True, "B": False}, shared_volume_unchanged=True,
                          original_boot_files_unchanged=not promoted,
                          original_A_kernel_and_initrd_unchanged=True)
            if promoted:
                result["boot_menu_verified_delta"] = self.splash_shared_proof
                result["slot_B_template_verified_delta"] = self.splash_template_proof
            self.record(key or phase, result)


def audit_settings(vm, g, slot):
    path = "/usr/local/bin/ming-settings"
    assert slot in ("A", "B") and g.is_file(path) and g.realpath(path) == path
    info = g.lstatns(path)
    assert info["st_uid"] == 0 and info["st_mode"] & 0o777 == 0o755
    digest = g.checksum("sha256", path)
    if slot == "A":
        # Exact executable from the shipped C04 source, checked after Calamares.
        assert digest == "8c0d88576c1d11998f38787556db1b4df56a751646207e509b3987b9afce21f9"
    vm.record("settings-entry-" + slot, dict(sha256=digest, root_owned=True, mode="0o755"))


def install(vm, image, target, scratch):
    if vm.baseline == "preview1":
        import transition
        legacy.old_install(vm, image)
        assert "guest-shutdown" in transition.shutdown_old(vm)
        vm.test_secret = "".join(secrets.choice("abcdefghjkmnpqrstuvwx23456789") for _ in range(20))
    else:
        def installed(machine, secret, cycles):
            assert machine is vm and cycles == 1
            vm.click(1103, 633)
            time.sleep(1.5)
            vm.call("system_powerdown")
            for _ in range(12):
                try:
                    prev.wait_exit(vm, 12, "guest-shutdown")
                    break
                except subprocess.TimeoutExpired:
                    vm.key("ret")
            else:
                raise TimeoutError("live shutdown")
            vm.test_secret = secret

        os.environ["CANDIDATE_SHA"] = vm.old["source_commit"]
        with patch.object(run, "cold_boot", installed):
            run.exercise(vm, image, 1)
    # Attach only after the single-disk installer has completed. The other
    # storage suite separately covers discovery before installation.
    vm.preservation_media = scratch
    vm.original_windows = storage_media.create(scratch)
    vm.flags.extend(["-smbios", "type=1,manufacturer=QEMU,product=MingQAPrevious"])
    with vm.mounted(write=True) as (g, parts):
        if vm.baseline == "c04":
            g.mount_ro(parts["A"], "/")
            audit_settings(vm, g, "A")
            g.umount_all()
        g.mount_ro(parts["B"], "/")
        assert set(g.ls("/")) <= {"lost+found"}
        g.umount_all()
        g.mount(parts["A"], "/")
        g.mount(parts["home"], "/home")
        guest.install(g, vm, "A")
        assert not g.exists(guest.MEDIA) and not g.exists("/home" + prev.TRANSACTION)
        g.mkdir_p(guest.MEDIA)
        g.chmod(0o700, "/home/.ming-ota")
        g.chmod(0o700, guest.MEDIA)
        dest = guest.MEDIA + "/next.iso"
        g.upload(str(target), dest)
        g.chmod(0o600, dest)
        assert g.checksum("sha256", dest) == vm.new["iso_sha256"]
    if vm.baseline == "preview1":
        vm.boot("provision")
        assert b"MING_QA:provisioned" in vm.finish(240)
    desktop(vm, "seed", "A")
    with vm.mounted() as (g, parts):
        g.mount_ro(parts["A"], "/")
        vm.accounts = checks.account_guard(g)
        assert len(vm.accounts) == (2 if vm.baseline == "preview1" else 1)
        g.umount_all()
        g.mount_ro(parts["home"], "/")
        assert not g.exists(prev.TRANSACTION)
        if vm.baseline == "c04":
            vm.enrollment = continuity_checks.first_run_proof(g, vm.old)
        vm.before = vm.read_home(g, False)
        vm.record("installed", dict(home=vm.before, protected_users=len(vm.accounts), boot=vm.boot_files,
                  shared_volume_sha256=hashlib.sha256(vm.initial_layout["home"]["uuid"].encode()).hexdigest(),
                  windows_sha256=vm.original_windows["windows"], single_disk_installer=True))


def xfce_login(vm):
    # The original GTK greeter in 26.4.5 has two empty fields. Never type a
    # secret into an unrecognized surface or save a screenshot during input.
    end = time.monotonic() + 110
    frames = 0
    while time.monotonic() < end:
        im = owner_probe.frame(vm)
        if (im.size == (1280, 800) and color(im, (494, 350, 567, 427), (83, 147, 226), 15)[1] > 1380
                and color(im, (586, 352, 794, 419), (255, 255, 255), 4)[1] > 6600):
            frames += 1
            if frames == 2:
                break
        else:
            frames = 0
        time.sleep(1)
    else:
        raise TimeoutError("legacy greeter")
    vm.click(658, 370)
    vm.key("ctrl+a")
    for key in "mingtester":
        vm.key(key)
    vm.key("ret")
    time.sleep(1)
    vm.click(663, 402)
    time.sleep(.7)
    im = owner_probe.frame(vm)
    assert color(im, (591, 390, 787, 414), (255, 255, 255), 4)[1] > 2800
    owner_probe.submit(vm, vm.test_secret)


def login_surface(im):
    """Recognize the 1280×800 Ming card or its *empty* manual account page.
    Chinese OCR of a whole translucent desktop is not a readiness probe.
    Never infer the selected account from these pixels alone.
    """
    if im.size != (1280, 800) or color(im, (30, 24, 86, 76), (8, 115, 88), 35)[1] < 280:
        return "unknown"
    if (color(im, (580, 228, 700, 343), (15, 95, 85), 12)[1] > 850
            and color(im, (747, 455, 804, 504), (8, 115, 88), 7)[1] > 900
            and color(im, (474, 468, 477, 496), (114, 180, 159), 12)[1] >= 22
            and color(im, (525, 468, 628, 495), (132, 148, 146), 20)[1] > 120
            and color(im, (640, 468, 720, 495), (255, 255, 255), 3)[1] > 2080):
        return "challenge"
    # LightDM with a two-user list and greeter-show-manual-login=true.
    # Bound the title, the focused field and its adjacent continue action.
    if (color(im, (510, 245, 770, 306), (28, 53, 51), 9)[1] > 480
            and color(im, (467, 395, 813, 453), (128, 165, 211), 17)[1] > 480
            and color(im, (475, 407, 805, 441), (255, 255, 255), 4)[1] > 7950
            and color(im, (592, 452, 688, 491), (8, 115, 88), 18)[1] > 28):
        return "chooser"
    return "unknown"


def tester_challenge(im):
    # No account substring matching. Only the synthetic account in the
    # bounded title crop is allowed, even if multiple names are present.
    if login_surface(im) != "challenge":
        return False
    return any(ocr(im, (500, 353, 780, 401), "eng", psm, scale).lower() == "mingtester"
               for psm, scale in ((7, 3), (11, 3), (7, 2)))


def upgraded_login(vm):
    """Select a synthetic identity only on the isolated two-user migration."""
    assert vm.baseline == "preview1" and vm.phase in ("upgraded", "persisted")
    assert vm.disk == vm.work / "disposable.qcow2" and vm.memory == 4096
    deadline = time.monotonic() + 72
    step = "greeter"
    last, consecutive = "", 0
    while time.monotonic() < deadline:
        time.sleep(.6)
        im = owner_probe.frame(vm)
        surface = login_surface(im)
        consecutive = consecutive + 1 if surface == last else 1
        last = surface
        if consecutive < 2 or surface == "unknown":
            continue
        vm.size = im.size
        if surface == "challenge" and step in ("greeter", "selected"):
            # The first visible user can be the legacy account or the
            # already selected test identity. Check the account text and the
            # empty password challenge separately. Never log OCR contents.
            if tester_challenge(im):
                # Revalidate on a new frame immediately before input. Give
                # LightDM time to complete any pending account switch.
                vm.click(609, 482)
                time.sleep(.4)
                current = owner_probe.frame(vm)
                if not tester_challenge(current):
                    raise RuntimeError("selected login challenge changed")
                owner_probe.submit(vm, vm.test_secret)
                vm.record("challenge-" + vm.phase, dict(identity_verified=True, empty=True,
                          switched=step == "selected", keyboard_submission_count=1))
                return
            if step == "greeter":
                vm.key("f2")
                step, consecutive = "chooser", 0
        elif surface == "chooser" and step in ("greeter", "chooser"):
            vm.key("ctrl+a")
            for key in "mingtester":
                vm.key(key)
            vm.key("ret")
            step, consecutive = "selected", 0
    # No screenshot is exported before or during authentication.
    vm.record("greeter-timeout-" + vm.phase, dict(stage=step, surface=last, credential_sent=False,
              resolution=list(im.size), avatar=color(im, (580, 228, 700, 343), (15, 95, 85), 12)[1],
              button=color(im, (747, 455, 804, 504), (8, 115, 88), 7)[1],
              brand=color(im, (30, 24, 86, 76), (8, 115, 88), 35)[1]))
    raise TimeoutError("unverified two-user greeter")


def desktop(vm, phase, slot):
    vm.boot(phase)
    if vm.splash_expected and phase == "persisted" and slot == "B":
        # Do not export an auth form or alter boot choice. A missed fast
        # animation window is evidence-incomplete, not a synthetic pass.
        vm.record("boot-animation-ota-B", splash.observe_qmp(vm))
    xfce = vm.baseline == "preview1" and slot == "A"
    vm.await_label(b"PRESERVE_XFCE_READY" if xfce else b"PREVIOUS_WATCH_READY")
    if xfce:
        xfce_login(vm)
    else:
        if vm.baseline == "preview1":
            upgraded_login(vm)
        else:
            owner_probe.login(vm, vm.test_secret)
        if phase == "seed":
            vm.wait("welcome", r"欢迎使用MingOS|稍后设置|认识.*存储|选择桌面外观", 75)
            vm.key("esc")
    action = "recovered" if phase == "after-cut" else phase
    vm.await_label(f"PREVIOUS_DESKTOP_{slot}_{action}".encode(), 200)
    time.sleep(3)
    picture = vm.capture("session-" + phase)
    with Image.open(picture) as im:
        assert im.size == (1280, 800)
        if phase in ("upgraded", "persisted") or (phase == "returned" and not xfce):
            assert color(im, (530, 330, 850, 555), (33, 88, 91), 6)[1] > 30000
    shutil.copyfile(picture, vm.evidence / picture.name)
    raw = vm.finish(reason="guest-reset" if phase == "upgraded" else "guest-shutdown")
    assert raw.count(b"PRESERVE_WINDOWS_VERIFIED") == 1
    if vm.splash_expected:
        assert raw.count(b"PRESERVE_BOOTSPLASH_CONFIRMED") == int(phase == "upgraded")
    if xfce:
        assert b"PREVIOUS_OOBE_OPEN" not in raw and raw.count(b"PRESERVE_XFCE_READY") == 1
    else:
        continuity_checks.session_evidence(raw, "installed" if phase == "seed" else action, slot)
    vm.record("login-" + phase, dict(slot=slot, authenticated=True, desktop="XFCE" if xfce else "Ming",
              oobe_opened=b"PREVIOUS_OOBE_OPEN" in raw, oobe_detection="dialog-and-marker" if xfce else "inotify",
              personal_application_ran=True, journal="SQLite read only" if xfce and phase == "returned" else
              ("not present" if xfce else "installed Notes"), desktop_sha256=hashlib.sha256(picture.read_bytes()).hexdigest()))


def arm(vm, attempt):
    with vm.mounted(write=True) as (g, parts):
        g.mount(parts["A"], "/")
        assert not g.exists(guest.ROOT + "/armed")
        g.write(guest.ROOT + "/armed", attempt.encode())


@contextmanager
def isolated_fault(vm, filename):
    """Only the negative login/schema checks are overlays. Never resume a mutated A."""
    assert filename in ("preflight-settings.qcow2", "incompatible.qcow2")
    assert vm.disk == vm.work / "disposable.qcow2"
    prev.check_disk(vm, gib=64)
    base, vm.disk = vm.disk, vm.work / filename
    backup = vm.work / (filename + ".nvram")
    assert not vm.disk.exists() and not backup.exists()
    shutil.copyfile(vm.work / "nvram.fd", backup)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", base, vm.disk],
                   check=True, timeout=20)
    yield
    prev.check_disk(vm, gib=64)
    vm.disk = base
    shutil.copyfile(backup, vm.work / "nvram.fd")


def incompatible(vm):
    """Before the first write, C04 must refuse an unsupported personal settings format."""
    assert vm.disk.name == "preflight-settings.qcow2" and vm.baseline == "c04"
    arm(vm, "incompatible")
    with vm.mounted(write=True) as (g, parts):
        g.mount(parts["home"], "/")
        assert vm.read_home(g, False) == vm.before
        path = "/mingtester/.config/ming/settings.json"
        data = continuity_checks.incompatible_fixture("settings", g.read_file(path))
        g.write(path, data)
        g.umount_all()
        g.mount(parts["B"], "/")
        g.write(prev.SENTINEL, b"standby-settings")
        g.umount_all()
        g.sync()
        before = prev.refusal_state(g, parts, "settings")
    vm.boot("incompatible")
    assert b"PRESERVE_SCHEMA_REFUSED" in vm.finish(360)
    with vm.mounted() as (g, parts):
        assert prev.refusal_state(g, parts, "settings") == before
    vm.record("incompatible-refused", dict(unchanged_standby_sha256=before["standby_sha256"],
              boot_and_profile_unchanged=True, transaction_absent=True, isolated_overlay=True))


def unsafe_login(vm):
    """26.4.5 cannot preflight accounts. B must fail before installing unsafe login records."""
    assert vm.baseline == "preview1" and vm.disk.name == "incompatible.qcow2"
    with vm.mounted(write=True) as (g, parts):
        g.mount_ro(parts["B"], "/")
        pin.verify_installed(g, vm.new, "B")
        accounts = prev.account_digests(g)
        assert not g.exists(MIGRATION)
        g.umount_all()
        g.mount(parts["A"], "/")
        path = "/etc/lightdm/lightdm.conf.d/99-legacy-fixture.conf"
        assert not g.exists(path) and not g.is_symlink(path)
        g.write(path, b"[Seat:*]\nautologin-user=mingtester\n")
    vm.boot("unsafe-login")
    vm.finish(225, "guest-reset")
    with vm.mounted() as (g, parts):
        g.mount_ro(parts["B"], "/")
        assert not g.exists(MIGRATION) and prev.account_digests(g) == accounts
        g.umount_all()
        g.mount_ro(parts["home"], "/")
        tx = json.loads(g.read_file(prev.TRANSACTION))
        assert tx["status"] == "rollback_required" and tx["boot_target"] == "A"
        assert tx["checksum"] == vm.new["iso_sha256"] and tx["build_id"] == vm.new["build_id"]
        assert "自动登录" in tx["failure_reason"] and vm.read_home(g, False) == vm.before
        g.umount_all()
        g.mount_ro(parts["boot"], "/")
        env = g.read_file("/grub/grubenv").decode().splitlines()
        for field in ("saved_entry", "next_entry"):
            assert [s for s in env if s.startswith(field + "=")] == [field + "=" + prev.ENTRY + "A"]
    vm.record("unsafe-login-refused", dict(unchanged_user_data=True, no_account_write=True,
              rollback_required=True, boot_target="A", unsafe_guest_never_logged_in=True, isolated_overlay=True))


def cut_proof(raw):
    assert not any(token in raw for token in (b"CUT_MISSED", b"CUT_REFUSED", b"PRESERVE_STAGED"))
    markers = (b"PRESERVE_DAMAGED_REFUSED", b"CUT_ARMED", b"PRESERVE_STAGING", b"CUT_EXTRACTOR", b"CUT_WRITING:")
    assert all(raw.count(token) == 1 for token in markers)
    positions = [raw.index(token) for token in markers]
    assert positions == sorted(positions)
    row, = beta_cut.MARKER.findall(raw)
    progress = tuple(map(int, row))
    assert beta_cut.cut_watch.io_ready(*progress)
    return dict(zip(("write_bytes", "B_sectors", "B_allocated", "B_inodes"), progress))


def interrupted(vm):
    arm(vm, "cut")
    vm.boot("cut")
    assert type(vm) is Machine and vm.disk == vm.work / "disposable.qcow2"
    assert vm.monitor == vm.work / "qmp" and vm.sock.getpeername() == str(vm.monitor)
    end = time.monotonic() + 420
    while time.monotonic() < end:
        vm.alive()
        raw = vm.serial.read_bytes()
        assert not any(token in raw for token in (b"CUT_REFUSED", b"PRESERVE_ERROR_", b"CUT_MISSED"))
        if beta_cut.MARKER.search(raw):
            break
        time.sleep(.025 if b"CUT_ARMED" in raw else .3)
    else:
        raise TimeoutError("partial extraction not observed")
    metrics = cut_proof(raw)
    vm.call("stop")
    assert vm.call("query-status")["status"] == "paused" and metrics == cut_proof(vm.serial.read_bytes())
    vm.call("quit")
    assert vm.proc.wait(timeout=30) == 0
    metrics.update(beta_cut.finish_cut_monitor(vm))
    vm.verify_media()
    with vm.mounted() as (g, parts):
        before = beta_cut.boot_record(g, parts)
        assert before == vm.initial_boot
        g.mount_ro(parts["home"], "/")
        assert not g.exists(prev.TRANSACTION) and vm.read_home(g, False) == vm.before
        relative_media = Path(guest.MEDIA).relative_to("/home")
        assert g.checksum("sha256", str(Path("/") / relative_media / "next.iso")) == vm.new["iso_sha256"]
        g.umount_all()
        assert g.checksum_device("sha256", parts["B"]) != vm.pristine
        g.mount_ro(parts["B"], "/")
        assert not g.exists("/etc/ming-ota-slot") and not g.exists(MIGRATION)
    vm.record("cut", dict(metrics, damaged_iso_refused=True, incomplete_B=True,
              transaction_absent=True, guest_power_lost=True, host_storage_failure=False))
    desktop(vm, "after-cut", "A")
    with vm.mounted() as (g, parts):
        g.mount_ro(parts["home"], "/")
        assert not g.exists(prev.TRANSACTION) and vm.read_home(g, False) == vm.before
    vm.record("interrupted-recovered", dict(slot="A", offline_repair=False, profile_unchanged=True))


def stage(vm, attempt):
    arm(vm, attempt)
    vm.boot(attempt)
    raw = vm.finish(890)
    assert raw.count(b"PRESERVE_STAGING") == raw.count(b"PRESERVE_STAGED") == 1
    vm.inspect("pending", key=attempt + "-pending")
    if vm.baseline == "preview1" and attempt == "first":
        with isolated_fault(vm, "incompatible.qcow2"):
            unsafe_login(vm)
        vm.inspect("pending", key="safe-pending-restored")
    with vm.mounted(write=True) as (g, parts):
        g.mount(parts["B"], "/")
        pin.verify_installed(g, vm.new, "B")
        assert not g.exists(MIGRATION)
        if attempt == "first":
            assert g.realpath("/etc/ming-version") == "/etc/ming-version"
            g.write("/etc/ming-version", b"deliberate-health-failure\n")
        else:
            audit_settings(vm, g, "B")
            guest.install(g, vm, "B")


def rehearse(vm):
    if vm.baseline == "c04":
        with isolated_fault(vm, "preflight-settings.qcow2"):
            incompatible(vm)
    with vm.mounted() as (g, parts):
        vm.initial_boot = beta_cut.boot_record(g, parts)
        vm.pristine = g.checksum_device("sha256", parts["B"])
    interrupted(vm)
    stage(vm, "first")
    vm.boot("rejected")
    vm.finish(230, "guest-reset")
    vm.inspect("rejected")
    desktop(vm, "recovered", "A")
    vm.inspect("recovered")
    stage(vm, "retry")
    for phase, slot in (("upgraded", "B"), ("returned", "A"), ("persisted", "B")):
        desktop(vm, phase, slot)
        vm.inspect(phase)
    vm.record("continuity", dict(sequence="A-cut-A-B(rejected)-A-B-A-B", same_disk=True,
              automatic_health_rollback=True, requested_return="grub-reboot A", reentry="saved B",
              user_app_and_settings_preserved=True, system_deb_in_new_slot=False,
              automatic_copy_of_system_packages=False,
              original_boot_files_unchanged=not vm.splash_expected,
              original_A_kernel_and_initrd_unchanged=True,
              only_verified_boot_menu_delta=vm.splash_expected,
              native_ostree_admin_test=False, real_hardware=False, production_ota_test=False))


def main(folder):
    if not guard() or folder.resolve() != folder or folder != Path("/home/runner/work/_temp"):
        raise SystemExit("Requires a networkless private release-branch CI runner")
    baseline = os.environ["BASELINE"]
    assert baseline in pin.SOURCES
    out = folder / "preservation"
    assert out.resolve() == out and out.is_dir()
    report = dict(passed=False, baseline=baseline, workflow=os.environ["GITHUB_RUN_ID"],
                  test_commit=os.environ["GITHUB_SHA"], production_signed_candidate=False,
                  scope="64 GiB private UEFI/KVM, no NIC, signed old media, direct trusted staging")
    start = time.monotonic()

    def record(name, item):
        report[name] = item
        report.setdefault("resources", {})[name] = dict(elapsed=round(time.monotonic()-start, 2),
                free_mib=shutil.disk_usage("/tmp").free // 1024**2)
        tmp = out / "report.tmp"
        with tmp.open("x") as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False)
        tmp.replace(out / "report.json")
        print("Checkpoint", name, flush=True)

    record("started", True)
    target, new = pin.media(folder / "candidate", pin.request())
    if baseline == "c04":
        old_image, old = pin.media(folder / "c04", pin.C04)
    else:
        old_image = folder / pin.LEGACY_FILE
        assert old_image.resolve() == old_image and old_image.is_file() and legacy.LEGACY_SHA == pin.LEGACY_SHA
        old = dict(version=pin.LEGACY, source_commit=pin.LEGACY_COMMIT, iso_sha256=pin.LEGACY_SHA,
                   iso_size=old_image.stat().st_size)
    record("media", dict(source=old, candidate=new, source_minisign_checked=True))
    with tempfile.TemporaryDirectory(prefix="ming-previous-", dir="/tmp") as root, \
            tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as data:
        work = Path(root)
        os.environ["HOME"] = root
        vm = Machine(work, work, "uefi", disk_gib=64)
        vm.old, vm.new, vm.baseline, vm.record, vm.evidence = old, new, baseline, record, out
        witness = os.getenv("MING_BOOT_SPLASH_WITNESS", "0")
        assert witness in ("0", "1")
        vm.splash_expected = witness == "1"
        record("boot-splash-witness-required", vm.splash_expected)
        try:
            install(vm, old_image, target, Path(data))
            rehearse(vm)
        except Exception as exc:
            events = labels(vm.serial.read_bytes()) if vm.serial.is_file() else []
            record("failure", dict(phase=vm.phase, error=type(exc).__name__, events=events))
            raise
        finally:
            vm.stop()
    record("passed", True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
