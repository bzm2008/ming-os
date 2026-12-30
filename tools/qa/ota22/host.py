"""Fresh installed exact 22, disposable single disk, guest-local synthetic HTTPS."""
import hashlib,json,os,re,shutil,subprocess,sys,tempfile,time
from pathlib import Path
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[2]
sys.path[:0]=[str(REPO/'tools/vm27')]
import run,owner_probe
from update_fixture import appliance
from update_gui import ocr

SOURCE='e3501aef77d875a821be303857087dfcc8965f16'
PIN='52762630776 '+SOURCE+' 6bba8009167d08dccd5dbf487a099a684f288ea7af5e168b9235628b870acfc8 1837950976'
BRANCH='refs/heads/dot/qa22-ota-r2'
CLI='/usr/local/bin/ming-update'
MIRROR='/usr/lib/ming-os/ming_ota_mirrors.py'
FILES={CLI:'17063a2a819af1716d37bf442107e64eefb8b7e9857be98df8bdda949a8d8a60',
       MIRROR:'caf86aa24d8630cfe9da671ad9a6a67079889fcf18a45d5a103b98b0f87b6890',
       '/etc/ming-update/ota-release.minisign.pub':'a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a'}
ROOT='/var/lib/ming-qa-ota22'
PROGRAM='/usr/local/lib/ming-qa-ota22/guest.py'
UNIT='/etc/systemd/system/ming-qa-ota22.service'
WANT='/etc/systemd/system/multi-user.target.wants/ming-qa-ota22.service'
SERVICE=b'''[Unit]
Description=Disposable installed OTA HTTPS range acceptance
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
ConditionPathExists=!/var/lib/ming-qa-ota22/report.json
[Service]
Type=oneshot
PrivateNetwork=yes
ExecStart=/usr/bin/python3 -IB /usr/local/lib/ming-qa-ota22/guest.py
TimeoutStartSec=650
StandardOutput=file:/dev/ttyS0
StandardError=file:/dev/ttyS0
[Install]
WantedBy=multi-user.target
'''

def need(ok,msg):
    if not ok:raise RuntimeError(msg)

def guard():
    return (__debug__ and sys.platform=='linux' and os.geteuid()==0 and os.getenv('GITHUB_ACTIONS')==os.getenv('CI')=='true'
            and os.getenv('GITHUB_REPOSITORY')=='bzm2008/ming-os' and os.getenv('GITHUB_REF')==BRANCH
            and os.getenv('RUNNER_ENVIRONMENT')=='github-hosted' and os.getenv('LIBGUESTFS_BACKEND')=='direct'
            and not os.getenv('GH_TOKEN') and not os.getenv('GITHUB_TOKEN')
            and Path('/dev/kvm').is_char_device() and owner_probe.private_network())

def save(vm,stage):
    vm.report['stage']=stage;vm.report_path.write_text(json.dumps(vm.report,indent=2,ensure_ascii=False)+'\n')
    print('OTA22 QA',stage,flush=True)

def original(g):
    dig={p:g.checksum('sha256',p) for p in FILES}
    need(dig==FILES,'actual installed product bytes must match exact candidate')
    return dig

def configure(vm):
    with appliance(vm,False) as (g,build):
        need(build['source_commit']==SOURCE,'installed exact candidate')
        vm.report['installed_product_sha256']=original(g)
        vm.original_trust={p:g.checksum('sha256',p) for p in ('/etc/hosts','/etc/ssl/certs/ca-certificates.crt')}
        for p in (ROOT,'/usr/local/lib/ming-qa-ota22',UNIT,WANT):
            need(not g.exists(p) and not g.is_symlink(p),'fixture path must be new')
        g.mkdir_mode(ROOT,0o700);g.mkdir_mode('/usr/local/lib/ming-qa-ota22',0o755)
        g.write(PROGRAM,(HERE/'guest.py').read_bytes());g.chmod(0o644,PROGRAM)
        g.write(UNIT,SERVICE);g.chmod(0o644,UNIT)
        g.ln_s('../ming-qa-ota22.service',WANT)
        need(original(g)==FILES,'QA fixture must not replace product')

