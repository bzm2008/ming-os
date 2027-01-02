"""Private offline test media. Only the legacy case installs an exact candidate as its update."""
from contextlib import ExitStack, contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

GIB = 1024**3
OLD = dict(version="27.0.2", run="53164272157", iso_size=1898618880,
           source_commit="9bf7a20f919e00005965d8754c2124c396be555e",
           iso_sha256="b01f488a1715594e844f2b81432f4d99cfb5bc642831d9a7ed99faac67dd5ffc")


def digest(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            h.update(chunk)
        return h.hexdigest()


def command(*args, timeout=30):
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=timeout)


@contextmanager
def mounted(source, target, bind=False):
    assert os.stat("/proc/self/ns/mnt").st_ino != os.stat("/proc/1/ns/mnt").st_ino
    assert source.resolve(strict=True) == source and target.resolve(strict=True) == target
    if bind:
        assert target.is_file() and source.is_file()
    command("mount", "-o", "bind" if bind else "loop,ro,nosuid,nodev,noexec", source, target)
    try:
        yield target
    finally:
        command("umount", target)


@contextmanager
def tree(image, scratch):
    with tempfile.TemporaryDirectory(dir=scratch) as folder, ExitStack() as stack:
        disc, root = Path(folder)/"media", Path(folder)/"tree"
        disc.mkdir()
        root.mkdir()
        stack.enter_context(mounted(image, disc))
        stack.enter_context(mounted(disc/"live/filesystem.squashfs", root))
        yield root


def legacy_media(path, scratch):
    assert path.resolve(strict=True) == path and path.is_file() and path.name == "ming-os-27.0.2-amd64.iso"
    assert path.stat().st_size == OLD["iso_size"] and digest(path) == OLD["iso_sha256"]
    with tree(path, scratch) as root:
        build = json.loads((root/"etc/ming-os-build.json").read_bytes())
        assert build["source_commit"] == OLD["source_commit"] and build["version"] == OLD["version"]
        assert (root/"etc/ming-version").read_text().strip() == OLD["version"]
        assert build["build_id"]=="2702-release-9bf7a20f919e-20270101T161358Z"
        expected = {
            "usr/libexec/ming-owner-install":"cbec41696696ef1fff5aaa6c34a78272e0646eb73636e55939da6f48bcbe74fe",
            "usr/libexec/ming-owner-init":"8691720ed6ad4aefabf8c4f43ea431a974e5eb96cff37949a76207e016d4677c",
            "usr/libexec/ming-owner-view":"d7cb68a7d15c03334c0baf49398a377dbdd3eebb948786980ebab8d35c6f9763",
            "usr/lib/systemd/system/ming-owner-setup.service":"e13563ecc5d06b58ec91c514550ec549c1e8022793b26092e3ca3431c7836300",
        }
        assert all(digest(root/name)==sha for name,sha in expected.items())
    return dict(build, **OLD)


def synthetic(build, index):
    assert build["version"] == "27.0.3" and index in (1, 2)
    version = f"27.0.3.{index}"
    suffix = build["build_id"].split("-release-")[1]
    return dict(build, profile="vm-test", version=version, release_eligible=False,
                build_id=f"2703{index}-offlineqa-{suffix}")


def repack(source, image, build, index):
    """Recompress read-only candidate data with only two identity files overlaid."""
    with tempfile.TemporaryDirectory(dir=image.parent) as tmp, tree(source, image.parent) as root:
        tmp = Path(tmp)
        live = tmp/"disc/live"
        live.mkdir(parents=True)
        original = json.loads((root/"etc/ming-os-build.json").read_bytes())
        assert original == {k:v for k,v in build.items() if k not in ("run","iso_size","iso_sha256")}
        patched = synthetic(original, index)
        with ExitStack() as stack:
            for name, value in (("ming-version", patched["version"]), ("ming-os-build.json", json.dumps(patched))):
                file = tmp/name
                file.write_text(value+"\n")
                file.chmod(0o644)
                stack.enter_context(mounted(file, root/"etc"/name, bind=True))
            size = int(subprocess.check_output(["du","-sb","--count-links",root], timeout=90).split()[0])
            assert 2*GIB < size < 9*GIB
            (live/"filesystem.size").write_text(str(size)+"\n")
            command("mksquashfs",root,live/"filesystem.squashfs","-noappend","-no-progress","-comp","zstd",
                    "-Xcompression-level","9","-b","524288","-processors","3",timeout=480)
        optical(live.parent, image)
    with tree(image, image.parent) as root:
        assert json.loads((root/"etc/ming-os-build.json").read_bytes()) == patched
        assert (root/"etc/ming-version").read_text().strip() == patched["version"]
    return dict(patched, iso_size=image.stat().st_size, iso_sha256=digest(image))


def optical(directory, path):
    assert path.parent.resolve() == path.parent and not path.exists() and not path.is_symlink()
    command("xorriso","-as","mkisofs","-iso-level","3","-R","-V","OFFLINE_QA","-o",path,directory,timeout=120)


def manifest(base, info):
    return dict(schema="ming.update.bundle.v1", version=info["version"], build_id=info["build_id"],
                update_type="major", base_version=base, payload="candidate.iso", payload_size=info["iso_size"],
                payload_sha256=info["iso_sha256"], trusted_comment="Ming OS OTA offline QA only "+info["build_id"])


def pack(directory, base, info, image):
    assert info["iso_size"] == image.stat().st_size and info["iso_sha256"] == digest(image)
    directory.mkdir(mode=0o700)
    bundle = directory/"candidate.ming-ota"
    doc = manifest(base, info)
    assert subprocess.check_output(["findmnt","-nro","FSTYPE","-T","/dev/shm"]).strip() == b"tmpfs"
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        secret, public, canonical = (Path(tmp)/name for name in ("secret","public","canonical"))
        canonical.write_bytes(subprocess.check_output(["jq","."],input=json.dumps(doc).encode(),timeout=6))
        command("minisign","-G","-W","-p",public,"-s",secret)
        command("minisign","-S","-s",secret,"-m",canonical,"-t",doc["trusted_comment"])
        secret.unlink()
        command("minisign","-V","-p",public,"-m",canonical)
        key = public.read_bytes()
        doc["signature"] = canonical.with_suffix(".minisig").read_text()
    archive(bundle, doc, image)
    return key, bundle, digest(bundle)


def archive(bundle, doc, image):
    content = json.dumps(doc).encode()
    with tarfile.open(bundle, "x:", format=tarfile.USTAR_FORMAT) as stream:
        header = tarfile.TarInfo("manifest.json")
        header.size = len(content)
        stream.addfile(header, io.BytesIO(content))
        stream.add(image, arcname="candidate.iso", recursive=False)
