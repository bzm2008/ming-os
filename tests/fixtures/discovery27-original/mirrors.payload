"""Bounded release downloads for signed Ming OS ISO manifests."""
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
GITEE_REPOS = ('bai-sca/ming-os-updates', 'bai-sca/ming-os-updates-2', 'bai-sca/ming-os-updates-3')
GITEE_PREFIX = f'https://gitee.com/{GITEE_REPOS[0]}/releases/download/'
GITEE_ASSET = re.compile(
    r'https://gitee\.com/(?:' + '|'.join(map(re.escape, GITEE_REPOS)) + r')/releases/download/'
    r'([a-zA-Z0-9][a-zA-Z0-9._-]{0,180})/(ming-os-[a-zA-Z0-9._-]+\.iso)(\.part[0-9]{3})'
)
R2_PREFIX = 'https://downloads.sca-hub.cn/'
PRODUCTION = (R2_PREFIX, 'https://ming.sca-hub.cn/')
BLOCK = 1024 * 1024


def validate_parts(parts, filename, size, source='github'):
    if not isinstance(parts, list) or not 1 <= len(parts) <= 32:
        raise ValueError('invalid part count')
    total = 0
    tag = None
    for index, part in enumerate(parts, 1):
        match = (GITEE_ASSET if source == 'gitee' else ASSET).fullmatch(part['url'])
        suffix = f'.part{index:03d}' if source == 'gitee' or len(parts) > 1 else None
        if not match or match[2] != filename or match[3] != suffix or (tag and match[1] != tag):
            raise ValueError('unexpected release asset')
        tag = match[1]
        limit = 100000000 if source == 'gitee' else 2**31 - 1
        if type(part['size']) is not int or not 0 < part['size'] <= limit:
            raise ValueError('invalid part size')
        if not re.fullmatch('[0-9a-fA-F]{64}', part['sha256']):
            raise ValueError('invalid part hash')
        total += part['size']
    if type(size) is not int or size <= 0 or (total > size if source == 'gitee' else total != size):
        raise ValueError('part sizes do not match ISO')


def validate_manifest(doc):
    name = doc.get('filename') or doc.get('iso_name') or f"ming-os-{doc.get('version') or doc['latest_version']}.iso"
    mirrors = doc.get('download_mirrors', [])
    if not isinstance(mirrors, list) or len(mirrors) > 8:
        raise ValueError('invalid mirrors')
    if 'github_parts' in doc:
        validate_parts(doc['github_parts'], name, doc['size'])
    if 'gitee_parts' in doc:
        validate_parts(doc['gitee_parts'], name, doc['size'], 'gitee')
    urls = [doc[key] for key in ('download_url', 'url') if doc.get(key) is not None]
    if not urls:
        raise ValueError('missing ISO URL')
    urls.extend(mirrors)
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
    gitee = GITEE_ASSET.fullmatch(url)
    if not gitee and not ASSET.fullmatch(url):
        raise ValueError('unexpected release URL')
    if gitee and offset:
        raise ValueError('Gitee byte ranges are unsupported')
    response = request(url, offset)
    if gitee and response.status in (301, 302, 303, 307, 308):
        repository = url.split('/releases/download/', 1)[0]
        filename = re.escape(gitee[2] + gitee[3])
        # Only the observed two-hop chain is allowed. The attachment must
        # belong to the original repository and both hops keep the filename.
        destinations = (
            re.escape(repository) + r'/attach_files/[0-9]+/download/' + filename,
            r'https://foruda\.gitee\.com/attach_file/[0-9]+/' + filename
            + r'(?:\?[^\s\x00-\x1f\x7f#\\]*)?',
        )
        for destination in destinations:
            location = response.headers.get('Location', '')
            status = response.status
            response.close()
            if status != 302 or not re.fullmatch(destination, location):
                raise ValueError('unexpected Gitee redirect')
            response = request(location, 0)
    elif not gitee and response.status in (301, 302, 303, 307, 308):
        location = response.headers.get('Location', '')
        response.close()
        if not re.fullmatch(r'https://release-assets\.githubusercontent\.com/[^\s#\\]+', location):
            raise ValueError('unexpected GitHub redirect')
        response = request(location, offset)
    if (response.status != (206 if offset else 200)
            or response.headers.get('Content-Length') != str(size - offset)
            or (offset and response.headers.get('Content-Range') != f'bytes {offset}-{size-1}/{size}')):
        response.close()
        raise ValueError('invalid release response or byte range')
    return response


def download_parts(parts, target, iso_size=None):
    # Keep one checksum-bound partial file, including across mirror changes.
    transferred = False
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
            if offset == size and digest.hexdigest() == part['sha256'].lower():
                start += size
                continue
            # Repair a bad complete cache once. Gitee also restarts incomplete
            # parts because it cannot serve byte ranges. Keep later cached data.
            if offset == size or GITEE_ASSET.fullmatch(part['url']):
                output.seek(start)
                offset = 0
                digest = hashlib.sha256()
            while True:
                request_offset = offset
                with open_asset(part['url'], offset, size) as response:
                    while offset < size:
                        chunk = response.read(min(BLOCK, size - offset))
                        if not chunk:
                            raise OSError('short release response')
                        transferred = True
                        output.write(chunk)
                        digest.update(chunk)
                        offset += len(chunk)
                if digest.hexdigest() == part['sha256'].lower():
                    break
                if not request_offset or not ASSET.fullmatch(part['url']):
                    if os.fstat(output.fileno()).st_size <= start + size:
                        output.truncate(start)
                    raise ValueError('part checksum mismatch')
                # A resumed GitHub part may contain a corrupt cached prefix.
                # Restart once. The next request has offset zero and cannot retry.
                output.seek(start)
                offset = 0
                digest = hashlib.sha256()
            start += size
        # Legacy two-argument GitHub calls imply full coverage. An explicit
        # signed size also identifies complete Gitee coverage.
        if iso_size is None and parts and all(ASSET.fullmatch(part['url']) for part in parts):
            iso_size = start
        if start == iso_size:
            output.truncate(start)
    return transferred


def main(args):
    action, manifest, *params = args
    doc = json.loads(Path(manifest).read_bytes())
    urls = validate_manifest(doc)
    if action == 'list':
        candidates = [url for url in urls if url.startswith(R2_PREFIX)]
        candidates.extend(source for source in ('gitee_parts', 'github_parts') if source in doc)
        candidates.extend(url for url in urls if ASSET.fullmatch(url))
        # Legacy production URLs are only useful to manifests without any of
        # the three current sources. They never join the new fallback chain.
        for candidate in candidates or urls:
            print(candidate)
        return
    if action != 'get':
        raise ValueError('unknown operation')
    url, target = params
    if url in ('gitee_parts', 'github_parts'):
        parts = doc[url]
    elif url in urls and ASSET.fullmatch(url):
        parts = [dict(url=url, size=doc['size'], sha256=doc.get('checksum') or doc['sha256'])]
    else:
        raise ValueError('not a release candidate')
    if not download_parts(parts, target, iso_size=doc['size']):
        print('cache')


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException) as error:
        sys.exit(f'Ming OTA mirror unavailable ({type(error).__name__})')
