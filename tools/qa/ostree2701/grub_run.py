"""Observe Debian GRUB without sending a kernel, command line, phase or key."""
import os
from pathlib import Path
import re
import socket
import subprocess

from ostree_deploy import Release, require, sha256
from run import Observer, compare, verify_boot

CAPACITY_BRANCH = "refs/heads/dot/2702-ostree-20261231"


def boot_command(folder):
    return ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "2048",
            "-smp", "2", "-nodefaults", "-nic", "none", "-display", "none", "-serial", "stdio",
            "-smbios", "type=1,manufacturer=QEMU,product=MingTreeQA",
            "-drive", f"if=none,id=target,file={folder / 'target.img'},format=raw,cache=writethrough",
            "-device", "virtio-blk-pci,drive=target,serial=MINGTREE-TARGET",
            "-drive", f"if=none,id=cd,file={folder / 'selector.iso'},media=cdrom,format=raw,readonly=on",
            "-device", "ide-cd,drive=cd,bus=ide.0", "-boot", "order=d,strict=on"]


def observe(transcript, expected):
    require("MING_GRUB_STOP" not in transcript, "GRUB returned to rescue")
    boots = transcript.split("MING_GRUB_ISO")[1:]
    require(len(boots) == len(expected), "unexpected number of firmware starts")
    results = []
    for text, (phase, release, selector) in zip(boots, expected):
        choices = re.findall(r"MING_GRUB_PICK (once|default) ([0-9a-f]{12})", text)
        require(choices == [(selector, release.checksum[:12])], "wrong firmware selection")
        require(text.count("MING_GRUB_CONSUMED") == (selector == "once"), "one-shot was not cleared")
        files = verify_boot([line.strip() for line in text.splitlines()], phase, release)
        results.append(dict(phase=phase, commit=release.checksum, selector=selector,
                            files=files, healthy=phase != "failed"))
    return results


class GrubObserver(Observer):
    def firmware(self, *expected):
        self.save("bios-" + expected[0][0])
        print("BIOS GRUB", [row[0] for row in expected], flush=True)
        try:
            proc = subprocess.run(boot_command(self.folder), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=95)
            text = proc.stdout.decode(errors="replace")
            require(proc.returncode == 0, "BIOS boot failed")
            results = observe(text, expected)
        except Exception as exc:
            if isinstance(exc, subprocess.TimeoutExpired):
                text = (exc.stdout or b"").decode(errors="replace")
            print(repr(locals().get("text", "")[-3500:]), flush=True)
            raise
        self.data["boots"].extend(results)
        self.data["firmware_sessions"].append([row["phase"] for row in results])

    def run(self):
        iso = self.folder / "selector.iso"
        require(iso.resolve() == iso and iso.is_file() and iso.stat().st_nlink == 1, "invalid ISO")
        self.data.update(scope="Debian 13 synthetic deployments, BIOS GRUB optical bootstrap, disk menu",
                         grub=True, grub_installed_to_disk=False, maintenance_direct_kernel=True,
                         selector_sha256=sha256(iso), firmware_sessions=[])
        self.phase("seed")
        a, b = [Release(**self.events["pinned"][key]) for key in ("a", "b")]
        a.validate(None)
        b.validate(a)
        self.firmware(("first", a, "default"))
        capacity = os.environ["GITHUB_REF"] == CAPACITY_BRANCH
        if capacity:
            from capacity import validate_capacity
            self.phase("capacity")
            pressure, audit = validate_capacity(self.data["events"], a.checksum)
            preflight = self.events["preflight"]
            require([event["preflight"] for event in pressure] == ["blocks", "inodes"]
                    and preflight["separate_budget_refused"] is True
                    and preflight["mount_replacement_refused"] is True
                    and len(preflight["shared"]) == len(audit["recovered_preflight"]) == 1
                    and len(preflight["separate"]) == 2, "unverified native preflight")
            self.data["capacity"] = {"pressure": pressure, "audit": audit, "preflight": preflight}
        else:
            self.phase("cut")
        self.firmware(("recover", a, "default"))
        if capacity:
            recovered = self.data["boots"][-1]
            require(recovered["files"] == audit["files"], "post-capacity boot personal data changed")
            self.data["capacity"]["reboot"] = recovered
        self.phase("update")
        rejected = [e["mode"] for e in self.data["events"] if e["kind"] == "rejected"]
        require(rejected == ["wrong-key", "summary", "disconnect", "corrupt"], "missing negative")
        self.data["measurement"] = compare(*(self.events[key] for key in
                                              ("initial", "incremental", "fresh", "baseline", "updated")))
        # No host restart/maintenance/keyboard between either pair of firmware boots.
        self.firmware(("failed", b, "once"), ("fallback", a, "default"))
        self.phase("retry")
        self.firmware(("trial", b, "once"))
        self.phase("promote")
        self.firmware(("rollback", a, "once"), ("return", b, "default"))
        self.phase("audit")
        for stage, default, once in (("seed", a, ""), ("update", a, b.checksum), ("retry", a, b.checksum),
                                     ("promote", b, a.checksum), ("audit", b, "")):
            receipt = self.events["grub-" + stage]
            require(receipt["default"] == default.checksum and receipt["next_entry"] == once,
                    "wrong environment")
            for entry in receipt.get("entries", []):
                require(all(entry[k] == self.data[k] for k in ("linux", "initrd")), "wrong boot assets")
        for phase, expected in (("recover", a), ("fallback", a), ("trial", b), ("return", b)):
            health = self.events["health-" + phase]
            require(health["commit"] == expected.checksum and health["next_entry"] == "", "stale health")
        require(self.events["grub-audit"]["repo_fsck"] is True, "missing final fsck")
        self.data["passed"] = True
        self.save("verified")


if __name__ == "__main__":
    temp = Path("/home/runner/work/_temp")
    require(os.geteuid() != 0 and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") in ("refs/heads/codex/ming-os-27-0-1", CAPACITY_BRANCH)
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and socket.if_nameindex() == [(1, "lo")] and Path("/dev/kvm").is_char_device(),
            "requires network-isolated hosted KVM")
    GrubObserver(temp / "tree2701", temp / "tree2701-report/report.json").run()
