"""Single same-job, sealed 27.0.2 BIOS Files lane. No artifact download or other QA modes."""
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "vm27"))
import run
import storage_files2702 as lab
from storage_gui_host import ORDER

HASH_PHASES = ("before", "after-live", "after-install", "hot-unplug", "hot-replug", "gui", "final")
JSON = {
    "build", "live-media", "installed-media", "storage-returned-media", "owner-handoff",
    "storage-install-target", "storage-boot-selection", "storage-summary", "storage-partition-fixtures",
    "storage-nvme-guard", "storage-discovery-first", "storage-discovery-restart", "storage-gui",
    "storage-gui-progress", "storage-gui-stages", "storage-gui-failure", "storage-terminal-status",
    *("storage-" + phase + "-hashes" for phase in HASH_PHASES),
}
PNG = {
    "layout", "summary", "finished", "storage-before-install", "storage-after-discovery", "storage-unselected",
    "storage-gui-desktop", "storage-gui-rejoined", "storage-gui-locked", "storage-gui-dirty",
    "storage-gui-ntfs", "storage-gui-vfat", "storage-gui-editor", "storage-gui-back", "storage-gui-exfat",
    "storage-gui-sata", "storage-gui-writer-welcome", "storage-gui-writer-after-welcome",
}
OUTPUT = lab.TEMP / "storage2702"
OLD_GATE = HERE.parent / "storage2701" / "verify.py"


def gate(rows, build):
    # The complete 27.0.1 owner/target/GUI/content test is still required.
    verify = runpy.run_path(str(OLD_GATE))
    target = verify["gate"](rows, "files", "bios")
    lab.require(rows("build") == build and target in ("/dev/vda", "/dev/vdb"))
    chosen = rows("storage-install-target")
    loader = rows("storage-boot-selection")
    lab.require(chosen["size_gib"] == 48 and chosen["other_drives_readonly"] is True
                and loader["firmware"] == "bios" and loader["reviewed_before_installation"] is True
                and loader["loader_targets"] == [target] and loader["matching_reads"] >= 2
                and rows("storage-summary")["observed"] == [target])
    original = rows("storage-before-hashes")["original"]
    lab.require(all(re.fullmatch("[a-f0-9]{64}", digest) for digest in original.values())
                and len(set(original.values())) == 3)
    for phase in HASH_PHASES:
        proof = rows("storage-" + phase + "-hashes")
        lab.require(proof["unchanged"] is True and proof["actual"] == proof["original"] == original)
    guard = rows("storage-nvme-guard")
    verify["require_flags"](guard, "qmp_read_only whole_disk_hash_verified exfat_vfs_read_only after_hash_verified")
    lab.require(guard["physical_media"] is False and type(guard["guest_namespace_ro"]) is bool
                and guard["whole_disk_sha256"] == original["legacy"])
    diagnostic = rows("storage-partition-fixtures")
    lab.require(diagnostic["assembled_readback"] is True and diagnostic["signature_only"] is True
                and diagnostic["real_encrypted_data"] is False and diagnostic["suspended_memory"] is False
                and not any(v & 1 for v in diagnostic["clean_volume_flags"])
                and all(v & 1 for v in diagnostic["dirty_volume_flags"])
                and len(diagnostic["clean_volume_flags"]) == len(diagnostic["dirty_volume_flags"]) == 2)
    lab.require(tuple(rows("storage-gui-progress")) == ORDER)
    for phase in ("live", "installed", "storage-returned"):
        drives = {"disposable.qcow2": ("qcow2", False), **{name+".raw": ("raw", True) for name in original}}
        if phase == "live":
            drives["ming-os-27.0.2-amd64.iso"] = ("raw", True)
        if phase == "storage-returned":
            drives["data.raw"] = ("raw", False)
        media = rows(phase + "-media")
        lab.require(media["phase"] == phase and media["network"] == "none" and media["firmware"] == "bios"
                    and media["memory_mib"] == 4096 and len(media["drives"]) == len(drives)
                    and {d["name"] for d in media["drives"]} == drives.keys())
        for d in media["drives"]:
            kind, ro = drives[d["name"]]
            lab.require(d["type"] == kind and d["readonly"] is ro)
    return target


def read(path, max_size):
    info = path.lstat()
    lab.require(path.resolve(strict=True) == path and path.is_file() and info.st_nlink == 1
                and info.st_uid == os.geteuid() and not info.st_mode & 0o022 and 0 < info.st_size <= max_size)
    return path.read_bytes()


def collect(frames, output):
    # Authentication screens, terminal input, serial logs, scratch disks and
    # unknown future filenames stay in the private temporary directory.
    for name, limit in [(name + ".json", 1024**2) for name in sorted(JSON)] + [
            (name + ".png", 8*1024**2) for name in sorted(PNG)]:
        source = frames / name
        if not source.exists():
            continue
        data = read(source, limit)
        if name.endswith(".json"):
            json.loads(data)
        else:
            lab.require(data.startswith(b"\x89PNG\r\n\x1a\n"))
        with (output / name).open("xb") as stream:
            stream.write(data)
            os.fchmod(stream.fileno(), 0o644)


def main():
    lab.require(len(sys.argv) == 1)
    build = lab.media()
    os.umask(0o022)
    OUTPUT.mkdir(mode=0o755)
    lab.require(OUTPUT.resolve(strict=True) == OUTPUT and OUTPUT.lstat().st_uid == 0)
    OUTPUT.chmod(0o755)
    verdict = dict(passed=False, firmware="bios", probe="files", memory_mib=4096,
                   version=build["version"], commit=build["source_commit"], build_id=build["build_id"],
                   image_run=os.environ["GITHUB_RUN_ID"], attempt=os.environ["GITHUB_RUN_ATTEMPT"],
                   sha256=build["iso_sha256"], size=build["iso_size"], synthetic_only=True,
                   physical_hardware=False, writable_cow_test=False, network="none")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ming-files-") as folder:
        frames = Path(folder) / "frames"
        os.environ["HOME"] = folder
        sys.argv = [run.__file__, str(lab.MEDIA), str(frames), "bios", "--memory", "4096", "--storage-check"]
        try:
            try:
                run.main()
            finally:
                collect(frames, OUTPUT)
            lab.require(read(frames / "passed.txt", 512).startswith(b"Installed Ming Files,"))
            lab.require(lab.host() == build)
            target = gate(lambda name: json.loads(read(OUTPUT / (name + ".json"), 1024**2)), build)
            for name in ("layout", "summary", "finished", "storage-gui-editor", "storage-gui-back"):
                lab.require((OUTPUT / (name + ".png")).is_file())
            verdict.update(target=target, passed=True)
        except Exception as exc:
            verdict.update(error=type(exc).__name__, locations=[
                f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)])
            raise SystemExit("Private Files acceptance failed; see bounded receipts") from None
        finally:
            with (OUTPUT / "storage-verdict.json").open("x") as stream:
                json.dump(verdict, stream, indent=2)
                os.fchmod(stream.fileno(), 0o644)


if __name__ == "__main__":
    main()
