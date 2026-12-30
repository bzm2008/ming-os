"""Hosted-only one exact ISO, a new disk, two disposable raw data blobs."""
import io,json,os,re,runpy,shutil,stat,subprocess,sys,tempfile,time
from pathlib import Path
from unittest.mock import patch
from PIL import Image

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[2]
VM=REPO/'tools/vm27'
sys.path[:0]=[str(HERE),str(VM)]
from case import *
import owner_probe,run
from update_fixture import appliance,identity
from update_gui import ocr

REPORT_NAME='report.json'
DMI_FLAG='type=1,manufacturer=QEMU,product='+DMI
ROOT_PATH=Path(ROOT)
HOME=Path('/home/mingtester')
REPORT_IN=HOME/'.cache/ming-qa-feedback19.json'
ROOT_REPORT=Path(OUT)/'root-observation.json'
CLIENT_DIAG=HOME/'.cache/ming-qa-feedback19-client-phase'
SETUP='ming-qa-feedback19-setup.service'
WATCH='ming-qa-feedback19-watch.service'
RELAY='ming-qa-feedback19-relay.service'
ENTRY='/etc/xdg/autostart/ming-qa-feedback19.desktop'
SERVICE='/etc/systemd/system'
PAYLOADS={
 'assets/ming-store.py':'/usr/local/bin/ming-store',
 'assets/ming-files.py':'/usr/local/bin/ming-files',
 'assets/ming_install_review.py':'/usr/local/lib/ming-os/ming_install_review.py',
 'assets/ming-office-templates.py':'/usr/local/lib/ming-os/ming-office-templates.py',
 'assets/ming-package-installer.py':'/usr/local/sbin/ming-package-installer',
 'desktop/shell/ming_shell/desktop_grid_gtk.py':'/usr/lib/ming-os/ming_shell/desktop_grid_gtk.py'
}

def save(vm,stage):
    vm.report['stage']=stage
    path=vm.report_path.with_suffix('.tmp')
    path.write_text(json.dumps(vm.report,indent=2,ensure_ascii=False)+'\n')
    path.replace(vm.report_path)
    print('Feedback19 QA:',stage,flush=True)

def verify_product(g):
    hashes={}
    for source,target in PAYLOADS.items():
        pinned=REPO/'pinned-feedback-source'
        need(subprocess.check_output(['git','-c','safe.directory='+str(pinned),'rev-parse','HEAD'],cwd=pinned,timeout=8).decode().strip()==SOURCE,'source identity')
        reviewed=pinned/source
        need(g.is_file(target) and g.realpath(target)==target and g.statns(target)['st_uid']==0
             and not g.statns(target)['st_mode']&0o022 and g.read_file(target)==reviewed.read_bytes(),'image source mismatch: '+source)
        # Pinned Git object, not merely current checked-out source.
        body=subprocess.check_output(['git','-c','safe.directory='+str(pinned),'show',SOURCE+':'+source],cwd=pinned,timeout=10)
        need(reviewed.read_bytes()==body,'reviewed source mismatch')
        hashes[target]=g.checksum('sha256',target)
    return hashes

def put(g,path,body,mode=0o644):
    need(path.startswith(('/etc/systemd/','/etc/xdg/autostart/','/usr/local/lib/ming-qa-feedback19/'))
         and not g.exists(path) and not g.is_symlink(path) and g.realpath(str(Path(path).parent))==str(Path(path).parent),'fixture')
    g.write(path,body.encode() if isinstance(body,str) else body)
    g.chmod(mode,path)
    need(g.statns(path)['st_uid']==0,'fixture')

def unit(g,name,text):
    path=SERVICE+'/'+name
    put(g,path,text)
    g.ln_s('../'+name,SERVICE+'/multi-user.target.wants/'+name)

