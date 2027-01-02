"""Reuse the release owner lab's exact ISO, blank disk, no-NIC and login guards."""
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tools/vm27"))
import owner_probe as lab
import run
from update_fixture import appliance, require

GUEST = runpy.run_path(str(HERE / "guest.py"))
PROGRAM = str(GUEST["HERE"])
ENTRY = "/etc/xdg/autostart/ming-qa-privacy.desktop"
UNIT = "/etc/systemd/system/ming-qa-privacy.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-qa-privacy.service"
RECORD = "/home/mingtester/.config/ming/permissions/access.json"
LIB = "/usr/local/lib/ming-os/"
PRODUCT = {
    "/usr/local/bin/ming-permissions": "assets/ming-permissions.py",
    LIB + "ming_portal27.py": "assets/ming_portal27.py",
    LIB + "ming_permissions27.py": "assets/ming_permissions27.py",
    LIB + "ming-recorder/ming_permissions27.py": "assets/ming_permissions27.py",
    LIB + "ming-share/ming_permissions27.py": "assets/ming_permissions27.py",
    LIB + "ming-recorder/main.py": "apps/ming-recorder/main.py",
}


def check_installed(g):
    for path, source in PRODUCT.items():
        require(g.is_file(path) and g.realpath(path) == path and g.read_file(path) == (ROOT/source).read_bytes(),
                "unexpected installed privacy modules")
    require(json.loads(g.read_file("/home/mingtester/.config/ming/settings.json"))["oobe"]["completed"] is True,
            "missing onboarding state")


def prepare(vm):
    require(lab.ci_only(), "CI only")
    with appliance(vm, False) as (g, build):
        check_installed(g)
        for path in (PROGRAM, ENTRY, UNIT, LINK, str(GUEST["CACHE"]), RECORD):
            require(not g.exists(path) and not g.is_symlink(path), "fixture must start from fresh state")
        cmd = f"/usr/bin/python3 -IB {PROGRAM} {build['build_id']}"
        g.write(PROGRAM, (HERE/"guest.py").read_bytes())
        g.write(ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                        "Name=Offline privacy controls\nExec=" + cmd + "\n").encode())
        g.write(UNIT, f"""[Unit]
Description=Private completion marker for disposable GTK observer
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-privacy
RuntimeDirectoryMode=0700
ExecStart={cmd} relay
RuntimeMaxSec=250
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (PROGRAM, ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s("../ming-qa-privacy.service", LINK)


def read(g, path):
    require(g.realpath(path) == path and g.is_file(path) and 0 < g.filesize(path) <= 4096, "guest readback")
    return json.loads(g.read_file(path))


def readback(vm, phase):
    with appliance(vm, True) as (g, _):
        check_installed(g)
        data = read(g, str(GUEST["CACHE"] / (phase + ".json")))
        require(set(data) == {"stage", "interfaces", "line"} and data["stage"] in GUEST["STAGES"]
                and type(data["line"]) is int and 0 <= data["line"] < 512
                and type(data["interfaces"]) is list and len(data["interfaces"]) <= len(GUEST["RESOURCES"])
                and all(item in GUEST["RESOURCES"] for item in data["interfaces"]), "unknown guest report")
        vm.report[phase] = data
        lab.save(vm, "readback-" + phase)
        require(data["stage"] == "verified" and data["line"] == 0, "controls not verified")
        decision = read(g, RECORD)
        require(decision["schema"] == 1 and set(decision["rules"]) == {"ming-recorder/screen"}
                and decision["rules"]["ming-recorder/screen"]["decision"] == "deny"
                and [event[1:] for event in decision["events"]] ==
                [["ming-recorder", "screen", "deny"]] * (2 if phase == "first" else 3), "bad denial history")
        vm.report["events"].append({"session": phase, "screen": "deny", "microphone": "ask",
                                    "capture_started": False, "denials": len(decision["events"])})


def exercise(vm, secret):
    lab.bound(vm, "installed")
    vm.report.update(scope="installed GTK controls, native app refusal and portal introspection",
                     hardware_tested=False, production_overlay=False)
    lab.save(vm, "installed")
    run.normal_power(vm, "shutdown")
    prepare(vm)
    for phase, boot in (("first", "owner-check"), ("second", "owner-reboot")):
        lab.save(vm, "login-" + phase)
        lab.boot(vm, boot, secret)
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            vm.alive()
            if b"MING_PRIVACY_DONE" in (vm.work / (boot + ".serial")).read_bytes():
                break
            time.sleep(.25)
        else:
            raise TimeoutError()
        time.sleep(.7)
        frame = vm.capture("permission-" + phase)
        time.sleep(5)
        run.normal_power(vm, "reboot" if phase == "first" else "shutdown")
        readback(vm, phase)
        # Export only the verified synthetic desktop, never login or input frames.
        shutil.copyfile(frame, vm.report_path.parent / frame.name)
    vm.report["passed"] = True
    lab.save(vm, "verified")


if __name__ == "__main__":
    require(lab.ci_only() and os.environ["LIBGUESTFS_BACKEND"] == "direct", "offline CI only")
    # A process-local callback, without changing the common installer or owner workflow.
    lab.PIN = HERE/"candidate"
    lab.exercise_owner = exercise
    lab.main(Path(sys.argv[1]).resolve())
