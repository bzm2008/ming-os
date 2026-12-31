"""Fresh-owner regression. QEMU only, no network, data, shell or credentials from outside."""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[1]/'vm27'))
import ab_probe
import initial_owner
import owner_probe
import run
from interaction_gui import empty_lock
from update_fixture import appliance, require
from update_gui import ocr

OUT=Path('/home/runner/work/_temp/owner-results')
STATE='/etc/ming-update/'
provision=initial_owner.provision


def stage(vm, name):
    vm.report['stage']=name
    temp=OUT/'report.tmp'
    temp.write_text(json.dumps(vm.report,ensure_ascii=False,indent=2)+'\n')
    temp.chmod(0o644)
    temp.replace(OUT/'report.json')
    print('Owner state:',name,flush=True)


def check_disk(vm, label, claimed):
    require(vm.proc.poll()==0 and vm.fresh_owner and vm.disk==vm.work/'disposable.qcow2',
            'offline test disk required')
    with appliance(vm,True) as (g,identity):
        require(identity['source_commit']==vm.report['build']['source_commit'],'target mismatch')
        for p in ('/etc/passwd','/etc/group','/etc/shadow','/etc/hostname'):
            require(g.is_file(p) and g.realpath(p)==p and g.filesize(p)<1024**2,'bad data file')
        rows=[line.split(':') for line in g.read_file('/etc/passwd').decode().splitlines()]
        owner,=[row for row in rows if 1000<=int(row[2])<60000]
        require(owner[0]=='ming' and owner[2]=='1000' and owner[4]=='设备拥有者' and
                owner[5:] == ['/home/ming','/bin/bash'], 'wrong owner')
        setup,=[row for row in rows if row[0]=='ming-setup']
        require(0<int(setup[2])<1000 and setup[5:]==['/nonexistent','/usr/sbin/nologin'],'unexpected bootstrap user')
        memberships={row.split(':')[0] for row in g.read_file('/etc/group').decode().splitlines()
                     if 'ming' in row.split(':')[-1].split(',')}
        require('sudo' in memberships and not {'autologin','nopasswdlogin'}.intersection(memberships),'unsafe group')
        # Only transient input inside the offline synthetic disk check.
        # No shadow records or derived credential values cross the QA boundary.
        def password_state(name):
            value,=[line.split(b':')[1] for line in g.read_file('/etc/shadow').splitlines()
                    if line.split(b':',1)[0]==name]
            return value==b'!',value.startswith((b'!',b'*')),value.startswith((b'$y$',b'$6$')) and len(value)>40
        require(password_state(b'root')[1] and password_state(b'ming-setup')[1],'system account unlocked')
        locked,_,configured=password_state(b'ming')
        require(configured if claimed else locked,'unexpected password state')
        host=g.read_file('/etc/hostname').decode().strip()
        require(re.fullmatch('ming-[0-9a-f]{8}',host),'host identity')
        if hasattr(vm,'host_check'):
            require(vm.host_check==host,'hostname changed')
        vm.host_check=host
        active=STATE+('owner-claimed.json' if claimed else 'owner-pending.json')
        absent=STATE+('owner-pending.json' if claimed else 'owner-claimed.json')
        require(g.is_file(active) and g.realpath(active)==active and not g.exists(absent)
                and not g.is_symlink(absent),'pending state')
        info=g.lstatns(active)
        require(info['st_uid']==0 and info['st_mode']&0o7777==0o600 and info['st_nlink']==1,'unsafe proof')
        answer=g.read_file('/home/.ming-first-run/answer')
        require(re.fullmatch((b'[DS]' if claimed else b'P')+rb' [a-f0-9]{32}\n',answer),'wrong first-run state')
        vm.report[label]=dict(locked=locked,configured=configured,setup_disabled_login=True,
                              only_personal_user=True,hostname_valid=True,proof_private=True,
                              initial_setup_done=claimed,login_exempt_group=False)
    stage(vm,label)


def wait_private(vm, matcher, seconds=24):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        frame=owner_probe.frame(vm)
        if frame.size==(1280,800) and matcher(frame):
            return
        time.sleep(.45)
    raise RuntimeError('private screen condition absent')


def message(image, pattern):
    return any(re.search(pattern,ocr(image,(285,86,995,748),'chi_sim+eng',mode,2))
               for mode in (6,11))


