"""No disks or user credentials. Exercise only the QA owner routing contracts."""
from pathlib import Path
import json
import runpy
import pytest
from types import SimpleNamespace

QA=Path(__file__).resolve().parents[1]/'tools/vm27'
lab=SimpleNamespace(**runpy.run_path(str(QA/'initial_owner.py')))


def test_preexisting_profile_does_not_become_new_owner(tmp_path,monkeypatch):
    p=tmp_path/'ming-os-27.0.1-amd64.iso'
    build={"version":"27.0.1","source_commit":"a"*40,"iso_sha256":"b"*64,"iso_size":1520000000}
    monkeypatch.setenv('CANDIDATE_SHA',build['source_commit'])
    (tmp_path/'build.json').write_text(json.dumps(build))
    profile=tmp_path/'profile.json'
    data=dict(embedded={k:v for k,v in build.items() if not k.startswith('iso_')},
              compressed_readback=True,qa_hooks_installed=False,verified_installed={})
    profile.write_text(json.dumps(data))
    assert not lab.detect(p)
    data['verified_installed']={lab.COMPONENTS[0]:'c'*64}
    profile.write_text(json.dumps(data))
    with pytest.raises(RuntimeError):lab.detect(p)
    data['verified_installed']={k:'d'*64 for k in lab.COMPONENTS}
    profile.write_text(json.dumps(data))
    assert lab.detect(p)
    monkeypatch.setenv('CANDIDATE_SHA','e'*40)
    with pytest.raises(RuntimeError):lab.detect(p)


def test_vm_home_change_is_bounded_to_new_media():
    fresh=SimpleNamespace(fresh_owner=True)
    old=SimpleNamespace(fresh_owner=False)
    qa="/home/mingtester/.cache/qa-result"
    assert lab.username(old)=='mingtester'
    assert lab.username(fresh)=='ming'
    assert lab.path_for(old,qa)==Path(qa)
    assert lab.path_for(fresh,qa)==Path('/home/ming/.cache/qa-result')
    for name in ('/home/mingtester2/access','/home/.ming-first-run','/run/control'):
        assert lab.path_for(fresh,name)==Path(name)
    with pytest.raises(RuntimeError):lab.path_for(fresh,'/home/mingtester/../other')
    assert lab.bind_fixture(old,b'/home/mingtester')==b'/home/mingtester'
    assert lab.bind_fixture(fresh,b'/home/mingtester')==b'/home/ming'


def test_no_typing_on_wrong_prompt():
    setup='设备拥有者\n设置本机密码\n输入本机密码 再次输入密码\n完成设置'
    login='设备拥有者\n欢迎回来 输入登录密码 登录帮助'
    assert lab.valid_setup(setup) and not lab.valid_greeter(setup)
    assert lab.valid_greeter(login) and not lab.valid_setup(login)
    for text in ('设置本机密码','设备拥有者','姓名 计算机名称 密码','欢迎回来 登录帮助',''):
        assert not lab.valid_setup(text) and not lab.valid_greeter(text)
    with pytest.raises(RuntimeError):lab.typed(None,'not-a-generated-credential')


def test_vm_sources_are_rendered_for_both_fixture_identities():
    for flag in (False,True):
        vm=SimpleNamespace(fresh_owner=flag)
        for group in ('memory2701','appspeed2701','windowvm2701'):
            for file in (QA.parent/'qa'/group).glob('*.py'):
                if file.name in ('host.py','runner.py'):continue
                src=lab.bind_fixture(vm,file.read_bytes())
                compile(src,str(file),'exec')
                if flag:assert b'mingtester' not in src
