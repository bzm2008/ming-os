"""Offline contracts only, never start a keyring, VM or user session from the test suite."""
from pathlib import Path
import runpy
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/vm27'))
try:
    import skylight_probe as probe
finally:
    sys.path.pop(0)

COMMIT = '49a7523fac54e09456107caeb4c2c6de1ddf2771'
DIGEST = '8db5408854addf65c3e75434d38b3f05a10a1108155be10250281576e1af8f9b'
PIN = '52501223408 ' + COMMIT + ' ' + DIGEST + ' 1869017088'
BUILD = dict(version='27.0.0', profile='release-candidate', source_commit=COMMIT, iso_size=1869017088,
             iso_sha256=DIGEST, build_id='2700-release-49a7523fac54-20261229T102902Z', architecture='amd64',
             release_eligible=True, xiahai_included=False)


def test_installed_account_accepts_only_exact_release():
    assert probe.pin(PIN+'\n',BUILD)['iso_size']==1869017088
    for field, value in [('version','27.0.0-rc.3'),('profile','beta-candidate'),('release_eligible',False),
                         ('source_commit','0'*40),('iso_size',1869017089),('architecture','arm64'),
                         ('iso_sha256','a'*64),('xiahai_included',True),('build_id','2700-release-other')]:
        with pytest.raises(RuntimeError):
            probe.pin(PIN,dict(BUILD,**{field:value}))
    for text in (PIN+'\n'+PIN,PIN.rsplit(' ',1)[0],PIN+' ',PIN.replace('52501223408','bad')):
        with pytest.raises(RuntimeError):
            probe.pin(text,BUILD)


def test_installed_account_rejects_extra_fields_and_missing_evidence():
    result = dict.fromkeys(probe.guest.RESULTS,True)
    result.update(extension=probe.PRODUCT[probe.guest.XPI],keyring_step='ok')
    assert probe.checked(result)==result
    for changed in (dict(token='bad'),dict(keyring_step='private message'),dict(extension='0'*64),
                    dict(keyring=False),dict(dbus=1),dict(firefox=False)):
        with pytest.raises(RuntimeError):
            probe.checked(dict(result,**changed))
    assert probe.checked(dict(result,keyring=False,keyring_step='offline'))['keyring'] is False


def test_disposable_linux_scope_and_report():
    lab = runpy.run_path(str(probe.SOURCES['keyring']))
    assert set(lab['CHECKS']) <= set(probe.STEPS)
    assert lab['UI_STAGES'] == probe.UI_STAGES and len(probe.UI_STAGES) == 21
    assert set(lab['UI_FAILURES']) <= set(probe.STEPS)
    assert set(lab['UI_FAILURES']).isdisjoint(lab['CHECKS'])
    assert set(probe.SOURCES)==set(probe.guest.SOURCES)
    assert all(path.is_file() for path in probe.SOURCES.values())
    workflow = (ROOT/'.github/workflows/ming-27-skylight.yml').read_text()
    for item in ('codex/ming-os-27-release','sudo unshare --net','private-keyring','ming27-release-$commit',
                 'skylight-results/report.json','release-candidate','-nolisten tcp','persist-credentials: false'):
        assert item in workflow
    assert workflow.count('actions/upload-artifact@')==1
    assert 'workflow_dispatch' not in workflow and 'pull_request' not in workflow