def exercise(vm,secret):
    save(vm,'installed')
    run.normal_power(vm,'shutdown');save(vm,'fixture')
    configure(vm)
    vm.flags=['-smbios','type=1,manufacturer=QEMU,product=MingQAOTA22']
    vm.boot('ota22-qa')
    need(vm.proc.args[vm.proc.args.index('-nic')+1]=='none' and vm.call('query-kvm')['enabled'],'networkless guest')
    drives=[d['inserted'] for d in vm.call('query-block') if 'inserted' in d]
    need(len(drives)==1 and drives[0]['file']==str(vm.disk) and not drives[0]['ro'],'single private disk')
    save(vm,'guest-https')
    serial=vm.work/'ota22-qa.serial'
    deadline=time.monotonic()+690
    marker=''
    while time.monotonic()<deadline:
        rows=serial.read_text(errors='replace') if serial.exists() else ''
        if 'MING_QA_OTA22_COMPLETE' in rows:marker='complete';break
        if 'MING_QA_OTA22_FAILED' in rows:marker='failed';break
        vm.alive();time.sleep(1)
    vm.report['guest_marker']=marker
    vm.call('system_powerdown');need(vm.proc.wait(timeout=120)==0,'clean shutdown')
    vm.stream.close();vm.sock.close();save(vm,'readback')
    with appliance(vm,True) as (g,build):
        need(original(g)==FILES,'product bytes restored')
        vm.report['host_readback_trust_restored']=all(g.checksum('sha256',p)==v for p,v in vm.original_trust.items())
        file=ROOT+'/report.json'
        if g.is_file(file):
            vm.report['guest']=json.loads(g.read_file(file))
    guest=vm.report.get('guest',{})
    vm.report['passed']=(marker=='complete' and guest.get('passed') is True and guest.get('trust_restored') is True
                          and vm.report['host_readback_trust_restored'] and len(guest['cases'])==12
                          and all(guest['cases'].values()) and guest['installed_cli_sha256']==FILES[CLI] and guest['installed_mirror_sha256']==FILES[MIRROR])
    save(vm,'verified' if vm.report['passed'] else 'incomplete')
    need(vm.report['passed'],'installed guest acceptance failed')

class PrivateVM(run.VM):
    def wait(self,name,pattern,timeout=100,interval=3):
        if name not in ('greeter','welcome'):return super().wait(name,pattern,timeout,interval)
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            time.sleep(.9);im=owner_probe.frame(self)
            if name=='greeter' and owner_probe.empty_login(im):return 'mingtester'
            if name=='welcome' and re.search(pattern,ocr(im,(0,0,*im.size),mode=11,scale=1)):return 'welcome'
        raise TimeoutError(name)

def main(folder):
    need(guard() and folder==Path('/home/runner/work/_temp'),'hosted isolated CI only')
    need((HERE/'request').read_text().strip()==PIN,'exact pin')
    runid,src,digest,size=PIN.split()
    build=json.loads((folder/'candidate/build.json').read_bytes())
    need(build['source_commit']==src==os.environ['CANDIDATE_SHA'] and build['iso_sha256']==digest and build['iso_size']==int(size),'identity')
    iso=run.verified_iso(folder/'candidate')
    out=folder/'ota22-report';out.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        work=Path(tmp);private=work/'private';private.mkdir(mode=0o700)
        shutil.copyfile(folder/'candidate/build.json',private/'build.json')
        vm=PrivateVM(work,private,'bios',2048)
        vm.owner_check=True;vm.interaction_check=vm.metrics=vm.extended=vm.observe_display=False
        vm.report={'passed':False,'candidate_pin':PIN,'real_installed_client':True,'synthetic_only':True,
                   'network':'none','physical_hardware':False,'product_replaced':False,'production':False}
        vm.report_path=out/'report.json'
        try:
            save(vm,'clean-install')
            with patch.object(owner_probe,'exercise_owner',exercise):run.exercise(vm,iso,1)
        except BaseException as e:
            vm.report['failure']=type(e).__name__+': '+str(e);save(vm,'incomplete')
            raise
        finally:vm.stop()

if __name__=='__main__':main(Path(sys.argv[1]).resolve())
