import json
import shutil
import subprocess

import pytest

from scripts import publish_system_ota as publisher
from test_ota_domain_migration import cli, manifest, write_source, PAYLOAD
from test_ota_mirror_cli import mirror_cli


@pytest.fixture
def release(tmp_path, monkeypatch):
    if not shutil.which('minisign'):
        pytest.skip('minisign required')
    image = tmp_path / 'ming-os-27.0.0.iso'
    image.write_bytes(PAYLOAD)
    secret, public = tmp_path / 'test.key', tmp_path / 'test.pub'
    subprocess.run(['minisign', '-G', '-W', '-s', secret, '-p', public], check=True)
    monkeypatch.setattr(publisher, 'PUBLIC_KEY', public)
    monkeypatch.setattr(publisher, 'PART_SIZE', 15)
    data = manifest(download_url='https://downloads.sca-hub.cn/27.0.0/' + image.name)
    data.pop('signature')
    data['github_parts'] = publisher.describe(image, data['build_id'])
    message = tmp_path / 'message'
    signature = tmp_path / 'message.minisig'
    message.write_bytes(subprocess.check_output(['jq', '.'], input=json.dumps(data).encode()))
    subprocess.run(['minisign', '-S', '-s', secret, '-m', message, '-x', signature,
                    '-t', data['trusted_comment']], check=True)
    data['signature'] = signature.read_text()
    return data, image


def test_dry_run_validates_each_part_without_writes(release, monkeypatch):
    data, image = release
    monkeypatch.setattr(publisher, 'publish', lambda *args: pytest.fail('unexpected publish'))
    assert len(data['github_parts']) == 2
    publisher.deliver(data, image, False)
    image.write_bytes(b'X' + PAYLOAD[1:])
    with pytest.raises(ValueError):
        publisher.deliver(data, image, False)


def test_reject_signed_field_tampering(release):
    data, image = release
    with pytest.raises(ValueError):
        publisher.deliver(data | {'release_notes': 'edited'}, image, False)


def test_remote_failure_never_advertises_update(release, monkeypatch):
    data, image = release
    events = []
    monkeypatch.setattr(publisher, 'stage_assets', lambda *args: events.append('assets'))
    monkeypatch.setattr(publisher, 'verify_remote', lambda *args: events.append('verify') or False)
    monkeypatch.setattr(publisher, 'update_channels', lambda *args: events.append('stable'))
    with pytest.raises(ValueError):
        publisher.deliver(data, image, True)
    assert events == ['assets', 'verify']


def test_signed_publisher_output_reaches_generated_cli(release, mirror_cli, tmp_path):
    data, image = release
    publisher.deliver(data, image, False)
    shutil.copyfile(publisher.PUBLIC_KEY, tmp_path / 'config/ota-release.minisign.pub')
    write_source(tmp_path, 'gitee', data)
    for command in ('check', 'download'):
        result = mirror_cli(command, MING_OTA_REAL_SIGNATURE='1', MING_OTA_R2_MODE='success')
        assert result.returncode == 0, result.stderr
    assert (tmp_path / 'cache' / image.name).read_bytes() == PAYLOAD
    assert (tmp_path / 'requests').read_text().splitlines() == ['gitee']
    assert (tmp_path / 'downloads').read_text().splitlines() == [image.name]
    state = json.loads((tmp_path / 'config/state.json').read_text())
    assert state['download_source'] == 'r2'
    assert state['download_url'] == data['download_url']
    assert not (tmp_path / 'asset-requests').exists()


@pytest.mark.parametrize('failure', [None, 'iso', 'manifest'])
def test_ab_private_copy_rechecks_authority_after_mirror_download(release, mirror_cli, tmp_path, failure):
    data, image = release
    shutil.copyfile(publisher.PUBLIC_KEY, tmp_path / 'config/ota-release.minisign.pub')
    write_source(tmp_path, 'gitee', data)
    env = {'MING_OTA_REAL_SIGNATURE': '1'}
    for command in ('check', 'download'):
        result = mirror_cli(command, **env)
        assert result.returncode == 0, result.stderr

    # Invoke only the real pre-stage verifier. Replace root ownership and sync
    # operations in its private temp directory. Never mount or write a slot.
    staging = tmp_path / 'private'
    script = tmp_path / 'ming-update'
    marker = 'case "${1:-help}" in'
    entry = '''install() {
    if [[ "$1" == -d ]]; then mkdir -p "${!#}"; else cp "${@: -2}"; fi
}
sync() { :; }
if [[ "$1" == verify-private-copy ]]; then
    prepare_authoritative_ab_iso "${MING_OTA_FIXTURE}/config/state.json"
    exit $?
fi
'''
    script.write_text(script.read_text().replace('/var/lib/ming-update/ab-staging', str(staging))
                      .replace(marker, entry + marker))
    # The original manifest host has gone away. The production source supplies
    # the same signed release, or an invalid substitute which must be rejected.
    (tmp_path / 'gitee.json').unlink()
    write_source(tmp_path, 'production', data if failure != 'manifest' else data | {'size': 1})
    if failure == 'iso':
        (tmp_path / 'cache' / image.name).write_bytes(b'X' + PAYLOAD[1:])
    result = mirror_cli('verify-private-copy', **env)
    assert (tmp_path / 'requests').read_text().splitlines() == ['gitee', 'gitee', 'github', 'production']
    if failure:
        assert result.returncode != 0
        assert not list(staging.iterdir())
    else:
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)['iso_path'] == str(staging / image.name)
        assert (staging / image.name).read_bytes() == PAYLOAD


