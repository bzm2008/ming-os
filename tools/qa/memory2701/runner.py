"""Install each precisely pinned ISO on one runner and measure the ordinary desktop."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
from time import monotonic, sleep
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
VM = HERE.parents[1] / "vm27"
sys.path.insert(0, str(VM))
import ab_probe
import run
from owner_probe import login, private_network
from update_fixture import appliance, identity, require
from workspace_probe import verify_oobe
from initial_owner import bind_fixture, path_for
from contract import (BASE, OUT, POLICY_PATHS, PRELAUNCH, PRELAUNCH_TRIALS,
                      ROOT, USER_REPORT, compare, inspect_policy, request,
                      summarize, trial_policy, validate_rows, validate_user)

ENTRY = "/etc/xdg/autostart/ming-qa-memory2701.desktop"
UNIT = "/etc/systemd/system/ming-qa-memory2701.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-qa-memory2701.service"
SOURCES = ["ab_guest.py", "workspace_guest.py", "candidate_identity.py"]
LOCAL = ["contract.py", "sampler.py", "desktop.py"]


def ci_only():
    return (__debug__ and sys.platform == "linux" and os.geteuid() == 0
            and os.environ.get("GITHUB_ACTIONS") == os.environ.get("CI") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-0-1"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and Path("/dev/kvm").is_char_device() and private_network())


def save(vm, stage):
    vm.report["stage"] = stage
    target = vm.evidence / "report.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(vm.report, indent=2) + "\n")
    tmp.replace(target)
    print(vm.report["side"], stage, flush=True)


def bound(vm, phase):
    build = identity(vm)
    require(ci_only() and phase in ("installed", "ab") and vm.ab_check == "memory2701"
            and vm.memory in (2048, 4096) and vm.size == (1280, 800)
            and vm.firmware in ("bios", "uefi") and vm.report["firmware"] == vm.firmware
            and not any((vm.metrics, vm.extended, vm.observe_display))
            and build["build_id"] == vm.report["build_id"] and build["iso_sha256"] == vm.report["iso_sha256"],
            "unexpected guest")
    flags = [] if vm.firmware == "bios" else [
        "-drive", "if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
        "-drive", f"if=pflash,format=raw,unit=1,file={vm.work}/nvram.fd"]
    args = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", str(vm.memory),
            "-smp", "4", "-vga", "std", "-display", "none", "-nic", "none", "-no-reboot",
            "-device", "qemu-xhci", "-device", "usb-tablet", "-qmp", f"unix:{vm.monitor},server=on,wait=off",
            "-drive", f"file={vm.disk},if=virtio,format=qcow2", "-serial", f"file:{vm.work}/{phase}.serial", *flags]
    if phase == "ab":
        args.extend(["-smbios", "type=1,manufacturer=QEMU,product=MingQAApps"])
    expected = {"phase": phase, "firmware": vm.firmware, "memory_mib": vm.memory, "network": "none",
                "drives": [{"name": "disposable.qcow2", "type": "qcow2", "readonly": False}]}
    require(vm.proc.args == args + ["-boot", "order=c"] and vm.flags == flags
            and json.loads((vm.out / (phase + "-media.json")).read_bytes()) == expected
            and json.loads((vm.out / "live-media.json").read_bytes())["network"] == "none"
            and json.loads((vm.out / "wizard.json").read_bytes())["blank_disk_only"] is True
            and vm.call("query-kvm")["enabled"] is True, "unverified VM hardware")
    vm.alive()


def browser_policy(vm, g, prepare):
    """Read or change one unlocked default only, on the stopped synthetic disk."""
    diagnostic = {"etc-policy": {}, "distribution-policy": {}, "state": "preflight"}
    vm.report["policy_preflight" if prepare else "policy_postflight"] = diagnostic
    save(vm, "policy-preflight" if prepare else "policy-postflight")
    inspected = [inspect_policy(g, path, diagnostic[label]) for path, label in
                 zip(POLICY_PATHS, ("etc-policy", "distribution-policy"))]
    paths, original = zip(*inspected)
    diagnostic["copies_equal"] = original[0] == original[1]
    diagnostic["state"] = "checking-equality"
    require(diagnostic["copies_equal"], "browser policy copies differ")
    digest = hashlib.sha256(original[0]).hexdigest()
    if prepare:
        diagnostic["state"] = "checking-default"
        edited = trial_policy(original[0])
        enabled = vm.report["side"] == "baseline"
        before = json.loads(original[0])["policies"]["Preferences"].get(PRELAUNCH)
        expected = original[0] if enabled else edited
        if not enabled:
            diagnostic["state"] = "writing-one-default"
            for path in paths:
                original_mode = g.lstatns(path)["st_mode"]
                g.write(path, expected)
                info = g.lstatns(path)
                require(info["st_uid"] == 0 and info["st_mode"] == original_mode
                        and read(g, path, 128 * 1024) == expected, "policy readback")
        vm.report["prelaunch_trial"] = dict(
            mode="untouched" if enabled else "default-false",
            original_policy_sha256=digest, measured_policy_sha256=hashlib.sha256(expected).hexdigest(),
            original_preference="browser-default" if before is None else "default-true",
            guestfs_readback=True, runtime_pref_direct_readback=False)
    else:
        require(digest == vm.report["prelaunch_trial"]["measured_policy_sha256"],
                "policy changed during workload")
        vm.report["prelaunch_trial"]["postrun_policy_preserved"] = True
    diagnostic["state"] = "verified"


def prepare(vm):
    with appliance(vm, False) as (g, build):
        verify_oobe(g,vm)
        if vm.report["experiment"] in PRELAUNCH_TRIALS:
            browser_policy(vm, g, True)
        paths = (str(ROOT), str(OUT), str(path_for(vm,USER_REPORT)), ENTRY, UNIT, LINK)
        for path in paths:
            parent = str(Path(path).parent)
            require(not g.exists(path) and not g.is_symlink(path) and g.realpath(parent) == parent,
                    "unexpected fixture path")
        g.mkdir_mode(str(ROOT), 0o755)
        g.mkdir_mode(str(OUT), 0o700)
        for name in SOURCES + LOCAL:
            path = str(ROOT / name)
            g.write(path, bind_fixture(vm, ((VM if name in SOURCES else HERE) / name).read_bytes()))
            g.chmod(0o644, path)
        command = f"/usr/bin/python3 -IB {ROOT}/desktop.py {build['source_commit']}"
        g.write(ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                        "Name=Disposable application memory benchmark\nExec=" + command + "\n").encode())
        # The only elevated QA component is a read-only census of this synthetic
        # VM's own /proc. The workload is launched by the ordinary desktop.
        g.write(UNIT, f"""[Unit]
