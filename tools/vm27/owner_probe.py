"""Pinned, offline KVM test. No credential, guest text, screenshot or disk in exported evidence."""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
import time

from PIL import Image

from candidate_identity import ECOLOGY_QA_REFS, ECOLOGY_RELEASE_BUILD, ECOLOGY_RELEASE_PIN

import owner_guest as guest
import run
from interaction_gui import empty_lock
from update_fixture import appliance, identity, require
from update_gui import color, ocr


HERE = Path(__file__).resolve().parent
PIN = HERE/"owner-candidate"
DMI = "type=1,manufacturer=QEMU,product=MingQAOwner"
VERSION = "27.0.0"
SIZE = 1280, 800
ORDER = ("session", "initial-denied", "cancel", "cancelled", "open", "open-approved",
         "separate-denied", "unknown-denied", "verify", "firewall", "closed-denied",
         "prelock", "locked-denied", "unlocked-denied", "prelogout", "logout-ready",
         "logout-denied", "prereboot", "reboot-ready", "reboot-denied")
FILES = {
    "broker.py": "/usr/libexec/ming-developer-broker",
    "ming-developer.service": "/usr/lib/systemd/system/ming-developer.service",
    "org.mingos.Developer1.service": "/usr/share/dbus-1/system-services/org.mingos.Developer1.service",
    "org.mingos.Developer1.conf": "/usr/share/dbus-1/system.d/org.mingos.Developer1.conf",
    "org.mingos.developer.policy": "/usr/share/polkit-1/actions/org.mingos.developer.policy",
}


def private_network():
    # /sys/class/net describes the namespace that originally mounted sysfs.
    # Check the calling process via rtnetlink and the kernel's own namespace
    # and route tables instead. Neither the runner nor the lab VM may
    # silently substitute a connected network for this isolated process.
    try:
        return (os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino
                and socket.if_nameindex() == [(1, "lo")]
                and not Path("/proc/self/net/route").read_text().splitlines()[1:])
    except OSError:
        return False


def ci_only():
    return (__debug__ and sys.platform == "linux" and os.geteuid() == 0
            and os.environ.get("CI") == os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and (os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release" or
                 (os.environ.get("GITHUB_REF") in ECOLOGY_QA_REFS
                  and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                  and os.environ.get("CANDIDATE_SHA") == ECOLOGY_RELEASE_PIN.split()[1]))
            and Path("/dev/kvm").is_char_device() and private_network())


def candidate(pin, build, sha):
    require(re.fullmatch(r"[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64}\n?", pin), "invalid pin")
    number, commit, digest = pin.split()
    version, prefix = VERSION, "2700-release-"
    if os.environ.get("GITHUB_REF") in ECOLOGY_QA_REFS:
        require(pin.strip() + " " + str(build["iso_size"]) == ECOLOGY_RELEASE_PIN
                and build["build_id"] == ECOLOGY_RELEASE_BUILD
                and build["xiahai_included"] is False, "exact ecology ISO mismatch")
        version, prefix = "27.0.1", "2701-release-"
    require(build["source_commit"] == sha == commit and build["iso_sha256"] == digest
            and type(build["iso_size"]) is int and build["iso_size"] > 0
            and build["version"] == version and build["profile"] == "release-candidate"
            and build["architecture"] == "amd64" and build["release_eligible"] is True
            and re.fullmatch(prefix + commit[:12] + r"-[0-9]{8}T[0-9]{6}Z", build["build_id"]),
            "candidate mismatch")
    return dict(schema=1, iso_run=number, source_commit=sha, iso_sha256=digest, build_id=build["build_id"],
                version=version, iso_size=build["iso_size"], memory_mib=4096, architecture="amd64",
                network="none", disk_gib=48, events=[], passed=False, stage="media")


def save(vm, stage):
    vm.report["stage"] = stage
    tmp = vm.report_path.with_suffix(".tmp")
    with tmp.open("x") as stream:
        stream.write(json.dumps(vm.report, indent=2) + "\n")
    tmp.replace(vm.report_path)
    print("Owner acceptance:", stage, flush=True)


