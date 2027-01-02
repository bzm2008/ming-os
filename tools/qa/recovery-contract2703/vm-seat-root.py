"""Synthetic account and TLS fixture inside a disconnected, real KVM guest."""
import os, sys, time, json, runpy, stat, socket, subprocess, secrets, pwd
from pathlib import Path
P=Path('/src/tools/qa/recovery-contract2703')
fixture=runpy.run_path(str(P/'linux_service_acceptance.py'),run_name='seat_fixture')
run=fixture['run']; root=fixture['root']; access=fixture['access']; R=fixture['ROOT']; OWNER=fixture['OWNER']; Site=fixture['Site']
assert os.getuid()==0 and socket.gethostname()=='ming-recovery-seatvm'
assert Path('/sys/class/dmi/id/product_name').read_text().strip()=='MingRecoverySeatQA'
assert run('systemd-detect-virt','--vm').stdout.strip() in (b'kvm',b'qemu')
assert socket.if_nameindex()==[(1,'lo')]
assert not Path('/home/ming').exists()
R.mkdir(mode=0o700)
run('mount','-t','tmpfs','-o','mode=0755','tmpfs','/home')
run('useradd','-m','-u','1000','-G','sudo','-s','/bin/bash','ming')
run('chpasswd',input=('ming:'+fixture['BEFORE']+'\n').encode())
first=Path('/home/.ming-first-run'); first.mkdir(mode=0o755)
profile=Path('/home/ming')
(profile/'keep.txt').write_text('synthetic owner data');os.chown(profile/'keep.txt',1000,profile.stat().st_gid)
receipt=dict(schema=1,id=secrets.token_hex(16),uid=1000,gid=profile.stat().st_gid,home_inode=Path('/home').stat().st_ino,profile_inode=profile.stat().st_ino)
(first/'installation.json').write_text(json.dumps(receipt));(first/'installation.json').chmod(0o644)
for target,source in {'ming-owner-access':'access.py','ming-owner-init':'owner.py','ming-owner-view':'view.py','ming-scallion-recovery-root':'scallion_root.py','ming-scallion-recovery-client':'scallion_client.py','ming-scallion-recovery-transport':'scallion_transport.py','ming-scallion-recovery-settings':'scallion_settings.py'}.items():
    run('install','-Dm755',str(OWNER/source),'/usr/libexec/'+target)
run('install','-Dm644','/src/desktop/greeter/lightdm27/touch27.py','/usr/lib/ming-os/lightdm27/touch27.py')
run('useradd','--system','--user-group','--no-create-home','--home-dir','/nonexistent','--shell','/usr/sbin/nologin','ming-recover')
for unit in ('ming-scallion-recovery.socket','ming-scallion-recovery@.service','ming-local-enrollment.service'):
    run('install','-Dm644',str(OWNER/unit),'/usr/lib/systemd/system/'+unit)
with open('/etc/hosts','a') as f:f.write('\n127.0.0.1 sca-hub.cn\n')
assert {x[4][0] for x in socket.getaddrinfo('sca-hub.cn',443,family=socket.AF_INET,type=socket.SOCK_STREAM)}=={'127.0.0.1'}
cert=R/'fixture.crt';key=R/'fixture.key'
run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=sca-hub.cn','-addext','subjectAltName=DNS:sca-hub.cn','-keyout',str(key),'-out',str(cert))
run('install','-m644',str(cert),'/usr/local/share/ca-certificates/ming-recovery-fixture.crt');run('update-ca-certificates')
site=Site()
p=Path('/etc/ming-update/scallion-recovery-pin.json');p.parent.mkdir(mode=0o755,exist_ok=True)
p.write_text(json.dumps(dict(schema=1,site_public_key=site.p['public_hex'](site.key))));p.chmod(0o644)
run('systemctl','daemon-reload');run('systemctl','start','ming-scallion-recovery.socket')
access()['bind'](fixture['CODE'])
offline=(first/'recovery-v1.json').read_bytes()
# Root-only coordinator acts as the separate device within the disconnected VM.
# It sees only public signed challenges for the disposable synthetic account.
Path('/run/ming-recovery-seat').mkdir(mode=0o755)
os.chown('/run/ming-recovery-seat',1000,1000)
run('systemctl','start','lightdm')
end=time.monotonic()+160
approved=False
while time.monotonic()<end:
    with site.lock:
        pending=[c for c,ok in site.pending.values() if not ok and c['request']['purpose']=='bind']
    if pending and not approved:
        c=pending[0];site.approve(dict(device=c['request']['device'],nonce=c['nonce']));approved=True
    result=Path('/run/ming-recovery-seat/result')
    if result.exists():
        status=json.loads(result.read_text());print('SESSION:',json.dumps(status,ensure_ascii=False),flush=True)
        if not status['pass']:
            for name in ('/tmp/seat-polkit.log','/tmp/seat-openbox.log','/var/log/lightdm/lightdm.log'):
                if Path(name).is_file():print(name,Path(name).read_text()[-6000:],flush=True)
            print(run('journalctl','-u','polkit','-n','30','--no-pager',check=False).stdout.decode(),flush=True)
            print(run('journalctl','_COMM=pkexec','-n','30','--no-pager',check=False).stdout.decode(),flush=True)
        assert status['pass'] and status['seat'] and status['polkit_prompts']>=3
        assert approved and 'consume:bind' in site.events
        assert root()['client'](access())[0].status()['state']=='bound'
        assert (first/'recovery-v1.json').read_bytes()==offline
        print('REAL-KVM-SEAT-POLKIT-PAM-BIND-PASS',flush=True);break
    time.sleep(.2)