def test_release_lookup_errors_do_not_create_tags(monkeypatch):
    def unavailable(*args):
        assert 'create' not in args
        raise subprocess.CalledProcessError(1, args, output=b'HTTP/2.0 503 Unavailable\n')
    monkeypatch.setattr(publisher, 'run', unavailable)
    with pytest.raises(subprocess.CalledProcessError):
        publisher.ensure_release('example')


@pytest.mark.parametrize('failure', ['preflight', 'write', 'lost_ack', 'raw_cache', 'none'])
def test_channel_failure_and_retry(tmp_path, monkeypatch, failure):
    from pathlib import Path
    import base64
    state = {'github': b'old', 'gitee': b'old'}
    data = {'build_id': 'fixture'}
    expected = json.dumps(data).encode()
    writes = []

    def remote(*args):
        if args[0] == 'curl':
            if 'github.com' in args[-1]:
                return state['github']
            assert '-fsSL' in args and args[args.index('--proto-redir') + 1] == '=https'
            assert args[args.index('--max-redirs') + 1] == '1'
            return b'old' if failure == 'raw_cache' else state['gitee']
        if args[0] == 'gh':
            assert args[1:3] == ('release', 'upload')
            state['github'] = Path(args[4]).read_bytes()
            writes.append('github')
            return b''
        assert args[:2] == ('gitee', 'api')
        if '-X' not in args:
            if failure == 'preflight':
                raise OSError('offline')
            if 'stable.json?' in args[2]:
                return json.dumps(dict(sha='abc', content=base64.b64encode(state['gitee']).decode()))
            return json.dumps([dict(name='stable.json', sha='abc')])
        assert 'sha=abc' in args and 'PUT' in args
        if failure == 'write':
            raise OSError('write rejected')
        writes.append('gitee')
        state['gitee'] = base64.b64decode(next(x[8:] for x in args if x.startswith('content=')))
        if failure == 'lost_ack':
            raise OSError('lost response')
        return b''

    monkeypatch.setattr(publisher, 'run', remote)
    monkeypatch.setattr(publisher, 'ensure_release', lambda name: {'stable.json': {}})
    if failure != 'none':
        with pytest.raises((OSError, RuntimeError, ValueError)):
            publisher.update_channels(data, tmp_path)
        if failure == 'preflight':
            assert not writes
        if failure in ('write', 'preflight'):
            assert state == {'github': b'old', 'gitee': b'old'}
        else:
            assert state == {'github': expected, 'gitee': expected}
    failure = 'none'
    publisher.update_channels(data, tmp_path)
    assert state == {'github': expected, 'gitee': expected}
    writes.clear()
    publisher.update_channels(data, tmp_path)
    assert not writes


@pytest.mark.parametrize('host', ['downloads.sca-hub.cn', 'ming.sca-hub.cn'])
@pytest.mark.parametrize('supports_resume', [False, True])
def test_direct_mirrors_verify_ranges_or_safe_r2_restart(release, monkeypatch, supports_resume, host):
    import io
    data, image = release
    data['download_url'] = data['download_url'].replace('downloads.sca-hub.cn', host)
    payload = image.read_bytes()
    monkeypatch.setattr(publisher.mirror, 'open_asset', lambda url, offset, size: io.BytesIO(
        payload[:size] if url.endswith('001') else payload[-size:]))

    def get(url, offset):
        assert url == data['download_url']
        if not supports_resume:
            offset = 0
        response = io.BytesIO(payload[offset:])
        response.status = 206 if offset else 200
        response.headers = {'Content-Length': str(len(payload) - offset),
                            'Content-Range': f'bytes {offset}-{len(payload)-1}/{len(payload)}'}
        return response

    monkeypatch.setattr(publisher.mirror, 'request', get)
    assert publisher.verify_remote(data) is (supports_resume or host == 'downloads.sca-hub.cn')


