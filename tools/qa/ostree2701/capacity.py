"""Scoped filesystem exhaustion in the detached, synthetic OSTree KVM only."""
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from dataclasses import replace

from ostree_deploy import (HEX, REF, REMOTE, OfflineSysroot, Refused, require,
                           require_maintenance_guest, run, sha256)
from preflight import Need, inspect_and_account, inspect_dir

MIB = 1024**2
TARGET_BYTES = 256*MIB
TARGET_INODES = 4608


def space(path):
    info = os.statvfs(path)
    return {"bytes": info.f_bavail * info.f_frsize, "inodes": info.f_ffree}


def validate_capacity(events, original):
    """Require actual pressure, correct failure and unchanged state, not a green exit alone."""
    attempts = [r for r in events if r["kind"] == "capacity-pressure"]
    audits = [r for r in events if r["kind"] == "capacity-audit"]
    require([r["mode"] for r in attempts] == ["blocks", "inodes"] and len(audits) == 1,
            "missing or unordered capacity evidence")
    blocks, inodes = attempts
    require(blocks["outcome"] == "reserve" and 0 < blocks["free"]["bytes"] <= 2*MIB
            and blocks["free"]["inodes"] > 0 and blocks["kernel_enospc"] is False,
            "not a genuine block-reserve refusal")
    require(inodes["outcome"] == "enospc" and inodes["free"]["bytes"] >= 64*MIB
            and inodes["free"]["inodes"] == 0 and inodes["kernel_enospc"] is True,
            "not a genuine inode ENOSPC refusal")
    for attempt in attempts:
        hashes = attempt["preserved"]
        require(type(attempt["exit_code"]) is int and attempt["exit_code"] > 0
                and attempt["original"] == original and len(hashes) == 3
                and len(set(hashes)) == 1 and re.fullmatch(HEX, hashes[0]),
                "original ref, boot or personal state changed")
    audit, = audits
    require(blocks["preserved"] == inodes["preserved"]
            and audit["original"] == original and audit["repo_fsck"] is True
            and audit["reserve_unchanged"] is True and audit["free"]["bytes"] >= 64*MIB
            and audit["free"]["inodes"] > 0
            and set(audit["files"]) == {"before.txt", "state.json"}
            and all(re.fullmatch(HEX, digest) for digest in audit["files"].values()),
            "missing recovery, retained pressure or repo audit")
    return attempts, audit


class ObservableSysroot(OfflineSysroot):
    def command(self, *args):
        if args[0] == "pull":
            # Same exact libostree command and options used by stage(); keep
            # its C-locale diagnostic to distinguish the intended failures.
            return subprocess.check_output(("ostree", "--repo=" + str(self.repo), *args),
                                           timeout=100, stdin=subprocess.DEVNULL,
                                           stderr=subprocess.PIPE, universal_newlines=True).strip()
        return super().command(*args)


def fill_blocks(folder):
    remaining = space(folder)["bytes"] - 2*MIB
    require(64*MIB <= remaining < TARGET_BYTES, "unexpected capacity target")
    zero = bytes(MIB)
    with (folder / "allocated").open("xb", buffering=0) as out:
        while remaining:
            written = out.write(zero[:min(remaining, MIB)])
            require(written > 0, "no allocation progress")
            remaining -= written
        os.fsync(out.fileno())
    return False


def fill_inodes(folder):
    count = space(folder)["inodes"]
    require(1 < count <= TARGET_INODES, "unexpected inode target")
    for i in range(count):
        with (folder / f"allocation-{i}").open("xb"):
            pass
    # Keep >64 MiB free for the block check to pass; the device must
    # independently refuse a real file creation with ENOSPC.
    try:
        with (folder / "must-fail").open("xb"):
            pass
    except OSError as exc:
        require(exc.errno == errno.ENOSPC, "inode witness failed for another reason")
        return True
    raise RuntimeError("file creation did not hit ENOSPC")


def snapshot(sysroot, original):
    root = sysroot.root
    old, = sysroot.entries()
    require(old["checksum"] == original and
            sysroot.command("rev-parse", REMOTE + ":" + REF) == original,
            "capacity attempt changed ref or default")
    checkout = (root / old["link"][1:]).resolve(strict=True)
    home = root / "ostree/deploy/ming/var/home/owner"
    files = {}
    for name in ("before.txt", "state.json"):
        file = home / name
        st = file.stat()
        require(file.resolve() == file and file.is_file() and st.st_uid == st.st_gid == 1000
                and st.st_mode & 0o777 == 0o600, "personal file identity changed")
        files[name] = sha256(file)
    state = {"entry": old, "files": files, "checkout": checkout.name,
             "grub": [sha256(root / "boot/grub" / name) for name in ("ming.cfg", "grubenv")],
             "bls": sorted(sha256(path) for path in (root / "boot/loader/entries").glob("*.conf")),
             "local_config": sha256(checkout / "etc/site"),
             "oobe": sha256(root / "ostree/deploy/ming/var/lib/ming/oobe")}
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest(), files