def portable_fixture(vm):
    identity(vm)
    base=vm.work/'portable-fixture';base.mkdir(mode=0o700)
    runtime=base/'runtime'
    env=dict(os.environ,LC_ALL='C.UTF-8')
    subprocess.run(['cc','-O2','-Wall','-Wextra','-Werror',str(HERE.parent/'appimage27/runtime.c'),'-o',str(runtime)],
                   check=True,timeout=20,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    fixture=runpy.run_path(str(HERE.parent/'appimage27/guest.py'))['build_fixture'](base,runtime,'version1',env)
    need(fixture.is_file() and fixture.stat().st_size<2*MIB,'fixture')
    return fixture.read_bytes()


def prepare(vm):
    portable=portable_fixture(vm)
    with appliance(vm,False) as (g,build):
        vm.original=verify_product(g)
        vm.report['product_sha256']=vm.original
        need(not g.exists(str(ROOT_PATH)) and not g.exists(str(REPORT_IN)) and not g.exists(str(ROOT_REPORT))
             and not g.exists(PAYLOAD) and not g.exists(PROGRAM) and not g.exists(DESKTOP)
             and g.realpath('/usr/local/lib')=='/usr/local/lib','fixture')
        vm.before_status=g.checksum('sha256','/var/lib/dpkg/status')
        g.mkdir_mode(ROOT,0o755)
        scripts=[HERE/'case.py',HERE/'setup.py',HERE/'guest.py',VM/'owner_guest.py',VM/'domestic_guest.py',VM/'vendor_guest.py',
                 HERE.parent/'vendor27/check_session.py']
        for src in scripts:
            put(g,ROOT+'/'+src.name,src.read_bytes())
        put(g,ROOT+'/QA19 Portable.AppImage',portable)
        vm.report['synthetic_appimage_sha256']=hashlib_sha(portable)
        # Controlled low runtime limit is explicitly part of the storage test,
        # not an undocumented performance tuning tweak.
        config='/etc/systemd/logind.conf.d'
        if not g.is_dir(config):g.mkdir_mode(config,0o755)
        put(g,config+'/95-ming-qa-feedback19.conf','[Login]\nRuntimeDirectorySize=128M\n')
        unit(g,SETUP,f'''[Unit]
Description=Set up fixed synthetic storage for Ming QA
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=oneshot
UMask=0022
ExecStart=/usr/bin/python3 -IB {ROOT}/setup.py setup
TimeoutStartSec=140
RemainAfterExit=yes
StandardOutput=file:/dev/ttyS0
StandardError=null
''')
        unit(g,WATCH,f'''[Unit]
Description=Observe only fixed synthetic staging paths
ConditionVirtualization=vm
After={SETUP}
Requires={SETUP}
Before=display-manager.service
[Service]
Type=simple
UMask=0077
ExecStart=/usr/bin/python3 -IB {ROOT}/setup.py watch
RuntimeMaxSec=800
NoNewPrivileges=yes
StandardOutput=file:/dev/ttyS0
StandardError=null
''')
        unit(g,RELAY,f'''[Unit]
Description=Fixed private QA event relay
ConditionVirtualization=vm
After={SETUP}
Requires={SETUP}
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-feedback19
RuntimeDirectoryMode=0700
ExecStart=/usr/bin/python3 -IB {ROOT}/guest.py relay
RuntimeMaxSec=800
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
''')
        put(g,ENTRY,f'[Desktop Entry]\nType=Application\nName=Disposable feedback QA\nOnlyShowIn=Ming;\nExec=/usr/bin/python3 -IB {ROOT}/guest.py client\n')
        need(g.checksum('sha256','/var/lib/dpkg/status')==vm.before_status,'fixture changed package state')

def raw(vm,name,size,argv):
    identity(vm)
    path=vm.work/(name+'.raw')
    with path.open('xb') as f:f.truncate(size)
    need(path.resolve()==path and path.stat().st_uid==os.geteuid() and path.stat().st_nlink==1
         and stat.S_ISREG(path.stat().st_mode),'fixture')
    subprocess.run([*argv,str(path)],check=True,timeout=35,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    need(path.stat().st_size==size,'fixture')
    return path

def block(vm,path,name,serial):
    identity(vm)
    need(path.parent==vm.work and re.fullmatch('qa-(data|fat)',name),'fixture')
    params=attach_args(name,serial)
    peripheral={row.get('name') for row in vm.call('qom-list',path='/machine/peripheral')}
    need(params['bus'] in peripheral and name not in peripheral,'isolated port')
    for action,arguments in (
         ('blockdev-add',{'node-name':name,'driver':'raw','read-only':False,
                          'file':{'driver':'file','filename':str(path),'read-only':False}}),
         ('device_add',params)):
        try:vm.call(action,**arguments)
        except RuntimeError as exc:
            vm.report['qmp_failure']=dict(action=action,target=name,**qmp_class(exc))
            save(vm,'hotplug-failure')
            raise
    need(name in {row.get('name') for row in vm.call('qom-list',path='/machine/peripheral')},'missing hotplug device')

def verify_running(vm,phase):
    identity(vm)
    args=vm.proc.args
    media={d['inserted']['file']:d['inserted']['ro'] for d in vm.call('query-block') if 'inserted' in d}
    expect={str(vm.disk):False}
    if phase=='feedback':
        expect.update({str(vm.raw_data):False,str(vm.raw_fat):False})
        vm.report['hotplug_observation']={
            'expected_media_count':len(expect),'actual_media_count':len(media),
            'exact_private_media':media==expect,
            'both_data_ports':all(config[0] in {row.get('name') for row in vm.call('qom-list',path='/machine/peripheral')}
                                  for config in PORTS.values())}
        need(vm.report['hotplug_observation']['both_data_ports'],'isolated port')
    need(vm.memory==2048 and vm.firmware=='bios' and args.count('-drive')==1
         and args.count('-nic')==1 and args[args.index('-nic')+1]=='none'
         and not any(t in args for t in ('-netdev','-cdrom','-virtfs','-fsdev'))
         and vm.call('query-kvm')['enabled'] is True and media==expect,'isolation')

def events(vm):
    path=vm.work/'feedback.serial'
    need(path.is_file() and path.stat().st_size<2*MIB,'serial limit')
    raw=path.read_bytes()
    vm.report['qa_diagnostic_serial']=serial_diagnostics(raw)
    return [s.decode('ascii') for s in re.findall(rb'MING_FEEDBACK19:([a-z-]{1,40});',raw)],b'MING_FEEDBACK19_ROOT_DONE' in raw

def observe(vm,secret,started):
    seen=[]
    for step in EVENTS:
        deadline=time.monotonic()+(240 if step=='installed' else 180 if step in ('office','workload') else 110)
        while True:
            vm.alive()
            require_root=events(vm)
            rows,root_done=require_root
            need(rows[:len(seen)]==seen and len(rows)<=len(EVENTS),'event order')
            if len(rows)>len(seen):
                val=rows[len(seen)]
                if val!=step:
                    vm.report['guest_failure']=val if val in ERRORS else 'unknown'
                    save(vm,'guest-failure');return False
                seen.append(val);vm.report['events']=seen[:]
                if step=='session':vm.report['fixture_boot_to_responsive_owner_ms']=round((time.monotonic()-started)*1000)
                if step in ('negative-auth','authorization'):
                    need(len(rows)==len(seen) and step not in vm.report.get('authorized_events',[]) and re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}',secret),'challenge')
                    vm.report.setdefault('authorized_events',[]).append(step)
                    # Host only sends the generated test password after guest PID/
                    # UID/request digest and exact focused agent are proved.
                    for key in [*secret,'ret']:
                        need(events(vm)[0]==seen,'challenge changed')
                        vm.key(key)
                save(vm,step);break
            if time.monotonic()>deadline:
                vm.report['guest_failure']='timeout-'+step
                if step=='session' and not seen:
                    try:
                        frame=owner_probe.frame(vm)
                        if owner_probe.empty_login(frame):vm.report['qa_login_surface']='greeter-empty'
                        elif frame.size==(1280,800) and re.search('我的存储|应用商店',ocr(frame,(0,0,*frame.size),mode=11,scale=1)):
                            vm.report['qa_login_surface']='desktop'
                        else:vm.report['qa_login_surface']='other'
                    except (OSError,RuntimeError,subprocess.SubprocessError):vm.report['qa_login_surface']='unavailable'
                save(vm,'timeout');return False
            time.sleep(.1)
    end=time.monotonic()+12
    while not events(vm)[1] and time.monotonic()<end:time.sleep(.15)
    vm.report['root_done']=events(vm)[1]
    return vm.report['root_done']

def bounded_read(g,path,owner_uid,maxsize):
    s=g.statns(str(path))
    need(g.is_file(str(path)) and g.realpath(str(path))==str(path) and s['st_uid']==owner_uid
         and s['st_nlink']==1 and 0<s['st_size']<=maxsize,'invalid guest evidence')
    return g.read_file(str(path))

def readback(vm,completed):
    with appliance(vm,True) as (g,_):
        need(verify_product(g)==vm.original,'product files changed')
        uid=g.statns(str(HOME))['st_uid']
        # Read back only fixed fixture existence and ownership; not arbitrary
        # system journal contents, device IDs, user files or credentials.
        lab=Path(OUT)
        vm.report['qa_fixture_readback']={
            label:bool(g.is_file(str(path)) and g.statns(str(path))['st_uid']==0)
            for label,path in (('archive',lab/'large.deb'),('ready',lab/'ready.json'),('observer',ROOT_REPORT))}
        if g.is_file(str(CLIENT_DIAG)):
            vm.report['qa_client_diagnostics']=client_diagnostics(bounded_read(g,CLIENT_DIAG,uid,2048))
        else:vm.report['qa_client_diagnostics']=[]
        if g.is_file(str(REPORT_IN)):
            obj=json.loads(bounded_read(g,REPORT_IN,uid,64000))
            need(type(obj) is dict and set(obj)<=set(('events','screenshots','flags','failures','desktop_idle','desktop','files','fat','personal_stage','negative_personal_stage','portable',
                 'store_first_window_ms','store_inventory_ms','idle_before_workload','workload','outcome')),'guest schema')
            need(obj['events']==vm.report['events'] and obj.get('outcome') in ERRORS+('done',),'guest report')
            hashes=obj.get('screenshots',{})
            need(set(hashes)<=set(SHOTS),'screenshots')
            for label,h in hashes.items():
                need(SHA.fullmatch(h),'frame sha')
                raw=bounded_read(g,HOME/'.cache'/('ming-qa-feedback19-'+label+'.png'),uid,8*MIB)
                need(hashlib_sha(raw)==h,'frame changed')
                with Image.open(io.BytesIO(raw)) as im:
                    need(im.format=='PNG' and im.size==(1280,800),'frame size')
                    # Re-encode only synthetic pixel content; no PNG metadata.
                    safe=Image.frombytes('RGB',im.size,im.convert('RGB').tobytes())
                    safe.save(vm.report_path.parent/(label+'.png'))
            vm.report['guest']=obj
        if g.is_file(str(ROOT_REPORT)):
            obj=json.loads(bounded_read(g,ROOT_REPORT,0,4096))
            vm.report['root_observation']=obj
            if completed:bounded_progress(obj)
        if completed:
            j=vm.report['guest'];r=vm.report['root_observation']
            need(j['outcome']=='done' and not j['failures'] and j['events']==list(EVENTS) and set(j['screenshots'])==set(SHOTS)
                 and all(j['flags'].get(name) is True for name in ('office_template_and_duplicate','cancel_no_write','all_system_stage_candidates_refused',
                           'normal_install_and_clean','local_deb_inventory_readonly','portable_management_lifecycle','dual_workload'))
                 and vm.report.get('authorized_events')==['negative-auth','authorization'] and j['personal_stage']['cache'] is True and j['personal_stage']['runtime_free_before']<j['personal_stage']['bytes']+64*MIB
                 and j['personal_stage']['cache_free_before']>=j['personal_stage']['bytes']+64*MIB
                 and ARCHIVE<=j['personal_stage']['bytes']<=ARCHIVE+2*MIB and j['personal_stage']['device']!=r['device'],'composite gate')
            for group in ('desktop','files','fat'):
                need(set(j[group])==set(MAIN) and all(SHA.fullmatch(x['sha256']) for x in j[group].values()),'office gate')
            need(j['fat']['docx']['device']!=j['desktop']['docx']['device'] and
                 all(len({j[group][kind]['sha256'] for group in ('desktop','files','fat')})==1 for kind in MAIN),'office identity')
            need(j['portable']['source_sha256']==vm.report['synthetic_appimage_sha256']
                 and j['portable']['cancel_preserved'] and j['portable']['removed'] and j['portable']['user_config_preserved'],
                 'portable lifecycle gate')
            w=j['workload']
            need(w['duration_s']==60 and w['offline'] and w['original_docx_unchanged'] and len(w['ram'])>=8
                 and w['document_content_observed'] and len(w['window_activation_ms'])==2*len(w['ram']),'workload gate')
            status=g.read_file('/var/lib/dpkg/status')
            need(re.search(rb'(?m)^Package: '+APP.encode()+rb'\n(?:(?!\n\n).)*?^Status: install ok installed$',status,re.S|re.M)
                 and g.is_file(PROGRAM) and g.is_file(DESKTOP) and g.is_file(PAYLOAD) and g.filesize(PAYLOAD)==ARCHIVE,'disk readback')
            fixture=json.loads(bounded_read(g,Path(OUT)/'ready.json',0,4096))
            need(g.checksum('sha256',PAYLOAD)==fixture['payload_sha256'] and r['fixture_sha256']==fixture['archive_sha256']
                 and r['max_bytes']==fixture['archive_bytes'] and r['device']==fixture['data_dev'],'root stage evidence')
            # Host-side exact local source retained and same disk status/digest.
            need(g.checksum('sha256',str(HOME/'Downloads/QA19 大安装包.deb'))==fixture['archive_sha256'],'source changed')
            vm.report['passed']=True

def hashlib_sha(raw):
    import hashlib
    return hashlib.sha256(raw).hexdigest()

def exercise(vm,secret):
    vm.report['first_boot_including_oobe_ms']=round((time.monotonic()-vm.pristine_boot_started)*1000)
    verify_running(vm,'installed')
    run.normal_power(vm,'shutdown');save(vm,'prepare')
    prepare(vm)
    save(vm,'fixtures-prepared')
    vm.raw_data=raw(vm,'data',1024*MIB,['mkfs.ext4','-F','-U',DATA_UUID])
    vm.raw_fat=raw(vm,'fat',64*MIB,['mkfs.vfat','-i',FAT_UUID.replace('-','')])
    vm.flags=['-smbios',DMI_FLAG,*port_args()]
    save(vm,'feedback-boot')
    start=time.monotonic()
    vm.boot('feedback')
    save(vm,'hotplug-data')
    block(vm,vm.raw_data,'qa-data','MingQAData19')
    save(vm,'hotplug-fat')
    block(vm,vm.raw_fat,'qa-fat','MingQAFat19')
    save(vm,'verify-private-media')
    verify_running(vm,'feedback')
    save(vm,'feedback-login')
    owner_probe.login(vm,secret)
    completed=observe(vm,secret,start)
    vm.call('system_powerdown')
    need(vm.proc.wait(timeout=145)==0,'shutdown')
    vm.stream.close();vm.sock.close()
    readback(vm,completed)
    if not completed:vm.report.setdefault('last_stage_before_failure',vm.report['stage'])
    save(vm,'verified' if completed else 'incomplete')
    need(vm.report['passed'],'incomplete acceptance')

class PrivateVM(run.VM):
    def boot(self,name,iso=None):
        if name=='installed':self.pristine_boot_started=time.monotonic()
        return super().boot(name,iso)
    def wait(self,name,pattern,timeout=100,interval=3):
        if name not in ('greeter','welcome'):return super().wait(name,pattern,timeout,interval)
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            time.sleep(.9);im=owner_probe.frame(self)
            if name=='greeter' and owner_probe.empty_login(im):return 'mingtester'
            if name=='welcome' and re.search(pattern,ocr(im,(0,0,*im.size),mode=11,scale=1)):return 'welcome'
        raise TimeoutError()

def main(folder):
    need(__debug__ and sys.platform=='linux' and os.geteuid()==0 and os.environ.get('CI')==os.environ.get('GITHUB_ACTIONS')=='true'
         and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os' and os.environ.get('GITHUB_REF')=='refs/heads/dot/qa21-feedback-diagnostics'
         and Path('/dev/kvm').is_char_device() and owner_probe.private_network() and
         os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and folder==Path('/home/runner/work/_temp'),'hosted isolated CI only')
    number,sha,dig,size=pin((HERE/'request').read_text())
    build=json.loads((folder/'media/build.json').read_bytes())
    need(build['iso_size']==int(size) and build['source_commit']==sha==os.environ['CANDIDATE_SHA'] and build['iso_sha256']==dig,'identity')
    iso=run.verified_iso(folder/'media')
    out=folder/'feedback19';need(out.is_dir() and not out.is_symlink(),'fixture')
    report=owner_probe.candidate(' '.join((number,sha,dig)),build,sha)
    report.update(memory_mib=2048,passed=False,real_accounts=False,online_install_tested=False,events=[],
                  firmware='bios',runtime_limit_mib=128,system_stage_cap_mib=96,
                  QA_fixture=True,network='none',product_replaced=False,physical_hardware=False)
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        work=Path(tmp);private=work/'private';private.mkdir(mode=0o700)
        shutil.copyfile(folder/'media/build.json',private/'build.json')
        vm=PrivateVM(work,private,'bios',2048)
        vm.owner_check=True;vm.interaction_check=vm.metrics=vm.extended=vm.observe_display=False
        vm.report=report;vm.report_path=out/REPORT_NAME
        try:
            save(vm,'clean-install')
            with patch.object(owner_probe,'exercise_owner',exercise):run.exercise(vm,iso,1)
            need(vm.report['passed'],'actual gate')
        except Exception as exc:
            vm.report['host_failure']=type(exc).__name__
            vm.report.setdefault('last_stage_before_failure',vm.report['stage'])
            if str(exc) in ('composite gate','office gate','portable lifecycle gate','office identity','workload gate','disk readback','root stage evidence','source changed'):vm.report['failed_gate']=str(exc)
            save(vm,'incomplete')
            raise
        finally:
            vm.stop();save(vm,vm.report['stage'])

if __name__=='__main__':
    try:main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print('Ming 21 composite stopped:',type(exc).__name__,flush=True)
        raise SystemExit(1) from None
