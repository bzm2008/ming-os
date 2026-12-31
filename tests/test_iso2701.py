"""Small synthetic records only. No image build, signed objects or guest boot."""
import hashlib
import json
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
ISO = ROOT / 'tools/iso27'
VM = ROOT / 'tools/vm27'
FLOW = ROOT / '.github/workflows'
profile = SimpleNamespace(**runpy.run_path(str(ISO / 'beta_profile.py')))
identity = SimpleNamespace(**runpy.run_path(str(VM / 'candidate_identity.py')))
ab = SimpleNamespace(**runpy.run_path(str(ROOT / 'assets/ming-ota-ab.py')))
COMMIT = 'abcde01234' * 4
ENV = dict(SOURCE_COMMIT=COMMIT, MING_BUILD_BASE=profile.BASE, MING_BUILD_REPOSITORY='bzm2008/ming-os',
           MING_ISO_PROFILE='release-candidate', MING_BUILD_RUN='1234567', MING_BUILD_ATTEMPT='1',
           SOURCE_DATE_EPOCH='1773693240', MING_BUILD_REF='refs/heads/codex/ming-os-27-0-1')
OLD_REF = 'refs/heads/codex/ming-os-27-release'


def test_patch_build_matches_installed_ab_validator():
    build = profile.receipt(ENV)
    assert build['version'] == (ISO/'version').read_text().strip() == '27.0.1'
    assert build['build_id'].startswith('2701-release-' + COMMIT[:12] + '-')
    ab.validate_identity(build['version'], build['build_id'])
    assert identity.match(build, COMMIT)
    assert 'ming-os-27.0.1-amd64.iso' in identity.INSTALLER_ISOS
    assert 'ming-os-27.0.0-amd64.iso' in identity.INSTALLER_ISOS
    assert 'ming-os-27.0.0-beta.1-amd64.iso' not in identity.INSTALLER_ISOS
    old = profile.receipt(dict(ENV, MING_BUILD_REF=OLD_REF))
    with pytest.raises(ab.ContractError):
        ab.validate_identity(build['version'], old['build_id'])
    for bad in ({'version': '27.0.0'}, {'version': '27.0.2'}, {'version': '27.0.1-rc.1'},
                {'profile': 'beta-candidate'}, {'profile': 'vm-test'}, {'release_eligible': False},
                {'architecture': 'arm64'}, {'xiahai_included': True}, {'build_id': old['build_id']},
                {'source_commit': 'b'*40}, {'build_id': build['build_id'].replace('release', 'rc3')}):
        assert not identity.match(build | bad, COMMIT)
    for bad in ({'MING_ISO_PROFILE': 'beta-candidate'}, {'MING_BUILD_REF': OLD_REF + '-patch'},
                {'MING_BUILD_REF': ENV['MING_BUILD_REF'] + '-copy'}, {'MING_BUILD_REF': 'refs/heads/main'}):
        with pytest.raises(ValueError):
            profile.receipt(ENV | bad)


