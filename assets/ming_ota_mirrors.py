"""Bounded GitHub Release downloads for signed Ming OS ISO manifests."""
import hashlib
import http.client
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

PREFIX = 'https://github.com/bzm2008/ming-os/releases/download/'
ASSET = re.compile(re.escape(PREFIX) + r'([a-zA-Z0-9][a-zA-Z0-9._-]{0,180})/(ming-os-[a-zA-Z0-9._-]+\.iso)(\.part[0-9]{3})?')
PRODUCTION = ('https://downloads.sca-hub.cn/', 'https://ming.sca-hub.cn/')
BLOCK = 1024 * 1024


def validate_parts(parts, filename, size):
    if not isinstance(parts, list) or not 1 <= len(parts) <= 32:
        raise ValueError('invalid part count')
    total = 0
    tag = None
    for index, part in enumerate(parts, 1):
        match = ASSET.fullmatch(part['url'])
        suffix = f'.part{index:03d}' if len(parts) > 1 else None
        if not match or match[2] != filename or match[3] != suffix or (tag and match[1] != tag):
            raise ValueError('unexpected GitHub asset')
        tag = match[1]
        if type(part['size']) is not int or not 0 < part['size'] < 2**31:
            raise ValueError('invalid part size')
        if not re.fullmatch('[0-9a-fA-F]{64}', part['sha256']):
            raise ValueError('invalid part hash')
        total += part['size']
    if total != size:
        raise ValueError('part sizes do not match ISO')


def validate_manifest(doc):
    name = doc.get('filename') or doc.get('iso_name') or f"ming-os-{doc.get('version') or doc['latest_version']}.iso"
    mirrors = doc.get('download_mirrors', [])
    if not isinstance(mirrors, list) or len(mirrors) > 8:
        raise ValueError('invalid mirrors')
    if 'github_parts' in doc:
        validate_parts(doc['github_parts'], name, doc['size'])
    urls = [doc.get('download_url') or doc['url'], *mirrors]
    for url in urls:
        if not isinstance(url, str) or re.search(r'[\s\x00-\x1f\x7f@#\\]', url):
            raise ValueError('invalid URL')
        if not url.startswith(PRODUCTION):
            match = ASSET.fullmatch(url)
            if not match or match[2] != name or match[3]:
                raise ValueError('untrusted ISO mirror')
    return list(dict.fromkeys(urls))


def request(url, offset):
    parsed = urlsplit(url)
    conn = http.client.HTTPSConnection(parsed.netloc, timeout=30)
    path = parsed.path + ('?' + parsed.query if parsed.query else '')
    headers = {'User-Agent': 'Ming-OS-OTA', 'Connection': 'close'}
    if offset:
        headers['Range'] = f'bytes={offset}-'
    conn.request('GET', path, headers=headers)
    return conn.getresponse()


def open_asset(url, offset, size):
    if not ASSET.fullmatch(url):
        raise ValueError('unexpected GitHub URL')
    response = request(url, offset)
    if response.status in (301, 302, 303, 307, 308):
        location = response.headers.get('Location', '')
        response.close()
        if not re.fullmatch(r'https://release-assets\.githubusercontent\.com/[^\s#\\]+', location):
            raise ValueError('unexpected GitHub redirect')
        response = request(location, offset)
    if (response.status != (206 if offset else 200)
            or response.headers.get('Content-Length') != str(size - offset)
            or (offset and response.headers.get('Content-Range') != f'bytes {offset}-{size-1}/{size}')):
        response.close()
        raise ValueError('invalid GitHub response or byte range')
    return response


def download_parts(parts, target):
    # Keep one checksum-bound partial file, including across mirror changes.
    fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+b') as output:
        start = 0
        for part in parts:
            size = part['size']
            digest = hashlib.sha256()
            offset = 0
            while offset < size:
                chunk = output.read(min(BLOCK, size - offset))
                if not chunk:
                    break
                digest.update(chunk)
                offset += len(chunk)
            if offset < size:
                with open_asset(part['url'], offset, size) as response:
                    while offset < size:
                        chunk = response.read(min(BLOCK, size - offset))
                        if not chunk:
                            raise OSError('short GitHub response')
                        output.write(chunk)
                        digest.update(chunk)
                        offset += len(chunk)
            if digest.hexdigest() != part['sha256'].lower():
                output.truncate(start)
                raise ValueError('part checksum mismatch')
            start += size
        output.truncate(start)


def main(args):
    action, manifest, *params = args
    doc = json.loads(Path(manifest).read_bytes())
    urls = validate_manifest(doc)
    if action == 'list':
        if 'github_parts' in doc:
            print('github_parts')
        print(*urls, sep='\n')
        return
    if action != 'get':
        raise ValueError('unknown operation')
    url, target = params
    if url == 'github_parts':
        parts = doc['github_parts']
    elif url in urls and ASSET.fullmatch(url):
        parts = [dict(url=url, size=doc['size'], sha256=doc.get('checksum') or doc['sha256'])]
    else:
        raise ValueError('not a GitHub candidate')
    download_parts(parts, target)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException) as error:
        sys.exit(f'Ming OTA mirror unavailable ({type(error).__name__})')
