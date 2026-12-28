"""Offline contract tests; no account, VM, packages or network are used."""
import json
from pathlib import Path
import sys

import pytest

VM = Path(__file__).resolve().parents[1] / 'tools/vm27'
sys.path.insert(0, str(VM))
try:
    import workspace_guest as guest
    import workspace_probe as probe
finally:
    sys.path.pop(0)

SHA = 'a' * 40
HASH = 'b' * 64
PIN = '52120384906 ' + SHA + ' ' + HASH + ' 1852088320\n'
BUILD = dict(source_commit=SHA, iso_sha256=HASH, iso_size=1852088320,
             architecture='amd64', version='27.0.0-rc.3', profile='beta-candidate', release_eligible=True,
             build_id='2700-rc3-' + SHA[:12] + '-20261227T120000Z')


@pytest.mark.parametrize('memory', [2048, 4096])
def test_candidate(memory):
    result = probe.candidate(PIN, BUILD, SHA, memory)
    assert result['memory_mib'] == memory and not result['passed']
    assert result['network'] == 'none' and not result['production_component_overlay']
    for key, value in (('iso_size', 1), ('iso_sha256', 'z'*64), ('source_commit', 'c'*40),
                       ('profile', 'release'), ('release_eligible', False), ('version', '27.0.0-rc.1'),
                       ('architecture', 'arm64'), ('build_id', 'other')):
        with pytest.raises(RuntimeError):
            probe.candidate(PIN, dict(BUILD, **{key: value}), SHA, memory)
    for bad in (PIN.strip() + ' extra', PIN.replace('1852088320', '0'), PIN.replace(' ', '\t', 1)):
        with pytest.raises(RuntimeError):
            probe.candidate(bad, BUILD, SHA, memory)


def test_progress_sequence_and_isolation():
    assert not probe.ci_only()  # Local invocation always lacks the dedicated isolated runner.
    sequence = ('session', 'papyrus-start', 'papyrus-pass', 'workflow-start', 'workflow-fail', 'done')
    assert all(probe.valid_event(index, value) for index, value in enumerate(sequence))
    assert probe.valid_event(2, 'papyrus-timeout') and probe.valid_event(4, 'workflow-skipped')
    assert not probe.valid_event(2, 'workflow-pass') and not probe.valid_event(6, 'done')


def report_base():
    return dict(schema=1, passed=True, source_commit=SHA, product=guest.DMI, phase='passed')


def test_papyrus_readback_rejects_untrusted_fields():
    data = dict(report_base(), offline=True, ordinary_before=True, ordinary_after=True, memory_kib=1960000,
                papyrus_to_writer_ms=2100, writer_rss_highwater_kib=150000, available_after_save_kib=170000,
                odt_source_preserved=True, restored=True, incremental_note=True, ocr_english_token=True, pdf_pages=3,
                **{key: HASH for key in (*probe.PAPYRUS_HASHES, 'writer_png_sha256', 'edited_sha256')})
    assert probe.validated('papyrus', data, SHA, 2048) == data
    for key, value in (('password', 'sample'), ('exception_type', 'RuntimeError'), ('memory_kib', 4096000),
                       ('pdf_pages', 4), ('ordinary_after', False), ('writer_png_sha256', 'raw output'),
                       ('papyrus_to_writer_ms', True), ('phase', 'other'), ('source_commit', 'c'*40)):
        with pytest.raises(RuntimeError):
            probe.validated('papyrus', dict(data, **{key: value}), SHA, 2048)
    failed = dict(data, passed=False, phase='writer', exception_type='a potentially private message')
    safe = probe.validated('papyrus', failed, SHA, 2048)
    assert safe['exception_type'] == 'other' and 'potentially private' not in json.dumps(safe)


def test_workflow_readback_requires_both_synthetic_previews_and_no_saved_files():
    data = dict(report_base(), input='synthetic citation envelopes', not_tested=probe.WORKFLOW_LIMITS,
                ordinary_offline_before=True, ordinary_offline_after=True, firefox_active=True,
                extension_version='0.7.6', extension_sha256=HASH, first_verified=True,
                second_verified=True, same_window=True, no_automatic_files=True,
                first_sha256=HASH, second_sha256='c'*64)
    assert probe.validated('workflow', data, SHA, 4096) == data
    for bad in (dict(data, second_verified=False), dict(data, same_window=False), dict(data, no_automatic_files=False),
                dict(data, extension_version='99'), dict(data, not_tested=[]), dict(data, output='secret'),
                dict(data, second_sha256=HASH)):
        with pytest.raises(RuntimeError):
            probe.validated('workflow', bad, SHA, 4096)
