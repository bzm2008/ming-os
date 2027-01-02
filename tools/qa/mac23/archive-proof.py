"""Read-only, independent exact-image payload comparator. No downloads or mounts.

Caller must first bind the ISO to its approved artifact SHA, verify Debian
package provenance via signed APT, and extract the initramfs in a disposable
networkless VM/container. This tool compares actual payload bytes, not package
claims; it does not by itself verify cryptographic module signatures.
"""
import argparse
import gzip
import hashlib
import json
import lzma
from pathlib import Path
import re
import stat
import subprocess

NAMES = ('kernel/drivers/mfd/intel-lpss-pci.ko',
         'kernel/drivers/spi/spi-pxa2xx-platform.ko',
         'kernel/drivers/input/keyboard/applespi.ko')
I915 = 'kernel/drivers/gpu/drm/i915/i915.ko'
DMC = 'firmware/i915/kbl_dmc_ver1_04.bin'
BOOT = 'scripts/init-top/ming-apple-spi'
MICRO = {'kernel/x86/microcode/GenuineIntel.bin': 'intel',
         'kernel/x86/microcode/AuthenticAMD.bin': 'amd'}
MODULE_MAGIC = b'~Module signature appended~\n'
REPO = Path(__file__).resolve().parents[2]


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024),b''):
            digest.update(block)
    return digest.hexdigest()


def align4(value):
    return (value + 3) & ~3


def early_microcode(image):
    """Follow real early cpio boundaries, then stop at the first zstd frame."""
    result = {}
    with image.open('rb') as stream:
        size = image.stat().st_size
        in_archive = False
        while stream.tell() < size:
            offset = stream.tell()
            prefix = stream.read(6)
            if not in_archive:
                if prefix.startswith(b'\x28\xb5\x2f\xfd') and len(prefix) == 6:
                    return {'zstd_offset': offset, 'microcode': result}
                if prefix[:1] == b'\0':
                    stream.seek(offset + 1)
                    continue
            require(prefix in (b'070701', b'070702'), 'not an early cpio or zstd frame')
            header = stream.read(104)
            require(re.fullmatch(b'[0-9a-fA-F]{104}', header), 'bad cpio header')
            nbytes, nname = int(header[48:56], 16), int(header[88:96], 16)
            require(1 <= nname <= 4096, 'bad cpio name length')
            raw = stream.read(nname)
            require(len(raw) == nname and raw.endswith(b'\0') and b'\0' not in raw[:-1], 'bad cpio name')
            name = raw[:-1].decode('ascii', errors='strict')
            if name.startswith('./'):
                name = name[2:]
            stream.seek(align4(stream.tell()))
            end = stream.tell() + align4(nbytes)
            require(end <= size, 'truncated early cpio record')
            in_archive = name != 'TRAILER!!!'
            require(in_archive or nbytes == 0, 'bad cpio trailer')
            if name in MICRO:
                vendor = MICRO[name]
                require(vendor not in result and 0 < nbytes <= 64 * 1024**2, 'invalid duplicate/empty microcode')
                result[vendor] = {'entry': name, 'bytes': nbytes, 'sha256': sha(stream.read(nbytes))}
            stream.seek(end)
    raise ValueError('missing zstd frame')


def safe_file(root, relative):
    p = root / relative
    require(p.is_file() and not p.is_symlink(), 'not an ordinary payload: ' + relative)
    real = p.resolve(strict=True)
    require(real.is_relative_to(root) and real.stat().st_uid == root.stat().st_uid and real.stat().st_mode & 0o022 == 0
            and 0 < real.stat().st_size < 128 * 1024**2, 'unsafe payload: ' + relative)
    return real


def find_payload(root, relative, required=True):
    hits = set()
    for base in ('usr/lib/', 'lib/'):
        for suffix in ('', '.xz', '.zst', '.gz'):
            name = base + relative + suffix
            p = root / name
            if p.exists() or p.is_symlink():
                hits.add(safe_file(root, name))
    require(len(hits) <= 1 and (not required or len(hits) == 1), 'missing/ambiguous payload: ' + relative)
    return next(iter(hits)) if hits else None


def data(path):
    if path.suffix == '.xz':
        blob = lzma.decompress(path.read_bytes())
    elif path.suffix == '.gz':
        blob = gzip.decompress(path.read_bytes())
    elif path.suffix == '.zst':
        blob = subprocess.run(['zstd', '-qdc', str(path)], check=True,
                              stdout=subprocess.PIPE, timeout=15).stdout
    else:
        blob = path.read_bytes()
    require(0 < len(blob) < 128 * 1024**2, 'invalid normalized payload size')
    return blob


