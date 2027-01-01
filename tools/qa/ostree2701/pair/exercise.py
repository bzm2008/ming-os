"""Disconnected native two-release transfer and deployment, without a product boot."""
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import time

from compose import make_key
from compose_pair import LAB, SOURCE, build, repo, run, used
from pins import PRIVATE_REF, read_pins, require, verify
from receiver import DEST, deployed, enroll, entries, initialize, install, pull, switch
from transport import savings

REPORT = Path("/out/report.json")
START = time.monotonic()


def checkpoint(report, stage):
    report["stage"] = stage
    report["elapsed_seconds"] = round(time.monotonic() - START, 2)
    report["available_bytes"] = shutil.disk_usage(LAB).free
    tmp = REPORT.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2) + "\n")
    tmp.replace(REPORT)
    print("Pair:", stage, report["elapsed_seconds"], report["available_bytes"], flush=True)


def compose(report, key, fingerprint):
    signer = ["--gpg-sign=" + fingerprint, "--gpg-homedir=" + str(key)]
    repo(SOURCE, "init", "--mode=archive")
    pins = read_pins()
    for side in ("old", "new"):
        checkpoint(report, "identify-" + side)
        image, receipt = verify(Path("/media") / side, side, pins[side])
        checkpoint(report, "compose-" + side)
        parent = report["old"]["commit"] if side == "new" else None
        report[side] = build(image, receipt, side, signer, parent)
    require(report["old"]["usr"]["manifest_sha256"] != report["new"]["usr"]["manifest_sha256"],
            "unchanged version content")
    checkpoint(report, "sign-summary")
    repo(SOURCE, "summary", "--update", *signer)
    repo(SOURCE, "fsck", "--quiet")
    report["origin_fsck"] = True


def cold(report, trusted, other):
    # Independent, fresh bare receivers. Delete each temporary directory before
    # measuring the next; no copy of the deployed receiver is rolled back.
    for mode in ("wrong-key", "summary", "fresh"):
        checkpoint(report, mode)
        with tempfile.TemporaryDirectory(dir=LAB, prefix="control-") as temp:
            folder = Path(temp) / "repo"
            repo(folder, "init", "--mode=bare")
            enroll(folder, other if mode == "wrong-key" else trusted)
            result = pull(folder, "new", report["new"], mode)
            if mode == "fresh":
                report["cold_repo_bytes"] = used(folder)
                report["cold"] = result.summary()
                return result
            report["negative"].append(result)


def exercise(report, trusted, other):
    old, new = report["old"], report["new"]
    full = cold(report, trusted, other)
    checkpoint(report, "pull-old")
    initialize(trusted)
    initial = pull(DEST, "old", old, "old")
    report["initial"] = initial.summary()
    checkpoint(report, "deploy-old")
    before = report["baseline"] = install(old)
    for mode in ("interrupt", "damage"):
        checkpoint(report, mode)
        result = pull(DEST, "new", new, mode)
        require(entries([old]) == before["entries"], "failure changed the default")
        report["negative"].append(dict(result, old_selection_intact=True))
    checkpoint(report, "pull-new")
    later = pull(DEST, "new", new, "incremental")
    report["incremental"] = later.summary()
    report["measurement"] = savings(initial, later, full)
    checkpoint(report, "deploy-new")
    after = report["trial"] = install(new, previous=old)
    delta = after["repo_bytes"] - before["repo_bytes"]
    require(0 < delta < report["cold_repo_bytes"], "no measured disk reuse")
    shared = []
    for path in ("usr/bin/bash", "usr/bin/env", "usr/bin/ls", "usr/bin/python3", "usr/bin/grep",
                 "usr/local/bin/ming-files", "usr/bin/ming-session", "usr/lib/systemd/systemd"):
        a, b = [deployed(tree) / path for tree in (old, new)]
        if not a.is_symlink() and not b.is_symlink() and a.is_file() and b.is_file() and a.samefile(b):
            shared.append(path)
    require(shared, "no hard-linked program among inspected files")
    report["measurement"].update(repo_growth_bytes=delta,
                                 avoided_repo_bytes=report["cold_repo_bytes"] - delta,
                                 sysroot_growth_bytes=after["sysroot_bytes"] - before["sysroot_bytes"],
                                 shared_inode_examples=shared)
    for label, left, right in (("promoted", old, new), ("rollback", new, old), ("reentry", old, new)):
        checkpoint(report, label)
        report[label] = switch(left, right)
    repo(DEST, "fsck", "--quiet")
    report.update(passed=True, receiver_fsck=True)
    checkpoint(report, "verified")


def main():
    require(os.geteuid() == 0 and Path("/.dockerenv").is_file() and list(LAB.iterdir()) == []
            and os.environ.get("CI_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("CI_REF") in ("refs/heads/codex/ming-os-27-0-1", PRIVATE_REF)
            and socket.if_nameindex() == [(1, "lo")] and not REPORT.exists(),
            "requires the isolated hosted CI container")
    report = dict(scope="pinned release usr+opt and three vendor defaults; native offline sysroot",
                  qa_source=os.environ["CI_SHA"], qa_run=os.environ["CI_RUN"],
                  ostree=run("ostree", "--version"), negative=[], passed=False,
                  persistent_user_upgrade=False, native_vm_boot=False, secure_boot=False,
                  complete_root=False, production_signed=False, production_update=False,
                  transport="loopback HTTP; successful bodies only; static deltas disabled")
    checkpoint(report, "prepare")
    with tempfile.TemporaryDirectory() as good, tempfile.TemporaryDirectory() as bad:
        trusted, other = Path(good), Path(bad)
        report["fingerprint"] = make_key(trusted)
        require(make_key(other) != report["fingerprint"], "test keys collided")
        compose(report, trusted, report["fingerprint"])
        for folder in (trusted, other):
            run("gpgconf", "--homedir", folder, "--kill", "all")
        exercise(report, trusted / "public.gpg", other / "public.gpg")


if __name__ == "__main__":
    main()
