"""Clock state, event idempotency and explicit consent, all against synthetic data."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

ROOT=Path(__file__).resolve().parents[1]
api=runpy.run_path(str(ROOT/'assets/ming_time27.py'))
clock=api['main'].__globals__
auto={'Timezone':'Asia/Shanghai','NTP':'yes','CanNTP':'yes','NTPSynchronized':'yes'}
manual={**auto,'NTP':'no','NTPSynchronized':'no'}


@pytest.mark.parametrize('props,active,connected,mark,source,want',[
    (auto,True,True,9500,'time.test','synced'),
    (auto,True,True,None,'time.test','checking'),
    (auto,True,True,2000,'time.test','checking'),
    (auto,True,True,10005,'time.test','checking'),
    ({**auto,'NTPSynchronized':'no'},True,True,9999,'time.test','checking'),
    (auto,True,True,None,'','waiting_server'),
    (auto,True,False,9900,'','waiting_network'),
    (auto,False,True,9999,'example','service_inactive'),
    (manual,False,False,None,'','manual'),
    ({},False,True,None,'','dbus_unavailable'),
    ({**manual,'CanNTP':'no'},False,False,None,'','unsupported'),
])
def test_state_is_never_inferred_from_service_or_network_alone(props,active,connected,mark,source,want):
    data=api['classify'](props,active,connected,mark,8080,source,10000)
    assert data['state']==want and data['synchronized'] is (want=='synced')
    assert data['last_sync']==(mark or 8080)


def test_offline_and_manual_events_do_not_enable_a_service(tmp_path):
    call=Mock(return_value=None)
    with patch.dict(clock,command=call):
        api['sync']({'network':'offline'},True,tmp_path)
        call.assert_not_called()
        state=api['classify'](manual,False,True,None,0,'',9000)
        api['sync'](state,True,tmp_path)
        with pytest.raises(api['ClockError']):
            api['sync'](state,False,tmp_path)
        assert all(action.args[1]=='is-enabled' for action in call.call_args_list)


def test_burst_writes_only_once_and_never_changes_zone(tmp_path):
    calls=[]
    def fake(*args,**kw):
        calls.append(args)
        return 'enabled' if args[1]=='is-enabled' else ''
    with patch.dict(clock,command=fake):
        for _ in range(6):
            api['sync'](api['classify'](auto,True,True,None,0,'',9000),True,tmp_path)
        assert sum(args[1]=='restart' for args in calls)==1
        assert all(args[0]=='/usr/bin/systemctl' for args in calls)
        calls.clear()
        api['sync'](api['classify'](auto,True,True,8990,0,'',9000),True,tmp_path)
        assert all(args[1]=='is-enabled' for args in calls)


def test_explicit_sync_must_get_an_actual_new_confirmation(tmp_path):
    remember=Mock()
    state=api['classify'](auto,True,True,7822,0,'',9000)
    with patch.dict(clock,command=Mock(return_value='enabled'), timestamp=Mock(return_value=7920),
                    clock_properties=lambda:auto, remember=remember):
        api['sync'](state,False,tmp_path)
        remember.assert_called_once()
    with patch.dict(clock,command=Mock(return_value='enabled'), WAIT=0):
        with pytest.raises(api['ClockError'],match='时间服务器'):
            api['sync'](state,False,tmp_path)


def test_manual_guard_and_timezone_confirmation():
    user=api['classify'](manual,False,False,None,None,'',2000)
    authorized=Mock()
    with patch.dict(clock,require_ok=authorized,clock_properties=lambda:manual):
        for text in ('1990-01-01 00:00:00','2026-02-29 00:00:00','2026-01-01','@12345678','2026-02-01 24:00:00'):
            with pytest.raises(api['ClockError']):
                api['requested']('set',['Asia/Shanghai',text],user)
        for zone in ('../localtime','UTC\n','UTC; echo','--help','/root','Etc/../../../'):
            with pytest.raises(api['ClockError']):
                api['requested']('zone',zone,user)
        with pytest.raises(api['ClockError']):
            api['requested']('set',['UTC','2026-01-01 11:24:00'],user)
        with pytest.raises(api['ClockError']):
            api['requested']('set',['Asia/Shanghai','2026-01-01 11:24:00'],dict(user,state='synced'))
        authorized.assert_not_called()
        with pytest.raises(api['ClockError'],match='时区'):
            api['requested']('zone','UTC',user)
        authorized.assert_called_once_with(api['TIMEDATE'],'set-timezone','UTC')


def test_only_confirmed_events_are_persisted(tmp_path):
    saved=tmp_path/'records/last'
    with patch.dict(clock,SAVED=saved,MARK=tmp_path/'trigger',clock_properties=lambda:manual):
        clock['MARK'].touch()
        api['remember']()
        assert not saved.exists()
        clock['clock_properties']=lambda:auto
        api['remember']()
        assert api['timestamp'](clock['MARK'])==int(saved.read_text())
        assert saved.stat().st_mode & 0o777 == 0o644


def test_staging_and_legacy_isolation(tmp_path):
    stage=tmp_path/'target'
    stage.mkdir()
    subprocess.run(['bash','assets/clock27/install',str(stage)],cwd=ROOT,check=True)
    assert (stage/'usr/local/sbin/ming-time-sync').read_bytes()==(ROOT/'assets/ming_time27.py').read_bytes()
    for label in ('etc/NetworkManager/dispatcher.d/90-ming-time-sync','usr/lib/systemd/system-sleep/90-ming-time-sync'):
        action=(stage/label).read_text()
        assert '--no-block' in action and 'set-ntp' not in action
    assert 'set-timezone' not in (stage/'usr/lib/systemd/system/ming-clock-check.service').read_text()
    assert 'NTP=' in (stage/'etc/systemd/timesyncd.conf.d/20-ming.conf').read_text()
    assert (stage/'etc/systemd/system/paths.target.wants/ming-clock-save.path').is_symlink()
    assert 'MINGTIMESYNC' in (ROOT/'modules/01_base.sh').read_text()
