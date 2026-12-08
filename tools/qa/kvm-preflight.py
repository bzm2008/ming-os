#!/usr/bin/env python3
"""Check real KVM usability at a stock QA launch point, without booting media."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess


def kvm_open_access():
    device = Path("/dev/kvm")
    observed = {"present": False, "character_device": False,
                "stat_errno": None, "open_errno": None, "read_write": False}
    try:
        info = device.stat()
    except OSError as exc:
        observed["stat_errno"] = exc.errno
        return observed
    observed.update(present=True, character_device=stat.S_ISCHR(info.st_mode),
                    mode=oct(stat.S_IMODE(info.st_mode)), device_uid=info.st_uid,
                    device_gid=info.st_gid, inode=info.st_ino,
                    read_write=os.access(device, os.R_OK | os.W_OK))
    if observed["character_device"]:
        try:
            fd = os.open(device, os.O_RDWR | os.O_CLOEXEC)
        except OSError as exc:
            observed["open_errno"] = exc.errno
        else:
            os.close(fd)
            observed["open_errno"] = 0
    return observed


def query(runner=subprocess.run):
    actions = [
        {"execute": "qmp_capabilities", "id": "handshake"},
        {"execute": "query-kvm", "id": "acceleration"},
        {"execute": "query-memory-size-summary", "id": "memory"},
        {"execute": "quit", "id": "exit"},
    ]
    args = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host",
            "-m", "4096", "-smp", "4", "-nic", "none", "-nodefaults",
            "-no-reboot", "-display", "none", "-device", "virtio-vga",
            "-device", "qemu-xhci,id=qa_usb", "-device", "usb-tablet",
            "-qmp", "stdio", "-S"]
    try:
        proc = runner(args, input="".join(json.dumps(a) + "\n" for a in actions),
                      text=True, capture_output=True, timeout=25, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"enabled": False, "verified": False, "failure": type(exc).__name__}
    responses = {}
    try:
        for line in proc.stdout.splitlines():
            event = json.loads(line)
            if isinstance(event, dict) and event.get("id") in {a["id"] for a in actions}:
                responses[event["id"]] = event.get("return", {})
    except (ValueError, TypeError):
        return {"enabled": False, "verified": False, "failure": "malformed QMP response"}
    acceleration = responses.get("acceleration", {})
    memory = responses.get("memory", {})
    enabled = acceleration.get("enabled") is True
    present = acceleration.get("present") is True
    ram_bytes = memory.get("base-memory")
    verified = (proc.returncode == 0 and "handshake" in responses and enabled and
                present and ram_bytes == 4096 * 1024**2 and not memory.get("plugged-memory"))
    outcome = {"enabled": enabled, "present": present, "verified": verified,
               "ram_bytes": ram_bytes, "qemu_exit": proc.returncode}
    if not verified:
        # Classify errors without printing host paths or other runner details.
        err = proc.stderr.casefold()
        outcome["failure"] = next((tag for tag in (
            "permission denied", "operation not permitted", "no such file or directory",
            "failed to initialize kvm", "kvm is not supported",
        ) if tag in err), "KVM or 4 GiB not verified by QMP")
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["host-after-packages", "after-live-image-build", "before-disk-session"], required=True)
    parser.add_argument("--require-kvm", action="store_true",
                        help="Fail closed on performance-only jobs; functional jobs may still use TCG.")
    args = parser.parse_args()
    qmp = query()
    print("MING_QA_KVM_PREFLIGHT " + json.dumps({
        "stage": args.stage, "uid": os.getuid(), "euid": os.geteuid(),
        "gid": os.getgid(), "groups": os.getgroups(),
        "existing_flag": os.environ.get("MING_QA_USE_KVM") == "1",
        "device": kvm_open_access(), "qmp": qmp,
    }, sort_keys=True), flush=True)
    return int(args.require_kvm and not qmp["verified"])


if __name__ == "__main__":
    raise SystemExit(main())