def attempt(vm, secret):
    require(initial_owner.fresh(vm),'not a fresh owner')
    stage(vm,'first-boot-awaiting-blank-form')
    try:
        initial_owner.inspect_screen(vm, True, export_blank=True)
    except Exception:
        # No credential event has occurred at this stage on guided installations.
        frame=owner_probe.frame(vm)
        frame.save(OUT/'pre-input-screen.png')
        vm.report['initial_dimensions']=list(frame.size)
        raise
    shutil.copyfile(vm.out/'owner-first-empty.png',OUT/'first-empty.png')
    vm.report['first_page']=True
    stage(vm,'first-page')
    other=('c' if secret[0]!='c' else 'd')+secret[1:]
    initial_owner.typed(vm,secret)
    time.sleep(.45)
    initial_owner.typed(vm,other)
    wait_private(vm,lambda im:message(im,'两次密码不一致|密码不一致'))
    vm.report['mismatch_rejected']=True
    stage(vm,'mismatch')
    # Crash only the disposable domain at a rejected, uncommitted prompt.
    # No overlay, host block device, password reset or credential injection.
    try:
        vm.call('quit')
    except ConnectionError:
        # A QMP shutdown can close its socket before writing the final reply.
        require(vm.proc.wait(timeout=10)==0,'unclean QEMU exit')
    require(vm.proc.wait(timeout=20)==0,'QEMU stop')
    vm.stream.close()
    vm.sock.close()
    check_disk(vm,'interrupted',False)
    vm.boot('installed')
    stage(vm,'retry')
    provision(vm,secret)
    vm.report['first_setup_recovered']=True
    stage(vm,'pam')
    initial_owner.typed(vm,other)
    wait_private(vm,lambda im:message(im,'验证失败|登录失败|密码不正确|密码错误|认证失败'))
    vm.report['pam_denied_wrong']=True
    initial_owner.inspect_screen(vm,False)
    stage(vm,'wrong-rejected')


def session(vm, secret):
    require((vm.out/'owner-handoff.json').exists() and vm.report['pam_denied_wrong'],'unexpected login')
    vm.report['pam_login']=True
    shutil.copyfile(vm.out/'desktop.png',OUT/'desktop.png')
    stage(vm,'desktop')
    vm.click(*run.layout(vm).start)
    vm.wait('owner-menu','常用应用|最近使用|全部应用|电源',20,1)
    vm.click(*run.layout(vm).power)
    vm.wait('owner-power','电源与会话|保存正在编辑|请先保存',20,1)
    time.sleep(.8)
    positions=run.power_tiles(owner_probe.frame(vm))
    require('lock' in positions and 'logout' not in positions,'unexpected power layout')
    vm.click(*positions['lock'])
    time.sleep(1)
    wait_private(vm,empty_lock)
    stage(vm,'locked')
    initial_owner.typed(vm,secret)
    wait_private(vm,lambda im:message(im,'我的存储|应用商店|若蘅浏览器|铭荼') or
                 bool(re.search('我的存储|应用商店|若蘅浏览器|铭荼',ocr(im,(0,0,310,709),'chi_sim+eng',11,2))))
    vm.report['lock_unlock']=True
    run.normal_power(vm,'shutdown')
    check_disk(vm,'configured',True)
    vm.boot('restarted')
    run.signin(vm,secret,False)
    vm.report['normal_relogin']=True
    run.normal_power(vm,'shutdown')
    check_disk(vm,'rebooted',True)
    vm.report['passed']=True
    stage(vm,'finished')


def main():
    require(sys.flags.isolated and __debug__ and sys.platform=='linux' and os.geteuid()==0 and
            os.environ.get('GITHUB_REF')=='refs/heads/codex/ming-os-27-0-1' and os.environ.get('GITHUB_ACTIONS')=='true'
            and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os'
            and Path('/dev/kvm').is_char_device() and socket.if_nameindex()==[(1,'lo')] and
            OUT.resolve()==OUT and not OUT.exists(),'private CI only')
    nr,commit,digest,size,retry=(HERE/'request').read_text().strip().split()
    media=OUT.parent/'media'
    os.environ['CANDIDATE_SHA']=commit
    iso=run.verified_iso(media)
    record=json.loads((media/'build.json').read_bytes())
    require(initial_owner.detect(iso) and record['source_commit']==commit and record['iso_size']==int(size)
            and record['iso_sha256']==digest and json.loads((media/'profile.json').read_bytes())['run']==int(nr),
            'unmatched candidate')
    OUT.mkdir()
    with tempfile.TemporaryDirectory(dir='/tmp',prefix='ming27-') as name:
        folder=Path(name)
        private=folder/'private'
        private.mkdir(mode=0o700)
        shutil.copyfile(media/'build.json',private/'build.json')
        vm=run.VM(folder,private,'bios',2048)
        vm.report=dict(passed=False,build=record,image_run=nr,qa_sha=os.environ['GITHUB_SHA'],
                       qa_run=os.environ['GITHUB_RUN_ID'],network='none',personal_credentials=False,attempt=retry)
        vm.ab_check='owner-enrollment'
        vm.metrics=vm.extended=vm.observe_display=vm.interaction_check=False
        vm.performance_check=None
        stage(vm,'install')
        try:
            with patch.object(initial_owner,'provision',attempt),patch.object(ab_probe,'exercise_apps',session):
                run.exercise(vm,iso,1)
            require(vm.report['passed'],'incomplete')
        except Exception as e:
            for label in ('layout', 'summary', 'finished'):
                if (private/(label+'.png')).is_file():
                    shutil.copyfile(private/(label+'.png'), OUT/(label+'.png'))
            vm.report['failure']=dict(kind=type(e).__name__,lines=[(Path(x.filename).name,x.lineno)
                    for x in traceback.extract_tb(e.__traceback__)[-7:]])
            stage(vm,vm.report['stage'])
            raise SystemExit(1) from None
        finally:
            vm.stop()


if __name__=='__main__':
    main()
