"""Map the installed Debian binaries to exact source objects from authenticated APT metadata."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


def digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def installed(commit):
    fmt = '\t'.join('${' + v + '}' for v in (
        'Package', 'Version', 'Architecture', 'source:Package', 'source:Version', 'Section',
        'db:Status-Status')) + '\n'
    data = subprocess.check_output(['dpkg-query', '-W', '-f=' + fmt], universal_newlines=True)
    rows = []
    for line in data.splitlines():
        package, version, arch, src, rev, section, status = line.split('\t')
        if status != 'installed':
            continue
        notice = Path('/usr/share/doc', package, 'copyright')
        entry = dict(binary=package, version=version, architecture=arch,
                     source=src, source_version=rev, section=section,
                     copyright_sha256=digest(notice) if notice.is_file() else None)
        if package.startswith('ming-'):
            entry['ming_commit'] = commit
        rows.append(entry)
    return rows


def sections(lines):
    fields, checks, key = {}, False, None
    for raw in lines:
        line = raw.rstrip('\n')
        if not line:
            if fields:
                yield fields
            fields, checks, key = {}, False, None
        elif line.startswith((' ', '\t')):
            if checks:
                fields['objects'].append(line.strip().split())
            elif key == 'Package-List' and fields.get('Package') in ('linux', 'grub2', 'shim'):
                fields.setdefault('produces', set()).add(line.strip().split(' ', 1)[0])
            elif key in ('Build-Depends', 'Build-Depends-Arch', 'Binary'):
                fields[key] += ' ' + line.strip()
        else:
            key, _, value = line.partition(':')
            checks = key == 'Checksums-Sha256'
            if checks:
                fields['objects'] = []
            elif key in ('Package', 'Version', 'Directory', 'Build-Depends', 'Build-Depends-Arch', 'Binary'):
                fields[key] = value.strip()
    if fields:
        yield fields


def source_objects(record, origin):
    folder = record['Directory']
    if not re.fullmatch(r'pool/(main|contrib|non-free-firmware|updates)/[a-zA-Z0-9.+_/-]+', folder
                        ) or '..' in folder or '//' in folder:
        raise ValueError('Unrecognized Debian source directory')
    result = []
    for sha, length, name in record['objects']:
        if (not re.fullmatch('[a-f0-9]{64}', sha)
                or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._+~%-]+', name)
                or not length.isdecimal() or int(length) <= 0):
            raise ValueError('Invalid source metadata')
        result.append(dict(url=f'{origin}/{folder}/{name}', size=int(length), sha256=sha))
    if sum(o['url'].endswith('.dsc') for o in result) != 1:
        raise ValueError('Expected one source descriptor')
    return result


# Signed wrappers contain signing metadata and are not a substitute for the
# sources from which the unsigned inputs were built. Use the actual build
# dependencies, never punctuation-based version reconstruction.
BOOT_WRAPPERS = {
    'grub-efi-amd64-signed': ('grub-efi-amd64-unsigned', 'grub2'),
    'shim-signed': ('shim-unsigned', 'shim'),
    'shim-helpers-amd64-signed': ('shim-unsigned', 'shim'),
}
BOOT_SOURCES = {'linux', 'linux-signed-amd64', 'grub2', 'shim'} | set(BOOT_WRAPPERS)


def boot_payloads(inventory, records):
    primary = {(r['source'], r['version']) for r in inventory['sources']}
    links, extra = [], {}
    for row in inventory['installed']:
        name = row['binary']
        if re.fullmatch(r'linux-image-[0-9][a-z0-9.+-]*-amd64', name):
            wrapper, dependency, source = 'linux-signed-amd64', name + '-unsigned', 'linux'
        elif name in BOOT_WRAPPERS:
            wrapper = name
            dependency, source = BOOT_WRAPPERS[name]
        else:
            continue
        key = wrapper, row['source_version']
        if (row['source'] != wrapper or key not in primary or key not in records
                or row['architecture'] != 'amd64' or not row['copyright_sha256']):
            raise ValueError('missing signed boot wrapper or notice: ' + name)
        record = records[key][0]
        deps = ', '.join(record.get(field, '') for field in ('Build-Depends', 'Build-Depends-Arch'))
        versions = re.findall(r'(?:^|,)\s*' + re.escape(dependency) +
                              r'\s*\(=\s*([0-9a-zA-Z.+:~-]+)\)', deps)
        if len(versions) != 1:
            raise ValueError('ambiguous or unpinned boot dependency: ' + name)
        payload = source, versions[0]
        if payload not in records:
            raise ValueError('missing underlying boot source: ' + str(payload))
        raw, index, origin = records[payload]
        produced = {v.strip() for v in raw.get('Binary', '').split(',')} | raw.get('produces', set())
        if dependency not in produced:
            raise ValueError('unsigned input is not produced by this source')
        if payload not in primary:
            extra[payload] = dict(source=source, version=versions[0], index=index,
                                  files=source_objects(raw, origin))
        links.append(dict(binary=name, version=row['version'], wrapper=wrapper, wrapper_version=key[1],
                          copyright_sha256=row['copyright_sha256'], build_input=dependency,
                          source=source, source_version=versions[0]))
    if not any(link['source'] == 'linux' for link in links):
        raise ValueError('no signed Debian kernel payload')
    return dict(schema=1, commit=inventory['commit'], links=links,
                extra_sources=[extra[key] for key in sorted(extra)],
                source_archive_verified=False, public_release_authorized=False)


def manifest(index, commit, boot_records=None):
    rows = installed(commit)
    keys = {(r['source'], r['source_version']) for r in rows if 'ming_commit' not in r}
    indices, objects = {}, {}
    for path in sorted(index.glob('*_Sources*')):
        if not path.is_file():
            continue
        origin = ('https://security.debian.org/debian-security'
                  if path.name.startswith('security.debian.org_debian-security_')
                  else 'https://deb.debian.org/debian')
        indices[path.name] = digest(path)
        with subprocess.Popen(['/usr/lib/apt/apt-helper', 'cat-file', path],
                              stdout=subprocess.PIPE, universal_newlines=True, errors='replace') as proc:
            for record in sections(proc.stdout):
                key = record['Package'], record['Version']
                if boot_records is not None and key[0] in BOOT_SOURCES:
                    boot_records.setdefault(key, (record, path.name, origin))
                if key in keys and key not in objects:
                    objects[key] = dict(source=key[0], version=key[1], index=path.name,
                                        files=source_objects(record, origin))
            if proc.wait():
                raise ValueError('Cannot decode APT source index')
    missing = sorted(keys - objects.keys())
    notices = [r['binary'] for r in rows if not r['copyright_sha256']]
    if (not re.fullmatch('[a-f0-9]{40}', commit) or len(objects) < 500 or
            not all(any('_' + channel + '_' in p for p in indices)
                    for channel in ('trixie', 'trixie-updates', 'trixie-security'))):
        raise ValueError('Incomplete input set')
    return dict(schema=1, commit=commit, installed=rows, source_indices=indices,
                sources=list(objects.values()), missing_sources=missing, missing_notices=notices,
                summary=dict(installed=len(rows), mapped_sources=len(objects),
                             missing_sources=len(missing), missing_notices=len(notices),
                             source_archive_verified=False, public_release_authorized=False))


if __name__ == '__main__':
    records = {} if sys.argv[3:] == ['release-candidate'] else None
    data = manifest(Path(sys.argv[1]), sys.argv[2], records)
    if records is not None:
        output = Path(sys.argv[1]).parent / 'boot-payloads.json'
        with output.open('x') as stream:
            json.dump(boot_payloads(data, records), stream, indent=2, sort_keys=True)
            stream.write('\n')
    print(json.dumps(data, indent=2, sort_keys=True))
