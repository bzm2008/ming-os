"""Two disjoint QA inputs. Neither path is a delivery or signing interface."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile

import run
import initial_owner
from update_fixture import require

BUILT_2703 = os.environ.get("TEST_BUILT_2703", "0")
BRANCH = "refs/heads/codex/ming-os-27-0-3" if BUILT_2703 == "1" else "refs/heads/codex/ming-os-27-0-2"
PIN = ("52952548523", "5669ed59e2f33d0004cc076e3dfb1892e824be9c",
       "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488)
MODULE = "usr/local/lib/ming-os/calamares/partition/libcalamares_viewmodule_partition.so"


def host_boundary(temp):
    require(BUILT_2703 in ("0", "1") and temp == Path("/home/runner/work/_temp") and temp.resolve(strict=True) == temp and __debug__
            and sys.flags.isolated and sys.platform == "linux" and os.geteuid() == 0
            and os.environ.get("CI") == "true" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os" and os.environ.get("GITHUB_REF") == BRANCH
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and socket.if_nameindex() == [(1, "lo")]
            and os.environ.get("LIBGUESTFS_BACKEND") == "direct" and Path("/dev/kvm").is_char_device()
            and re.fullmatch("[0-9a-f]{40}", os.environ["GITHUB_SHA"])
            and re.fullmatch("[1-9][0-9]+", os.environ["GITHUB_RUN_ID"]), "isolated runner required")


def regular(path):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1,
            "expected regular isolated input")
    return path


def media(temp, mode, *, diagnostic=False):
    host_boundary(temp)
    require(mode in ("remaster", "exact"), "unrecognized media scope")
    exact = mode == "exact"
    require(BUILT_2703 != "1" or exact, "27.0.3 requires the exact same-run ISO")
    require(not (diagnostic and exact), "input lab must not use candidate media")
    source = temp / "media"
    commit = os.environ["GITHUB_SHA"]
    run_id = int(os.environ["GITHUB_RUN_ID"])
    os.environ["CANDIDATE_SHA"] = commit if exact else PIN[1]
    build = json.loads(regular(source / "build.json").read_bytes())
    profile = json.loads(regular(source / "profile.json").read_bytes())
    version = ("27.0.3" if BUILT_2703 == "1" else "27.0.2") if exact else "27.0.1"
    require(build["version"] == version and build["source_commit"] == os.environ["CANDIDATE_SHA"]
            and profile["run"] == (run_id if exact else int(PIN[0])), "media identity does not match this invocation")
    iso = regular(run.verified_iso(source))
    require(initial_owner.detect(iso), "first-owner path unavailable")
    if exact:
        # Bind the installed module and staging calculation to this very optical
        # image, not a remaster or a previous patch's projected squashfs size.
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="ming2702-image-") as scratch:
            root = Path(scratch)
            for file in ("filesystem.size", "filesystem.squashfs"):
                subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                                "/live/" + file, str(root/file)], timeout=120, check=True)
            expanded = int(regular(root/"filesystem.size").read_bytes())
            module = subprocess.check_output(["unsquashfs", "-cat", str(regular(root/"filesystem.squashfs")), MODULE],
                                             timeout=45)
            require(expanded > 0 and module.startswith(b"\x7fELF"), "incomplete candidate")
        record = dict(module_sha256=hashlib.sha256(module).hexdigest(), expanded_bytes=expanded)
    else:
        require(build["iso_sha256"] == PIN[2] and build["iso_size"] == PIN[3], "unexpected 27.0.1 release")
        folder = temp / "floor-remaster"
        record = json.loads(regular(folder / "receipt.json").read_bytes())
        require(record["qa_only"] is True and record["release_authorized"] is False
                and record["base_iso_sha256"] == PIN[2] and record["qa_source"] == commit
                and record["original_efi_kernel_initrd_readback"] is True, "untethered test media")
        if Path(__file__).with_name("accept-request").read_text().startswith("manual-wm-"):
            wm = regular(temp/"wm/ming-wm")
            require(record.get("wm_sha256") == hashlib.sha256(wm.read_bytes()).hexdigest(),
                    "unbound test WM")
        else:
            require(not record.get("wm_sha256"), "unexpected test WM")
        expected_probe = hashlib.sha256(Path(__file__).with_name("probe_guest.py").read_bytes()).hexdigest() if diagnostic else ""
        require(record.get("input_probe_sha256") == expected_probe, "wrong diagnostic media scope")
        iso = regular(folder / "ming-os-27.0.1-amd64.iso")
        with iso.open("rb") as fd:
            require(hashlib.file_digest(fd, "sha256").hexdigest() == record["remastered_sha256"], "wrong remix hash")
        record["expanded_bytes"] = max(record["original_expanded_bytes"], record["remastered_expanded_bytes"])
    record.update(qa_only=True, release_authorized=False, media_scope=mode, qa_run=run_id, qa_source=commit,
                  version=version, embedded_build=build["build_id"], embedded_source=build["source_commit"],
                  source_run=profile["run"], iso_bytes=iso.stat().st_size,
                  iso_sha256=build["iso_sha256"] if exact else record["remastered_sha256"])
    return iso, record


def installed(g, receipt):
    build = json.loads(g.read_file("/etc/ming-os-build.json"))
    require(build["version"] == receipt["version"] and build["source_commit"] == receipt["embedded_source"]
            and build["build_id"] == receipt["embedded_build"]
            and g.checksum("sha256", "/" + MODULE) == receipt["module_sha256"], "installed media identity mismatch")
    if receipt.get("wm_sha256"):
        require(g.checksum("sha256", "/usr/bin/ming-wm") == receipt["wm_sha256"], "wrong installed WM")
    return build["build_id"]
