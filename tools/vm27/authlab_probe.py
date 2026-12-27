"""Independent installed-system account regression. Only the enum receipt is public."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

import authlab_guest as guest
import owner_probe as owner
import run
from update_fixture import appliance, identity, require

HERE = Path(__file__).resolve().parent
PIN = HERE/"authlab-candidate"
DMI = "type=1,manufacturer=QEMU,product=MingQAAuthLab"
UNIT = "/etc/systemd/system/ming-authlab.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-authlab.service"
PIN_FORMAT = r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n?"


def candidate(pin, build, sha):
    require(re.fullmatch(PIN_FORMAT, pin), "invalid four-field pin")
    number, commit, digest, size = pin.split()
    report = owner.candidate(" ".join((number, commit, digest)), build, sha)
    require(build["iso_size"] == int(size), "wrong length")
    report.update(standard_session="installed binaries, private tmpfs user and Xvfb",
                  password_change="self-service passwd", owner_login="pending",
                  standard_lightdm_tested=False, polkit_tested=False, settings_ui_tested=False)
    return report


def unit(build):
    require(re.fullmatch(r"2700-rc2-[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z", build), "wrong build")
    # The installed PAM stack is only mounted read-only. No real users, passwords,
    # home files, system bus or greeter X sockets are inherited by this service.
    return f"""[Unit]
