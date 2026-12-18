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
        result = mirror_cli(command, MING_OTA_REAL_SIGNATURE='1')
        assert result.returncode == 0, result.stderr
    assert (tmp_path / 'cache' / image.name).read_bytes() == PAYLOAD
    assert (tmp_path / 'requests').read_text().splitlines() == ['gitee']
    assert not (tmp_path / 'downloads').read_text()
    assert len((tmp_path / 'asset-requests').read_text().splitlines()) == 2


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


@pytest.mark.parametrize('supports_resume', [False, True])
def test_production_must_serve_correct_resume_bytes(release, monkeypatch, supports_resume):
    import io
    data, image = release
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
    assert publisher.verify_remote(data) is supports_resume
