"""Stage immutable Ming OS ISO segments on the three public Gitee releases."""
import hashlib
import http.client
import json
import subprocess
import uuid

from assets.ming_ota_mirrors import GITEE_REPOS, validate_parts

PART_SIZE = 96_000_000
REPO_BYTES = 1_000_000_000


def describe(image, release_tag, count=None):
    size = image.stat().st_size
    maximum = min((size + PART_SIZE - 1) // PART_SIZE, 10 * len(GITEE_REPOS))
    if count is None:
        count = maximum
    if type(count) is not int or not 1 <= count <= maximum:
        raise ValueError('invalid Gitee segment count')
    parts = []
    with image.open('rb') as source:
        for index in range(count):
            repo = GITEE_REPOS[index * len(GITEE_REPOS) // count]
            name = f'{image.name}.part{index + 1:03d}'
            chunk = source.read(PART_SIZE)
            if len(chunk) != min(PART_SIZE, size - index * PART_SIZE):
                raise ValueError('ISO changed while preparing Gitee parts')
            parts.append(dict(url=f'https://gitee.com/{repo}/releases/download/{release_tag}/{name}',
                              size=len(chunk), sha256=hashlib.sha256(chunk).hexdigest()))
    validate_parts(parts, image.name, size, 'gitee')
    return parts


def api(path, *args):
    return json.loads(subprocess.check_output(['gitee', 'api', path, *args]))


def pages(path):
    for n in range(1, 101):
        items = api(f'{path}?per_page=100&page={n}')
        if not isinstance(items, list):
            raise ValueError('unexpected Gitee listing')
        yield from items
        if len(items) < 100:
            return
    raise ValueError('incomplete Gitee listing')


def inventory(repo, release_tag, parts):
    root = '/repos/' + repo
    meta = api(root)
    if meta['private'] is not False or meta['full_name'] != repo:
        raise ValueError('Gitee repository must be public')
    used, release_id, existing = 0, None, {}
    for release in pages(root + '/releases'):
        rid = int(release['id'])
        if release['tag_name'] == release_tag:
            release_id = rid
        for asset in pages(f'{root}/releases/{rid}/attach_files'):
            used += asset['size']
            if rid == release_id:
                if asset['name'] in existing:
                    raise ValueError('duplicate Gitee attachment')
                existing[asset['name']] = asset
    for part in parts:
        name = part['url'].rsplit('/', 1)[1]
        if name not in existing:
            used += part['size']
        elif (existing[name]['size'] != part['size'] or
              existing[name]['browser_download_url'] != part['url']):
            raise ValueError('Gitee attachment conflict')
    if used > REPO_BYTES:
        raise ValueError(f'{repo} has insufficient attachment space')
    return release_id, meta['default_branch'], existing


def upload(repo, release_id, name, chunk):
    # The CLI only accepts JSON. Send multipart directly to Gitee, with the
    # CLI token in memory only. Never forward it to a download or redirect.
    boundary = uuid.uuid4().hex
    header = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
              'Content-Type: application/octet-stream\r\n\r\n').encode()
    trailer = f'\r\n--{boundary}--\r\n'.encode()
    token = subprocess.check_output(['gitee', 'auth', 'token', '--hostname', 'gitee.com']).decode().strip()
    conn = http.client.HTTPSConnection('gitee.com', timeout=180)
    try:
        conn.putrequest('POST', f'/api/v5/repos/{repo}/releases/{release_id}/attach_files')
        conn.putheader('Authorization', 'token ' + token)
        conn.putheader('Content-Type', 'multipart/form-data; boundary=' + boundary)
        conn.putheader('Content-Length', str(len(header) + len(chunk) + len(trailer)))
        conn.endheaders()
        for block in (header, chunk, trailer):
            conn.send(block)
        response = conn.getresponse()
        if response.status != 201:
            raise ValueError(f'Gitee upload failed (HTTP {response.status})')
        asset = json.loads(response.read(65536))
        if asset['name'] != name or asset['size'] != len(chunk):
            raise ValueError('unexpected Gitee upload receipt')
    finally:
        conn.close()


def stage(image, release_tag, parts):
    if describe(image, release_tag, len(parts)) != parts:
        raise ValueError('Gitee asset list does not match ISO')
    groups = {}
    for index, part in enumerate(parts):
        repo = GITEE_REPOS[index * len(GITEE_REPOS) // len(parts)]
        groups.setdefault(repo, []).append(part)
    plans = {repo: inventory(repo, release_tag, group) for repo, group in groups.items()}
    with image.open('rb') as source:
        for repo, group in groups.items():
            release_id, branch, existing = plans[repo]
            if release_id is None:
                result = api(f'/repos/{repo}/releases', '-X', 'POST', '--body', json.dumps(dict(
                    tag_name=release_tag, target_commitish=branch, name=release_tag,
                    body='Ming OS ISO 分片。请按主仓库清单顺序拼接并验证 SHA-256。单片不能安装。',
                    prerelease=True)))
                if result['tag_name'] != release_tag:
                    raise ValueError('unexpected Gitee release')
                release_id = int(result['id'])
            for part in group:
                name = part['url'].rsplit('/', 1)[1]
                chunk = source.read(part['size'])
                if hashlib.sha256(chunk).hexdigest() != part['sha256']:
                    raise ValueError('ISO changed before Gitee upload')
                if name not in existing:
                    upload(repo, release_id, name, chunk)