def bound(vm, phase):
    build = identity(vm)
    require(ci_only() and phase in ("installed", "owner-check", "owner-reboot")
            and vm.owner_check and not any((vm.flags, vm.metrics, vm.extended, vm.interaction_check))
            and not any(v for k, v in vars(vm).items() if k.endswith("_check") and k != "owner_check")
            and vm.firmware == "bios" and vm.memory == 4096 and vm.size == SIZE
            and build["build_id"] == vm.report["build_id"] and build["iso_sha256"] == vm.report["iso_sha256"],
            "wrong guest")
    expected = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host",
                "-m", "4096", "-smp", "4", "-vga", "std", "-display", "none", "-nic", "none",
                "-no-reboot", "-device", "qemu-xhci", "-device", "usb-tablet",
                "-qmp", f"unix:{vm.work}/qmp,server=on,wait=off", "-drive",
                f"file={vm.disk},if=virtio,format=qcow2", "-serial", f"file:{vm.work}/{phase}.serial"]
    if phase != "installed":
        expected += ["-smbios", DMI]
    record = json.loads((vm.out/f"{phase}-media.json").read_bytes())
    require(vm.proc.args == expected + ["-boot", "order=c"]
            and record == dict(phase=phase, firmware="bios", memory_mib=4096, network="none",
                               drives=[dict(name="disposable.qcow2", type="qcow2", readonly=False)])
            and json.loads((vm.out/"live-media.json").read_bytes())["network"] == "none"
            and json.loads((vm.out/"wizard.json").read_bytes())["blank_disk_only"] is True,
            "unexpected media or hardware")
    vm.alive()


def verify_install(g):
    for source, installed in FILES.items():
        require(g.realpath(installed) == installed and g.is_file(installed)
                and g.read_file(installed) == (HERE.parents[1]/"assets/developer27"/source).read_bytes(),
                "developer service differs from reviewed build")
    require(g.is_file("/usr/bin/lxpolkit") and g.is_file("/usr/local/sbin/ming-security-control")
            and not g.exists("/etc/polkit-1/rules.d/47-ming-live.rules"), "invalid installed agent")
    require(json.loads(g.read_file(str(guest.HOME/".config/ming/settings.json")))["oobe"]["completed"] is True,
            "unexpected setup state")