def module_bytes(path):
    blob = data(path)
    require(blob.startswith(b'\x7fELF') and blob.endswith(MODULE_MAGIC), 'unsigned/non-ELF module bytes')
    end = len(blob) - len(MODULE_MAGIC)
    require(end >= 12, 'short module signing trailer')
    length = int.from_bytes(blob[end-4:end], 'big')
    require(0 < length < end-12, 'bad module signing trailer')
    return blob


def compare(root, main, official, kernel, live, initrd, expected):
    require(re.fullmatch(r'[0-9][A-Za-z0-9.+_-]{1,95}', kernel), 'invalid kernel release')
    roots = [p.resolve(strict=True) for p in (root, main, official)]
    root, main, official = roots
    require(len(set(roots)) == 3 and all(p.is_dir() and p != Path('/') for p in roots), 'isolated roots required')
    require(set(expected) <= {'intel','amd'} and expected, 'explicit prior microcode requirement needed')
    require(all(p.is_absolute() and p.is_file() and not p.is_symlink() and p.resolve(strict=True)==p
                for p in (live, initrd)), 'requires extracted ordinary live files')
    root_initrd=safe_file(root, 'boot/initrd.img-'+kernel)
    initrd_sha=file_sha(initrd)
    require(initrd_sha == file_sha(root_initrd), 'root/versioned and actual initramfs differ')
    early = early_microcode(initrd)
    require(set(early['microcode']) == set(expected), 'early microcode vendor set differs from reviewed expectation')
    # Actual boot/live image and root-selected kernel must match the authenticated package extraction.
    kernel_rel = 'boot/vmlinuz-' + kernel
    root_kernel, pkg_kernel = (safe_file(p, kernel_rel) for p in (root, official))
    digests = [sha(p.read_bytes()) for p in (live, root_kernel, pkg_kernel)]
    require(len(set(digests)) == 1, 'kernel bytes differ from authenticated package')
    script_rel = 'etc/initramfs-tools/scripts/init-top/ming-apple-spi'
    script = safe_file(root, script_rel)
    staged = safe_file(main, BOOT)
    ref = (REPO / 'iso27/mac-spi-init-top').read_bytes()
    require(script.read_bytes() == staged.read_bytes() == ref and all(p.stat().st_mode & stat.S_IXUSR for p in (script, staged)), 'actual early script differs')
    hook = safe_file(root, 'etc/initramfs-tools/hooks/ming-apple-spi')
    require(hook.read_bytes() == (REPO / 'iso27/mac-spi-hook').read_bytes() and hook.stat().st_mode & stat.S_IXUSR, 'installed hook differs')
    modules = {}
    for rel in NAMES:
        files = [find_payload(p, 'modules/'+kernel+'/'+rel) for p in (root, main, official)]
        hashes = [sha(module_bytes(file)) for file in files]
        require(len(set(hashes)) == 1, 'module differs from official package: ' + rel)
        modules[rel] = {'normalized_sha256': hashes[0], 'package_root_initramfs_match': True, 'signature_trailer_present': True}
    dmc_root, dmc_pkg = [find_payload(p, DMC) for p in (root, official)]
    dmc_digest = sha(data(dmc_root))
    require(dmc_digest == sha(data(dmc_pkg)), 'KBL DMC differs from authenticated package')
    i915 = find_payload(main, 'modules/'+kernel+'/'+I915, False)
    if i915 is not None:
        files = [find_payload(p, 'modules/'+kernel+'/'+I915) for p in (root, official)]
        require(sha(module_bytes(i915)) == sha(module_bytes(files[0])) == sha(module_bytes(files[1])), 'early i915 differs from signed package')
    early_dmc = find_payload(main, DMC, i915 is not None)
    if early_dmc is not None:
        require(sha(data(early_dmc)) == dmc_digest, 'early KBL DMC differs')
    for micro in MICRO:
        require(not (main/micro).exists() and not (main/('usr/lib/firmware/'+Path(micro).name)).exists(), 'microcode only belongs in early archive')
    return {'kernel':kernel, 'kernel_package_root_live_sha256':digests[0], 'initrd_sha256':initrd_sha,
            'early':early,'script_sha256':sha(ref),'hook_sha256':sha(hook.read_bytes()),'modules':modules,
            'kbl_dmc_sha256':dmc_digest,'i915_early':i915 is not None,'kbl_dmc_early':early_dmc is not None,
            'independent_package_provenance_required': True,'cryptographic_module_signature_verified':False,
            'physical_mac_tested':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for k in ('root','main','official','live','initrd'):
        parser.add_argument('--'+k,type=Path,required=True)
    parser.add_argument('--kernel',required=True)
    parser.add_argument('--expected-microcode',choices=('intel','amd'),action='append',required=True)
    a=parser.parse_args()
    print(json.dumps(compare(a.root,a.main,a.official,a.kernel,a.live,a.initrd,a.expected_microcode),sort_keys=True,indent=2))


if __name__=='__main__':main()
