"""Test the actual disposable KVM, not the developer host or a live drive."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading

import bootfault
from grub_run import boot_command, observe
from ostree_deploy import KARGS, Release, require
from run import Observer

BRANCH = "refs/heads/dot/2702-ostree-bootfault-20270101"
SERIALS = {"boot": "MINGTREE-BOOT", "target": "MINGTREE-TARGET", "controller": "MINGTREE-CONTROL"}


def attach(cmd, role, file, fmt):
    require(file.resolve() == file and file.is_file() and file.stat().st_nlink == 1,
            "not a private boot fault image")
    cmd.extend(["-drive", f"if=none,id={role},file={file},format={fmt},cache=writethrough",
                "-device", f"virtio-blk-pci,drive={role},serial={SERIALS[role]}"])


def collect(cmd, case, timeout):
    marker = "MING_QA_LOADER_CUT " + case
    cut = False
    lines = []
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, errors="replace") as vm:
        timer = threading.Timer(timeout, vm.kill)
        timer.start()
        try:
            for raw in vm.stdout:
                row = raw.strip()
                if len(lines) > 3500 or len(row) > 65536:
                    vm.kill()
                    raise RuntimeError("oversized transcript")
                lines.append(row)
                if case in ("pre", "post") and row == marker:
                    vm.kill()
                    cut = True
            rc = vm.wait()
        finally:
            timer.cancel()
    return rc, cut, lines


def read_events(lines):
    events = {}
    for row in lines:
        if row.startswith("MING_EVENT "):
            val = json.loads(row[len("MING_EVENT "):])
            require(val["kind"] not in events, "duplicate receipt from guest")
            events[val["kind"]] = val
    return events


def valid_a(baseline, outcome):
    return bootfault.stable_payload(baseline) == bootfault.stable_payload(outcome)


class Lab(Observer):
    def view(self, role, overlay):
        return (self.folder / overlay / (role + ".qcow2"), "qcow2") if overlay else (
            self.folder / (role + ".img"), "raw")

    def maintenance(self, phase, overlay=None):
        self.save("maint-" + phase)
        print("maintenance", phase, flush=True)
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "2048",
               "-smp", "2", "-nodefaults", "-no-reboot", "-nic", "none", "-display", "none",
               "-serial", "stdio", "-smbios", "type=1,manufacturer=QEMU,product=MingTreeQA",
               "-kernel", self.folder / "kernel", "-initrd", self.folder / "initrd"]
        for role in ("controller", "target", "boot"):
            attach(cmd, role, *self.view(role, overlay))
        cmd += ["-append", " ".join([*KARGS, "init=/init", f"ming.phase={phase}"])]
        rc, cut, lines = collect(cmd, phase, 135)
        self.data["transcripts"][str(overlay) + "-" + phase] = "\n".join(lines[-45:])
        self.save("maint-result-" + phase)
        if phase in ("pre", "post"):
            require(cut and rc == -9, "no verified loader transaction interruption")
            return {}
        require(rc == 0 and "MING_DONE " + phase in lines, "maintenance error")
        return read_events(lines)

    def boot(self, phase, release, overlay=None):
        self.save("firmware-" + phase)
        print("firmware", phase, overlay, flush=True)
        cmd = boot_command(self.folder)
        drive = cmd.index("-drive")
        cmd = cmd[:drive] + cmd[drive + 4:]  # Replace the old single root device.
        cd = cmd.index("-drive")
        head, tail = cmd[:cd], cmd[cd:]
        for role in ("target", "boot"):
            attach(head, role, *self.view(role, overlay))
        rc, cut, lines = collect(head + tail, "firmware", 85)
        self.data["transcripts"][str(overlay) + "-firmware-" + phase] = "\n".join(lines[-80:])
        self.save("firmware-result-" + phase)
        require(rc == 0 and not cut, "GRUB/KVM failed")
        result, = observe("\n".join(lines), [(phase, release, "default")])
        self.data["boots"].append(dict(scenario=overlay or "baseline", **result))
        return result

    def fork(self, name):
        place = self.folder / name
        place.mkdir(mode=0o700)
        for role in SERIALS:
            output = place / (role + ".qcow2")
            subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw",
                            "-b", self.folder / (role + ".img"), output], check=True, timeout=10)

    def run(self):
        self.data.update(scope="KVM GRUB BIOS on genuine separate ext4 /boot; controlled OSTree BLS cut",
                         ext4_boot_separate=True, boot_method="GRUB optical selector",
                         grub=True, trials={}, transcripts={})
        seen = self.maintenance("seed")
        a, b = [Release(**seen["pinned"][key]) for key in ("a", "b")]
        self.data["pins"] = dict(a=a.checksum, b=b.checksum)
        self.boot("first", a)
        receipt = self.maintenance("baseline")["baseline"]
        baseline = receipt["state"]
        require(receipt["fsck"] and baseline["entries"] == [a.checksum], "invalid preserved A")
        self.data["baseline"] = baseline
        for name in ("pressure", "pre", "post"):
            self.fork(name)
            fault = self.maintenance(name, name)
            boot = self.boot("recover", a, name)
            audit = self.maintenance("audit", name)["audit"]
            state = audit["state"]
            require(audit["fsck"] and audit["no_pending_trial"] and valid_a(baseline, state),
                    "the original artifacts, owner or configuration changed")
            require(boot["files"] == {key: item["digest"] for key, item in baseline["files"].items()},
                    "cold A did not see the original owner payload")
            if name == "pressure":
                require(fault["pressure"]["kernel_enospc"] and fault["pressure"]["preserved"]
                        and state == baseline, "capacity pressure not proven")
            elif name == "pre":
                require(state == baseline, "BLS became active before its commit")
            else:
                if state["loader"] == baseline["loader"]:
                    require(state["entries"] == [a.checksum], "partial previous BLS set")
                else:
                    require(state["entries"] == [a.checksum, b.checksum], "incomplete new BLS set")
            self.data["trials"][name] = dict(fault=fault, check=audit, cold_A=boot,
                                             interrupted=(name != "pressure"))
            self.save("verified-" + name)
        self.data["passed"] = True
        self.save("verified")


if __name__ == "__main__":
    temp = Path("/home/runner/work/_temp")
    require(os.geteuid() != 0 and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == BRANCH
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and socket.if_nameindex() == [(1, "lo")] and Path("/dev/kvm").is_char_device(),
            "requires network-isolated hosted KVM test")
    Lab(temp / "tree2701", temp / "tree2701-report/report.json").run()
