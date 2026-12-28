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
    fields, checks = {}, False
    for raw in lines:
        line = raw.rstrip('\n')
        if not line:
            if fields:
                yield fields
            fields, checks = {}, False
        elif line.startswith((' ', '\t')):
            if checks:
                fields['objects'].append(line.strip().split())
        else:
            key, _, value = line.partition(':')
            checks = key == 'Checksums-Sha256'
            if checks:
                fields['objects'] = []
            elif key in ('Package', 'Version', 'Directory'):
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


def manifest(index, commit):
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
    print(json.dumps(manifest(Path(sys.argv[1]), sys.argv[2]), indent=2, sort_keys=True))
