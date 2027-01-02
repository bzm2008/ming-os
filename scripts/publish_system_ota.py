"""Prepare and deliver signed stable system updates. Never reads a signing key."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from assets import ming_ota_mirrors as mirror
from scripts import gitee_ota_assets as gitee_assets

PUBLIC_KEY = Path(__file__).resolve().parents[1] / 'assets/trusted-keys/ota-release.minisign.pub'
PART_SIZE = 1024**3
REPO = 'bzm2008/ming-os'
CHANNEL = 'ming-os-ota-stable'
GITEE = '/repos/bai-sca/ming-os-updates/contents/stable.json'
R2_PREFIX = mirror.R2_PREFIX


def run(*args, payload=None):
    return subprocess.check_output(args, input=payload)


def tag(build):
    if not re.fullmatch('[A-Za-z0-9._-]{1,160}', build):
        raise ValueError('unsafe build ID')
    return 'ming-os-ota-build-' + build


def describe(image, build, directory=None):
    """Stream the same boundaries when preparing, checking and uploading."""
    size = image.stat().st_size
    if not 0 < size <= 32 * PART_SIZE or not re.fullmatch(r'ming-os-[a-zA-Z0-9._-]+\.iso', image.name):
        raise ValueError('invalid image name or size')
    parts = []
    with image.open('rb') as source:
        for offset in range(0, size, PART_SIZE):
            name = image.name + (f'.part{len(parts)+1:03}' if size > PART_SIZE else '')
            destination = directory / name if directory else None
            length = min(PART_SIZE, size - offset)
            digest = hashlib.sha256()
            output = destination.open('xb') if destination else None
            try:
                remaining = length
                while remaining:
                    chunk = source.read(min(mirror.BLOCK, remaining))
                    if not chunk:
                        raise ValueError('ISO changed during read')
                    remaining -= len(chunk)
                    digest.update(chunk)
                    if output:
                        output.write(chunk)
            finally:
                if output:
                    output.close()
            parts.append(dict(url=mirror.PREFIX + tag(build) + '/' + name,
                              size=length, sha256=digest.hexdigest()))
    return parts


def release_fields(image, build, gitee_parts=None):
    """Generate the R2-first fields to include *before* signing a release.

    The digest-addressed R2 key is immutable by convention. Provision that
    public object separately; --publish verifies it but never guesses cloud
    credentials or silently advertises a missing object.
    """
    fields = {'github_parts': describe(image, build)}
    digest = hashlib.sha256()
    with image.open('rb') as source:
        for chunk in iter(lambda: source.read(mirror.BLOCK), b''):
            digest.update(chunk)
    fields.update(filename=image.name, size=image.stat().st_size,
                  checksum=digest.hexdigest(),
                  download_url=R2_PREFIX + 'ota/' + digest.hexdigest() + '.iso')
    if gitee_parts != 0:
        fields['gitee_parts'] = gitee_assets.describe(image, tag(build), gitee_parts)
    return fields


def verify_signature(data):
    canonical = run('jq', 'del(.signature, .minisign_signature)', payload=json.dumps(data).encode())
    with tempfile.TemporaryDirectory() as temp:
        message, signature = Path(temp) / 'message', Path(temp) / 'message.minisig'
        message.write_bytes(canonical)
        signature.write_text(data['signature'])
        try:
            run('minisign', '-V', '-q', '-p', PUBLIC_KEY, '-m', message, '-x', signature)
        except subprocess.CalledProcessError as exc:
            raise ValueError('invalid system OTA signature') from exc


def supported_stable_build(version, build):
    numbers = tuple(int(part) for part in version.split('.'))
    numbers += (0,) * (4 - len(numbers))
    if numbers >= (26, 4, 5, 0):
        return bool(re.fullmatch(
            re.escape(version.replace('.', ''))
            + r'-[A-Za-z0-9][A-Za-z0-9._-]*-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z', build))
    if numbers[:2] == (26, 4):
        return version == '26.4.1' and bool(re.fullmatch(
            r'2641-rc[0-9]+-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z', build))
    return True


def deliver(data, image, publish_now):
    verify_signature(data)
    version = data['version']
    build = data['build_id']
    # Base64-encoded Gitee CLI fields must fit a single Linux argv entry.
    if (data['schema'] != 'ming.update.discovery.v1' or data['channel'] != 'stable'
            or data['delivery'] != 'iso' or data['update_type'] != 'major'
            or not isinstance(data['capability'], str) or data.get('prerelease') is not False or data.get('error')
            or 'patch_script_url' in data
            or not all(data[key] is True for key in ('has_update', 'available', 'ready'))
            or not re.fullmatch(r'Ming OS OTA(?:[ :/_-].*)?', data['trusted_comment'])
            or not re.fullmatch(r'\d+(?:\.\d+){1,3}', version, re.ASCII)
            or not supported_stable_build(version, build)
            or not data['download_url'].startswith(mirror.PRODUCTION)
            or image.name != data['filename']
            or not re.fullmatch(r'ming-os-' + re.escape(version) + r'(?:[-_][a-zA-Z0-9._-]+)?\.iso', image.name)
            or type(data['size']) is not int or data['size'] != image.stat().st_size
            or len(json.dumps(data).encode()) > 90000):
        raise ValueError('incompatible stable OTA manifest')
    mirror.validate_manifest(data)
    if 'gitee_parts' in data and gitee_assets.describe(image, tag(build), len(data['gitee_parts'])) != data['gitee_parts']:
        raise ValueError('Gitee asset list does not match ISO')
    if describe(image, build) != data['github_parts']:
        raise ValueError('GitHub asset list does not match ISO')
    digest = hashlib.sha256()
    with image.open('rb') as source:
        for chunk in iter(lambda: source.read(mirror.BLOCK), b''):
            digest.update(chunk)
    if digest.hexdigest() != data['checksum'].lower():
        raise ValueError('ISO checksum mismatch')
    if publish_now:
        publish(data, image)


def gh(*args):
    return run('gh', 'release', *args, '--repo', REPO)


def ensure_release(name):
    # Never overwrite an existing build asset. A failed create also stops delivery.
    try:
        view = json.loads(gh('view', name, '--json', 'isDraft,assets'))
    except subprocess.CalledProcessError:
        # 'gh release view' also fails on auth, rate limits and network errors.
        try:
            run('gh', 'api', '--include', f'repos/{REPO}/releases/tags/{name}')
        except subprocess.CalledProcessError as exc:
            if not re.match(rb'HTTP/\S+ 404(?: |\r?\n)', exc.output or b''):
                raise
        else:
            raise
        gh('create', name, '--title', name, '--notes', 'Ming OS system OTA', '--latest=false')
        return {}
    if view['isDraft']:
        raise ValueError('private draft is not a delivery channel')
    return {item['name']: item for item in view['assets']}


def stage_assets(data, image, directory):
    build = data['build_id']
    if describe(image, build, directory) != data['github_parts']:
        raise ValueError('ISO changed after validation')
    if 'gitee_parts' in data:
        gitee_assets.stage(image, tag(build), data['gitee_parts'])
    existing = ensure_release(tag(build))
    for part in data['github_parts']:
        name = part['url'].rsplit('/', 1)[1]
        if name not in existing:
            gh('upload', tag(build), directory / name)


def verify_remote(data):
    def verified_body(response, size, checksum):
        digest, length, last = hashlib.sha256(), 0, b''
        for chunk in iter(lambda: response.read(mirror.BLOCK), b''):
            length += len(chunk)
            if length > size:
                return None
            digest.update(chunk)
            last = chunk[-1:]
        return last if length == size and digest.hexdigest() == checksum.lower() else None

    # Read back every advertised part anonymously, including pre-existing assets.
    verified_complete = set()
    for part in [*data.get('gitee_parts', []), *data['github_parts']]:
        with mirror.open_asset(part['url'], 0, part['size']) as response:
            if verified_body(response, part['size'], part['sha256']) is None:
                return False
        if part['size'] == data['size'] and part['sha256'].lower() == data['checksum'].lower():
            verified_complete.add(part['url'])
    # Verify every declared direct mirror too. A GitHub full image on another
    # release tag is not covered by successful reads of numbered parts.
    for url in mirror.validate_manifest(data):
        if url in verified_complete:
            continue
        size = data['size']
        if mirror.ASSET.fullmatch(url):
            with mirror.open_asset(url, 0, size) as response:
                if verified_body(response, size, data['checksum']) is None:
                    return False
            continue
        if size < 2:
            return False

        def whole_response(response):
            if response.status != 200 or response.headers.get('Content-Length') != str(size):
                return None
            return verified_body(response, size, data['checksum'])

        with mirror.request(url, 0) as response:
            last_byte = whole_response(response)
        if last_byte is None:
            return False
        with mirror.request(url, size - 1) as response:
            if response.status == 200 and url.startswith(R2_PREFIX):
                if whole_response(response) is None:
                    return False
            elif not (response.status == 206 and response.headers.get('Content-Length') == '1'
                      and response.headers.get('Content-Range') == f'bytes {size-1}-{size-1}/{size}'
                      and response.read(2) == last_byte):
                return False
    return True


def gitee_snapshot():
    listing = json.loads(run('gitee', 'api', GITEE.rsplit('/', 1)[0] + '?ref=main'))
    previous = next((item['sha'] for item in listing if item['name'] == 'stable.json'), None)
    if previous is None:
        return None, None
    entry = json.loads(run('gitee', 'api', GITEE + '?ref=main'))
    if entry['sha'] != previous:
        raise ValueError('Gitee changed during preflight')
    return previous, base64.b64decode(entry['content'])


def github_snapshot():
    if 'stable.json' not in ensure_release(CHANNEL):
        return None
    return run('curl', '--disable', '-fsSL', '--proto', '=https', '--proto-redir', '=https',
               '--max-redirs', '3', '--max-time', '30', '--max-filesize', '262144',
               mirror.PREFIX + CHANNEL + '/stable.json')


def update_channels(data, directory):
    stable = directory / 'stable.json'
    payload = json.dumps(data).encode()
    previous, old_gitee = gitee_snapshot()
    old_github = github_snapshot()
    try:
        if old_github != payload:
            stable.write_bytes(payload)
            gh('upload', CHANNEL, stable, '--clobber')
            if github_snapshot() != payload:
                raise ValueError('GitHub stable readback failed')
        if old_gitee != payload:
            fields = ['-f', 'sha=' + previous] if previous else []
            run('gitee', 'api', GITEE, '-X', 'PUT' if previous else 'POST', '-f', 'branch=main',
                '-f', 'message=Publish system OTA ' + data['build_id'],
                '-f', 'content=' + base64.b64encode(payload).decode(), *fields)
        if run('curl', '--disable', '-fsSL', '--proto', '=https', '--proto-redir', '=https',
               '--max-redirs', '1', '--max-time', '30', '--max-filesize', '262144',
               'https://gitee.com/bai-sca/ming-os-updates/raw/main/stable.json') != payload:
            raise ValueError('Gitee stable readback failed')
    except Exception as error:
        # Gitee is the last write. A timeout may mean the write succeeded.
        # Never undo an acknowledged promotion or overwrite a different release.
        if old_github != payload and old_gitee != payload:
            try:
                if gitee_snapshot() == (previous, old_gitee):
                    current = github_snapshot()
                    if current != old_github:
                        if current not in (None, payload):
                            raise ValueError('another publisher changed GitHub')
                        if old_github is None:
                            gh('delete-asset', CHANNEL, 'stable.json', '--yes')
                        else:
                            stable.write_bytes(old_github)
                            gh('upload', CHANNEL, stable, '--clobber')
                        if github_snapshot() != old_github:
                            raise ValueError('GitHub rollback readback failed')
            except Exception as recovery:
                raise RuntimeError('Channel state uncertain. Check both channels before retrying.') from recovery
        raise RuntimeError('Publication incomplete. Verify channels and retry the same signed release.') from error


def publish(data, image):
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        stage_assets(data, image, directory)
        if not verify_remote(data):
            raise ValueError('remote ISO verification failed; channels unchanged')
        update_channels(data, directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('iso', type=Path)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--describe', metavar='BUILD_ID')
    inputs.add_argument('--manifest', type=Path)
    parser.add_argument('--publish', action='store_true', help='write GitHub and Gitee channels')
    parser.add_argument('--gitee-parts', type=int, metavar='N',
                        help='limit Gitee to the first N parts during --describe (0 disables Gitee assets)')
    args = parser.parse_args()
    if args.gitee_parts is not None and not args.describe:
        parser.error('--gitee-parts requires --describe')
    if args.describe:
        if args.publish:
            parser.error('--publish requires --manifest')
        print(json.dumps(release_fields(args.iso, args.describe, args.gitee_parts), indent=2))
    else:
        deliver(json.loads(args.manifest.read_bytes()), args.iso, args.publish)
        print('Published and read back both channels.' if args.publish else 'Verified locally. No remote changes.')


if __name__ == '__main__':
    main()
