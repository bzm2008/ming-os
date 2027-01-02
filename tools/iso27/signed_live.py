"""Authenticated Debian optical payloads for the amd64 release builder only.

No device, ESP or signing key is an input. The build container's Debian
indexes supply the original binaries, including the public CA used by shim.
This file never installs a boot loader or modifies the guest's trust store.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

DISC = Path('/disc')
OUT = Path('/out')
TARGET = Path('/target')
SQUASH = Path('/package-check')
KERNEL = Path('/tmp/read-vmlinuz')
OVMF = Path('/usr/share/OVMF/OVMF_VARS_4M.ms.fd')
EFI = {
    'BOOTX64.EFI': ('shim-signed', 'usr/lib/shim/shimx64.efi.signed'),
    'grubx64.efi': ('grub-efi-amd64-signed', 'usr/lib/grub/x86_64-efi-signed/gcdx64.efi.signed'),
    'mmx64.efi': ('shim-helpers-amd64-signed', 'usr/lib/shim/mmx64.efi.signed'),
}
SECTORS = 16384


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    require(path.is_file() and not path.is_symlink(), 'expected an ordinary file: ' + str(path))
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(*args, **options):
    subprocess.run([str(a) for a in args], check=True, **options)


def plan(boot, commit):
    require(boot['commit'] == commit and re.fullmatch('[0-9a-f]{40}', commit), 'wrong boot sources')
    links = {row['binary']: row for row in boot['links']}
    kernels = [name for name in links if re.fullmatch('linux-image-[0-9][a-z0-9.+-]*-amd64', name)]
    require(len(kernels) == 1 and len(links) == len(boot['links'])
            and set(links) == {pkg for pkg, path in EFI.values()} | set(kernels),
            'expected one signed kernel, shim, helper and GRUB')
    kernel = kernels[0]
    versions = {name: row['version'] for name, row in links.items()}
    versions['shim-unsigned'] = links['shim-signed']['source_version']
    require(all(re.fullmatch('[0-9][0-9a-zA-Z.+:~-]*', v) for v in versions.values()),
            'invalid boot package version')
    return versions, dict(EFI, kernel=(kernel, 'boot/vmlinuz-' + kernel[len('linux-image-'):]))


def fetch(work, versions):
    # Re-fetch the exact versions via the pinned Debian builder, independent
    # of the installed tree and its local application repository. No scripts.
    specs = [name + ':amd64=' + version for name, version in sorted(versions.items())]
    run('apt-get', '-o', 'Acquire::Retries=3', '-o', 'APT::Get::AllowUnauthenticated=false',
        'download', *specs, cwd=work)
    result = {}
    for deb in sorted(work.glob('*.deb')):
        def field(key):
            return subprocess.check_output(['dpkg-deb', '-f', deb, key], universal_newlines=True).strip()
        name = field('Package')
        require(name not in result and name in versions and field('Version') == versions[name]
                and field('Architecture') == 'amd64', 'unexpected boot package')
        result[name] = dict(version=versions[name], sha256=digest(deb))
        run('dpkg-deb', '-x', deb, work / name)
    require(result.keys() == versions.keys(), 'incomplete Debian boot set')
    return result


def accepted_signature(path, pem):
    status = subprocess.run(['sbverify', '--cert', pem, path], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, universal_newlines=True)
    return status.returncode == 0 and 'Signature verification OK' in status.stdout


def verify_certificates(work, inputs):
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    from virt.firmware.varstore import autodetect

    def verify(path, cert):
        pem = work / 'public.pem'
        pem.write_bytes(cert.public_bytes(Encoding.PEM))
        return accepted_signature(path, pem)

    def identify(cert):
        return dict(subject=cert.subject.rfc4514_string(),
                    sha256=hashlib.sha256(cert.public_bytes(Encoding.DER)).hexdigest())

    db = autodetect.open_varstore(str(OVMF)).get_varlist()['db'].sigdb
    accepted = []
    for entry in db:
        cert = entry.x509
        if cert is not None:
            subject = cert.subject.rfc4514_string()
            if 'Microsoft' in subject and 'UEFI' in subject and verify(inputs['BOOTX64.EFI'], cert):
                accepted.append(identify(cert))
    ca = x509.load_der_x509_certificate((work/'shim-unsigned/usr/share/shim/debian-uefi-ca.der').read_bytes())
    require(accepted and 'Debian Secure Boot CA' in ca.subject.rfc4514_string()
            and all(verify(inputs[key], ca) for key in ('grubx64.efi', 'mmx64.efi', 'kernel')),
            'Debian optical chain failed verification')
    return dict(ovmf_template_sha256=digest(OVMF.resolve(strict=True)), microsoft=accepted, debian=identify(ca))


def make_fat(fat, inputs, config):
    # Debian mtools honors SOURCE_DATE_EPOCH. No mounts or device paths.
    with fat.open('xb') as stream:
        stream.truncate(SECTORS * 512)
    run('mformat', '-i', fat, '-N', '0x4d323730', '-T', SECTORS, '::')
    for folder in ('EFI', 'EFI/BOOT', 'boot', 'boot/grub'):
        run('mmd', '-i', fat, '::/' + folder)
    for name in EFI:
        run('mcopy', '-i', fat, inputs[name], '::/EFI/BOOT/' + name)
    run('mcopy', '-i', fat, config, '::/boot/grub/grub.cfg')


def prepare(work, commit):
    boot = OUT/'sources/boot-payloads.json'
    versions, files = plan(json.loads(boot.read_bytes()), commit)
    debs = fetch(work, versions)
    inputs = {name: work / pkg / path for name, (pkg, path) in files.items()}
    certs = verify_certificates(work, inputs)
    entries = {}
    for name, (pkg, path) in files.items():
        sha = digest(inputs[name])
        require(digest(TARGET / path) == sha, 'installed file differs: ' + name)
        entries[name] = dict(binary=pkg, path=path, sha256=sha)
    require(digest(DISC/'live/vmlinuz') == entries['kernel']['sha256'], 'wrong Live kernel')
    marker = '/.disk/ming-' + commit
    (DISC / marker[1:]).write_text(commit + '\n')
    config = work/'grub.cfg'
    config.write_text('search --set=root --file ' + marker + '\n'
                      'set prefix=($root)/boot/grub\nconfigfile ($root)/boot/grub/grub.cfg\n')
    run('grub-script-check', config)
    fat = DISC/'efi.img'
    make_fat(fat, inputs, config)
    make_fat(work/'repeat.img', inputs, config)
    require(digest(fat) == digest(work/'repeat.img'), 'non-repeatable optical FAT')
    receipt = dict(schema=1, commit=commit, boot_payloads_sha256=digest(boot), packages=debs,
                   certificates=certs, files=entries, efi_sha256=digest(fat), marker=marker,
                   config_sha256=digest(config), fat_repeat_match=True, secure_boot_tested=False,
                   installed_system_tested=False, ship_authorized=False)
    with (OUT/'live-efi.json').open('x') as stream:
        json.dump(receipt, stream, sort_keys=True, indent=2)
        stream.write('\n')


def check_catalog(catalog):
    images = re.findall(r'El Torito boot img\s*:\s*(\d+)\s+(\w+)\s+y\s+none\s+\S+\s+\S+\s+(\d+)\s+(\d+)', catalog)
    paths = re.findall(r'El Torito img path\s*:\s*(\d+)\s+(/\S+)', catalog)
    require([(n, mode) for n, mode, size, pos in images] == [('1', 'BIOS'), ('2', 'UEFI')]
            and paths == [('1', '/boot/grub/i386-pc/eltorito.img'), ('2', '/efi.img')]
            and int(images[1][2]) == SECTORS, 'incorrect dual boot catalog')
    return int(images[1][3]) * 2048


def readback(work, commit):
    profile = json.loads((OUT/'profile.json').read_bytes())
    receipt = OUT/'live-efi.json'
    proof = json.loads(receipt.read_bytes())
    require(proof['commit'] == commit and digest(receipt) == profile['live_efi_sha256']
            and proof['boot_payloads_sha256'] == profile['boot_payloads_sha256'], 'unbound EFI inventory')
    embedded = profile['embedded']
    require(embedded['source_commit'] == commit and embedded['profile'] == 'release-candidate'
            and embedded['version'] in ('27.0.0', '27.0.1', '27.0.2', '27.0.3'), 'wrong optical candidate')
    iso = OUT / f"ming-os-{embedded['version']}-amd64.iso"
    offset = check_catalog((OUT/'boot.txt').read_text())
    with iso.open('rb') as stream:
        stream.seek(offset)
        require(hashlib.sha256(stream.read(SECTORS * 512)).hexdigest() == proof['efi_sha256'],
                'firmware boot range differs from FAT')
    fat = work/'efi.img'
    run('xorriso', '-osirrox', 'on', '-indev', iso, '-extract', '/efi.img', fat,
        '-extract', proof['marker'], work/'marker', '-extract', '/boot/grub/grub.cfg', work/'menu')
    require(digest(fat) == proof['efi_sha256'] and (work/'marker').read_bytes() == (commit+'\n').encode()
            and digest(work/'menu') == digest(DISC/'boot/grub/grub.cfg'), 'EFI readback mismatch')
    run('mcopy', '-i', fat, '::/boot/grub/grub.cfg', work/'config')
    require(digest(work/'config') == proof['config_sha256'], 'wrong optical prefix')
    for name, item in proof['files'].items():
        source = KERNEL
        if name != 'kernel':
            source = work/name
            run('mcopy', '-i', fat, '::/EFI/BOOT/' + name, source)
        require(digest(source) == item['sha256'] == digest(SQUASH / item['path']),
                'EFI or kernel readback mismatch: ' + name)
    print('MING27_SIGNED_OPTICAL_READBACK_OK', proof['efi_sha256'])


if __name__ == '__main__':
    require(Path('/.dockerenv').is_file() and Path.cwd() == Path('/src')
            and os.environ['MING_ISO_PROFILE'] == 'release-candidate'
            and os.environ['SOURCE_DATE_EPOCH'].isdecimal(), 'requires isolated release builder')
    os.environ.update(TZ='UTC', LC_ALL='C.UTF-8')
    with tempfile.TemporaryDirectory(dir='/tmp') as temp:
        {'prepare': prepare, 'readback': readback}[sys.argv[1]](Path(temp), os.environ['SOURCE_COMMIT'])
