"""Exact Debian source ZIP recipe; no extraction or code execution."""
from pathlib import Path
from urllib.parse import urlsplit
import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile

VERSION = '27.0.3'
RUN = '53295079072'
COMMIT = 'add7674b002f69ceacc75360c4eb709e3e5eead0'
EPOCH = 1798891628
OLD_COMMIT = '9bf7a20f919e00005965d8754c2124c396be555e'
OLD = {
    'size': 5683686869,
    'sha256': '0cfd138828703978ed5b9ff27159f4a6bf4287b4c6566a0f6fb62ed5a7985eb4',
    'manifest.json': '866a7a2dea0b06236c43b72115de21a0fac1bbb681fe5cc88803b9e6e324bedc',
    'boot-payloads.json': '2fe59235e0d223e30d8739b502bebef2adf891daddf4b33f471cb514629faa58',
}
NAMES = ('manifest.json', 'boot-payloads.json')
HEX = re.compile('[0-9a-f]{64}')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def stream(source, sink=None):
    size, digest = 0, hashlib.sha256()
    for block in iter(lambda: source.read(1024 * 1024), b''):
        size += len(block)
        digest.update(block)
        if sink is not None:
            sink.write(block)
    return digest.hexdigest(), size


def read_json(path):
    return json.loads(path.read_bytes())


def sources(blobs, commit):
    manifest = json.loads(blobs['manifest.json'])
    boot = json.loads(blobs['boot-payloads.json'])
    require(manifest['commit'] == boot['commit'] == commit, 'source commit mismatch')
    require(manifest['schema'] == boot['schema'] == 1, 'source schema mismatch')
    require(not manifest['missing_sources'] and not manifest['missing_notices'], 'source mapping incomplete')
    require(boot['public_release_authorized'] is False and boot['source_archive_verified'] is False,
            'unexpected immutable boot receipt')
    rows = {}
    groups = {}
    for group in manifest['sources'] + boot['extra_sources']:
        pair = group['source'], group['version']
        require(pair not in groups, 'duplicated source version')
        require(group['index'] in manifest['source_indices']
                and HEX.fullmatch(manifest['source_indices'][group['index']]), 'unbound source index')
        require(sum(row['url'].endswith('.dsc') for row in group['files']) == 1, 'missing/duplicate DSC')
        groups[pair] = group
        for row in group['files']:
            url = urlsplit(row['url'])
            path = url.path[1:]
            require(url.scheme == 'https' and not url.query and not url.fragment
                    and ((url.netloc == 'deb.debian.org' and path.startswith('debian/pool/'))
                         or (url.netloc == 'security.debian.org' and path.startswith('debian-security/pool/')))
                    and re.fullmatch(r'debian(?:-security)?/pool/[a-zA-Z0-9._+~/-]+', path)
                    and '..' not in path and '//' not in path, 'unsafe Debian source URL')
            require(type(row['size']) is int and 0 < row['size'] < 2**30
                    and HEX.fullmatch(row['sha256']), 'bad source object metadata')
            require(path not in rows or rows[path] == row, 'conflicting source path')
            rows[path] = row
    actual = {row['binary']: row for row in manifest['installed']}
    require(len(actual) == len(manifest['installed']), 'duplicate installed binary')
    for row in actual.values():
        require((row['source'], row['source_version']) in groups or row.get('ming_commit') == commit,
                'missing installed source')
    expected = {name for name in actual if name in (
        'shim-signed', 'shim-helpers-amd64-signed', 'grub-efi-amd64-signed')
        or re.fullmatch(r'linux-image-[0-9][a-z0-9.+-]*-amd64', name)}
    require(len(boot['links']) == len(expected) and {row['binary'] for row in boot['links']} == expected,
            'boot wrapper mapping incomplete')
    required = set()
    for link in boot['links']:
        item = actual[link['binary']]
        require((link['version'], link['wrapper'], link['wrapper_version'], link['copyright_sha256']) ==
                (item['version'], item['source'], item['source_version'], item['copyright_sha256']),
                'boot wrapper mismatch')
        required.update(((link['wrapper'], link['wrapper_version']), (link['source'], link['source_version'])))
    require(any(name == 'linux' for name, version in required) and required.issubset(groups),
            'underlying Linux or signed boot source missing')
    boot_paths = {
        urlsplit(row['url']).path[1:]
        for pair in required for row in groups[pair]['files']
    }
    return rows, {'source_count': len(groups), 'binary_count': len(actual),
                  'boot_objects': len(boot_paths)}, boot_paths


def delta(old, new, counts):
    reused = sorted(path for path, row in new.items() if old.get(path) == row)
    needed = sorted(set(new)-set(reused))
    discarded = sorted(set(old)-set(reused))
    totals = dict(counts, object_count=len(new), payload_bytes=sum(row['size'] for row in new.values()),
                  reused=len(reused), reused_bytes=sum(new[path]['size'] for path in reused),
                  new=len(needed), new_bytes=sum(new[path]['size'] for path in needed),
                  discarded=len(discarded))
    return totals, reused, needed, discarded


def regular(path):
    require(path.resolve() == path.absolute() and path.is_file()
            and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
            'expected private ordinary file: '+str(path))


def open_previous(path, archive):
    regular(path)
    require(path.stat().st_size == OLD['size'], 'old ZIP size mismatch')
    blobs = {name:archive.read(name) for name in NAMES}
    require(all(sha(blobs[name]) == OLD[name] for name in NAMES), 'old ZIP manifest mismatch')
    old, _, _ = sources(blobs, OLD_COMMIT)
    entries = archive.infolist()
    require(len(entries) == len(old)+3 and set(archive.namelist()) == set(old)|set(NAMES)|{'README.txt'},
            'old ZIP member inventory mismatch')
    for item in entries:
        if item.filename in old:
            require(item.file_size == old[item.filename]['size'], 'old ZIP member size mismatch')
    return old



def create(partial,rows,reused,previous,root,blobs,build,request):
    reuse = set(reused)
    def zi(name,size):
        entry = zipfile.ZipInfo(name,(2027,1,2,0,0,0))
        entry.external_attr = (stat.S_IFREG | 0o644)<<16
        entry.file_size = size
        return entry
    with zipfile.ZipFile(partial,'x',compression=zipfile.ZIP_STORED,allowZip64=True) as target:
        for index,(name,row) in enumerate(sorted(rows.items()),1):
            source = previous.open(name) if name in reuse else (root/'objects'/row['sha256']).open('rb')
            with source,target.open(zi(name,row['size']),'w',force_zip64=True) as sink:
                require(stream(source,sink)==(row['sha256'],row['size']),'wrong source object: '+name)
            if index % 500 == 0:
                print('PROGRESS copied',index,flush=True)
        for name,data in sorted(blobs.items()):
            target.writestr(zi(name,len(data)),data)
        readme = (f"Ming OS {VERSION} amd64 Debian source materials\n"
                  f"{build['source_commit']}\n{build['iso_sha256']}\n"
                  f"Build run {request['run']}\n"
                  "Use the union of manifest.json sources and boot-payloads.json extra_sources. "
                  "Archive member paths omit the HTTPS origin. ZIP64 reader required. "
                  "The embedded build inventories are unchanged; this private archive has a separate readback receipt.\n").encode()
        target.writestr(zi('README.txt',len(readme)),readme)
