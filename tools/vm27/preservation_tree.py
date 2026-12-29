"""Independently bind the read-only tree boots to the signed old and pinned new ISO roots."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import preservation_pin as pin

MARKERS = ("etc/ming-os-build.json", "usr/bin/ming-wm", "usr/local/bin/ming-files")
ORDER = (("first", "alpha"), ("upgrade", "beta"), ("return", "alpha"), ("reentry", "beta"))


def reference(image):
    def run(*args):
        return subprocess.check_output(args, timeout=120, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

    listing = run("xorriso", "-no_rc", "-indev", image, "-find", "/live/filesystem.squashfs",
                  "-exec", "report_lba", "--")
    (index, lba), = re.findall(rb"File data lba:\s*(\d+)\s*,\s*(\d+)\s*,", listing)
    assert index == b"0" and 0 < int(lba)*2048 < image.stat().st_size
    root = {}
    for name in MARKERS:
        data = subprocess.check_output(["unsquashfs", "-offset", str(int(lba)*2048), "-no-progress",
                                       "-strict-errors", "-cat", image, name],
                                      stdin=subprocess.DEVNULL, timeout=90)
        assert data
        root[name] = hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory(prefix="tree-original-", dir="/tmp") as directory:
        kernel = Path(directory) / "original-kernel"
        run("xorriso", "-no_rc", "-osirrox", "on", "-indev", image, "-extract", "/live/vmlinuz", kernel)
        assert kernel.is_file() and not kernel.is_symlink()
        with kernel.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(kernel=digest, root_sha256=root)


def verify(data, boots, sums, original):
    assert data["scope"] == "full-root" and data["repo_mode"] == "bare"
    assert all(data["verified"][key] is True for key in ("signatures", "fsck", "parent", "checkouts"))
    assert data["alpha"]["parent"] is None and data["beta"]["parent"] == data["alpha"]["commit"]
    assert data["alpha"]["commit"] != data["beta"]["commit"] and data["shared_regular_paths"] > 0
    assert data["production_ota"] is False and data["native_ostree_admin"] is False
    assert boots["mode"] == "isolated-direct-kernel-squashfs"
    assert all(boots[key] is False for key in ("same_physical_install", "persistent_home",
                                               "native_ostree_admin", "iso_replaced"))
    assert sums["trees.iso"] == boots["transport_sha256"]
    assert len(boots["starts"]) == len(ORDER)
    for row, (phase, alias) in zip(boots["starts"], ORDER):
        root = data[alias]
        raw = original[alias]
        assert root["signature_verified"] is True and root["checkout_verified"] is True
        assert root["identity"]["iso_sha256"] == raw["iso_sha256"] == row["iso_sha256"] != sums["trees.iso"]
        assert row["deployment"] == alias and row["phase"] == phase and row["commit"] == root["commit"]
        assert row["root_sha256"] == raw["root_sha256"] and sums[alias + "-kernel"] == raw["kernel"]
        assert row["kvm"] is True and row["readonly"] is True and row["network"] is False
        assert row["disks"] == 1 and row["files_opened"] is True
    return dict(passed=True, signed_full_checkout=True, booted_checked_out_content=True,
                alternate_initramfs=True, original_kernel=True, persistent_home=False,
                installed_bootloader=False, native_ostree_admin=False, production_signed=False,
                sequence=["C04", "candidate", "C04", "candidate"], original=original)


def main():
    import socket
    folder = Path("/home/runner/work/_temp")
    if not (__debug__ and os.geteuid() != 0 and sys.platform == "linux"
            and socket.if_nameindex() == [(1, "lo")] and not Path("/proc/self/net/route").read_text().splitlines()[1:]
            and os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_TEMP") == str(folder)
            and os.getenv("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.getenv("GITHUB_REF") == "refs/heads/codex/ming-os-27-release"):
        raise SystemExit("requires a non-root offline release runner")
    bundle = folder / "boot-bundle"
    out = folder / "tree-observation"
    assert (out / "passed.txt").is_file()
    data = json.loads((bundle / "compose.json").read_bytes())
    boots = json.loads((out / "observations.json").read_bytes())
    sums = {row.split()[1]: row.split()[0] for row in (bundle / "SHA256SUMS").read_text().splitlines()}
    original = {}
    for alias, name, pinning in (("alpha", "c04", pin.C04), ("beta", "candidate", pin.request())):
        image, info = pin.media(folder / name, pinning)
        original[alias] = dict(reference(image), iso_sha256=info["iso_sha256"], source=info["source_commit"],
                               build_id=info["build_id"], version=info["version"])
        assert data[alias]["identity"]["build_id"] == info["build_id"]
    result = verify(data, boots, sums, original)
    with (out / "verified.json").open("x") as stream:
        json.dump(result, stream, indent=2)


if __name__ == "__main__":
    main()
