"""Negative evidence tests use only tiny temporary records, never a VM or device."""
import hashlib
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

TOOLS=Path(__file__).resolve().parents[1]/'tools/vm27'


def test_shutdown_diagnostic_write_race_still_requires_guest_evidence(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    monkeypatch.setenv("OMP_THREAD_LIMIT", "1")
    close = runpy.run_path(str(TOOLS/'run.py'))['finish_power_monitor']
    vm = SimpleNamespace(proc=SimpleNamespace(returncode=0), stream=Mock(), sock=Mock())
    vm.stream.close.side_effect = BrokenPipeError()
    event = dict(event='SHUTDOWN', data=dict(guest=True, reason='guest-shutdown'))
    for code, events in [(1, [event]), (None, [event]), (0, []),
                         (0, [dict(event, data=dict(guest=False, reason='guest-shutdown'))]),
                         (0, [dict(event, data=dict(guest=True, reason='guest-reset'))]),
                         (0, [dict(event, event='STOP')])]:
        vm.proc.returncode = code
        with pytest.raises(RuntimeError):
            close(vm, 'shutdown', events)
    vm.stream.close.assert_not_called()
    vm.sock.close.assert_not_called()
    close(vm, 'shutdown', [event])
    vm.stream.close.assert_called_once_with()
    vm.sock.close.assert_called_once_with()
    vm.stream.close.side_effect = OSError('different failure')
    with pytest.raises(OSError, match='different failure'):
        close(vm, 'shutdown', [event])
    assert vm.sock.close.call_count == 2


@pytest.fixture
def checks():
    return SimpleNamespace(**runpy.run_path(str(TOOLS/'verify.py')))


def test_duplicate_field_is_never_a_new_value(checks, tmp_path):
    record=tmp_path/'state.json'
    record.write_text('{"state":{"ok":false,"ok":true}}')
    with pytest.raises(ValueError,match="duplicate"):
        checks.read(record)


def test_power_events_are_unique_ordered_and_guest_initiated(checks,tmp_path):
    qmp=tmp_path/'shutdown-events.json'
    timings=tmp_path/'shutdown-timing.json'
    sample=dict(event='SHUTDOWN',timestamp=dict(seconds=41,microseconds=100),
                data=dict(guest=True,reason='guest-shutdown'))
    qmp.write_text(json.dumps([sample]))
    timings.write_text(json.dumps(dict(action='shutdown',seconds=1.1,slow=False)))
    duration,stamp=checks.check_action(tmp_path,'shutdown',1)
    assert (duration,stamp)==(1.1,41000100)
    with pytest.raises(ValueError):
        checks.check_action(tmp_path,'shutdown',stamp)
    for invalid in ([],[sample,sample],[dict(sample,data=dict(guest=False,reason='guest-shutdown'))],
                    [dict(sample,data=dict(guest=True,reason='guest-reset'))]):
        qmp.write_text(json.dumps(invalid))
        with pytest.raises(ValueError):
            checks.check_action(tmp_path,'shutdown',0)


def test_volume_checks_reject_missing_disk_and_altered_copy(checks,tmp_path):
    sample=hashlib.sha256(bytes(range(256))*8192+b'ming-qa-storage').hexdigest()
    main=dict(name='disposable.qcow2',readonly=False,type='qcow2')
    data=dict(name='data.raw',readonly=False,type='raw')
    usb=dict(name='usb.raw',readonly=False,type='raw')
    joined=dict(usb_rejected=True,duplicate_rejected=True,cross_device=True,kept_both=True,
                pending_after_exit=True,copy_sha256=sample,backup_files=1,migrated_files=1)
    absent=dict(offline_rejected=True,pending_preserved=True)
    returned=dict(uuid_rejoined=True,recovery_verified=True,leave_preserved=True,
                  restored_files=1,restored_sha256=sample,copy_sha256=sample)
    for phase,drives,fields in (('joined',[main,data,usb],joined),('absent',[main],absent),
                                ('returned',[main,data],returned)):
        label='storage-'+phase
        boot=dict(phase=label,drives=drives,firmware='bios',memory_mib=4096,network='none')
        (tmp_path/(label+'-media.json')).write_text(json.dumps(boot))
        payload=dict(phase=phase,passed=True,capacity_unique=True,source_sha256=sample,
                     offline=int(phase=='absent'),eligible=1 if phase=='absent' else 2,**fields)
        (tmp_path/(label+'.json')).write_text(json.dumps(payload))
    assert len(checks.volume_receipts(tmp_path))==3
    for leaf,field,value in (
        ('returned','restored_sha256','0'*64),
        ('joined-media','drives',[main,data]),
        ('absent','pending_preserved',False),
        ('returned','eligible',3),
        ('joined','backup_files',0),
    ):
        path=tmp_path/('storage-'+leaf+'.json')
        initial=path.read_text()
        path.write_text(json.dumps(dict(json.loads(initial),**{field:value})))
        with pytest.raises(ValueError):
            checks.volume_receipts(tmp_path)
        path.write_text(initial)