def must_refuse(action, reason):
    try:
        action()
    except Refused as exc:
        require(reason in str(exc), "capacity preflight rejected for an unexpected reason")
        return
    raise RuntimeError("capacity preflight accepted " + reason)


def capacity_entry(sysroot, emit):
    """Use the read-only future planner on real Linux mount descriptors in this guest."""
    root = sysroot.root
    running = Path("/")
    active, inactive = [(path, inspect_dir(path).volume) for path in (running, root)]
    paths = {"repo": sysroot.repo, "deploy": root / "ostree/deploy", "boot": root / "boot"}
    pins = {role: inspect_dir(path).volume for role, path in paths.items()}
    needs = {"repo": Need(8*MIB, 16, 4*MIB, 4), "deploy": Need(12*MIB, 32, 2*MIB, 4),
             "boot": Need(6*MIB, 8, MIB, 4)}

    def plan():
        return inspect_and_account(active, inactive, paths, pins, needs)

    shared = plan()
    require(len(shared) == 1, "expected boot and standby to share this fixture's disk")
    # This is an independent small Linux filesystem, not a bootable /boot
    # image. Never mount it over the real readback or the guest's disk.
    with tempfile.TemporaryDirectory(dir="/lab", prefix=".ming-plan-boot-") as tmp:
        boot = Path(tmp)
        run("mount", "-t", "tmpfs", "-o", "size=4m,nr_inodes=64,mode=0700,nodev,nosuid,noexec",
            "ming-qa-plan", boot)
        try:
            other = inspect_dir(boot).volume
            split_paths = {**paths, "boot": boot}
            split_pins = {**pins, "boot": other}
            split_needs = {**needs, "boot": replace(needs["boot"], bytes=MIB)}
            split = inspect_and_account(active, inactive, split_paths, split_pins, split_needs)
            require(len(split) == 2 and other.device != inactive[1].device, "independent mount missing")
            must_refuse(lambda: inspect_and_account(active, inactive, split_paths, split_pins, needs),
                        "insufficient free blocks")
        finally:
            run("umount", boot)
        must_refuse(lambda: inspect_and_account(active, inactive, split_paths, split_pins, split_needs),
                    "unexpected or read-only mount")
    emit("preflight", shared=shared, separate=split, boot_probe="bounded-tmpfs",
         separate_budget_refused=True, mount_replacement_refused=True)
    return plan

def exercise(root, previous, target, origin, emit):
    require_maintenance_guest(root)
    stat = os.statvfs(root)
    require(200*MIB < stat.f_blocks * stat.f_frsize <= TARGET_BYTES
            and 2048 <= stat.f_files <= TARGET_INODES, "not the bounded capacity disk")
    sysroot = ObservableSysroot(root)
    baseline, files = snapshot(sysroot, previous.checksum)
    config_sha = sha256(sysroot.repo / "config")
    preflight = capacity_entry(sysroot, emit)
    for mode, fill, diagnostic in (
            ("blocks", fill_blocks, r"min-free-space-(?:percent|size)"),
            ("inodes", fill_inodes, r"No space left on device")):
        print("MING_CAPACITY_START " + mode, flush=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".ming-capacity-") as tmp:
            kernel_enospc = fill(Path(tmp))
            free = space(root)
            problem = "blocks" if mode == "blocks" else "inodes"
            must_refuse(preflight, "insufficient free " + problem)
            try:
                with origin("capacity"):
                    sysroot.stage(target, previous)
            except subprocess.CalledProcessError as exc:
                require(len(exc.cmd) > 2 and exc.cmd[2] == "pull"
                        and re.search(diagnostic, exc.stderr or "", re.I),
                        "unexpected capacity-stage failure: " + str(exc.stderr or "")[-300:])
                code = exc.returncode
            else:
                raise RuntimeError("accepted signed update despite filesystem pressure")
            under_pressure, _ = snapshot(sysroot, previous.checksum)
        after, _ = snapshot(sysroot, previous.checksum)
        require(baseline == under_pressure == after, "did not preserve healthy A")
        emit("capacity-pressure", mode=mode, free=free, kernel_enospc=kernel_enospc,
             exit_code=code, preflight=problem, outcome="reserve" if mode == "blocks" else "enospc",
             original=previous.checksum, preserved=[baseline, under_pressure, after])
    sysroot.command("fsck", "--quiet")
    require(sha256(sysroot.repo / "config") == config_sha, "repository reserve reconfigured")
    emit("capacity-audit", original=previous.checksum, repo_fsck=True, reserve_unchanged=True,
         free=space(root), files=files, recovered_preflight=preflight())
