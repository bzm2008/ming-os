"""Hosted-only one exact ISO, a new disk, one disposable FAT blob."""
import io,json,os,re,runpy,shutil,stat,subprocess,sys,tempfile,time
from pathlib import Path
from unittest.mock import patch
from PIL import Image

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[2]
VM=REPO/'tools/vm27'
sys.path[:0]=[str(HERE),str(VM)]
from case import *
import ui_evidence as visual
import owner_probe,run
from update_fixture import appliance,identity
from update_gui import ocr

REPORT_NAME='report.json'
DMI_FLAG='type=1,manufacturer=QEMU,product='+DMI
ROOT_PATH=Path(ROOT)
HOME=Path('/home/mingtester')
REPORT_IN=HOME/'.cache/ming-qa-feedback19.json'
CLIENT_DIAG=HOME/'.cache/ming-qa-feedback19-client-phase'
PARTIAL=HOME/'.cache'/CHECKPOINT
SETUP='ming-qa-feedback19-setup.service'
RELAY='ming-qa-feedback19-relay.service'
ENTRY='/etc/xdg/autostart/ming-qa-feedback19.desktop'
SERVICE='/etc/systemd/system'
TEMPLATE_ROOT='/usr/share/ming-os/office-templates'
TEMPLATE_OWNER=0
PAYLOADS={
 'assets/ming-store.py':'/usr/local/bin/ming-store',
 'assets/ming-store-core.py':'/usr/local/lib/ming-os/ming-store-core.py',
 'assets/ming_market27.py':'/usr/local/lib/ming-os/ming_market27.py',
 'assets/ming-files-model.py':'/usr/local/lib/ming-os/ming-files-model.py',
 'assets/ming-storage27.py':'/usr/local/lib/ming-os/ming-storage27.py',
 'assets/ming_apt_plan.py':'/usr/local/lib/ming-os/ming_apt_plan.py',
 'assets/ming-files.py':'/usr/local/bin/ming-files',
 'assets/ming_install_review.py':'/usr/local/lib/ming-os/ming_install_review.py',
 'assets/ming-office-templates.py':'/usr/local/lib/ming-os/ming-office-templates.py',
 'assets/ming-package-installer.py':'/usr/local/sbin/ming-package-installer',
 'assets/ming-appimage-installer.py':'/usr/local/bin/ming-appimage-installer',
 'assets/ming_appimage_storage.py':'/usr/local/lib/ming-os/ming_appimage_storage.py',
 'desktop/shell/ming_shell/desktop_grid_gtk.py':'/usr/lib/ming-os/ming_shell/desktop_grid_gtk.py',
 'apps/ming-compat/center.py':'/usr/local/lib/ming-os/ming-compat/center.py',
 'apps/papyrus/papyrus-workbench.desktop':'/usr/share/applications/papyrus-workbench.desktop',
 'apps/papyrus/workbench/__main__.py':'/usr/share/ming-papyrus/workbench/__main__.py',
 'apps/papyrus/workbench/core.py':'/usr/share/ming-papyrus/workbench/core.py',
 'apps/papyrus/workbench/ui.py':'/usr/share/ming-papyrus/workbench/ui.py',
 'apps/papyrus/workbench/documents_ui.py':'/usr/share/ming-papyrus/workbench/documents_ui.py',
 'apps/papyrus/workbench/documents.py':'/usr/share/ming-papyrus/workbench/documents.py'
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
        pinned=REPO/'pinned-core-source'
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
    with appliance(vm,False) as (g,build):
        vm.original=verify_product(g)
        vm.report['product_sha256']=vm.original
        need(not g.exists(str(ROOT_PATH)) and not g.exists(str(REPORT_IN))
             and not g.exists(PAYLOAD) and not g.exists(PROGRAM) and not g.exists(DESKTOP)
             and g.realpath('/usr/local/lib')=='/usr/local/lib','fixture')
        vm.before_status=g.checksum('sha256','/var/lib/dpkg/status')
        g.mkdir_mode(ROOT,0o755)
        scripts=[HERE/'case.py',HERE/'setup.py',HERE/'guest.py',HERE/'ui_evidence.py',VM/'owner_guest.py',VM/'domestic_guest.py',VM/'vendor_guest.py',
                 HERE.parent/'vendor27/check_session.py']
        for src in scripts:
            put(g,ROOT+'/'+src.name,src.read_bytes())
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
RuntimeMaxSec=1050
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
    need(path.parent==vm.work and name=='qa-fat','fixture')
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
        vm.report['private_single_disk_observation']={'expected_media_count':len(expect),'actual_media_count':len(media),'exact_private_media':media==expect,'fat_repeated':False}
        need(media==expect,'isolated private disk')
    need(vm.memory==2048 and vm.firmware=='bios' and args.count('-drive')==1
         and args.count('-nic')==1 and args[args.index('-nic')+1]=='none'
         and not any(t in args for t in ('-netdev','-cdrom','-virtfs','-fsdev'))
         and vm.call('query-kvm')['enabled'] is True and media==expect,'isolation')

def events(vm):
    path=vm.work/'feedback.serial'
    need(path.is_file() and path.stat().st_size<2*MIB,'serial limit')
    raw=path.read_bytes()
    vm.report['qa_diagnostic_serial']=serial_diagnostics(raw)
    return [s.decode('ascii') for s in re.findall(rb'MING_FEEDBACK19:([a-z-]{1,40});',raw)]

def observe(vm,secret,started):
    seen=[]
    for step in EVENTS:
        deadline=time.monotonic()+BUDGETS[step]
        while True:
            vm.alive();rows=events(vm)
            need(rows[:len(seen)]==seen and len(rows)<=len(EVENTS),'event order')
            if len(rows)>len(seen):
                value=rows[len(seen)]
                if value!=step:
                    vm.report['guest_failure']=value if value in ERRORS else 'unknown';save(vm,'guest-failure');return False
                seen.append(value);vm.report['events']=seen[:]
                if step=='session':vm.report['fixture_boot_to_responsive_owner_ms']=round((time.monotonic()-started)*1000)
                save(vm,step);break
            if time.monotonic()>deadline:
                vm.report['guest_failure']='timeout-'+step;save(vm,'timeout');return False
            time.sleep(.1)
    return True

def bounded_read(g,path,owner_uid,maxsize):
    s=g.statns(str(path))
    need(g.is_file(str(path)) and g.realpath(str(path))==str(path) and s['st_uid']==owner_uid
         and s['st_nlink']==1 and 0<s['st_size']<=maxsize,'invalid guest evidence')
    return g.read_file(str(path))

def verify_office(g,base,rows):
    need(set(rows)==set(MAIN),'office gate')
    for kind,item in rows.items():
        p=str(Path(base)/(STEMS[kind]+'.'+kind))
        need(g.is_file(p) and SHA.fullmatch(item['sha256']) and g.checksum('sha256',p)==item['sha256'],'office gate')
    dup=str(Path(base)/(STEMS['docx']+' (2).docx'))
    need(g.is_file(dup) and g.checksum('sha256',dup)==rows['docx']['sha256'],'office gate')

def read_office_inventory(g,base):
    # Fresh synthetic paths only and finite filenames; inspect even after
    # the guest failed instead of erasing any actual partial file creation.
    rows={}
    if not g.is_dir(str(base)):return {'directory_present':False,'files':rows}
    for kind in MAIN:
        for suffix in ('',' (2)'):
            name=STEMS[kind]+suffix+'.'+kind;p=str(Path(base)/name)
            if not g.exists(p) and not g.is_symlink(p):continue
            st=g.statns(p);safe=g.is_file(p) and not g.is_symlink(p) and g.realpath(p)==p and st['st_nlink']==1 and 0<st['st_size']<=128*1024
            row={'safe':bool(safe),'bytes':st['st_size'],'uid':st['st_uid'],'mode':stat.S_IMODE(st['st_mode'])}
            if safe:
                row['sha256']=g.checksum('sha256',p)
                try:row['format_ok']=office(g.read_file(p),kind)==row['sha256']
                except (ValueError,RuntimeError,OSError,BadZipFile):row['format_ok']=False
            rows[name]=row
    return {'directory_present':True,'files':rows}


def raw_fat_inventory(vm,rows=None):
    import guestfs
    g=guestfs.GuestFS(python_return_dict=True);g.set_backend('direct');g.set_network(False);g.add_drive_opts(str(vm.raw_fat),format='raw',readonly=True);g.launch()
    try:
        disk,=g.list_devices();need(g.blockdev_getsize64(disk)==64*MIB and g.vfs_type(disk)=='vfat' and g.vfs_uuid(disk).upper()==FAT_UUID,'fixture')
        g.mount_ro(disk,'/')
        if rows is not None:verify_office(g,'/qa-office',rows)
        return read_office_inventory(g,'/qa-office')
    finally:g.umount_all();g.shutdown();g.close()


def diagnostic_fat_names(g):
    # This is a fresh synthetic volume, not a user disk. Record actual names
    # (including '?' or escaped LFNs) and their hashes, not only expected-name exists.
    rows={};names=g.ls('/qa-office');need(len(names)<=12,'FAT directory scope')
    for name in names:
        need(type(name) is str and 0<len(name)<=255 and Path(name).name==name and name not in ('.','..') and not any(ord(c)<32 for c in name),'FAT directory name')
        path='/qa-office/'+name
        if not g.is_file(path) or g.is_symlink(path):rows[name]={'regular':False};continue
        st=g.statns(path);need(0<st['st_size']<=128*1024,'FAT entry size')
        rows[name]={'regular':True,'bytes':st['st_size'],'sha256':g.checksum('sha256',path)}
    return rows


def mtools_names(raw):
    lines=raw.splitlines();need(len(lines)<=12,'FAT mtools scope');names=[]
    for line in lines:
        need(line.startswith('::/qa-office/'),'FAT mtools path');name=line[len('::/qa-office/'):]
        need(0<len(name)<=255 and Path(name).name==name and name not in ('.','..') and not any(ord(c)<32 for c in name),'FAT mtools name');names.append(name)
    need(len(set(names))==len(names),'FAT mtools duplicate');return names


def diagnostic_mtools(vm,raw):
    """Independent user-space LFN read from the exact retained synthetic raw.

    The old host gate is deliberately unchanged; diagnose before interpreting
    an apparently empty default guestfs-mounted path. No media writes.
    """
    if not shutil.which('mdir') or not shutil.which('mcopy'):return {'status':'NOT_RUN-tools-unavailable'}
    env=dict(os.environ,LC_ALL='C.UTF-8');result={'status':'started','entries':{}}
    try:
        cp=subprocess.run(['mdir','-b','-i',str(raw),'::/qa-office/*'],env=env,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=18)
        need(cp.returncode==0 and len(cp.stdout)<=8192,'FAT mtools listing');names=mtools_names(cp.stdout.decode('utf-8'));result['actual_names']=names
        expected={STEMS[k]+'.'+k for k in MAIN}|{STEMS['docx']+' (2).docx'}
        with tempfile.TemporaryDirectory(prefix='fat-mtools-readonly-',dir=vm.work) as tmp:
            for name in expected:
                if name not in names:continue
                dest=Path(tmp)/name
                res=subprocess.run(['mcopy','-i',str(raw),'::/qa-office/'+name,str(dest)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
                need(res.returncode==0 and dest.is_file() and dest.resolve()==dest and 0<dest.stat().st_size<=128*1024,'FAT mtools readback')
                result['entries'][name]={'bytes':dest.stat().st_size,'sha256':digest(dest)}
        result['status']='read-only';return result
    except Exception as exc:result['status']='failed';result['error_class']=diagnostic_result(exc);return result


def diagnostic_fat_readback(vm):
    import guestfs
    raw_path=vm.raw_fat;need(raw_path==vm.work/'fat.raw' and raw_path.resolve()==raw_path and raw_path.stat().st_uid==os.geteuid() and raw_path.stat().st_nlink==1
                             and stat.S_ISREG(raw_path.stat().st_mode) and raw_path.stat().st_size==64*MIB,'private FAT media')
    before=digest(raw_path);dest=vm.report_path.parent/'fat-disposable.raw'
    # Preserve exactly the synthetic post-shutdown medium (64MiB; zero-filled
    # content compresses well). Do not attach or copy the user's actual disk.
    fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
    with os.fdopen(fd,'wb') as out,raw_path.open('rb') as src:
        shutil.copyfileobj(src,out,1024*1024);out.flush();os.fsync(out.fileno())
    need(dest.stat().st_size==64*MIB and digest(dest)==before,'FAT retained media')
    report={'raw_sha256':before,'raw_bytes':64*MIB,'retained':'fat-disposable.raw','default':None,'utf8':None}
    vm.report['fat_raw_diagnostics']=report;save(vm,'readback-private-fat-retained')
    g=guestfs.GuestFS(python_return_dict=True);g.set_backend('direct');g.set_network(False);g.add_drive_opts(str(dest),format='raw',readonly=True);g.launch()
    try:
        disk,=g.list_devices();need(g.blockdev_getsize64(disk)==64*MIB and g.vfs_type(disk)=='vfat' and g.vfs_uuid(disk).upper()==FAT_UUID,'fixture')
        for label in ('default','utf8'):
            try:
                if label=='default':g.mount_ro(disk,'/')
                else:g.mount_options('ro,utf8=1',disk,'/')
                report[label]={'directory_present':g.is_dir('/qa-office'),'entries':diagnostic_fat_names(g) if g.is_dir('/qa-office') else {}}
            except Exception as exc:report[label]={'error_class':diagnostic_result(exc)}
            finally:g.umount_all();save(vm,'readback-private-fat-'+label)
    finally:g.shutdown();g.close()
    report['mtools']=diagnostic_mtools(vm,dest)
    report['immutable_after']=digest(dest)==before and digest(raw_path)==before;need(report['immutable_after'],'FAT evidence changed')
    save(vm,'readback-private-fat-diagnostic')


def strict_fat_dual_readback(report,guest):
    """Actual data gate: exact four LFNs + bytes + hashes from two decoders
    on immutable retained post-shutdown media. Default mount discrepancies
    are recorded separately, not used to pretend lost or present files.
    """
    report['fat_two_decoder_verified']=False
    need(set(guest)==set(MAIN),'FAT guest formats')
    expect={STEMS[k]+'.'+k:guest[k]['sha256'] for k in MAIN};expect[STEMS['docx']+' (2).docx']=guest['docx']['sha256']
    devices={guest[k]['device'] for k in MAIN};need(len(devices)==1 and all(SHA.fullmatch(x) for x in expect.values()),'FAT guest identity')
    teardown=report.get('fat_teardown',{});d=report.get('fat_raw_diagnostics',{})
    need(teardown.get('uuid')==FAT_UUID and teardown.get('serial')=='MingQAFat19' and teardown.get('bytes')==64*MIB and teardown.get('synced') is True and teardown.get('unmounted') is True
         and teardown.get('device_number') in devices and teardown.get('stage')=='complete','FAT sync unmount')
    need(d.get('raw_bytes')==64*MIB and d.get('retained')=='fat-disposable.raw' and SHA.fullmatch(d.get('raw_sha256','')) and d.get('immutable_after') is True,'FAT preserved raw')
    utf8=d.get('utf8') or {};mtools=d.get('mtools') or {};guest_files=teardown.get('files',{});u=utf8.get('entries',{});m=mtools.get('entries',{})
    need(utf8.get('directory_present') is True and mtools.get('status')=='read-only' and set(mtools.get('actual_names',[]))==set(expect)
         and set(guest_files)==set(u)==set(m)==set(expect),'FAT exact Unicode entries')
    for name,sha in expect.items():
        g,a,b=guest_files[name],u[name],m[name]
        need(g['device'] in devices and a.get('regular') is True and g['sha256']==a['sha256']==b['sha256']==sha and 0<g['bytes']==a['bytes']==b['bytes']<=128*1024,'FAT payload identity')
    report['fat_default_translation_differed']=set((d.get('default') or {}).get('entries',{}))!=set(expect)
    report['fat_two_decoder_verified']=True


def installed_office_templates(g):
    p=TEMPLATE_ROOT;info=g.statns(p)
    result={'root_mode':stat.S_IMODE(info['st_mode']),'root_uid':info['st_uid'],
            'root_safe':g.is_dir(p) and g.realpath(p)==p and info['st_uid']==TEMPLATE_OWNER and not info['st_mode']&0o022,'templates':{}}
    for kind in MAIN:
        path=str(Path(p)/('blank.'+kind))
        if not g.is_file(path):
            result['templates'][kind]={'safe':False,'missing':True};continue
        info=g.statns(path)
        row={'uid':info['st_uid'],'mode':stat.S_IMODE(info['st_mode']),'bytes':info['st_size']}
        row['safe']=g.realpath(path)==path and not g.is_symlink(path) and info['st_uid']==TEMPLATE_OWNER and not info['st_mode']&0o022 and info['st_nlink']==1 and 0<info['st_size']<=128*1024
        if row['safe']:
            try:row['sha256']=office(g.read_file(path),kind)
            except (ValueError,RuntimeError,OSError,BadZipFile):row['safe']=False
        result['templates'][kind]=row
    return result


def readback(vm,completed):
    with appliance(vm,True) as (g,_):
        need(verify_product(g)==vm.original,'product files changed')
        uid=g.statns(str(HOME))['st_uid']
        if g.is_file(str(CLIENT_DIAG)):vm.report['qa_client_diagnostics']=client_diagnostics(bounded_read(g,CLIENT_DIAG,uid,2048))
        key=REPORT_IN if g.is_file(str(REPORT_IN)) else PARTIAL
        if not g.is_file(str(key)):return
        obj=json.loads(bounded_read(g,key,uid,131072))
        allowed=('events','screenshots','flags','failures','stages','desktop_idle','desktop','desktop_folder','files','fat','portable','store_first_window_ms','store_inventory_ms','idle_before_workload','workload','workload_progress','workload_partial','manager_stage','manager_error_class','outcome','office_progress','office_templates','portable_progress','workload_steps','diagnostic_errors','office_clicks','manager_diagnostics','workload_copy')
        need(type(obj) is dict and set(obj)<=set(allowed),'guest schema')
        need(type(obj['stages']) is dict and type(obj['events']) is list and type(obj['failures']) is dict and type(obj['flags']) is dict
             and set(obj['stages'])<=set(REMAIN_STAGES) and set(obj['stages'].values())<=set(STAGE_STATES)
             and obj['events']==list(EVENTS[:len(obj['events'])]) and obj['events'][:len(vm.report['events'])]==vm.report['events']
             and set(obj['failures'])<={k for k,v in obj['stages'].items() if v=='failed'}
             and all(v in DIAGNOSTIC_RESULTS and v!='ok' for v in obj['failures'].values()),'guest report')
        vm.report['guest']=obj;readback={};vm.report['readback']=readback
        hashes=obj.get('screenshots',{});need(type(hashes) is dict and set(hashes)<=set(SHOTS),'screenshots')
        vm.report['readback_errors']={};valid_shots=set()
        for label,sha in hashes.items():
            try:
                need(type(sha) is str and SHA.fullmatch(sha),'frame sha')
                raw=bounded_read(g,HOME/'.cache'/('ming-qa-feedback19-'+label+'.png'),uid,8*MIB)
                need(hashlib_sha(raw)==sha,'frame changed')
                with Image.open(io.BytesIO(raw)) as im:
                    need(im.format=='PNG' and im.size==(1280,800),'frame size')
                    Image.frombytes('RGB',im.size,im.convert('RGB').tobytes()).save(vm.report_path.parent/(label+'.png'))
                valid_shots.add(label)
            except Exception as exc:
                vm.report['readback_errors']['screenshot-'+label]=diagnostic_result(exc)
            save(vm,'readback-screenshot-'+label)
        required_shots={loc:tuple([loc+'-office']+[f'{loc}-{action}-{phase}' for action in OFFICE_ACTIONS for phase in ('before','menu','confirm','result')]) for loc in OFFICE_LOCATIONS}
        required_shots.update(manager=('portable-store-row','portable-manager-open','portable-manager','portable-cancel','portable-cancel-return','portable-confirm','portable-removed')+tuple(k+'-recheck' for k in CONTROL_SHOTS),
                              workload=('workload-browser','workload','workload-doc-preflight','workload-doc-preflight-recheck','workload-doc-preflight-final','workload-browser-preflight','workload-papyrus-desk','workload-papyrus-main'))
        def checked(stage,fn):
            try:
                fn();readback[stage]=True
            except Exception as exc:
                readback[stage]=False
                vm.report['readback_errors'][stage]=diagnostic_result(exc)
            save(vm,'readback-'+stage)
        def screenshots(stage):
            need(set(required_shots.get(stage,()))<=valid_shots,'stage screenshot')
        def workload_setup():
            ready=Path(OUT)/'ready.json'
            need(remaining_manifest(json.loads(bounded_read(g,ready,0,4096)))=={'workload_fixture':True,'source_commit':SOURCE},'workload fixture')
            need(g.checksum('sha256','/var/lib/dpkg/status')==vm.before_status and not g.exists(PAYLOAD)
                 and not g.exists(PROGRAM) and not g.exists(DESKTOP),'no package changes')
        checked('workload_setup',workload_setup)
        def template_check():
            actual=installed_office_templates(g);vm.report['installed_office_templates']=actual
            guest=obj.get('office_templates')
            need(actual['root_safe'] and all(v.get('safe') for v in actual['templates'].values()),'office templates')
            if guest:
                need(guest['root_safe'] and all(guest['templates'][k].get('sha256')==actual['templates'][k].get('sha256') for k in MAIN),'office templates')
        checked('office_templates',template_check)
        # If the workload stopped before sample-60s, still independently
        # verify the actual original local doc/page files when they exist.
        ws=obj.get('workload_steps',{})
        if all(SHA.fullmatch(ws.get(k,'')) for k in ('docx_sha256','page_sha256')):
            vm.report['workload_originals_partial']={
                name:bool(g.is_file(str(path)) and g.checksum('sha256',str(path))==ws[key])
                for name,path,key in (
                  ('docx',HOME/'QA19-本地办公/合成中文工作稿.docx','docx_sha256'),
                  ('page',HOME/'QA19-本地办公/合成网页.html','page_sha256'))}
            save(vm,'readback-workload-originals')
        # Independently retain exact private synthetic copy components even
        # when the guest's compound copy verification or writer wait failed.
        if isinstance(ws.get('documents_relative'),str):
            rel=Path(ws['documents_relative']);root=HOME/rel
            if not rel.is_absolute() and '..' not in rel.parts and rel.name=='documents' and rel.parent.name=='ming-papyrus':
                out={'root_relative':str(rel),'directory_present':g.is_dir(str(root)),'folders':[]};vm.report['workload_copy_partial']=out
                try:
                    if out['directory_present']:
                        need(g.realpath(str(root))==str(root),'private copy root')
                        st=g.statns(str(root));out['root']={k:st[k] for k in ('st_uid','st_mode','st_dev','st_ino')}
                        names=g.ls(str(root));need(len(names)<=12,'private copy folder count')
                        for name in names:
                            if not re.fullmatch('[0-9a-f]{32}',name):continue
                            folder=root/name;need(g.is_dir(str(folder)) and g.realpath(str(folder))==str(folder),'private copy folder')
                            st=g.statns(str(folder));item={'name':name,'uid':st['st_uid'],'mode':stat.S_IMODE(st['st_mode']),'device':st['st_dev']};out['folders'].append(item)
                            for key,filename in (('backup','original.docx'),('working','合成中文工作稿 · 副本.docx'),('record','record.json')):
                                path=folder/filename
                                if not g.is_file(str(path)):item[key]={'present':False};continue
                                i=g.statns(str(path));safe=g.realpath(str(path))==str(path) and not g.is_symlink(str(path)) and i['st_uid']==uid and i['st_nlink']==1 and 0<i['st_size']<=4*MIB
                                item[key]={'present':True,'safe':safe,'uid':i['st_uid'],'mode':stat.S_IMODE(i['st_mode']),'bytes':i['st_size'],'device':i['st_dev'],'inode':i['st_ino'],'sha256':g.checksum('sha256',str(path)) if safe else None}
                            if item['record'].get('safe') and item['record']['bytes']<=2048:
                                try:
                                    v=json.loads(bounded_read(g,folder/'record.json',uid,2048));item['record_name_matches']=isinstance(v,list) and len(v)==2 and v[0]=='合成中文工作稿 · 副本.docx';item['record_digest_matches']=isinstance(v,list) and len(v)==2 and v[1]==ws.get('docx_sha256')
                                except (ValueError,UnicodeError):item['record_parse_error']=True
                except Exception as exc:out['error_class']=diagnostic_result(exc)
                save(vm,'readback-workload-copy-components')
        pp=obj.get('portable_progress',{})
        if SHA.fullmatch(pp.get('source_sha256','')) and pp.get('download_relative'):
            source=checked_relative(pp['download_relative'],HOME)
            vm.report['portable_source_partial']=bool(g.is_file(str(source)) and g.checksum('sha256',str(source))==pp['source_sha256']==vm.report['synthetic_appimage_sha256'])
            save(vm,'readback-portable-source')

        def verify_office_clicks(loc):
            receipts=obj['office_clicks'][loc];need(set(receipts)==set(OFFICE_ACTIONS),'office visual')
            def independent_ocr(png,psm):
                cp=subprocess.run(['tesseract','stdin','stdout','-l','chi_sim+eng','--psm',str(psm),'-c','tessedit_create_tsv=1'],input=png,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=18)
                need(cp.returncode==0,'office visual');return cp.stdout.decode('utf-8')
            for action,q in receipts.items():
                kind='docx' if action=='docx-repeat' else action;prefix=loc+'-'+action
                before,shown,confirm=[vm.report_path.parent/(prefix+'-'+phase+'.png') for phase in ('before','menu','confirm')]
                need(all(q[key+'_sha']==hashes[prefix+'-'+key] for key in ('before','menu','confirm')),'office visual')
                frame=visual.menu_frame(before,shown)
                need(frame and list(frame)==q['frame'] and q['stable'] is True and visual.stable_menu(before,shown,confirm,frame),'office visual')
                primary,second=visual.menu_ocr(shown,frame,independent_ocr)
                selected=visual.dual_menu_target(kind,frame,primary,second,[{'name':q['semantic_name'],'point':q['semantic_point']}])
                need(selected and max(abs(a-b) for a,b in zip(selected['point'],q['point']))<=4,'office visual')
        def verify_desktop():
            screenshots('desktop');verify_office_clicks('desktop')
            need(obj.get('desktop_folder') in ('Desktop','桌面'),'office gate')
            verify_office(g,HOME/obj['desktop_folder'],obj['desktop'])
        def verify_files():
            screenshots('files');verify_office_clicks('files');verify_office(g,HOME/'QA19-办公文件',obj['files'])
        def verify_fat():
            screenshots('fat');verify_office_clicks('fat')
            strict_fat_dual_readback(vm.report,obj['fat'])
        def verify_portable():
            q=obj['portable'];p=obj['portable_progress'];need(q['source_sha256']==vm.report['synthetic_appimage_sha256'] and q.get('setup_only') is True and q.get('launch_repeated') is False
                and p.get('inspect_ok') is True and p.get('install_ok') is True and p['phase']=='ready-for-management','management fixture gate')
            source=checked_relative(q['download_relative'],HOME)
            need(g.checksum('sha256',str(source))==q['source_sha256'],'management source disk')
        def verify_manager():
            screenshots('manager');q=obj['portable']
            need(obj['flags'].get('portable_management_lifecycle') is True and q.get('cancel_preserved') is True and q.get('cancel_exact_bytes_preserved') is True and q.get('removed') is True and q.get('user_config_preserved') is True,'manager gate')
            for name in ('installed_relative','desktop_relative'):
                rel=Path(q[name]);need(not rel.is_absolute() and '..' not in rel.parts and bool(rel.parts) and rel.parts[0] in ('.local','.config','Applications'),'manager path');need(not g.exists(str(HOME/rel)) and not g.is_symlink(str(HOME/rel)),'manager path')
            need(bounded_read(g,HOME/'.config/QA19Portable/user.txt',uid,4096)==CONTENT and SHA.fullmatch(q.get('installed_sha256','')) and SHA.fullmatch(q.get('desktop_sha256','')),'manager data')
            diag=obj['manager_diagnostics'];row=diag['store_row'];need(row.get('visible') is True and row.get('selected_name')=='QA19 Portable' and 0<=row['row'][1]<row['row'][1]+row['row'][3]<=row['page'] and row['row'][1]<=row['button'][1]<row['button'][1]+row['button'][3]<=row['row'][1]+row['row'][3],'visible portable row');need(diag.get('completed') is True and SHA.fullmatch(diag.get('owned_window_identity','')) and all(diag.get(k)=='owner-atspi-full-layout+two-screen-pixel-frames' for k in ('open_method','cancel_method','reopen_method','confirm_method')) and all(diag.get(k) in ('owner-atspi','owner-ocr') for k in ('manager_context','cancel_context','cancel_return_context','confirm_context')),'manager identity')
            controls=diag.get('controls',{});need(set(controls)==set(CONTROL_SHOTS),'management control proofs')
            for shot,label in zip(CONTROL_SHOTS,('卸载…','取消','卸载…','移除应用')):
                q=controls[shot];a_path=vm.report_path.parent/(shot+'.png');b_path=vm.report_path.parent/(shot+'-recheck.png')
                need(q.get('before_sha')==hashes[shot] and q.get('after_sha')==hashes[shot+'-recheck'] and q.get('stable') is True
                     and q.get('owner')==diag['owned_window_identity'] and q.get('label')==label,'management proof identity')
                a=visual.manager_button_target(a_path,q['frame'],label,q['owner'],q['semantic']);b=visual.manager_button_target(b_path,q['frame'],label,q['owner'],q['semantic'])
                base={k:v for k,v in q.items() if k not in ('before_sha','after_sha','stable')}
                need(a==base and b==base and visual.stable_manager_button(a_path,b_path,a,b),'management pixel replay')
        def verify_workload():
            screenshots('workload');w=obj['workload']
            need(obj['workload_steps'].get('manager_residual_window') is False and w['duration_s']==60 and w['elapsed_ms']>=60000 and w['offline'] is True and w['original_docx_unchanged'] is True and len(w['ram'])>=8 and w['document_content_observed'] is True and w['browser_content_observed'] is True and SHA.fullmatch(w['browser_identity']) and SHA.fullmatch(w['papyrus_identity']) and w['browser_identity']!=w['papyrus_identity'] and len(w['window_activation_ms'])==2*len(w['ram']) and w['both_windows_closed'] is True,'workload gate')
            ids=[w.get(k) for k in ('browser_identity','editor_identity','papyrus_main_identity','papyrus_desk_identity')]
            need(all(isinstance(i,str) and SHA.fullmatch(i) for i in ids) and len(set(ids))==4 and w['papyrus_identity']==w['editor_identity'] and w['editor']=='LibreOffice Writer'
                 and w['filedesk_copy_observed'] is True and w['papyrus_windows_closed'] is True and w['working_copy_sha256']==w['docx_sha256'],'native editor identity')
            # Independently replay the exact original two raw-screen crops;
            # fixed body paragraphs, not fuzzy OCR or a visible title alone.
            proof=obj['workload_steps'].get('writer_visual_proof',{})
            a_path=vm.report_path.parent/'workload-doc-preflight.png';b_path=vm.report_path.parent/'workload-doc-preflight-recheck.png';c_path=vm.report_path.parent/'workload-doc-preflight-final.png'
            need(proof.get('owner')==w['editor_identity'] and proof.get('working_sha256')==w['docx_sha256']
                 and proof.get('before_sha')==hashes['workload-doc-preflight'] and proof.get('after_sha')==hashes['workload-doc-preflight-recheck']
                 and proof.get('final_sha')==hashes['workload-doc-preflight-final']
                 and proof.get('stable') is True and type(proof.get('wait_elapsed_ms')) is int and 0<=proof['wait_elapsed_ms']<=15000
                 and obj['workload_steps'].get('document_content')=='owned-writer-warning-body-dual-exact','writer proof identity')
            def writer_ocr(png,language,psm):
                need((language,psm) in (('chi_sim+eng',6),('chi_sim',7)),'writer proof')
                cp=subprocess.run(['tesseract','stdin','stdout','-l',language,'--psm',str(psm)],input=png,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=20)
                need(cp.returncode==0,'writer proof');return cp.stdout.decode('utf-8')
            actual_a=visual.writer_warned_content_proof(a_path,proof['frame'],writer_ocr);actual_b=visual.writer_warned_content_proof(b_path,proof['frame'],writer_ocr)
            need(actual_a and actual_b and actual_a==proof['first'] and actual_b==proof['second']
                 and visual.writer_warned_stable(a_path,b_path,proof['frame']) and visual.writer_warned_stable(b_path,c_path,proof['frame']),'writer proof readback')
            q=obj['workload_copy'];paths={k:visual.papyrus_safe_path(q[k],HOME,k) for k in ('folder_relative','working_relative','backup_relative','record_relative')};need(all(paths.values()) and all(g.realpath(str(p))==str(p) for p in paths.values()),'native editor copy')
            folder=paths['folder_relative'];work=paths['working_relative'];backup=paths['backup_relative'];record=paths['record_relative']
            need(re.fullmatch('[0-9a-f]{32}',folder.name) and folder.parent.name=='documents' and folder.parent.parent.name=='ming-papyrus' and all(p.parent==folder for p in (work,backup,record))
                 and work.name=='合成中文工作稿 · 副本.docx' and backup.name=='original.docx' and record.name=='record.json' and q['sha256']==w['docx_sha256'] and q['distinct_inodes'] is True,'native editor copy')
            infos=[g.statns(str(p)) for p in (HOME/'QA19-本地办公/合成中文工作稿.docx',work,backup)]
            need(len({(i['st_dev'],i['st_ino']) for i in infos})==3 and all(i['st_uid']==uid and stat.S_ISREG(i['st_mode']) for i in infos)
                 and stat.S_IMODE(infos[1]['st_mode'])==0o600 and stat.S_IMODE(infos[2]['st_mode'])==0o400 and g.checksum('sha256',str(work))==g.checksum('sha256',str(backup))==w['docx_sha256']
                 and stat.S_IMODE(g.statns(str(record))['st_mode'])==0o600
                 and stat.S_IMODE(g.statns(str(folder))['st_mode'])==0o700 and stat.S_IMODE(g.statns(str(folder.parent))['st_mode'])==0o700
                 and q.get('record_mode')==0o600 and obj['workload_steps'].get('papyrus_process_umask')=='0002'
                 and json.loads(bounded_read(g,record,uid,2048))==[work.name,w['docx_sha256']],'native editor disk')
            need(all(type(x) is int and x>=0 for x in w['window_activation_ms']) and len(w['sample_elapsed_ms'])==len(w['ram'])
                 and all(type(x) is int and 0<=x<=w['elapsed_ms'] for x in w['sample_elapsed_ms'])
                 and w['sample_elapsed_ms']==sorted(w['sample_elapsed_ms']),'workload latency')
            for sample in w['ram']:
                need(type(sample) is dict and set(sample)=={'available','total','swap_used','psi_avg10'} and all(type(sample[k]) is int for k in ('available','total','swap_used')) and 0<sample['available']<=sample['total'] and sample['swap_used']>=0 and isinstance(sample['psi_avg10'],dict),'workload sample')
            need(SHA.fullmatch(w['docx_sha256']) and SHA.fullmatch(w['page_sha256']) and g.checksum('sha256',str(HOME/'QA19-本地办公/合成中文工作稿.docx'))==w['docx_sha256'] and g.checksum('sha256',str(HOME/'QA19-本地办公/合成网页.html'))==w['page_sha256'],'workload disk')
        if obj['flags'].get('local_deb_inventory_readonly') is True and 'manager-detail' in valid_shots:readback['local_deb_detail']=True
        for stage in REMAIN_STAGES:
            if obj['stages'].get(stage)=='passed':
                checked(stage,{'desktop':verify_desktop,'files':verify_files,'fat':verify_fat,'portable':verify_portable,
                               'manager':verify_manager,'workload':verify_workload}[stage])
        vm.report['passed']=bool(completed and obj.get('outcome')=='done' and obj['events']==list(EVENTS) and not obj['failures']
            and not vm.report['readback_errors'] and readback.get('workload_setup') is True and readback.get('office_templates') is True and set(obj['stages'])==set(REMAIN_STAGES)
            and all(obj['stages'][s]=='passed' and readback.get(s) is True for s in REMAIN_STAGES))


def hashlib_sha(raw):
    import hashlib
    return hashlib.sha256(raw).hexdigest()

def exercise(vm,secret):
    vm.report['first_boot_including_oobe_ms']=round((time.monotonic()-vm.pristine_boot_started)*1000)
    verify_running(vm,'installed')
    run.normal_power(vm,'shutdown');save(vm,'prepare')
    prepare(vm)
    save(vm,'fixtures-prepared')
    vm.flags=['-smbios',DMI_FLAG]
    save(vm,'feedback-boot')
    start=time.monotonic()
    vm.boot('feedback')
    save(vm,'verify-private-media')
    verify_running(vm,'feedback')
    save(vm,'feedback-login')
    owner_probe.login(vm,secret)
    completed=observe(vm,secret,start)
    vm.call('system_powerdown')
    need(vm.proc.wait(timeout=145)==0,'shutdown')
    vm.stream.close();vm.sock.close()
    phase_before_readback=vm.report['stage']
    readback(vm,completed)
    if not completed:vm.report.setdefault('last_stage_before_failure',phase_before_readback)
    save(vm,'verified' if vm.report['passed'] else 'incomplete')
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
         and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os' and os.environ.get('GITHUB_REF')=='refs/heads/dot/qa23-native-stable-warning'
         and Path('/dev/kvm').is_char_device() and owner_probe.private_network() and
         os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and folder==Path('/home/runner/work/_temp'),'hosted isolated CI only')
    number,sha,dig,size=pin((HERE/'request').read_text())
    build=json.loads((folder/'media/build.json').read_bytes())
    need(build['iso_size']==int(size) and build['source_commit']==sha==os.environ['CANDIDATE_SHA'] and build['iso_sha256']==dig,'identity')
    iso=run.verified_iso(folder/'media')
    out=folder/'workload23-stable';need(out.is_dir() and not out.is_symlink(),'fixture')
    report=owner_probe.candidate(' '.join((number,sha,dig)),build,sha)
    report.update(memory_mib=2048,passed=False,real_accounts=False,online_install_tested=False,events=[],
                  firmware='bios',remaining_only=True,large_deb_repeated=False,wps_installed=False,
                  QA_fixture=True,network='none',product_replaced=False,physical_hardware=False,night_remaining_only=True,fat_repeated=False,appimage_repeated=False,workload_only=True,excluded=['desktop','ordinary-files','fat','monitor','standard-four','large-deb','ota','portable-launch','portable-manager','debian-detail','tiny-deb'])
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
        print('Ming 21 remaining stopped:',type(exc).__name__,flush=True)
        raise SystemExit(1) from None