else:raise TimeoutError('session did not finish')


# Now request recovery using the actual greeter request implementation, never
# writing a fake root credential or overriding the production trusted boot/Qr.
# This is a real pre-login VT transition in the same disposable VM; a full boot
# power cycle is separately qualified in the product's A/B ISO acceptance.
g=pwd.getpwnam('lightdm');gh=Path(g.pw_dir)
print('synthetic greeter home metadata:',str(gh),gh.resolve(),gh.stat().st_uid,g.pw_uid,flush=True)
# LightDM package's test image may not create the normal greeter home ownership
# until a greeter is actually used; this fixture autologins first.
assert gh.resolve(strict=True)==gh and str(gh).startswith('/var/lib/lightdm')
if gh.stat().st_uid!=g.pw_uid:os.chown(gh,g.pw_uid,g.pw_gid)
request_test=run('runuser','-u','lightdm','--','/usr/bin/python3','-IB','-c',
    "import runpy; m=runpy.run_path('/src/desktop/greeter/lightdm27/recovery27.py');assert m['supported']('ming');m['request'](True)",check=False)
if request_test.returncode:print('synthetic greeter request failure:',request_test.stderr.decode(),flush=True)
assert request_test.returncode==0
run('systemctl','stop','lightdm')
run('loginctl','terminate-user','ming',check=False)
end=time.monotonic()+20
while time.monotonic()<end and run('loginctl','list-sessions','--no-legend','--no-pager').stdout.strip():time.sleep(.2)
assert not run('loginctl','list-sessions','--no-legend','--no-pager').stdout.strip()
run('systemctl','start','--no-block','ming-local-enrollment.service')
actions=[];used=set();end=time.monotonic()+120
def privateui(directory):
    pid=run('systemctl','show','ming-local-enrollment.service','-p','MainPID','--value').stdout.decode().strip()
    if not pid.isdigit() or int(pid)==0:return None
    auth=directory/'authority'
    if not auth.is_file():return None
    args=['nsenter','-t',pid,'-m','-n','--','env','DISPLAY=:71','XAUTHORITY='+str(auth),'xdotool']
    focus=run(*args,'getwindowfocus','getwindowname',check=False)
    if focus.returncode or focus.stdout.decode(errors='replace').strip()!='设置本机密码':return None
    return args
while time.monotonic()<end:
    if run('systemctl','is-active','ming-local-enrollment.service',check=False).returncode==0:break
    for d in Path('/run/ming-private-login').glob('tmp*'):
        if d in used:continue
        args=privateui(d)
        if args is None:continue
        # The real private X server must own tty7; actual GTK app's guard
        # independently rejects other displays, uid or output descriptor.
        assert Path('/sys/class/tty/tty0/active').read_text().strip()=='tty7'
        q=d/'ui/.ming-scallion-link'
        if q.is_file():
            detail=json.loads(q.read_text())
            assert detail['purpose']==('show' if not actions else 'reset')
            site.approve(detail)
            run(*args,'key','Return')
            actions.append(detail['purpose'])
        else:
            assert actions==['show']
            for i in range(2):
                run(*args,'type','--clearmodifiers',fixture['AFTER'])
                run(*args,'key','Return');time.sleep(.2)
            actions.append('password')
        used.add(d)
    time.sleep(.2)
assert run('systemctl','is-active','ming-local-enrollment.service',check=False).returncode==0,actions
assert actions==['show','password','reset'],actions
assert 'consume:show' in site.events and 'consume:reset' in site.events
root()['verify_password'](access(),fixture['AFTER'])
try:root()['verify_password'](access(),fixture['BEFORE'])
except ValueError:pass
else:raise AssertionError('old password accepted')
assert (profile/'keep.txt').read_text()=='synthetic owner data'
assert not (first/'scallion-recovery-v1.json').exists()
# Real production LightDM PAM stack (not a credential hash comparison).
assert run('pamtester','lightdm','ming','authenticate',input=(fixture['BEFORE']+'\n').encode(),check=False).returncode!=0
assert run('pamtester','lightdm','ming','authenticate','acct_mgmt',input=(fixture['AFTER']+'\n').encode()).returncode==0
print('REAL-KVM-PRIVATE-VT7-RECOVERY-OLD-PAM-REJECT-NEW-PAM-ACCEPT-DATA-PASS',flush=True)

# The actual 27.0.3 greeter request implementation is part of this QA commit.