def prepare(vm):
    require(ci_only(), "CI only")
    # The common appliance checks the stopped standalone disk, all four
    # filesystems, manifest and test owner, and mounts shared /home read-only.
    with appliance(vm, False) as (g, build):
        verify_install(g)
        unit = "/etc/systemd/system/ming-owner-qa.service"
        link = "/etc/systemd/system/multi-user.target.wants/ming-owner-qa.service"
        for path in (unit, link, guest.PROBE, guest.ENTRY, str(guest.STATE)):
            require(not g.exists(path) and not g.is_symlink(path) and g.realpath(str(Path(path).parent))
                    == str(Path(path).parent), "unexpected fixture location")
        cmd = f"/usr/bin/python3 -IB {guest.PROBE} {build['build_id']}"
        g.write(guest.PROBE, (HERE/"owner_guest.py").read_bytes())
        g.write(guest.ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                              "Name=Offline owner acceptance\nExec=" + cmd + "\n").encode())
        # The unit only relays fixed progress codes. It has no input from
        # QEMU, no access to credentials and is not an authorization agent.
        g.write(unit, f"""[Unit]
Description=Disposable progress relay
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-owner
RuntimeDirectoryMode=0700
ExecStart={cmd} relay
RuntimeMaxSec=650
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (unit, guest.PROBE, guest.ENTRY):
            g.chmod(0o644, path)
        g.ln_s("../ming-owner-qa.service", link)


def event(vm, expected, timeout=60):
    index = len(vm.report["events"])
    require(index < len(ORDER) and expected == ORDER[index], "unexpected step")
    save(vm, "waiting-" + expected)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        vm.alive()
        raw = (vm.work/f"{vm.phase}.serial").read_bytes()
        records = re.findall(rb"MING_OWNER(_DIAG)?:([^;\r\n]{1,200});", raw)
        while vm.cursor < len(records):
            diagnostic, payload = records[vm.cursor]
            vm.cursor += 1
            if diagnostic:
                # Persist observations immediately, including on subsequent
                # failure. This channel can never advance ORDER or trigger input.
                state = guest.decode_focus(payload)
                if state is None or state["prompt"] != expected or len(vm.report.get("focus", [])) >= 18:
                    vm.report["stopped_at"] = "invalid"
                    save(vm, "stopped-" + expected)
                    raise RuntimeError("invalid focus diagnostic")
                vm.report.setdefault("focus", []).append(state)
                save(vm, "waiting-" + expected)
                continue
            value = payload.decode("ascii", errors="replace")
            if value not in guest.EVENTS or not accepts(expected, value):
                # No raw serial data, errors or unknown values in the report.
                vm.report["stopped_at"] = value if value in guest.EVENTS else "invalid"
                save(vm, "stopped-" + expected)
                raise RuntimeError("guest assertion failed")
            vm.report["events"].append(value)
            save(vm, "observed-" + expected)
            return value
        time.sleep(.15)
    vm.report["stopped_at"] = "timeout"
    save(vm, "stopped-" + expected)
    raise TimeoutError()


def accepts(expected, actual):
    return actual in ("limited", "verified") if expected == "firewall" else expected == actual


def frame(vm):
    # Only the pre-input login, lock and logout controls, never polkit or
    # credential submission. QEMU writes to anonymous RAM; no frame artifact.
    vm.alive()
    with os.fdopen(os.memfd_create("owner-preinput", os.MFD_CLOEXEC), "w+b") as buffer:
        vm.call("screendump", filename=f"/proc/{os.getpid()}/fd/{buffer.fileno()}")
        buffer.seek(0)
        with Image.open(buffer) as image:
            return image.convert("RGB")


def empty_login(im):
    if im.size != SIZE:
        return False
    # The sole-owner card can move vertically when user switching is hidden.
    for shift in range(-8, 54, 2):
        def pixels(rect, rgb, tol):
            x, y, r, b = rect
            return color(im, (x, y+shift, r, b+shift), rgb, tol)[1]
        if (pixels((747, 455, 804, 504), (8, 115, 88), 7) > 900
                and pixels((580, 228, 700, 343), (15, 95, 85), 12) > 850
                and pixels((525, 468, 628, 495), (132, 148, 146), 20) > 120
                and pixels((640, 468, 720, 495), (255, 255, 255), 3) > 2080):
            return "mingtester" in ocr(im, (440, 330, 840, 455+shift), "eng", 11, 3).lower()
    return False


def submit(vm, secret):
    require(re.fullmatch("[abcdefghjkmnpqrstuvwx23456789]{20}", secret), "not the disposable account")
    for key in secret:
        vm.key(key)
    vm.key("ret")


def login(vm, secret):
    if getattr(vm, "fresh_owner", False):
        from initial_owner import inspect_screen
        inspect_screen(vm, False)
        submit(vm, secret)
        return
    deadline = time.monotonic() + 105
    while time.monotonic() < deadline:
        time.sleep(.9)
        if empty_login(frame(vm)):
            submit(vm, secret)
            return
    raise TimeoutError()


def unlock(vm, secret):
    # The guest has just checked logind LockedHint, the locker PID and the
    # original connection. Use the interaction suite's exact empty prompt
    # geometry (mark, clock, chevrons, hint and absence of an entry) instead
    # of inferring an empty field from OCR of a single line of small type.
    expected = ORDER[:ORDER.index("locked-denied") + 1]
    events = vm.report["events"]
    require(len(events) == len(expected) and all(accepts(k, v) for k, v in zip(expected, events)),
            "not at locked denial")
    save(vm, "checking-empty-lock")
    deadline = time.monotonic() + 20
    stable = 0
    while time.monotonic() < deadline:
        time.sleep(.35)
        im = frame(vm)
        require(im.size == SIZE, "wrong lock surface")
        stable = stable + 1 if empty_lock(im) else 0
        if stable == 2:
            submit(vm, secret)
            return
    raise TimeoutError("no stable empty lock prompt")


def authorize(vm, secret, stage):
    require(stage in guest.PROMPTS, "not an authorization step")
    # The client emitted the code only after checking lxpolkit's process,
    # action text, selected user and focused empty protected entry through AT-SPI.
    require(event(vm, stage) == stage, "unverified prompt")
    if stage == "cancel":
        vm.key("esc")
    else:
        submit(vm, secret)


def logout_confirmation(im):
    require(im.size == SIZE, "unexpected confirmation surface")
    bounds, count = color(im, (523, 398, 757, 533), (8, 115, 88), 5)
    x, y, right, bottom = bounds
    require(abs((x+right)//2 - 640) < 6 and 124 < right-x < 183 and 35 <= bottom-y <= 62
            and count >= (bottom-y)*(right-x)*.65, "missing confirmation button")
    # The panel hint lists several actions. Check only the title immediately
    # above the actual button and the caption inside it, independently.
    for box in ((x-27, y-60, right+27, y-4), bounds):
        for scale in (3, 4):
            caption = ocr(im, box, "chi_sim", 7, scale)
            if "注销" in caption and ("确定" in caption or "确认" in caption):
                return (x+right)//2, (y+bottom)//2
    raise RuntimeError("wrong logout confirmation")


def logout(vm):
    # Dedicated advanced shortcut opens the very same Shell confirmation as
    # Settings → Login and Recovery. Never issue a direct session command.
    # Exercise the first user request immediately after unlock and the
    # preceding authority decision, not after a scheduled status refresh.
    vm.key("meta_l+shift+q")
    save(vm, "checking-logout-confirmation")
    until=time.monotonic()+20
    observed=False
    while time.monotonic()<until:
        time.sleep(.6)
        image=frame(vm)
        if not image.size==SIZE:
            continue
        _,count=color(image,(523,398,757,533),(8,115,88),5)
        if count<2900:
            continue
        observed=True
        try:
            target=logout_confirmation(image)
        except RuntimeError:
            continue
        vm.click(*target)
        return
    save(vm,"unrecognized-logout" if observed else "missing-logout-dialog")
    raise RuntimeError("logout not confirmed")


def boot(vm, phase, secret):
    vm.boot(phase)
    vm.phase, vm.cursor = phase, 0
    bound(vm, phase)
    login(vm, secret)


def exercise_owner(vm, secret):
    bound(vm, "installed")
    save(vm, "installed")
    run.normal_power(vm, "shutdown")
    save(vm, "fixture")
    prepare(vm)
    save(vm, "login")
    boot(vm, "owner-check", secret)
    event(vm, "session")
    event(vm, "initial-denied")
    authorize(vm, secret, "cancel")
    event(vm, "cancelled")
    authorize(vm, secret, "open")
    event(vm, "open-approved")
    event(vm, "separate-denied")
    event(vm, "unknown-denied")
    authorize(vm, secret, "verify")
    vm.report["firewall"] = event(vm, "firewall")
    event(vm, "closed-denied")
    authorize(vm, secret, "prelock")
    event(vm, "locked-denied")
    unlock(vm, secret)
    event(vm, "unlocked-denied")
    authorize(vm, secret, "prelogout")
    event(vm, "logout-ready")
    logout(vm)
    save(vm, "login-after-logout")
    login(vm, secret)
    event(vm, "logout-denied")
    authorize(vm, secret, "prereboot")
    event(vm, "reboot-ready")
    run.normal_power(vm, "reboot")
    save(vm, "login-after-reboot")
    boot(vm, "owner-reboot", secret)
    event(vm, "reboot-denied")
    run.normal_power(vm, "shutdown")
    save(vm, "readback")
    with appliance(vm, True) as (g, _):
        verify_install(g)
    require(len(vm.report["events"]) == len(ORDER), "incomplete results")
    vm.report["passed"] = True
    save(vm, "verified")


def main(folder):
    require(ci_only(), "CI only")
    media = folder/"media"
    require(media.resolve() == media and (media/"build.json").is_file() and
            not (media/"build.json").is_symlink() and not PIN.is_symlink(), "invalid input")
    report = candidate(PIN.read_text(), json.loads((media/"build.json").read_bytes()), os.environ["CANDIDATE_SHA"])
    iso = run.verified_iso(media)
    require(iso.name == f"ming-os-{VERSION}-amd64.iso", "wrong image filename")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as temp:
        work = Path(temp)
        out = work/"private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media/"build.json", out/"build.json")
        vm = run.VM(work, out, "bios", 4096)
        vm.owner_check = True
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report, vm.report_path = report, folder/"owner-report.json"
        try:
            save(vm, "clean-install")
            run.exercise(vm, iso, 1)
            require(report["passed"], "missing acceptance")
        finally:
            vm.stop()


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print("Owner test stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
