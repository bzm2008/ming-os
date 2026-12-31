"""Unprivileged, network-isolated KVM observer. Only its JSON report may leave CI."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading

from ostree_deploy import KARGS, LINK, Release, require, sha256


def content(value):
    return hashlib.sha256(value.encode()).hexdigest()


def verify_boot(lines, phase, release):
    require("MING_PREPARE_OK" in lines and "MING_PREPARE_FAILED" not in lines,
            "missing native prepare-root")
    mounted = [row for row in lines if row.startswith("MING_MOUNT ")]
    require(mounted == [f"MING_MOUNT {phase} {release.sequence} {release.checksum}"], "wrong boot")
    healthy = [row for row in lines if row.startswith(("MING_HEALTHY ", "MING_UNHEALTHY "))]
    if phase == "failed":
        require(healthy == ["MING_UNHEALTHY failed"], "failure injection missed")
        return {}
    require(healthy == ["MING_HEALTHY " + phase], "no health acknowledgement")
    files = {}
    for line in lines:
        if line.startswith("MING_FILE "):
            _, name, digest, path = line.split()
            require(name == phase, "wrong state observation")
            files[path] = digest
    expected = {"before.txt": content("owner-before"), "state.json": content('{"dock":"three"}')}
    if phase in ("trial", "rollback", "return"):
        expected.update({"after.txt": content("owner-after"), "state.json": content('{"dock":"unified"}')})
    require(files == expected, "data or application state hash mismatch")
    return files


def compare(initial, incremental, fresh, baseline, updated):
    old = set(initial["object_paths"])
    new = set(incremental["object_paths"])
    full = set(fresh["object_paths"])
    require(0 < incremental["body_bytes"] < fresh["body_bytes"], "no measured transfer saving")
    require(not (old & new) and len(old & full) > 1, "unchanged objects transferred")
    require(0 < updated["repo_bytes"] - baseline["repo_bytes"] < baseline["repo_bytes"],
            "no measured disk reuse")
    return dict(shared_download_objects=len(old & full),
                saved_body_bytes=fresh["body_bytes"] - incremental["body_bytes"],
                repo_growth_bytes=updated["repo_bytes"] - baseline["repo_bytes"],
                sysroot_growth_bytes=updated["sysroot_bytes"] - baseline["sysroot_bytes"])


class Observer:
    def __init__(self, folder, report):
        self.folder = folder
        self.report = report
        self.events = {}
        self.data = dict(passed=False, source=os.environ["GITHUB_SHA"],
                         run_id=os.environ["GITHUB_RUN_ID"], versions=(folder / "versions").read_text(),
                         scope="Debian 13 synthetic deployments, direct kernel, BLS selected by KVM observer",
                         physical=False, ming_desktop=False, grub=False, secure_boot=False,
                         production=False, boots=[], events=[])
        for name in ("target.img", "controller.img", "kernel", "initrd", "versions"):
            path = folder / name
            require(path.is_file() and path.resolve() == path and path.stat().st_nlink == 1,
                    "unsafe KVM input")
        self.data.update(linux=sha256(folder / "kernel"), initrd=sha256(folder / "initrd"))

    def save(self, step):
        self.data["step"] = step
        tmp = self.report.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2) + "\n")
        os.replace(tmp, self.report)

    def phase(self, name, entry=None, release=None):
        print("KVM", name, flush=True)
        self.save(name)
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "2048",
               "-smp", "2", "-nodefaults", "-no-reboot", "-nic", "none", "-display", "none",
               "-serial", "stdio", "-smbios", "type=1,manufacturer=QEMU,product=MingTreeQA",
               "-kernel", self.folder / "kernel", "-initrd", self.folder / "initrd"]

        def attach(file, drive, serial):
            cmd.extend(["-drive", f"if=none,id={drive},file={self.folder / file},format=raw,cache=writethrough",
                        "-device", f"virtio-blk-pci,drive={drive},serial={serial}"])

        args = list(KARGS) + [f"ming.phase={name}"]
        if entry:
            require(entry["checksum"] == release.checksum and re.fullmatch(LINK, entry["link"])
                    and all(self.data[k] == entry[k] for k in ("linux", "initrd")), "invalid BLS binding")
            args.append("ostree=" + entry["link"])
        else:
            attach("controller.img", "control", "MINGTREE-CONTROL")
            args.append("init=/init")
        attach("target.img", "target", "MINGTREE-TARGET")
        cmd.extend(["-append", " ".join(args)])
        lines, cut = [], False
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, errors="replace") as vm:
            timer = threading.Timer(200, vm.kill)
            timer.start()
            try:
                for raw in vm.stdout:
                    row = raw.strip()
                    if not row:
                        continue
                    if len(lines) > 3000 or len(row) > 65536:
                        vm.kill()
                        raise RuntimeError("oversized guest transcript")
                    lines.append(row)
                    if name == "cut" and row == "MING_CUT_READY":
                        vm.kill()
                        cut = True
                rc = vm.wait()
            finally:
                timer.cancel()
        try:
            if name == "cut":
                require(cut and rc == -9, "missing abrupt termination")
                self.data["killed_mid_object"] = True
                return
            require(rc == 0, "QEMU did not exit normally")
            if entry:
                files = verify_boot(lines, name, release)
                self.data["boots"].append(dict(phase=name, commit=release.checksum, link=entry["link"],
                                               files=files, healthy=name != "failed"))
                return
            for row in lines:
                if row.startswith("MING_EVENT "):
                    event = json.loads(row[len("MING_EVENT "):])
                    self.events[event["kind"]] = event
                    self.data["events"].append(event)
            require("MING_DONE " + name in lines, "maintenance phase failed")
        except Exception:
            print("\n".join(line[:550] for line in lines[-45:] if not line.startswith("MING_EVENT ")),
                  flush=True)
            raise

    def run(self):
        self.phase("seed")
        a, b = [Release(**self.events["pinned"][key]) for key in ("a", "b")]
        a.validate(None)
        b.validate(a)
        first, = self.events["baseline"]["entries"]
        self.phase("first", first, a)
        self.phase("cut")
        self.phase("recover", first, a)
        self.phase("update")
        old, trial = self.events["updated"]["entries"]
        rejected = [e["mode"] for e in self.data["events"] if e["kind"] == "rejected"]
        require(rejected == ["wrong-key", "summary", "disconnect", "corrupt"], "missing refusal evidence")
        self.data["measurement"] = compare(*(self.events[key] for key in
                                              ("initial", "incremental", "fresh", "baseline", "updated")))
        # One-shot trial only. Failure leaves the actual default BLS entry unchanged.
        self.phase("failed", trial, b)
        self.phase("fallback", old, a)
        self.phase("trial", trial, b)
        self.phase("promote")
        new, previous = self.events["promoted"]["entries"]
        self.phase("rollback", previous, a)
        self.phase("return", new, b)
        self.data["passed"] = True
        self.save("verified")


if __name__ == "__main__":
    temp = Path("/home/runner/work/_temp")
    require(os.geteuid() != 0 and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-0-1"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and socket.if_nameindex() == [(1, "lo")] and Path("/dev/kvm").is_char_device(),
            "requires network-isolated hosted KVM")
    Observer(temp / "tree2701", temp / "tree2701-report/report.json").run()