@pytest.mark.parametrize('gitee_count', [None, 0])
def test_describe_defaults_to_digest_addressed_r2(release, gitee_count):
    import hashlib
    data, image = release
    fields = publisher.release_fields(image, data['build_id'], gitee_count)
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    assert fields['download_url'] == f'https://downloads.sca-hub.cn/ota/{digest}.iso'
    assert fields['filename'] == image.name
    assert fields['size'] == len(PAYLOAD)
    assert fields['checksum'] == digest
    assert fields['github_parts'] == data['github_parts']
    assert ('gitee_parts' in fields) is (gitee_count != 0)
    publisher.mirror.validate_manifest(fields)


@pytest.mark.parametrize('failure', ['wrong-body', 'short-body', 'long-body', 'wrong-length', 'redirect'])
def test_r2_range_ignored_still_requires_valid_full_body(release, monkeypatch, failure):
    import io
    data, image = release
    payload = image.read_bytes()
    monkeypatch.setattr(publisher.mirror, 'open_asset', lambda url, offset, size: io.BytesIO(
        payload[:size] if url.endswith('001') else payload[-size:]))

    def get(url, offset):
        body = payload
        if offset:
            body = {'wrong-body': b'X' + payload[1:], 'short-body': payload[:-1],
                    'long-body': payload + b'X'}.get(failure, payload)
        response = io.BytesIO(body)
        response.status = 302 if offset and failure == 'redirect' else 200
        response.headers = {'Content-Length': str(len(payload) + (1 if offset and failure == 'wrong-length' else 0))}
        return response

    monkeypatch.setattr(publisher.mirror, 'request', get)
    assert publisher.verify_remote(data) is False


def test_r2_mirror_also_verified_when_not_primary(release, monkeypatch):
    import io
    data, image = release
    payload = image.read_bytes()
    r2_url = data['download_url']
    data['download_url'] = r2_url.replace('downloads.sca-hub.cn', 'ming.sca-hub.cn')
    data['download_mirrors'] = [r2_url]
    monkeypatch.setattr(publisher.mirror, 'open_asset', lambda url, offset, size: io.BytesIO(
        payload[:size] if url.endswith('001') else payload[-size:]))
    calls = []

    def get(url, offset):
        calls.append((url, offset))
        response = io.BytesIO(payload[offset:])
        response.status = 503 if url == r2_url else 206 if offset else 200
        response.headers = {'Content-Length': str(len(payload) - offset),
                            'Content-Range': f'bytes {offset}-{len(payload)-1}/{len(payload)}'}
        return response

    monkeypatch.setattr(publisher.mirror, 'request', get)
    assert publisher.verify_remote(data) is False
    assert (r2_url, 0) in calls


@pytest.mark.parametrize('field', ['download_mirrors', 'url'])
@pytest.mark.parametrize('result', ['missing', 'wrong-body', 'short-body', 'long-body', 'valid'])
def test_each_github_full_url_is_read_before_channel_promotion(release, monkeypatch, field, result):
    import io
    data, image = release
    payload = image.read_bytes()
    full_url = publisher.mirror.PREFIX + 'independent-release/' + image.name
    data[field] = [full_url] if field == 'download_mirrors' else full_url
    requests, writes = [], []

    def asset(url, offset, size):
        requests.append((url, offset, size))
        if url == full_url:
            if result == 'missing':
                raise OSError('missing full GitHub image')
            return io.BytesIO({'wrong-body': b'X' + payload[1:], 'short-body': payload[:-1],
                               'long-body': payload + b'X'}.get(result, payload))
        return io.BytesIO(payload[:size] if url.endswith('001') else payload[-size:])

    def direct(url, offset):
        response = io.BytesIO(payload[offset:])
        response.status = 206 if offset else 200
        response.headers = {'Content-Length': str(len(payload) - offset),
                            'Content-Range': f'bytes {offset}-{len(payload)-1}/{len(payload)}'}
        return response

    monkeypatch.setattr(publisher, 'stage_assets', lambda *args: None)
    monkeypatch.setattr(publisher.mirror, 'open_asset', asset)
    monkeypatch.setattr(publisher.mirror, 'request', direct)
    monkeypatch.setattr(publisher, 'update_channels', lambda *args: writes.append('stable'))
    if result == 'valid':
        publisher.publish(data, image)
        assert writes == ['stable']
    else:
        with pytest.raises((OSError, ValueError)):
            publisher.publish(data, image)
        assert writes == []
    assert requests[-1] == (full_url, 0, len(payload))


