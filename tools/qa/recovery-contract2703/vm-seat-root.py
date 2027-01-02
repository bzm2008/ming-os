"""Synthetic account and TLS fixture inside a disconnected, real KVM guest."""
import os, sys, time, json, runpy, stat, socket, subprocess, secrets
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
receipt=dict(schema=1,id=secrets.token_hex(16),uid=1000,gid=profile.stat().st_gid,home_inode=Path('/home').stat().st_ino,profile_inode=profile.stat().st_ino)
(first/'installation.json').write_text(json.dumps(receipt));(first/'installation.json').chmod(0o644)
for target,source in {'ming-owner-access':'access.py','ming-owner-init':'owner.py','ming-scallion-recovery-root':'scallion_root.py','ming-scallion-recovery-client':'scallion_client.py','ming-scallion-recovery-transport':'scallion_transport.py','ming-scallion-recovery-settings':'scallion_settings.py'}.items():
    run('install','-Dm755',str(OWNER/source),'/usr/libexec/'+target)
for unit in ('ming-scallion-recovery.socket','ming-scallion-recovery@.service'):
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
