"""Extract a single authenticated /usr at a time. No block device or host mount."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from compose import inventory
from pins import HEX, REFS, require, sha256

LAB = Path("/lab")
SOURCE = LAB / "origin"
BOOT_FILES = ("vmlinuz", "initrd.img")


def run(*args, timeout=750, combined=False):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=timeout,
                                   stderr=subprocess.STDOUT if combined else None,
                                   universal_newlines=True).strip()


def repo(path, *args):
    return run("ostree", "--repo=" + str(path), *args)


def used(path):
    return int(run("du", "-s", "-B1", path).split()[0])


def offset(image):
    listing = run("xorriso", "-no_rc", "-indev", image, "-find", "/live/filesystem.squashfs",
                  "-exec", "report_lba", "--", combined=True)
    (index, block), = re.findall(r"File data lba:\s*([0-9]+)\s*,\s*([0-9]+)\s*,", listing)
    require(index == "0" and 0 < int(block) * 2048 < image.stat().st_size, "invalid SquashFS extent")
    return int(block) * 2048


def root_from_iso(image, info, stage):
    root = stage / "root"
    opts = ["unsquashfs", "-offset", str(offset(image)), "-strict-errors", "-no-progress"]
    embedded = json.loads(run(*opts, "-cat", image, "etc/ming-os-build.json"))
    require(embedded == {k: v for k, v in info.items() if k not in ("iso_size", "iso_sha256", "run")},
            "unsigned identity substitution")
    require(shutil.disk_usage(LAB).free > 8 * 1024**3, "insufficient ephemeral extraction space")
    run(*opts, "-processors", "3", "-dest", root, image, "usr", "opt", "etc/ming-os-build.json",
        "etc/os-release", "etc/ming-version")
    require((root / "usr").is_dir() and not (root / "usr").is_symlink()
            and not (root / "usr/etc").exists() and json.loads((root / "etc/ming-os-build.json").read_bytes())
            == embedded and (root / "etc/ming-version").read_text().strip() == info["version"],
            "unexpected payload layout")
    require(set(item.name for item in (root / "etc").iterdir())
            == {"ming-os-build.json", "os-release", "ming-version"}, "private local state")
    (root / "etc").rename(root / "usr/etc")
    for name in ("boot", "sysroot", "proc", "dev", "run", "sys", "home", "var", "tmp", "root"):
        (root / name).mkdir()
    for name in ("bin", "sbin", "lib", "lib64", "lib32", "libx32"):
        if (root / "usr" / name).is_dir():
            (root / name).symlink_to("usr/" + name)
    (root / "ostree").symlink_to("sysroot/ostree")
    (root / "tmp").chmod(0o1777)
    (root / "root").chmod(0o700)
    modules, = [p for p in (root / "usr/lib/modules").iterdir() if (p / "modules.dep").is_file()]
    release = modules.name
    require(re.fullmatch(r"[0-9a-zA-Z.+\-]+-amd64", release), "wrong kernel release")
    # Bind the original live assets for BLS layout verification only. They
    # do not contain the installed pilot's prepare-root hook; never boot them.
    run("xorriso", "-no_rc", "-osirrox", "on", "-indev", image,
        "-extract", "/live/vmlinuz", stage / "vmlinuz",
        "-extract", "/live/initrd.img", stage / "initrd.img")
    import hashlib
    pair = hashlib.sha256()
    for name in BOOT_FILES:
        with (stage / name).open("rb") as stream:
            for block in iter(lambda: stream.read(1024**2), b""):
                pair.update(block)
    hashes = [sha256(stage / name) for name in BOOT_FILES]
    (stage / "vmlinuz").rename(root / ("boot/vmlinuz-" + release + "-" + pair.hexdigest()))
    (stage / "initrd.img").rename(root / ("boot/initramfs-" + release + ".img-" + pair.hexdigest()))
    return root, hashes


def build(image, info, side, signer, parent=None):
    with tempfile.TemporaryDirectory(dir=LAB, prefix="extract-") as tmp:
        root, boots = root_from_iso(image, info, Path(tmp))
        manifest = inventory(root / "usr")
        require(manifest.get("regular_files", 0) > 10000, "incomplete usr")
        if (root / "opt").is_dir():
            opt = inventory(root / "opt")
        else:
            opt = None
        identity = {"ming.iso": info["iso_sha256"], "ming.ref": REFS[side],
                    "ming.source": info["source_commit"], "ming.arch": "amd64",
                    "version": info["version"], "ming.build": info["build_id"]}
        opts = ["--add-metadata-string=" + k + "=" + v for k, v in identity.items()]
        if parent:
            opts.append("--parent=" + parent)
        commit = repo(SOURCE, "commit", "--branch=" + REFS[side], "--subject=" + info["build_id"],
                      "--tree=dir=" + str(root), *opts, *signer)
        require(re.fullmatch(HEX, commit) and repo(SOURCE, "rev-parse", REFS[side]) == commit, "bad ref")
        if parent:
            require(repo(SOURCE, "rev-parse", commit + "^") == parent, "bad parent")
        return dict(iso=info, commit=commit, parent=parent, metadata=identity, usr=manifest, opt=opt,
                    linux=boots[0], initrd=boots[1], archive_bytes=used(SOURCE))
