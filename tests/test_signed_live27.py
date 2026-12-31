"""Synthetic optical records only. No ISO builder, devices or network."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('signed_live', ROOT / 'tools/iso27/signed_live.py')
live = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(live)
COMMIT = 'f' * 40
KERNEL = 'linux-image-6.12.122+deb13-amd64'
CATALOG = '''El Torito boot img :   1  BIOS  y   none  0x0000  0x00      4        5510
El Torito boot img :   2  UEFI  y   none  0x0000  0x00  16384          51
El Torito img path :   1  /boot/grub/i386-pc/eltorito.img
El Torito img path :   2  /efi.img
'''


def boot():
    return dict(commit=COMMIT, links=[
        dict(binary=name, version='1.2.3-4', source_version='16.1-2~deb13u1')
        for name in (KERNEL, 'shim-signed', 'grub-efi-amd64-signed', 'shim-helpers-amd64-signed')])


def test_plan_requires_optical_grub_and_exact_versions():
    data = boot()
    versions, files = live.plan(data, COMMIT)
    assert versions['shim-unsigned'] == '16.1-2~deb13u1'
    assert files['BOOTX64.EFI'] == ('shim-signed', 'usr/lib/shim/shimx64.efi.signed')
    assert files['grubx64.efi'][1].endswith('/gcdx64.efi.signed')
    assert files['mmx64.efi'][0] == 'shim-helpers-amd64-signed'
    assert files['kernel'] == (KERNEL, 'boot/vmlinuz-6.12.122+deb13-amd64')
    for incomplete in [data['links'][:n]+data['links'][n+1:] for n in range(4)] + [
            data['links'] * 2, data['links'] + [dict(data['links'][0], binary=KERNEL+'-unsigned')]]:
        with pytest.raises(ValueError):
            live.plan(dict(data, links=incomplete), COMMIT)
    with pytest.raises(ValueError):
        live.plan(data, 'a'*40)
    data['links'][1]['version'] = 'untrusted'
    with pytest.raises(ValueError):
        live.plan(data, COMMIT)


def test_certificate_inventory_or_failed_command_is_insufficient(monkeypatch):
    for code, log, expected in ((1, 'Signature verification OK', False), (0, 'signature 1', False),
                                (0, 'Signature verification OK', True)):
        def status(args, **options):
            assert args == ['sbverify', '--cert', 'template', 'payload']
            return SimpleNamespace(returncode=code, stdout=log)
        monkeypatch.setattr(live.subprocess, 'run', status)
        assert live.accepted_signature('payload', 'template') is expected


def test_storage_commands_only_use_new_regular_file(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(live, 'run', lambda *args: commands.append(args))
    path = tmp_path/'optical-data'
    live.make_fat(path, {name: name for name in live.EFI}, 'config')
    assert commands[0][:3] == ('mformat', '-i', path)
    assert path.stat().st_size == 16384*512
    assert all(args[0] in {'mmd', 'mcopy'} and args[1:3] == ('-i', path) for args in commands[1:])
    with pytest.raises(FileExistsError):
        live.make_fat(path, {}, 'config')


def test_catalog_binds_optical_range_and_both_paths():
    assert live.check_catalog(CATALOG) == 51*2048
    for bad in ('', CATALOG*2, CATALOG.replace('16384', '120'), CATALOG.replace('/efi.img', '/other'),
                CATALOG.replace('BIOS', 'UEFI'), CATALOG.replace('UEFI  y', 'UEFI  n')):
        with pytest.raises(ValueError):
            live.check_catalog(bad)


def test_release_gate_precedes_build_receipt():
    build = (ROOT/'tools/iso27/build').read_text()
    assert build.index('shim-signed shim-helpers-amd64-signed grub-efi-amd64-signed') < build.index('tools/iso27/source-map')
    assert build.index('signed_live.py prepare') < build.index('tools/iso27/package-check')
    assert 'grub-mkrescue -d /usr/lib/grub/i386-pc' in build
    assert '-efi-boot-part --efi-boot-image' in build
    assert build.index('signed_live.py readback') < build.index('> build.json')
    assert not any(x in (ROOT/'tools/iso27/signed_live.py').read_text() for x in (
        'grub-install', 'efibootmgr', 'sbsign ', 'mokutil', 'mkfs', '/dev/'))


@pytest.mark.parametrize('bad', ['', 'wrong-package', 'bad-certificate', 'changed-fat'])
def test_prepare_binds_original_packages_only(tmp_path, monkeypatch, bad):
    out, target, disc = [tmp_path/p for p in ('out', 'target', 'disc')]
    for folder in (out/'sources', disc/'live', disc/'.disk'):
        folder.mkdir(parents=True)
    monkeypatch.setattr(live, 'OUT', out)
    monkeypatch.setattr(live, 'DISC', disc)
    monkeypatch.setattr(live, 'TARGET', target)
    (out/'sources/boot-payloads.json').write_text(json.dumps(boot()))
    _, files = live.plan(boot(), COMMIT)
    for name, (pkg, path) in files.items():
        for folder in (tmp_path/pkg, target):
            entry = folder/path
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text(name)
    (disc/'live/vmlinuz').write_text('kernel')
    if bad == 'wrong-package':
        (target/files['grubx64.efi'][1]).write_text('wrong')
    def verify(work, inputs):
        if bad == 'bad-certificate':
            raise ValueError('untrusted')
        return {}
    def fake_fat(path, inputs, config):
        path.write_text(path.name if bad == 'changed-fat' else 'fixed')
        assert '/.disk/ming-'+COMMIT in config.read_text()
    monkeypatch.setattr(live, 'run', lambda *args: None)
    monkeypatch.setattr(live, 'fetch', lambda *args: {})
    monkeypatch.setattr(live, 'verify_certificates', verify)
    monkeypatch.setattr(live, 'make_fat', fake_fat)
    if bad:
        with pytest.raises(ValueError):
            live.prepare(tmp_path, COMMIT)
        assert not (out/'live-efi.json').exists()
    else:
        live.prepare(tmp_path, COMMIT)
        proof = json.loads((out/'live-efi.json').read_bytes())
        assert set(proof['files']) == {*live.EFI, 'kernel'}
        assert proof['fat_repeat_match'] and not proof['secure_boot_tested']
        assert not proof['installed_system_tested'] and not proof['ship_authorized']


@pytest.mark.parametrize('changed', ['', 'wrong-sector', 'profile', 'squash', 'kernel', 'bootx64'])
@pytest.mark.parametrize('version', ['27.0.0', '27.0.1'])
def test_product_readback_must_match_virtual_firmware_and_root(tmp_path, monkeypatch, changed, version):
    # File bytes and all extraction calls are simulated, no bootable image.
    import hashlib
    def sha(data):
        return hashlib.sha256(data).hexdigest()
    out, work = tmp_path/'out', tmp_path/'work'
    out.mkdir()
    work.mkdir()
    for key in ('OUT', 'DISC', 'SQUASH'):
        monkeypatch.setattr(live, key, out)
    monkeypatch.setattr(live, 'KERNEL', out/'kernel')
    monkeypatch.setattr(live, 'SECTORS', 1)
    (out/'boot.txt').write_text(CATALOG.replace('16384', '1').replace('51\n', '0\n'))
    (out/f'ming-os-{version}-amd64.iso').write_bytes(b'x' if changed == 'wrong-sector' else b'fat')
    (out/'boot/grub').mkdir(parents=True)
    (out/'boot/grub/grub.cfg').write_bytes(b'menu')
    (out/'kernel').write_bytes(b'bad' if changed == 'kernel' else b'kernel')
    _, files = live.plan(boot(), COMMIT)
    entries = {}
    for name, (pkg, path) in files.items():
        content = name.encode()
        entries[name] = dict(binary=pkg, path=path, sha256=sha(content))
        (out/path).parent.mkdir(parents=True, exist_ok=True)
        (out/path).write_bytes(b'bad' if changed == 'squash' else content)
    proof = dict(commit=COMMIT, boot_payloads_sha256='a'*64, efi_sha256=sha(b'fat'),
                 files=entries, marker='marker', config_sha256=sha(b'config'))
    receipt = out/'live-efi.json'
    receipt.write_text(json.dumps(proof))
    (out/'profile.json').write_text(json.dumps(dict(boot_payloads_sha256='a'*64,
        embedded=dict(source_commit=COMMIT, profile='release-candidate', version=version),
        live_efi_sha256='b'*64 if changed == 'profile' else live.digest(receipt))))
    def simulate(command, *args):
        if command == 'xorriso':
            (work/'efi.img').write_bytes(b'fat')
            (work/'marker').write_text(COMMIT+'\n')
            (work/'menu').write_bytes(b'menu')
        else:
            assert command == 'mcopy'
            target = args[-1]
            target.write_text('bad' if changed == 'bootx64' and target.name == 'BOOTX64.EFI' else target.name)
    monkeypatch.setattr(live, 'run', simulate)
    if changed:
        with pytest.raises(ValueError):
            live.readback(work, COMMIT)
    else:
        live.readback(work, COMMIT)


@pytest.mark.parametrize('changed', ['', 'boot-receipt', 'disk-grub', 'root', 'kernel', 'missing-helper',
                                     'prefix', 'unbound', 'no-certificate'])
def test_independent_correspondence_never_claims_runtime(tmp_path, monkeypatch, changed):
    import sys
    spec = importlib.util.spec_from_file_location('independent_live_audit', ROOT/'tools/qa/beta-audit27/audit.py')
    audit = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, audit)
    spec.loader.exec_module(audit)
    versions, files = live.plan(boot(), COMMIT)
    (tmp_path/'sources').mkdir()
    (tmp_path/'sources/boot-payloads.json').write_text(json.dumps(boot()))
    config = ('search --set=root --file /.disk/ming-' + COMMIT + '\n'
              'set prefix=($root)/boot/grub\nconfigfile ($root)/boot/grub/grub.cfg\n').encode()
    proof = dict(schema=1, commit=COMMIT, boot_payloads_sha256='z' if changed == 'boot-receipt' else 'a'*64,
                 fat_repeat_match=True, ship_authorized=False, secure_boot_tested=False, installed_system_tested=False,
                 efi_sha256='f'*64, files={}, marker='/.disk/ming-'+COMMIT, config_sha256=audit.sha(config),
                 packages={k:dict(version=v, sha256='c'*64) for k,v in versions.items()})
    root = {}
    for name,(pkg,path) in files.items():
        root[path] = audit.sha(name.encode())
        proof['files'][name] = dict(path=path, binary=pkg, sha256=root[path])
    if changed == 'disk-grub':
        proof['files']['grubx64.efi']['path'] = 'usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed'
    if changed == 'missing-helper':
        del proof['files']['mmx64.efi']
    receipt = tmp_path/'live-efi.json'
    receipt.write_text(json.dumps(proof))
    (tmp_path/'profile.json').write_text(json.dumps(dict(boot_payloads_sha256='a'*64,
        live_efi_sha256='a'*64 if changed == 'unbound' else audit.file_sha(receipt))))
    def fake_copy(args, **kw):
        assert args[0] == 'mcopy'
        name = Path(args[-2]).name
        if name == 'grub.cfg':
            Path(args[-1]).write_bytes(b'unexpected' if changed == 'prefix' else config)
        else:
            Path(args[-1]).write_text(name)
    monkeypatch.setattr(audit, 'command', fake_copy)
    fs = SimpleNamespace(digest=lambda path: root[path] if changed != 'root' else 'bad')
    result = dict(efi_certificate_table_present=changed != 'no-certificate', efi_sha256=audit.sha(b'BOOTX64.EFI'),
                  members=dict(efi=dict(bytes=8388608,sha256='f'*64),
                               vmlinuz=dict(sha256='bad' if changed == 'kernel' else audit.sha(b'kernel'))))
    if changed:
        with pytest.raises(audit.AuditError):
            audit.inspect_signed_live(fs, tmp_path, tmp_path, result, COMMIT)
    else:
        check = audit.inspect_signed_live(fs, tmp_path, tmp_path, result, COMMIT)
        assert check['compressed_match']
        assert not any(check[k] for k in ('certificate_verification_in_this_audit', 'secure_boot_tested',
                                          'installed_system_tested'))
