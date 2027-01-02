"""Synthetic, offline signed-wrapper/underlying-source packaging fixtures."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]


def module(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build = module('boot_map', 'tools/iso27/source_map.py')
audit = module('boot_receipt', 'tools/qa/secure-boot27/source_receipt.py')
SECURITY = 'https://security.debian.org/debian-security'
KERNEL = 'linux-image-6.12.122+deb13-amd64'
WRAPPER = 'linux-signed-amd64'
SHA = hashlib.sha256(b'abc').hexdigest()


def fixture():
    primary = dict(commit='a' * 40, installed=[], sources=[], source_indices={'i': 'f' * 64})
    records = {}

    def add(package, version, fields, installed):
        raw = ('Package: ' + package + '\nVersion: ' + version + '\nDirectory: pool/updates/main/l/' +
               package + '\n' + fields + '\nChecksums-Sha256:\n ' + SHA + ' 3 ' + package + '.dsc\n ' +
               SHA + ' 3 ' + package + '.tar.xz\n\n')
        record, = build.sections(raw.splitlines(True))
        records[package, version] = (record, 'i', SECURITY)
        if installed:
            primary['sources'].append(dict(source=package, version=version, index='i',
                                           files=build.source_objects(record, SECURITY)))

    for name, wrapper, rev, dep, src, original in [
            (KERNEL, WRAPPER, '6.12.122+1', KERNEL + '-unsigned', 'linux', '6.12.122-1'),
            ('shim-signed', 'shim-signed', '1.51~1+deb13u1', 'shim-unsigned', 'shim', '16.1-2~deb13u1'),
            ('shim-helpers-amd64-signed', 'shim-helpers-amd64-signed', '1+16.1+2~deb13u1',
             'shim-unsigned', 'shim', '16.1-2~deb13u1'),
            ('grub-efi-amd64-signed', 'grub-efi-amd64-signed', '1+2.12+9+deb13u4',
             'grub-efi-amd64-unsigned', 'grub2', '2.12-9+deb13u4')]:
        primary['installed'].append(dict(binary=name, version=original, source=wrapper, source_version=rev,
                                         architecture='amd64', copyright_sha256='b' * 64))
        field = 'Build-Depends-Arch' if src == 'linux' else 'Build-Depends'
        add(wrapper, rev, field + ': tool,\n ' + dep + ' (= ' + original + ') [amd64] <!profile>', True)
        if (src, original) not in records:
            add(src, original, 'Package-List:\n ' + dep + ' deb kernel optional arch=amd64', src == 'grub2')
    return primary, records


def test_exact_original_sources_and_no_duplicate_payload():
    inventory, records = fixture()
    result = build.boot_payloads(inventory, records)
    assert [(p['source'], p['version']) for p in result['extra_sources']] == [
        ('linux', '6.12.122-1'), ('shim', '16.1-2~deb13u1')]
    assert len(result['links']) == 4 and not result['public_release_authorized']
    assert not result['source_archive_verified']
    assert not any(item['source'] in ('linux', 'shim') for item in inventory['sources'])


@pytest.mark.parametrize('problem', ['missing', 'different', 'unversioned', 'wrong-binary', 'notice', 'unsigned'])
def test_missing_or_ambiguous_inputs_fail_closed(problem):
    inventory, records = fixture()
    wrapper = records[WRAPPER, '6.12.122+1'][0]
    if problem == 'missing':
        del records['linux', '6.12.122-1']
    elif problem == 'different':
        wrapper['Build-Depends-Arch'] += ', ' + KERNEL + '-unsigned (= 6.12.123-1)'
    elif problem == 'unversioned':
        wrapper['Build-Depends-Arch'] = KERNEL + '-unsigned (>= 6.12.122-1)'
    elif problem == 'wrong-binary':
        records['linux', '6.12.122-1'][0]['produces'].clear()
    elif problem == 'notice':
        inventory['installed'][0]['copyright_sha256'] = None
    elif problem == 'unsigned':
        inventory['installed'][0]['source'] = 'linux'
    with pytest.raises(ValueError):
        build.boot_payloads(inventory, records)


def test_verify_offline_combined_or_supplementary_pool(tmp_path):
    inventory, records = fixture()
    extra = build.boot_payloads(inventory, records)
    src = tmp_path / 'sources'
    src.mkdir()
    profile = dict(embedded=dict(source_commit=inventory['commit']))
    for path, data, key in [('manifest', inventory, 'source_inventory_sha256'),
                            ('boot-payloads', extra, 'boot_payloads_sha256')]:
        blob = json.dumps(data).encode()
        profile[key] = hashlib.sha256(blob).hexdigest()
        (src / (path + '.json')).write_bytes(blob)
    (tmp_path / 'profile.json').write_text(json.dumps(profile))
    plan = audit.source_plan(tmp_path)

    def archive(label, names, content=b'abc'):
        path = tmp_path / label
        with tarfile.open(path, 'w') as tar:
            for name in names:
                item = tarfile.TarInfo(name)
                item.size = len(content)
                tar.addfile(item, io.BytesIO(content))
        return path

    names = list(plan['objects'])
    main = archive('main', names[:-4])
    supplement = archive('extra', names[-4:])
    assert audit.verify_archives(plan, [main, supplement])['source_archive_verified']
    assert not audit.verify_archives(plan, [archive('all', names)])['public_release_authorized']
    for bad in ([main], [main, supplement, supplement], [archive('changed', names, b'bad')]):
        with pytest.raises(ValueError):
            audit.verify_archives(plan, bad)
    (src / 'boot-payloads.json').write_bytes(b'{}')
    with pytest.raises(ValueError):
        audit.source_plan(tmp_path)
