"""Shared state upgrade and rollback checks in temporary, non-bootable trees."""
import json
import os
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace

import pytest


module = runpy.run_path('assets/ming-slot-users.py')
Refused = module['Refused']
verify = module['verify_pair']
MANIFEST = Path('assets/ming-state-compat.json')
RELATIVE = 'ming-update/state-compat.json'


@pytest.fixture()
def roots(tmp_path, monkeypatch):
    old, new = [tmp_path/slot/'etc' for slot in ('old', 'new')]
    request = {'version': '27.0.0-beta.3', 'build_id': 'fixture'}
    for etc in (old, new):
        (etc/'ming-update').mkdir(parents=True)
        (etc/RELATIVE).write_bytes(MANIFEST.read_bytes())
        (etc/'ming-os-build.json').write_text(json.dumps(dict(request, architecture='amd64')))
        for name in module['WRITERS']:
            file = etc.parent/name
            file.parent.mkdir(parents=True, exist_ok=True)
            source = Path('apps/ming-tools' if 'ming-tools' in name else 'desktop/shell/ming_shell')
            file.write_bytes((source/file.name).read_bytes())

    # No privileges needed for fixture files. The production entry point
    # requires root ownership; these tests only substitute that JSON loader.
    def load(file):
        assert file.is_relative_to(tmp_path)
        return json.loads(file.read_text(), object_pairs_hook=module['unique_object'])

    monkeypatch.setitem(verify.__globals__, 'trusted', load)
    return old, new, request


def test_preflight_is_before_inactive_slot_changes_and_account_creation():
    stage = Path('assets/ming-ota-ab-stage.sh').read_text()
    assert (stage.index('ISO checksum mismatch') < stage.index('mount -t squashfs -o loop,ro,nosuid,nodev,noexec')
            < stage.index('/usr/local/sbin/ming-slot-users --preflight-root')
            < stage.index('mount -o rw,nosuid,nodev') < stage.index('unsquashfs -f')
            < stage.index('ming-ota-ab begin'))
    code = Path('assets/ming-slot-users.py').read_text()
    assert code.index('files = preflight(old, target, request)') < code.index('install_accounts(target, files, marker, receipt')
    assert code.index('private_file(path, files[name]') < code.index('private_file(marker')


def test_shipped_writers_and_manifest_survive_both_directions(roots):
    old, new, request = roots
    verify(old, new, request)
    verify(new, old, request)


@pytest.mark.parametrize('version', list(module['LEGACY']))
def test_only_audited_pre_contract_versions_are_sources(roots, version):
    old, new, request = roots
    (old/RELATIVE).unlink()
    receipt = {'version': version, 'source_commit': module['LEGACY'][version]}
    if version.startswith('26.'):
        for name in module['WRITERS']:
            (old.parent/name).unlink()
    else:
        receipt.update(architecture='amd64')
    (old/'ming-os-build.json').write_text(json.dumps(receipt))
    verify(old, new, request)
    receipt['source_commit'] = '0' * 40
    (old/'ming-os-build.json').write_text(json.dumps(receipt))
    with pytest.raises(Refused):
        verify(old, new, request)


@pytest.mark.parametrize('side', ['source', 'target'])
@pytest.mark.parametrize('fault', ['version', 'duplicate', 'extra', 'missing', 'journal', 'grid', 'dock',
                                   'schema_type', 'architecture'])
def test_incompatible_either_direction_stops_before_account_plan(roots, side, fault, monkeypatch):
    old, new, request = roots
    etc = old if side == 'source' else new
    path = etc/RELATIVE
    manifest = json.loads(path.read_text())
    if fault == 'missing':
        path.unlink()
    elif fault == 'duplicate':
        path.write_text('{"schema":2,' + path.read_text()[1:])
    elif fault in ('journal', 'grid', 'dock'):
        name = next(p for p in module['WRITERS'] if fault in p)
        (etc.parent/name).write_text('unreviewed writer')
    elif fault == 'architecture':
        receipt = etc/'ming-os-build.json'
        receipt.write_text(receipt.read_text().replace('amd64', 'arm64'))
    else:
        if fault == 'extra':
            manifest['formats']['unreviewed'] = 'v2'
        elif fault == 'schema_type':
            manifest['schema'] = True
        else:
            manifest['formats']['notes'] = 'journal-entries-v2'
        path.write_text(json.dumps(manifest))
    preflight = module['preflight']
    monkeypatch.setitem(preflight.__globals__, 'prepare', lambda *_: pytest.fail('account plan ran'))
    with pytest.raises(Refused) as err:
        preflight(old, new, request)
    assert str(err.value) == module['STATE']


def test_checker_subprocess_has_no_root_rights_or_journal_output(tmp_path, monkeypatch):
    inspect = module['inspect_users']
    uid = 1100
    home = tmp_path/'person'
    home.mkdir()
    previous = Path.stat

    def fake_stat(path, *args, **kwargs):
        info = previous(path, *args, **kwargs)
        if path == home:
            return SimpleNamespace(st_uid=uid, st_mode=info.st_mode, st_dev=info.st_dev)
        return info

    monkeypatch.setattr(Path, 'stat', fake_stat)
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(subprocess, 'run', run)
    passwd = 'root:x:0:0:system:/root:/bin/sh\nperson:x:1100:1200::/home/person:/bin/sh\n'
    with pytest.raises(Refused) as err:
        inspect(passwd, tmp_path)
    assert str(err.value) == module['STATE']
    assert len(calls) == 1
    command, options = calls[0]
    assert command == ['/usr/bin/python3', '-I', '-B', '/usr/local/sbin/ming-state-compat', str(home)]
    assert options['user'] == uid and options['group'] == 1200 and options['extra_groups'] == ()
    assert not options['env'] and options['timeout'] <= 6
    assert options['stdout'] == options['stderr'] == options['stdin'] == subprocess.DEVNULL


@pytest.mark.skipif(not hasattr(os, 'fwalk') or not Path('/proc/self/fd').is_dir(), reason='Linux file descriptors')
def test_system_group_drift_cannot_change_shared_file_permissions(tmp_path, monkeypatch):
    check = module['check_group_ownership']
    (tmp_path/'document').write_text('test')
    (tmp_path/'symlink').symlink_to('missing')
    gid = tmp_path.stat().st_gid
    check(tmp_path, {gid+1})
    with pytest.raises(Refused):
        check(tmp_path, {gid})
    monkeypatch.setattr(os, 'listxattr', lambda *_args, **_kwargs: ['system.posix_acl_access'])
    with pytest.raises(Refused):
        check(tmp_path, {gid+1})


def test_partial_or_incorrect_write_never_releases_the_login_gate(tmp_path, monkeypatch):
    install = module['install_accounts']
    marker = tmp_path/'account-migration.json'
    writes = []

    def faulty_write(path, text, mode, gid=0):
        writes.append(path.name)
        path.write_text('truncated')

    monkeypatch.setitem(install.__globals__, 'private_file', faulty_write)
    with pytest.raises(Refused):
        install(tmp_path, {'group': 'fixture\n', 'passwd': 'example\n'}, marker, 'test-build')
    assert writes == ['group'] and not marker.exists()


def test_stage_and_first_boot_both_invoke_same_guard():
    code = Path('assets/ming-slot-users.py').read_text()
    assert "preflight(Path('/etc'), root/'etc', vars(args))" in code
    assert "files = preflight(old, target, request)" in code
    assert "private_file(Path('/run/ming-slot-compat-reason'), reason+" in code
    assert "reason = {LOGIN: 'login', GROUP: 'group', STATE: 'state'}" in code