Description=Read-only disposable memory census
ConditionVirtualization=vm
Before=display-manager.service
After=local-fs.target
[Service]
Type=simple
User=root
RuntimeDirectory=ming-qa-memory2701
RuntimeDirectoryMode=0755
ExecStart=/usr/bin/python3 -IB {ROOT}/sampler.py {build['source_commit']}
NoNewPrivileges=yes
RuntimeMaxSec=670
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s("../" + Path(UNIT).name, LINK)


def read(g, path, maximum):
    require(g.is_file(str(path)) and g.realpath(str(path)) == str(path)
            and 0 < g.filesize(str(path)) <= maximum, "unexpected guest report")
    return g.read_file(str(path))


def readback(vm, completed):
    with appliance(vm, True) as (g, _):
        verify_oobe(g,vm)
        if vm.report["experiment"] in PRELAUNCH_TRIALS:
            browser_policy(vm, g, False)
        if g.is_file(str(OUT / "samples.jsonl")):
            rows = [json.loads(line) for line in read(g, OUT / "samples.jsonl", 4 * 1024**2).splitlines()]
            vm.report["rows"] = validate_rows(rows, vm.memory)
        user_report=path_for(vm,USER_REPORT)
        if g.is_file(str(user_report)):
            vm.report["desktop"] = validate_user(json.loads(read(g, user_report, 16384)))
        save(vm, "readback")
        require(completed and vm.report["desktop"]["passed"], "incomplete sampler or desktop")
        vm.report["summary"] = summarize(vm.report["rows"], vm.report["desktop"], vm.memory)
        vm.report.update(oobe_preserved=True, passed=True)
        save(vm, "finished")


def exercise(vm, secret):
    bound(vm, "installed")
    save(vm, "first-installed-login")
    run.normal_power(vm, "shutdown")
    prepare(vm)
    save(vm, "measurement-boot")
    start = monotonic()
    vm.boot("ab")
    bound(vm, "ab")
    login(vm, secret)
    vm.report["host_boot_to_login_submit_ms"] = round((monotonic() - start) * 1000)
    save(vm, "observing")
    complete = False
    deadline = monotonic() + 520
    pending = b""
    with (vm.work / "ab.serial").open("rb") as serial:
        while monotonic() < deadline:
            vm.alive()
            pending = pending[-40:] + serial.read(65536)
            if b"MING_MEMORY2701_DONE!" in pending:
                complete = True
                break
            if b"MING_MEMORY2701_FAILED!" in pending:
                break
            sleep(.25)
    bound(vm, "ab")
    save(vm, "poweroff")
    if complete:
        run.normal_power(vm, "shutdown")
    else:
        # No repeat workload or unverified menu click after failure. Ask the
        # disposable guest to shut down over ACPI solely for bounded readback.
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=155) == 0, "guest shutdown failed")
        vm.stream.close()
        vm.sock.close()
    vm.report["clean_shutdown"] = True
    readback(vm, complete)


