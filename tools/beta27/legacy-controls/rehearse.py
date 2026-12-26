"""CI-only cold install, before/after probe and disposable overlay rollback."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from guest import DEVICE, LAB, PINS, SETTINGS, TASKBAR, check, identity
from old_controls import analyse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
VM27 = ROOT / "tools/vm27"
UNIT = "/etc/systemd/system/ming-legacy-clock-lab.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-legacy-clock-lab.service"
NETWORK_UNIT = "/etc/systemd/system/ming-clock-check.service"
LOCAL_TIME = "/etc/systemd/timesyncd.conf.d/zz-ming-qa.conf"
LAB_UNIT = f"""[Unit]
Description=Legacy clock regression probe on disposable CI storage
After=NetworkManager.service systemd-timesyncd.service
Before=display-manager.service
ConditionVirtualization=vm
ConditionPathExists=!{LAB}/result.json
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IB {LAB}/guest.py
TimeoutStartSec=340
StandardOutput=null
StandardError=null
"""


def digest(path):
    check(path.is_file() and not path.is_symlink())
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect(g):
    identity(json.loads(g.read_file("/etc/ming-os-build.json")),
             g.read_file("/etc/ming-version").decode().strip(), g.read_file("/etc/ming-ota-slot").decode().strip())
    print("Verified 26.4.5 Preview release identity",flush=True)
    for path, value in PINS.items():
        if not (g.is_file(path) and g.realpath(path)==path and g.checksum("sha256",path)==value):
            raise RuntimeError('unexpected public release file '+path)
    for path in (str(LAB), UNIT, LINK, NETWORK_UNIT, LOCAL_TIME):
        check(not g.exists(path) and not g.is_symlink(path)
              and g.realpath(str(Path(path).parent)) == str(Path(path).parent))


def stage(g, provider, expected):
    inspect(g)
    g.mkdir_mode(str(LAB), 0o755)
    for source, name in ((HERE / "guest.py", "guest.py"), (HERE / "adapter.py", "adapter.py"),
                         (ROOT / "assets/ming_time27.py", "clock.py"), (VM27 / "time_guest.py", "time_guest.py"),
                         (ROOT / "assets/clock27/network", "network"), (provider, "provider.deb")):
        dest = str(LAB / name)
        g.write(dest, source.read_bytes())
        g.chmod(0o600 if name == "provider.deb" else 0o644, dest)
    check(g.checksum("sha256", str(LAB / "provider.deb")) == expected)
    g.write(NETWORK_UNIT, (ROOT / "assets/clock27/ming-clock-check.service").read_bytes())
    # Sort *after* the old ming-ntp.conf. Clear both default and fallback addresses.
    g.write(LOCAL_TIME, b"[Time]\nNTP=\nNTP=192.0.2.123\nFallbackNTP=\nConnectionRetrySec=5s\n")
    g.write(UNIT, LAB_UNIT.encode())
    for path in (UNIT, NETWORK_UNIT, LOCAL_TIME):
        g.chmod(0o644, path)
    g.ln_s("../" + Path(UNIT).name, LINK)


def report_from(g):
    path = str(LAB / "result.json")
    check(g.is_file(path) and g.realpath(path) == path and g.filesize(path) < 2048)
    report = json.loads(g.read_file(path))
    check(isinstance(report, dict) and set(report) <= set("""
        phase exception lines passed provider_missing can_ntp offline initial_automatic legacy_reenabled
        legacy_synced legacy_retry_failed manual_preserved offline_ms initial_error_s seconds received
        final_error_s zone_preserved source_local command exit_code provider_same_version
    """.split()))
    for key, value in report.items():
        if key in ("phase", "exception", "command"):
            check(re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", value))
        elif key == "lines":
            check(isinstance(value, list) and all(type(i) is int for i in value))
        else:
            check(type(value) in (bool, int, float))
    return report


def run(vm, iso, provider, expected):
    from legacy import old_install
    from transition import appliance, shutdown_old, wait_exit

    old_install(vm, iso)
    shutdown_old(vm)
    base = vm.disk
    original = digest(base)
    vm.disk = vm.work / "failure.qcow2"  # transition.appliance's allowlisted overlay name
    subprocess.run(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(base),
                    str(vm.disk)], check=True)
    with appliance(vm) as (g, parts):
        g.mount(parts["A"], "/")
        stage(g, provider, expected)
        static = analyse(*(g.read_file(path) for path in (SETTINGS, TASKBAR, DEVICE)))
        (vm.out / "legacy-source-check.json").write_text(json.dumps(static, indent=2))
    vm.flags.extend(["-smbios", "type=1,manufacturer=QEMU,product=MingQALegacyClock"])
    vm.boot("legacy-clock")
    wait_exit(vm, 390)
    with appliance(vm, readonly=True) as (g, parts):
        g.mount_ro(parts["A"], "/")
        report = report_from(g)
    (vm.out / "probe.json").write_text(json.dumps(report, indent=2))
    print("Legacy clock probe", report, flush=True)
    # Select the untouched parent again. Never merge the child or export a guest disk.
    vm.disk = base
    check(digest(base) == original)
    with appliance(vm, readonly=True) as (g, parts):
        g.mount_ro(parts["A"], "/")
        inspect(g)
    (vm.out / "rollback.json").write_text(json.dumps({"base_unchanged": True, "original_files_verified": True}))
    check(report["passed"] is True and report["phase"] == "complete")


def main():
    parser = argparse.ArgumentParser()
    for arg in ("iso", "out", "provider"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    check(__debug__ and os.geteuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
          and os.environ.get("CI") == "true" and os.environ.get("LIBGUESTFS_BACKEND") == "direct"
          and Path("/dev/kvm").is_char_device() and args.provider.is_dir() and not args.provider.is_symlink())
    provider = args.provider / "provider.deb"
    expected = (args.provider / "provider.sha256").read_text().strip()
    check(re.fullmatch("[0-9a-f]{64}", expected) and 0 < provider.stat().st_size < 2**20
          and digest(provider) == expected)
    sys.path.insert(0, str(VM27))
    from run import VM

    args.out.mkdir(exist_ok=False)
    (args.out / "provider.sha256").write_text(expected + "\n")
    with tempfile.TemporaryDirectory(prefix="ming-legacy-", dir="/tmp") as tmp:
        vm = VM(Path(tmp), args.out, "uefi")
        try:
            run(vm, args.iso, provider, expected)
        finally:
            vm.stop()


if __name__ == "__main__":
    main()
