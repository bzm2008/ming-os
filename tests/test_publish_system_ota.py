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