def test_github_full_url_reuses_only_matching_verified_complete_asset(release, monkeypatch):
    import io
    data, image = release
    payload = image.read_bytes()
    monkeypatch.setattr(publisher, 'PART_SIZE', 1024)
    data['github_parts'] = publisher.describe(image, data['build_id'])
    url = data['github_parts'][0]['url']
    data['download_mirrors'] = [url]
    calls = []

    def asset(address, offset, size):
        calls.append((address, offset, size))
        return io.BytesIO(payload)

    def direct(address, offset):
        response = io.BytesIO(payload[offset:])
        response.status = 206 if offset else 200
        response.headers = {'Content-Length': str(len(payload) - offset),
                            'Content-Range': f'bytes {offset}-{len(payload)-1}/{len(payload)}'}
        return response

    monkeypatch.setattr(publisher.mirror, 'open_asset', asset)
    monkeypatch.setattr(publisher.mirror, 'request', direct)
    assert publisher.verify_remote(data)
    assert calls == [(url, 0, len(payload))]


def test_gitee_publication_is_signed_and_repeatable(release, tmp_path, monkeypatch):
    import hashlib
    from scripts import gitee_ota_assets as gitee
    data, image = release
    monkeypatch.setattr(gitee, 'PART_SIZE', 8)
    tag = publisher.tag(data['build_id'])
    parts = gitee.describe(image, tag)
    assert len(parts) >= 3
    data['gitee_parts'] = parts
    with pytest.raises(ValueError, match='signature'):
        publisher.deliver(data, image, False)
    del data['signature']
    message = tmp_path / 'augmented'
    message.write_bytes(subprocess.check_output(['jq', '.'], input=json.dumps(data).encode()))
    subprocess.run(['minisign', '-S', '-s', tmp_path / 'test.key', '-m', message,
                    '-t', data['trusted_comment']], check=True)
    data['signature'] = (tmp_path / 'augmented.minisig').read_text()
    publisher.deliver(data, image, False)
    uploads = {}
    def fake_inventory(repo, release_tag, group):
        return 123, 'main', uploads
    def fake_upload(repo, rid, name, chunk):
        index = int(name[-3:]) - 1
        assert name not in uploads and rid == 123
        assert parts[index]['url'] == f'https://gitee.com/{repo}/releases/download/{tag}/{name}'
        assert parts[index]['sha256'] == hashlib.sha256(chunk).hexdigest()
        uploads[name] = chunk
    monkeypatch.setattr(gitee, 'inventory', fake_inventory)
    monkeypatch.setattr(gitee, 'upload', fake_upload)
    gitee.stage(image, tag, parts)
    gitee.stage(image, tag, parts)
    assert b''.join(uploads.values()) == PAYLOAD
    assert len({part['url'].split('/')[4] for part in parts}) == 3
    assert gitee.describe(image, tag, 1)[0]['size'] == 8
    with pytest.raises(ValueError):
        gitee.stage(image, tag, [parts[0] | {'sha256': 'f' * 64}])


@pytest.mark.parametrize('conflict', ['quota', 'name', 'private', 'ok'])
def test_gitee_inventory_checks_all_releases(monkeypatch, conflict):
    from scripts import gitee_ota_assets as gitee
    repo = gitee.GITEE_REPOS[0]
    part = dict(url='https://gitee.com/' + repo + '/releases/download/v1/iso.part001', size=100)
    def api(path):
        if '?' not in path:
            return dict(private=conflict == 'private', full_name=repo, default_branch='main')
        if '/attach_files' not in path:
            return [dict(id=1, tag_name='old'), dict(id=2, tag_name='v1')]
        if '/1/' in path:
            return [dict(size=gitee.REPO_BYTES - 99 if conflict == 'quota' else 5)]
        return [dict(name='iso.part001', size=101 if conflict == 'name' else 100,
                     browser_download_url=part['url'])]
    monkeypatch.setattr(gitee, 'api', api)
    if conflict == 'ok':
        rid, branch, existing = gitee.inventory(repo, 'v1', [part])
        assert (rid, branch) == (2, 'main') and 'iso.part001' in existing
    else:
        with pytest.raises(ValueError):
            gitee.inventory(repo, 'v1', [part])


def test_failed_anonymous_gitee_readback_blocks_promotion(monkeypatch, tmp_path):
    import io
    part = dict(url='gitee', size=4, sha256='0' * 64)
    monkeypatch.setattr(publisher, 'stage_assets', lambda *args: None)
    monkeypatch.setattr(publisher.mirror, 'open_asset', lambda *args: io.BytesIO(b'fail'))
    monkeypatch.setattr(publisher, 'update_channels', lambda *args: pytest.fail('unsafe promotion'))
    with pytest.raises(ValueError, match='verification failed'):
        publisher.publish(dict(gitee_parts=[part], github_parts=[]), tmp_path / 'unused')