@pytest.mark.parametrize('ref,version,accepted', [
    (ENV['MING_BUILD_REF'], '27.0.1', True), (OLD_REF, '27.0.0', True),
    (ENV['MING_BUILD_REF'], '27.0.0', False), (OLD_REF, '27.0.1', False),
    (ENV['MING_BUILD_REF'], '27.0.2', False), (OLD_REF + '-copy', '27.0.0', False),
])
def test_chroot_version_gate_in_isolation(ref, version, accepted):
    # Only the pure case statement. No chroot, filesystem changes or installer.
    source = (ISO/'configure').read_text()
    gate = source[source.index('case "$MING_ISO_PROFILE"'):source.index('export MING_USER=')]
    result = subprocess.run(['bash', '-eu', '-c', gate], timeout=5,
                            env=dict(ENV, MING_BUILD_REF=ref, MING_OS_VERSION=version))
    assert (result.returncode == 0) == accepted


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_real_vm_entrypoint_rejects_crossed_media_and_permissions(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    monkeypatch.setenv('CANDIDATE_SHA', COMMIT)
    monkeypatch.setenv('OMP_THREAD_LIMIT', '1')
    verify = runpy.run_path(str(VM/'run.py'))['verified_iso']
    embedded = profile.receipt(ENV)
    image = tmp_path/'ming-os-27.0.1-amd64.iso'
    payload = b'no bootable media'
    image.write_bytes(payload)
    receipt = dict(embedded, iso_sha256=digest(payload), iso_size=len(payload))
    (tmp_path/'build.json').write_text(json.dumps(receipt))
    sources = tmp_path/'sources'
    sources.mkdir()
    manifest = json.dumps(dict(commit=COMMIT)).encode()
    (sources/'manifest.json').write_bytes(manifest)
    (sources/'notices.tar.gz').write_bytes(b'notices')
    (sources/'boot-payloads.json').write_bytes(b'boot')
    (tmp_path/'live-efi.json').write_bytes(b'efi')
    (tmp_path/'index-check.json').write_text('{"security_candidates":0}')
    audit = dict(embedded=embedded, source_ref=ENV['MING_BUILD_REF'], legal_review_complete=False,
                 machine_identity='first-installed-boot', default_tls_pair_embedded=False,
                 compressed_readback=True, qa_hooks_installed=False, ship_authorized=False,
                 production_signed=False, ota_public_key_sha256=identity.KEY,
                 source_inventory_sha256=digest(manifest), notice_archive_sha256=digest(b'notices'),
                 live_efi_sha256=digest(b'efi'), boot_payloads_sha256=digest(b'boot'))
    file = tmp_path/'profile.json'
    for change in (dict(source_ref=OLD_REF), dict(legal_review_complete=True), dict(ship_authorized=True),
                   dict(production_signed=True), dict(qa_hooks_installed=True), dict(ota_public_key_sha256='f'*64),
                   dict(live_efi_sha256='f'*64), dict(boot_payloads_sha256='f'*64),
                   dict(embedded=profile.receipt(dict(ENV, MING_BUILD_REF=OLD_REF)))):
        file.write_text(json.dumps(audit | change))
        with pytest.raises(ValueError):
            verify(tmp_path)
    file.write_text(json.dumps(audit))
    assert verify(tmp_path) == image
    old_name = tmp_path/'ming-os-27.0.0-amd64.iso'
    old_name.write_bytes(payload)
    with pytest.raises(ValueError):
        verify(tmp_path)
    image.rename(tmp_path/'other.dat')
    with pytest.raises(ValueError, match='identity'):
        verify(tmp_path)
    old_name.rename(image)
    image.write_bytes(payload[::-1])
    with pytest.raises(ValueError, match='digest'):
        verify(tmp_path)


@pytest.mark.skipif(not shutil.which('jq'), reason='jq not installed')
def test_local_guest_index_binds_whole_embedded_receipt(monkeypatch):
    monkeypatch.syspath_prepend(str(VM))
    monkeypatch.setenv('CANDIDATE_SHA', COMMIT)
    render = runpy.run_path(str(VM/'update_fixture.py'))['index_script']
    build = profile.receipt(ENV)
    script = render(dict(build, extra="'unsafe")).decode()
    assert 'unsafe' not in script
    line, = (row for row in script.splitlines() if row.startswith('jq -e '))
    command = shlex.split(line)
    assert command[-1] == '/etc/ming-os-build.json'
    for change in ({}, dict(source_commit=COMMIT[:12]+'0'*28), dict(version='27.0.0'),
                   dict(profile='beta-candidate'), dict(release_eligible=False), dict(xiahai_included=True)):
        result = subprocess.run(command[:-1], input=json.dumps(build | change), universal_newlines=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        assert result.returncode == (1 if change else 0)
    with pytest.raises(RuntimeError):
        render(dict(build, build_id="malformed'"))


def test_only_requested_patch_branch_invokes_full_isolated_matrix():
    source = (FLOW/'ming-2701-iso.yml').read_text()
    assert source.split('on:\n', 1)[1].split('permissions:', 1)[0].splitlines() == [
        '  push:', '    branches: [codex/ming-os-27-0-1]', "    paths: ['tools/iso27/request-2701']"]
    for text in ("github.repository == 'bzm2008/ming-os'", "github.ref == '" + ENV['MING_BUILD_REF'] + "'",
                 "MING_ISO_PROFILE=release-candidate", "ming27-release-${{ github.sha }}",
                 "uses: ./.github/workflows/ming-27-vm.yml", 'diagnostic: false',
                 '.production_signed == false', '.ship_authorized == false', 'persist-credentials: false'):
        assert text in source
    assert all(part not in source for part in ('secrets.', 'contents: write', 'id-token:', 'workflow_dispatch:'))
    vm = (FLOW/'ming-27-vm.yml').read_text()
    assert 'Ming 27.0.1 isolated release candidate:' + ENV['MING_BUILD_REF'] + '") version=27.0.1' in vm
    assert '--metrics --extended' in vm
    matrix = json.loads(vm.split(" || '", 1)[1].split("'", 1)[0])
    assert {(item['firmware'], item['memory']) for item in matrix} == {
        (firmware, memory) for firmware in ('bios', 'uefi') for memory in (2048, 4096)}


@pytest.mark.parametrize('version', ['27.0.0', '27.0.1'])
def test_gtk_installer_uses_media_version(monkeypatch, version):
    # Stop at the window constructor, without GTK, display or installer access.
    class WindowFound(Exception):
        pass

    def window(**kwargs):
        assert kwargs['title'] == f'安装 Ming OS {version} · 青岚流光'
        raise WindowFound

    read_text = Path.read_text

    def read_media(path, *args, **kwargs):
        if path == Path('/etc/ming-version'):
            return version + '\n'
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_media)
    monkeypatch.setitem(sys.modules, 'gi', SimpleNamespace(require_version=lambda *_: None))
    monkeypatch.setitem(sys.modules, 'gi.repository', SimpleNamespace(
        Adw=SimpleNamespace(ApplicationWindow=window), Gtk=None, Gdk=None, Gio=None, GLib=None))
    wizard = runpy.run_path(str(ROOT/'assets/ming_install27.py'))
    with pytest.raises(WindowFound):
        wizard['activate'](SimpleNamespace(get_active_window=lambda: None))


@pytest.mark.skipif(not shutil.which('jq'), reason='jq not installed')
@pytest.mark.parametrize('ref,workflow,version,ok', [
    (ENV['MING_BUILD_REF'], 'Ming 27.0.1', '27.0.1', True),
    (OLD_REF, 'Ming 27', '27.0.0', True),
    (ENV['MING_BUILD_REF'], 'Ming 27.0.1', '27.0.0', False),
    (ENV['MING_BUILD_REF'], 'Ming 27', '27.0.0', False),
    (OLD_REF, 'Ming 27.0.1', '27.0.1', False),
])
def test_same_run_vm_binding(tmp_path, ref, workflow, version, ok):
    source = (FLOW/'ming-27-vm.yml').read_text()
    block = source.split('Bind media to the current ISO build', 1)[1].split('run: |', 1)[1]
    gate = textwrap.dedent(block.split('      - name:', 1)[0])
    (tmp_path/'media').mkdir()
    (tmp_path/'media/build.json').write_text(json.dumps(dict(
        version=version, source_commit=COMMIT, profile='release-candidate')))
    output = tmp_path/'environment'
    env = dict(GITHUB_REF=ref, GITHUB_WORKFLOW=workflow+' isolated release candidate',
               GITHUB_SHA=COMMIT, RUNNER_TEMP=str(tmp_path), GITHUB_ENV=str(output))
    result = subprocess.run(['bash', '-c', gate], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
    assert (result.returncode == 0) == ok
    assert output.exists() == ok
    if ok:
        assert output.read_text() == f'CANDIDATE_SHA={COMMIT}\n'
