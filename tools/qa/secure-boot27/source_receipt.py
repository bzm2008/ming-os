"""List or verify exact signed wrapper and underlying source objects, entirely offline."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tarfile
from urllib.parse import urlsplit


def bound(path, digest):
    if path.is_symlink() or not path.is_file():
        raise ValueError('missing ordinary inventory file')
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('inventory checksum mismatch')
    return json.loads(data)


def source_plan(media):
    profile = json.loads((media / 'profile.json').read_bytes())
    primary = bound(media / 'sources/manifest.json', profile['source_inventory_sha256'])
    extra = bound(media / 'sources/boot-payloads.json', profile['boot_payloads_sha256'])
    commit = profile['embedded']['source_commit']
    if (primary['commit'] != commit or extra['commit'] != commit or extra['schema'] != 1
            or extra['public_release_authorized'] is not False or extra['source_archive_verified'] is not False):
        raise ValueError('invalid boot inventory identity')
    wanted = set()
    actual = {p['binary']: p for p in primary['installed']}
    expected = {n for n in actual if n in ('shim-signed', 'shim-helpers-amd64-signed', 'grub-efi-amd64-signed')
                or re.fullmatch(r'linux-image-[0-9][a-z0-9.+-]*-amd64', n)}
    if len(extra['links']) != len(expected) or {item['binary'] for item in extra['links']} != expected:
        raise ValueError('incomplete signed wrapper list')
    for link in extra['links']:
        row = actual[link['binary']]
        if (link['version'], link['wrapper'], link['wrapper_version'], link['copyright_sha256']) != (
                row['version'], row['source'], row['source_version'], row['copyright_sha256']):
            raise ValueError('wrapper differs from the installed inventory')
        wanted.update([(link['wrapper'], link['wrapper_version']), (link['source'], link['source_version'])])
    if not any(name == 'linux' for name, version in wanted):
        raise ValueError('no kernel sources')
    objects = {}
    for src in primary['sources'] + extra['extra_sources']:
        pair = src['source'], src['version']
        if pair not in wanted:
            continue
        wanted.remove(pair)
        if src['index'] not in primary['source_indices'] or sum(
                f['url'].endswith('.dsc') for f in src['files']) != 1:
            raise ValueError('unbound source record')
        for obj in src['files']:
            url = urlsplit(obj['url'])
            path = url.path[1:]
            if (url.scheme != 'https' or url.netloc not in ('deb.debian.org', 'security.debian.org')
                    or url.query or url.fragment or '..' in path or '//' in path
                    or not re.fullmatch(r'debian(?:-security)?/pool/[a-zA-Z0-9._+~/-]+', path)
                    or path in objects or type(obj['size']) != int or not 0 < obj['size'] < 2 ** 30
                    or not re.fullmatch('[0-9a-f]{64}', obj['sha256'])):
                raise ValueError('unsafe or duplicated source object')
            objects[path] = obj
    if wanted:
        raise ValueError('corresponding source missing')
    return dict(commit=commit, objects=objects, source_archive_verified=False, public_release_authorized=False)


def verify_archives(plan, archives):
    seen = set()
    for path in archives:
        if not path.is_file() or path.is_symlink():
            raise ValueError('expected a regular source tar')
        with tarfile.open(path, 'r:') as archive:
            for entry in archive:
                if entry.name not in plan['objects']:
                    continue  # The primary source pool also contains unrelated package sources.
                expected = plan['objects'][entry.name]
                if not entry.isreg() or entry.name in seen or entry.size != expected['size']:
                    raise ValueError('unexpected source tar entry')
                with archive.extractfile(entry) as data:
                    if hashlib.file_digest(data, 'sha256').hexdigest() != expected['sha256']:
                        raise ValueError('incorrect source object')
                seen.add(entry.name)
    if seen != set(plan['objects']):
        raise ValueError('boot source pool is incomplete')
    return dict(plan, source_archive_verified=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('media', type=Path)
    parser.add_argument('--verify', nargs='+', type=Path, metavar='SOURCE_TAR')
    args = parser.parse_args()
    result = source_plan(args.media)
    if args.verify:
        result = verify_archives(result, args.verify)
    print(json.dumps(result, sort_keys=True, indent=2))