Description=Disposable private UID and locker acceptance
ConditionVirtualization=vm
ConditionPathExists=!/run/live/medium
Before=display-manager.service
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IB {guest.PROBE} {build}
TimeoutStartSec=225
PrivateMounts=yes
PrivateNetwork=yes
ProtectSystem=strict
TemporaryFileSystem=/etc:mode=0755 /home:mode=0755 /var:mode=0755 /tmp:mode=1777 /run:mode=0755
BindReadOnlyPaths=/etc/pam.d /etc/security /etc/login.defs /etc/fonts /etc/X11 /etc/alternatives
BindReadOnlyPaths=/etc/machine-id /etc/os-release /etc/ming-os-build.json /etc/ming-ota-slot /etc/ld.so.cache
BindReadOnlyPaths=-/etc/ld.so.conf -/etc/ld.so.conf.d -/etc/localtime -/etc/gai.conf
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
LimitCORE=0
""".encode()


def bound(vm, phase):
    build = identity(vm)
    require(owner.ci_only() and phase in ("installed", "authlab") and vm.authlab_check is True
            and vm.firmware == "bios" and vm.memory == 4096 and vm.size == owner.SIZE
            and not any((vm.flags, vm.metrics, vm.extended, vm.observe_display))
            and not any(v for k, v in vars(vm).items() if k.endswith("_check") and k != "authlab_check")
            and build["build_id"] == vm.report["build_id"] and build["iso_sha256"] == vm.report["iso_sha256"],
            "unexpected machine")
    args = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "4096", "-smp", "4",
            "-vga", "std", "-display", "none", "-nic", "none", "-no-reboot", "-device", "qemu-xhci",
            "-device", "usb-tablet", "-qmp", f"unix:{vm.work}/qmp,server=on,wait=off",
            "-drive", f"file={vm.disk},if=virtio,format=qcow2", "-serial", f"file:{vm.work}/{phase}.serial"]
    if phase == "authlab":
        args.extend(["-smbios", DMI])
    require(vm.proc.args == args+["-boot", "order=c"] and
            json.loads((vm.out/f"{phase}-media.json").read_bytes()) ==
            dict(phase=phase, firmware="bios", memory_mib=4096, network="none",
                 drives=[dict(name="disposable.qcow2", type="qcow2", readonly=False)])
            and json.loads((vm.out/"live-media.json").read_bytes())["network"] == "none"
            and json.loads((vm.out/"wizard.json").read_bytes())["blank_disk_only"] is True,
            "unexpected media")
    vm.alive()


def verify_install(g):
    for source, installed in (("desktop/oobe/ming_oobe.py", "/usr/lib/ming-os/ming_oobe.py"),
                              ("assets/ming-login-state27.py", "/usr/libexec/ming-login-state")):
        require(g.realpath(installed) == installed and g.is_file(installed)
                and g.read_file(installed) == (HERE.parents[1]/source).read_bytes(), "unexpected software")
    for path in ("/usr/bin/ming-lock", "/etc/pam.d/ming-lock", "/usr/bin/xdotool", "/usr/bin/passwd"):
        require(g.is_file(path), "missing installed program")
    require(not g.exists("/etc/polkit-1/rules.d/47-ming-live.rules")
            and not g.exists(str(guest.HOME)) and not g.is_symlink(str(guest.HOME)), "unsafe guest")
    # Compare account identity and memberships without reading shadow or the first-run ID.
    rows = [s.split(":") for s in g.read_file("/etc/passwd").decode().splitlines()]
    groups = [s.split(":") for s in g.read_file("/etc/group").decode().splitlines()]
    require(not any(r[0] == guest.USER or int(r[2]) == guest.UID for r in rows+groups), "UID collision")
    personal = [r for r in rows if 1000 <= int(r[2]) < 60000]
    require(len(personal) == 1 and personal[0][0] == "mingtester" and personal[0][5] == "/home/mingtester",
            "not a clean synthetic installation")
    settings = "/home/mingtester/.config/ming/settings.json"
    answer = "/home/.ming-first-run/answer"
    require(g.realpath(settings) == settings and g.realpath(answer) == answer
            and 0 < g.filesize(settings) <= 1048576 and g.filesize(answer) == 35
            and g.pread(answer, 1, 0) == b"S"
            and json.loads(g.read_file(settings))["oobe"]["completed"] is True, "missing skip receipt")
    return personal[0][2:4], sorted(gp[0] for gp in groups if "mingtester" in gp[3].split(","))


def prepare(vm):
    require(owner.ci_only(), "CI only")
    with appliance(vm, False) as (g, build):
        before = verify_install(g)
        for path in (str(guest.BASE), UNIT, LINK):
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), "unsafe location")
        g.mkdir(str(guest.BASE))
        g.chmod(0o755, str(guest.BASE))
        # Copy the Debian 13 archive's virtual display tools, never install a
        # package or use the real greeter display. They run as the synthetic UID.
        display = vm.report_path.parent/"display"
        require(display.resolve(strict=True) == display and display.is_dir(), "unsafe tool path")
        for src in (display/"Xvfb", display/"xvfb-run", HERE/"authlab_guest.py",
                    HERE.parent/"qa/account27/authlab_session.py"):
            require(src.is_file() and not src.is_symlink() and 0 < src.stat().st_size < 12*1024**2,
                    "invalid lab tool")
            dest = str(guest.BASE/src.name)
            g.upload(str(src), dest)
            g.chmod(0o755 if src.parent == display else 0o644, dest)
        g.write(UNIT, unit(build["build_id"]))
        g.chmod(0o644, UNIT)
        g.ln_s("../ming-authlab.service", LINK)
        return before


def consume(raw, previous):
    records = re.findall(rb"MING_AUTHLAB:([^;]{1,48});", raw)
    require(len(previous) <= len(records) <= len(guest.ORDER)
            and records == [v.encode() for v in guest.ORDER[:len(records)]]
            and previous == list(guest.ORDER[:len(previous)]), "unexpected stage")
    return list(guest.ORDER[:len(records)])


def diagnostics(raw):
    known_cases = {s.encode(): s for s in guest.CASES}
    known_steps = {s.encode(): s for s in guest.STEPS}
    output = {}
    for case, step in re.findall(rb"MING_AUTHSTEP:([a-z]{1,10})/([a-z-]{1,22});", raw)[:256]:
        if case in known_cases and step in known_steps:
            output.setdefault(known_cases[case], []).append(known_steps[step])
    return output


def exercise_authlab(vm, secret):
    bound(vm, "installed")
    owner.save(vm, "installed")
    run.normal_power(vm, "shutdown")
    owner.save(vm, "private-fixture")
    before = prepare(vm)
    vm.boot("authlab")
    bound(vm, "authlab")
    owner.save(vm, "private-boot")
    deadline = time.monotonic()+260
    while len(vm.report["events"]) < len(guest.ORDER):
        vm.alive()
        require(time.monotonic() < deadline, "fixture timeout")
        time.sleep(.35)
        old = vm.report["events"]
        raw = (vm.work/"authlab.serial").read_bytes()
        details = diagnostics(raw)
        if details != vm.report.get("checks"):
            vm.report["checks"] = details
            # Persist partial diagnostic state even when the same serial read
            # also contains a failure, which consume() must always reject.
            owner.save(vm, "checking-"+guest.ORDER[len(old)])
        events = consume(raw, old)
        if events != old:
            vm.report["events"] = events
            owner.save(vm, "checked-"+events[-1])
    owner.save(vm, "owner-relogin")
    owner.login(vm, secret)
    screen = vm.wait("owner-desktop", r"我的存储|应用商店|若蘅浏览器|铭荼", 65)
    require(not re.search("欢迎使用MingOS|稍后设置|选择桌面外观", screen), "setup repeated")
    time.sleep(4)
    run.normal_power(vm, "shutdown")
    owner.save(vm, "readback")
    require(consume((vm.work/"authlab.serial").read_bytes(), events) == list(guest.ORDER), "incomplete events")
    with appliance(vm, True) as (g, _):
        require(verify_install(g) == before, "owner changed")
    vm.report.update(passed=True, owner_login="verified", oobe_receipt_preserved=True)
    owner.save(vm, "verified")


def main(folder):
    require(owner.ci_only(), "CI only")
    media = folder/"media"
    require(media.resolve() == media and (media/"build.json").is_file()
            and not (media/"build.json").is_symlink() and PIN.is_file() and not PIN.is_symlink(), "bad input")
    report = candidate(PIN.read_bytes().decode("ascii"), json.loads((media/"build.json").read_bytes()),
                       os.environ["CANDIDATE_SHA"])
    iso = run.verified_iso(media)
    require(iso.name == "ming-os-27.0.0-rc.2-amd64.iso", "wrong image")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as temp:
        work = Path(temp)
        out = work/"private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media/"build.json", out/"build.json")
        vm = run.VM(work, out, "bios", 4096)
        vm.authlab_check = True
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report, vm.report_path = report, folder/"authlab-report.json"
        try:
            owner.save(vm, "clean-install")
            run.exercise(vm, iso, 1)
            require(report["passed"], "missing result")
        finally:
            vm.stop()


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve(strict=True))
    except Exception as exc:
        print("Authlab stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
