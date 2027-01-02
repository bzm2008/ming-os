"""Candidate-only invariants. Synthetic data, no device or network access."""
from pathlib import Path
import importlib.util
import json
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def module(name, location):
    spec = importlib.util.spec_from_file_location(name, ROOT / location)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


profile = module('beta_profile', 'tools/iso27/beta_profile.py')
check = module('candidate_identity', 'tools/vm27/candidate_identity.py')
sources = module('source_map', 'tools/iso27/source_map.py')
ab = module('ab', 'assets/ming-ota-ab.py')
ENV = dict(SOURCE_COMMIT='a'*40, MING_BUILD_BASE=profile.BASE,
           MING_BUILD_REPOSITORY='bzm2008/ming-os', MING_ISO_PROFILE='beta-candidate',
           MING_BUILD_RUN='1234567', MING_BUILD_ATTEMPT='1', SOURCE_DATE_EPOCH='1773693240',
           MING_BUILD_REF='refs/heads/codex/ming-os-27-rc3')


@pytest.mark.parametrize('bad', [
    {'MING_BUILD_REF':'refs/heads/master'}, {'SOURCE_COMMIT':'0'*12},
    {'MING_BUILD_BASE':'debian:13'}, {'MING_ISO_PROFILE':'vm-test'},
    {'MING_BUILD_REPOSITORY':'x/ming-os'}, {'MING_BUILD_RUN':''},
    {'SOURCE_DATE_EPOCH':'0'}, {'MING_BUILD_ATTEMPT':'0'}])
def test_build_origin(bad):
    with pytest.raises(ValueError):
        profile.receipt(ENV | bad)


def test_release_identity_is_bound_to_its_own_branch_and_forward_route():
    release_env = ENV | dict(MING_ISO_PROFILE='release-candidate',
                             MING_BUILD_REF='refs/heads/codex/ming-os-27-release')
    build = profile.receipt(release_env)
    assert build['version'] == '27.0.0'
    assert build['build_id'].startswith('2700-release-' + 'a'*12 + '-')
    assert check.match(build, 'a'*40)
    ab.validate_identity(build['version'], build['build_id'])
    for wrong in ('MING_BUILD_REF', 'MING_ISO_PROFILE'):
        with pytest.raises(ValueError):
            profile.receipt(release_env | {wrong: ENV[wrong]})
    for changed in ({'version': check.BETA}, {'profile': 'beta-candidate'},
                    {'release_eligible': False}, {'build_id': profile.receipt(ENV)['build_id']}):
        assert not check.match(build | changed, 'a'*40)


def test_eligible_is_conditional_and_no_identity_crossover():
    build = profile.receipt(ENV)
    assert check.match(build, 'a'*40)
    for context in ({'profile':'vm-test'}, {'release_eligible':1}, {'release_eligible':False},
                    {'version':'27.0.0-rc.2'}, {'architecture':'arm64'}, {'xiahai_included':True},
                    {'source_commit':'9'*40}, {'build_id':build['build_id'].replace('rc3','rc2')}):
        assert not check.match(build | context, 'a'*40)
    previous = dict(build, profile='vm-test', release_eligible=False, version='27.0.0-rc.2',
                    build_id=build['build_id'].replace('rc3','rc2'))
    assert check.match(previous, 'a'*40)
    assert not check.match(dict(previous,release_eligible=True), 'a'*40)
    assert not check.match(dict(previous,profile='beta-candidate'), 'a'*40)


def test_input_is_a_real_source_record():
    raw = 'Package: abc\nVersion: 3.1~4\nDirectory: pool/main/a/abc\nChecksums-Sha256:\n ' + '0'*64 + ' 120 abc_3.1~4.dsc\n\n'
    record, = sources.sections(raw.splitlines(keepends=True))
    item, = sources.source_objects(record, 'https://deb.debian.org/debian')
    assert item['url'].endswith('/pool/main/a/abc/abc_3.1~4.dsc') and item['size'] == 120
    with pytest.raises(ValueError):
        sources.source_objects(dict(record, Directory='pool/main/../etc'), 'https://deb.debian.org/debian')


@pytest.mark.parametrize('state,boot,expected', [
    ('pending','start','pending'), ('pending','different','rolled_back'),
    ('pending',None,'rolled_back'), ('rollback_required','start','rolled_back')])
def test_health_timer_before_and_after_a_real_reboot(state, boot, expected, monkeypatch, capsys):
    tx = dict(status=state, previous_slot='A', target_slot='B')
    if boot:
        tx['staged_boot_id'] = boot
    writes = []
    monkeypatch.setattr(ab, 'current_boot_id', lambda: 'start')
    monkeypatch.setattr(ab, 'current_status', lambda _: {'active_slot':'A'})
    monkeypatch.setattr(ab, '_load_regular', lambda _: tx)
    monkeypatch.setattr(ab, '_write_atomic', lambda p, x:writes.append(x))
    ab.command_observe(SimpleNamespace(layout='fixture', transaction='fixture', build_id='local', health='healthy'))
    assert json.loads(capsys.readouterr().out)['status'] == expected
    assert len(writes) == (expected != 'pending')


identity = module('media_identity', 'tools/iso27/media_identity.py')


def test_no_external_root_or_unsafe_certificate_remove(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.chdir(root)
    with pytest.raises(ValueError):
        identity.sanitize()
    key, cert = root / identity.KEY, root / identity.CERT
    for path in (key, cert):
        path.parent.mkdir(mode=0o750, parents=True)
    assert identity.generated(root) == []
    key.write_bytes(b'placeholder')
    key.chmod(0o640)
    with pytest.raises(ValueError):
        identity.generated(root)
    cert.write_bytes(b'public fixture')
    link = cert.parent/'aaaaaaaa.0'
    link.symlink_to(cert.name)
    unrelated = cert.parent/'bbbbbbbb.1'
    unrelated.symlink_to('other-public.pem')
    assert identity.generated(root) == [link, key, cert]
    key.chmod(0o666)
    with pytest.raises(ValueError):
        identity.generated(root)
    key.chmod(0o600)
    other = root/'unrelated'
    other.hardlink_to(key)
    with pytest.raises(ValueError):
        identity.generated(root)
    assert key.exists() and link.is_symlink() and other.exists() and unrelated.is_symlink()


def test_no_certificate_alias_or_outside_link(tmp_path):
    root = tmp_path.resolve()
    key, cert = root / identity.KEY, root / identity.CERT
    for path in (key, cert):
        path.parent.mkdir(mode=0o750, parents=True)
    key.symlink_to(root / 'not-a-key')
    cert.write_bytes(b'not a real certificate')
    with pytest.raises(ValueError):
        identity.generated(root)
    unit = (ROOT/'tools/iso27'/identity.UNIT).read_text()
    for item in ('ConditionKernelCommandLine=!boot=live','--no-overwrite generate-default-snakeoil',
                 'PrivateNetwork=yes','UMask=0077','NoNewPrivileges=yes'):
        assert item in unit
    for name in (identity.KEY,identity.CERT):
        assert 'ConditionPathExists=!/'+name in unit and 'test ! -L /'+name in unit
