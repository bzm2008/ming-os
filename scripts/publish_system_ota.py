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

PUBLIC_KEY = Path(__file__).resolve().parents[1] / 'assets/trusted-keys/ota-release.minisign.pub'
PART_SIZE = 1024**3
REPO = 'bzm2008/ming-os'
CHANNEL = 'ming-os-ota-stable'
GITEE = '/repos/bai-sca/ming-os-updates/contents/stable.json'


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


def deliver(data, image, publish_now):
    verify_signature(data)
    version = data['version']
    build = data['build_id']
    # Base64-encoded Gitee CLI fields must fit a single Linux argv entry.
    if (data['schema'] != 'ming.update.discovery.v1' or data['channel'] != 'stable'
            or data['delivery'] != 'iso' or data['update_type'] != 'major'
            or not isinstance(data['capability'], str) or data.get('prerelease') or data.get('error')
            or 'patch_script_url' in data
            or not all(data[key] is True for key in ('has_update', 'available', 'ready'))
            or not re.fullmatch(r'Ming OS OTA(?:[ :/_-].*)?', data['trusted_comment'])
            or not re.fullmatch(r'\d+(?:\.\d+){1,3}', version, re.ASCII)
            or (re.match(r'^26\.4(?:\.|$)', version) and (version != '26.4.1' or not re.fullmatch(
                r'2641-rc[0-9]+-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z', build)))
            or not data['download_url'].startswith(mirror.PRODUCTION)
            or image.name != data['filename']
            or not re.fullmatch(r'ming-os-' + re.escape(version) + r'(?:[-_][a-zA-Z0-9._-]+)?\.iso', image.name)
            or type(data['size']) is not int or data['size'] != image.stat().st_size
            or len(json.dumps(data).encode()) > 90000):
        raise ValueError('incompatible stable OTA manifest')
    mirror.validate_manifest(data)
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
        gh('create', name, '--title', name, '--notes', 'Ming OS system OTA', '--latest=false')
        return {}
    if view['isDraft']:
        raise ValueError('private draft is not a delivery channel')
    return {item['name']: item for item in view['assets']}


def stage_assets(data, image, directory):
    build = data['build_id']
    if describe(image, build, directory) != data['github_parts']:
        raise ValueError('ISO changed after validation')
    existing = ensure_release(tag(build))
    for part in data['github_parts']:
        name = part['url'].rsplit('/', 1)[1]
        if name not in existing:
            gh('upload', tag(build), directory / name)


def verify_remote(data):
    # Verify anonymous GitHub bytes and the production fallback, not just API metadata.
    for part in data['github_parts']:
        digest = hashlib.sha256()
        with mirror.open_asset(part['url'], 0, part['size']) as response:
            for chunk in iter(lambda: response.read(mirror.BLOCK), b''):
                digest.update(chunk)
        if digest.hexdigest() != part['sha256']:
            return False
    digest = hashlib.sha256()
    with mirror.request(data['download_url'], 0) as response:
        if response.status != 200 or response.headers.get('Content-Length') != str(data['size']):
            return False
        for chunk in iter(lambda: response.read(mirror.BLOCK), b''):
            digest.update(chunk)
    return digest.hexdigest() == data['checksum'].lower()


def update_channels(data, directory):
    stable = directory / 'stable.json'
    stable.write_bytes(json.dumps(data).encode())
    ensure_release(CHANNEL)
    gh('upload', CHANNEL, stable, '--clobber')
    if run('curl', '--disable', '-fsSL', '--proto', '=https', '--proto-redir', '=https',
           '--max-redirs', '3', '--max-time', '30', '--max-filesize', '262144',
           mirror.PREFIX + CHANNEL + '/stable.json') != stable.read_bytes():
        raise ValueError('GitHub stable readback failed')
    listing = json.loads(run('gitee', 'api', GITEE.rsplit('/', 1)[0] + '?ref=main'))
    previous = next((item['sha'] for item in listing if item['name'] == 'stable.json'), None)
    fields = ['-f', 'sha=' + previous] if previous else []
    run('gitee', 'api', GITEE, '-X', 'PUT' if previous else 'POST', '-f', 'branch=main',
        '-f', 'message=Publish system OTA ' + data['build_id'],
        '-f', 'content=' + base64.b64encode(stable.read_bytes()).decode(), *fields)
    if run('curl', '--disable', '-fsS', '--max-time', '30', '--max-filesize', '262144',
           'https://gitee.com/bai-sca/ming-os-updates/raw/main/stable.json') != stable.read_bytes():
        raise ValueError('Gitee stable readback failed')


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
    args = parser.parse_args()
    if args.describe:
        if args.publish:
            parser.error('--publish requires --manifest')
        print(json.dumps({'github_parts': describe(args.iso, args.describe)}, indent=2))
    else:
        deliver(json.loads(args.manifest.read_bytes()), args.iso, args.publish)
        print('Published and read back both channels.' if args.publish else 'Verified locally. No remote changes.')


if __name__ == '__main__':
    main()
