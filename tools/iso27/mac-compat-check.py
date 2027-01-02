"""Read the actual built root and initramfs, not merely the requested packages.

This builder-only audit deliberately distinguishes payload presence from a
physical Apple boot. The existing signed-APT, live compression and Secure Boot
checks remain independent and mandatory.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
FIRMWARE_PACKAGE = 'firmware-intel-graphics'
KBL_DMC = 'usr/lib/firmware/i915/kbl_dmc_ver1_04.bin'
MODULES = (
    'kernel/drivers/mfd/intel-lpss-pci.ko',
    'kernel/drivers/spi/spi-pxa2xx-platform.ko',
    'kernel/drivers/input/keyboard/applespi.ko',
)
I915 = 'kernel/drivers/gpu/drm/i915/i915.ko'
BOOT_SCRIPT = 'scripts/init-top/ming-apple-spi'
SCRIPTS = {
    'etc/initramfs-tools/hooks/ming-apple-spi': 'mac-spi-hook',
    'etc/initramfs-tools/scripts/init-top/ming-apple-spi': 'mac-spi-init-top',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def verify_listing(listing, kernel):
    """Use the complete lsinitramfs listing for the selected kernel version."""
    require(type(listing) is str and 0 < len(listing) < 8 * 1024**2 and '\0' not in listing
            and re.fullmatch(r'[0-9][A-Za-z0-9.+_-]{1,95}', kernel) is not None, 'invalid initramfs listing')
    files = [(name[2:] if name.startswith('./') else name).lstrip('/') for name in listing.splitlines() if name]

    def module_paths(module):
        pattern = r'(?:usr/)?lib/modules/' + re.escape(kernel) + '/' + re.escape(module) + r'(?:\.(?:xz|zst|gz))?'
        return [file for file in files if re.fullmatch(pattern, file)]

    modules = []
    for module in MODULES:
        hits = module_paths(module)
        require(len(hits) == 1, 'missing or duplicate initramfs module: ' + module)
        modules.append(hits[0].split('/'+kernel+'/', 1)[1])
    require(files.count(BOOT_SCRIPT) == 1, 'missing or duplicate initramfs Apple DMI/ACPI boot script')
    i915 = len(module_paths(I915)) == 1
    require(len(module_paths(I915)) <= 1, 'duplicate initramfs i915 module')
    # Only require an early firmware copy if i915 itself is staged for early
    # loading. Otherwise the driver is supplied by, and can use, the real root.
    dmc_paths = [file for file in files if re.fullmatch(r'(?:usr/)?lib/firmware/i915/kbl_dmc_ver1_04\.bin(?:\.(?:xz|zst|gz))?', file)]
    require(len(dmc_paths) <= 1 and (not i915 or bool(dmc_paths)), 'i915 initramfs missing or duplicate Kaby Lake DMC firmware')
    return {'modules':modules,'boot_script':BOOT_SCRIPT, 'i915_in_initramfs':i915,
            'kbl_dmc_in_initramfs':bool(dmc_paths)}


def regular(root, relative, label):
    path = root / relative
    require(path.is_file() and not path.is_symlink() and path.resolve(strict=True).is_relative_to(root)
            and path.stat().st_uid == root.stat().st_uid and not path.stat().st_mode & 0o022
            and path.stat().st_size > 0, label)
    return path


def audit(root, capture):
    root = Path(root)
    require(root.is_absolute() and root.is_dir() and root.resolve() == root and root != Path('/'), 'requires an isolated root')
    firmware = regular(root, KBL_DMC, 'Kaby Lake DMC file is missing or not trusted')
    status = capture(('/usr/bin/dpkg-query', '-W', '-f=${Status}\\t${Version}\\t${Installed-Size}\\n', FIRMWARE_PACKAGE)).strip().split('\t')
    require(len(status) == 3 and status[0] == 'install ok installed'
            and re.fullmatch(r'[0-9][A-Za-z0-9.+:~_-]{1,127}', status[1])
            and re.fullmatch(r'[1-9][0-9]{0,8}',status[2]), 'Intel display firmware package is not installed')
    owner = capture(('/usr/bin/dpkg-query', '-S', '/'+KBL_DMC)).strip()
    require(owner == FIRMWARE_PACKAGE+': /'+KBL_DMC, 'Kaby Lake DMC not owned by official package')
    require(not capture(('/usr/bin/dpkg','--verify',FIRMWARE_PACKAGE)).strip(), 'Intel display firmware package verification failed')
    scripts = {}
    for path, source in SCRIPTS.items():
        target = regular(root,path,'Apple SPI script missing or untrusted')
        require(target.stat().st_mode & 0o111 and target.read_bytes() == (HERE/source).read_bytes(), 'Apple SPI script differs from reviewed source')
        scripts[path] = sha(target)
    boot = (root/'boot').resolve(strict=True)
    image = (root/'initrd.img').resolve(strict=True)
    require(boot == root/'boot' and image.parent == boot and image.name.startswith('initrd.img-'), 'invalid selected initramfs')
    # A/B OTA independently uses the latest versioned initrd from the slot.
    # Verify every shipped versioned payload, not only the Live symlink, so no
    # alternate installed boot path can silently bypass the Apple proof.
    images = sorted(boot.glob('initrd.img-*'))
    require(image in images and 1 <= len(images) <= 8,'invalid shipped initramfs inventory')
    receipts = []
    for path in images:
        kernel = (path.name[len('initrd.img-'):] if path.name.startswith('initrd.img-') else path.name)
        require(re.fullmatch(r'[0-9][A-Za-z0-9.+_-]{1,95}',kernel), 'invalid shipped initramfs version')
        path = regular(root,'boot/'+path.name,'invalid shipped initramfs')
        receipt = verify_listing(capture(('/usr/bin/lsinitramfs','/boot/'+path.name)),kernel)
        receipt.update(kernel=kernel, sha256=sha(path), bytes=path.stat().st_size)
        receipts.append(receipt)
    selected, = [r for r in receipts if r['kernel'] == (image.name[len('initrd.img-'):] if image.name.startswith('initrd.img-') else image.name)]
    return {'schema':1,'physical_mac_tested':False,
            'firmware':{'package':FIRMWARE_PACKAGE,'version':status[1],'installed_size_kib':int(status[2]),
                        'path':'/'+KBL_DMC,'bytes':firmware.stat().st_size,'sha256':sha(firmware),'package_verify':True},
            'installed_initramfs_scripts':scripts,'initramfs':selected,'all_initrds':receipts}


def main():
    require(len(sys.argv)==2 and os.geteuid()==0 and sys.platform=='linux', 'isolated Linux image builder required')
    root=Path(sys.argv[1])
    require(root == Path('/target') and Path('/.dockerenv').is_file() and Path.cwd() == Path('/src')
            and (root/'etc/ming-os-build.json').is_file(), 'candidate staging root required')

    def capture(args):
        result=subprocess.run(['chroot',str(root),*args],check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              universal_newlines=True,encoding='utf-8',timeout=90,env=dict(os.environ,LC_ALL='C'))
        require(len(result.stdout)<8*1024**2,'oversized image audit result')
        return result.stdout

    receipt=audit(root,capture)
    meta=json.loads((root/'etc/ming-os-build.json').read_bytes())
    receipt['source_commit']=meta['source_commit']
    print(json.dumps(receipt,sort_keys=True,indent=2))


if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        raise SystemExit('mac-compat-check: '+str(exc)) from None