def main(folder, memory, firmware):
    require(ci_only() and memory in (2048, 4096) and firmware in ("bios", "uefi"), "isolated KVM only")
    pins = request((HERE / "request").read_text())
    trial = next((name for name in PRELAUNCH_TRIALS if name in pins), None)
    require(not trial or (memory == 2048 and firmware == "bios"), "prelaunch experiment is BIOS 2 GiB only")
    qa_commit, qa_run = os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"]
    require(re.fullmatch("[a-f0-9]{40}", qa_commit) and re.fullmatch("[1-9][0-9]{5,15}", qa_run), "QA identity")
    reports = {}
    pair = secrets.token_hex(8)  # Correlates two sequential observations on the same runner.
    for side, (number, commit, digest, size) in pins.items():
        media = folder / ("memory-" + ("baseline" if trial else side))
        build = json.loads((media / "build.json").read_bytes())
        require((commit, digest, size) == (build["source_commit"], build["iso_sha256"], build["iso_size"])
                and build["profile"] == "release-candidate" and build["release_eligible"] is True,
                "unmatched ISO")
        os.environ["CANDIDATE_SHA"] = commit
        iso = run.verified_iso(media)
        with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as directory:
            work = Path(directory)
            private = work / "private"
            private.mkdir(mode=0o700)
            shutil.copyfile(media / "build.json", private / "build.json")
            vm = run.VM(work, private, firmware, memory)
            vm.ab_check = "memory2701"
            vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
            vm.performance_check = None
            vm.evidence = folder / "memory-results" / side
            vm.evidence.mkdir(parents=True)
            vm.report = dict(schema=2, pair=pair, side=side, memory_mib=memory, firmware=firmware,
                             experiment=trial if trial else "pinned-iso",
                             vcpus=4, graphics="std VGA", resolution=[1280, 800], network="none",
                             iso_run=number, iso_size=size, source_commit=commit, iso_sha256=digest,
                             build_id=build["build_id"], version=build["version"], qa_commit=qa_commit, qa_run=qa_run,
                             measurements="all guest processes with readable smaps_rollup, grouped fixed labels",
                             cold="first launch since measured login; installed caches unchanged", passed=False)
            try:
                save(vm, "install")
                # The standard installer selects its existing QA branch. Only
                # the callback after actual first login is process-locally replaced.
                with patch.object(ab_probe, "exercise_apps", exercise):
                    run.exercise(vm, iso, 1)
                require(vm.report["passed"], "no complete measurement")
                reports[side] = vm.report
            except Exception as exc:
                allowed = ("RuntimeError", "ValueError", "OSError", "TimeoutError", "TimeoutExpired", "AssertionError",
                           "KeyError", "TypeError", "FileNotFoundError", "PermissionError")
                vm.report["failure"] = type(exc).__name__ if type(exc).__name__ in allowed else "other"
                save(vm, vm.report["stage"])
                raise
            finally:
                vm.stop()
    if len(reports) == 2:
        result = compare(reports["baseline"], reports[trial if trial else "candidate"])
        if trial:
            baseline, treatment = reports["baseline"], reports[trial]
            left, right = (report["prelaunch_trial"] for report in (baseline, treatment))
            require(baseline["iso_sha256"] == treatment["iso_sha256"] == BASE[2]
                    and left["original_policy_sha256"] == right["original_policy_sha256"]
                    and left["measured_policy_sha256"] == left["original_policy_sha256"]
                    and right["measured_policy_sha256"] != right["original_policy_sha256"]
                    and left["postrun_policy_preserved"] and right["postrun_policy_preserved"],
                    "uncontrolled prelaunch experiment")
            result["comparison"] = {"kind": trial, "same_iso": True,
                                    "one_default_preference_changed": True,
                                    "browser_runtime_pref_direct_readback": False,
                                    "app_launch_ms": [baseline["desktop"]["launches"], treatment["desktop"]["launches"]],
                                    "focus_switch_ms": [baseline["summary"]["focus_switch_ms"],
                                                        treatment["summary"]["focus_switch_ms"]]}
        (folder / "memory-results" / "paired.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 4, "runner directory, memory, firmware")
        main(Path(sys.argv[1]).resolve(), int(sys.argv[2]), sys.argv[3])
    except Exception as exc:
        print("Memory QA stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
