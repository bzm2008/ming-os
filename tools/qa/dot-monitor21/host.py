"""Exactly one 2 GiB UEFI offline install; short real care→search→monitor witness."""
from pathlib import Path
import hashlib,json,os,re,shutil,subprocess,sys,tempfile,time
from unittest.mock import patch
from PIL import Image
HERE=Path(__file__).resolve().parent;REPO=HERE.parents[2];VM=REPO/'tools/vm27';sys.path[:0]=[str(HERE),str(VM)]
from case import *
from update_fixture import appliance,identity
from update_gui import ocr
import owner_probe,run,app_checks
PRODUCT={'apps/ming-search/main.py':'/usr/local/lib/ming-os/ming-search/main.py',
 'apps/ming-search/ming_search.py':'/usr/local/lib/ming-os/ming-search/ming_search.py',
 'apps/ming-care/main.py':'/usr/local/lib/ming-os/ming-care/main.py',
 'apps/ming-care/ui.py':'/usr/local/lib/ming-os/ming-care/ui.py'}
ENTRY='/etc/xdg/autostart/ming-qa-monitor21.desktop'; SCRIPT=LIB+'/guest.py'; CASE=LIB+'/case.py'; SEMANTIC=LIB+'/semantic.py'

def save(vm,stage):
    vm.report['stage']=stage
    p=vm.report_path.with_suffix('.tmp');p.write_text(json.dumps(vm.report,indent=2)+'\n');p.replace(vm.report_path)
    print('Monitor21 QA:',stage,flush=True)

def verify_product(g):
    hashes={}
    for src,dst in PRODUCT.items():
        root=REPO/'pinned-monitor-source'
        require(subprocess.check_output(['git','-c','safe.directory='+str(root),'rev-parse','HEAD'],cwd=root,timeout=8).decode().strip()==SOURCE)
        expected=(root/src).read_bytes();require(g.is_file(dst) and g.realpath(dst)==dst and g.statns(dst)['st_uid']==0 and not g.statns(dst)['st_mode']&0o022 and g.read_file(dst)==expected)
        require(expected==subprocess.check_output(['git','-c','safe.directory='+str(root),'show',SOURCE+':'+src],cwd=root,timeout=10))
        hashes[dst]=g.checksum('sha256',dst)
    for app in ('ming-care','ming-monitor','ming-search'):
        p='/usr/share/applications/'+app+'.desktop'
        require(g.is_file(p) and g.statns(p)['st_uid']==0 and f'Exec=/usr/local/bin/{app}\n'.encode() in g.read_file(p))
    return hashes

def prepare(vm):
    with appliance(vm,False) as (g,_):
        vm.original=verify_product(g);vm.report['product_sha256']=vm.original
        require(not any(g.exists(p) or g.is_symlink(p) for p in (LIB,SCRIPT,CASE,SEMANTIC,ENTRY,STATE)) and g.realpath('/usr/local/lib')=='/usr/local/lib')
        g.mkdir_mode(LIB,0o755)
        for name,file in ((SCRIPT,'guest.py'),(CASE,'case.py'),(SEMANTIC,'semantic.py')):
            g.write(name,(HERE/file).read_bytes());g.chmod(0o644,name);require(g.statns(name)['st_uid']==0)
        g.write(ENTRY,f'[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Offline monitor observer\nExec=/usr/bin/python3 -IB {SCRIPT}\n'.encode());g.chmod(0o644,ENTRY)

def after_stop(vm):
    with appliance(vm,True) as (g,_):
        require(verify_product(g)==vm.original)
        uid=g.statns('/home/mingtester')['st_uid'];require(g.is_file(STATE) and g.realpath(STATE)==STATE and g.statns(STATE)['st_uid']==uid and g.statns(STATE)['st_nlink']==1 and 0<g.filesize(STATE)<=131072)
        rows=parse(g.read_file(STATE));vm.report['observer']=rows
        taps=vm.report['fixed_input']
        if taps:
            require(rows[0]['at_ms']<=taps[0]['at_ms']+2000 and rows[-1]['at_ms']>=taps[-1]['at_ms']-2000)
        log='/home/mingtester/.xsession-errors';
        if g.is_file(log) and g.filesize(log)<4*1024**2:
            raw=g.read_file(log);vm.report['wm_counts']={x:raw.count(x.encode()) for x in ('keybind <Super>space','launcher.search','keybind <Alt>F4','window.close','keybind <Super>a','window.toggle_above','focus fallback','Traceback (most recent call last)','Gtk-WARNING')}
        vm.report['observer_search_seen']=any(r['active']=='search' and r['focus']=='search' and r['active_owned'] and r['focus_owned'] and r['same_active_focus'] and r['visible_search'] and r['search_owner_generation']>0 for r in rows)
        vm.report['observer_monitor_seen']=any(r['active']=='monitor' and r['focus']=='monitor' and r['active_owned'] and r['focus_owned'] and r['same_active_focus'] for r in rows)
        vm.report['observer_care_seen']=any(r['active']=='care' and r['focus']=='care' and r['active_owned'] and r['focus_owned'] and r['same_active_focus'] for r in rows)
        for a in vm.report['attempts']:
            if a.get('first_pass') is True:
                a['lifecycle']=lifecycle(a,rows,taps)

def safe_frame(vm,label):
    # No screenshots from sign-in or authorization. Only fixed app search
    # sequence on the synthetic ordinary desktop is copied.
    require(re.fullmatch(r'[a-z0-9-]{1,90}',label))
    src=vm.out/(label+'.png');require(src.is_file() and src.stat().st_size<8*1024**2)
    with Image.open(src) as im:
        require(im.size==(1280,800)); Image.frombytes('RGB',im.size,im.convert('RGB').tobytes()).save(vm.report_path.parent/(label+'.png'))

def check_private(vm):
    args=vm.proc.args;require(args.count('-nic')==1 and args[args.index('-nic')+1]=='none' and '-cdrom' not in args and '-netdev' not in args and '-virtfs' not in args and vm.call('query-kvm')['enabled'] is True)
    drive_set={args[i+1] for i,v in enumerate(args) if v=='-drive'}
    expected={f'file={vm.disk},if=virtio,format=qcow2','if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',f'if=pflash,format=raw,unit=1,file={vm.work}/nvram.fd'}
    require(drive_set==expected and vm.memory==2048 and vm.firmware=='uefi' and vm.disk_gib==48)
    vm.report['only_private_disk_and_firmware']=True

def exercise(vm,secret):
    vm.report['installed_2g_uefi']=True
    run.normal_power(vm,'shutdown');save(vm,'prepare-observer');prepare(vm)
    vm.flags.extend(['-smbios','type=1,manufacturer=QEMU,product='+DMI]);vm.boot('monitor-observe');check_private(vm)
    owner_probe.login(vm,secret)
    # Use current actual owner desktop gate, not merely sending login input.
    vm.wait('monitor-current-desktop','我的存储|应用商店|若蘅浏览器',50,1)
    time.sleep(1.5);vm.trace=True;save(vm,'care-monitor')
    try:
        for n in (1,2):
            row={'attempt':n};vm.report['attempts'].append(row)
            vm.key('meta_l+spc');vm.wait('finder',app_checks.SEARCH_PATTERN,10,1)
            vm.key('ctrl+a')
            for letter in 'mingcare':vm.key(letter)
            time.sleep(.95);vm.capture(f'care-query-{n}');safe_frame(vm,f'care-query-{n}')
            vm.key('ret');row['care_enter_at_ms']=vm.report['fixed_input'][-1]['at_ms'];vm.wait(f'care-visible-{n}',dict(app_checks.TARGETS)['care'],13,1.3);row['care_at_ms']=time.time_ns()//10**6;safe_frame(vm,f'care-visible-{n}');time.sleep(.85)
            row['care_visible']=True;vm.key('alt+f4');row['care_close_at_ms']=vm.report['fixed_input'][-1]['at_ms'];time.sleep(2.5);vm.capture(f'care-dismissed-{n}');safe_frame(vm,f'care-dismissed-{n}')
            vm.key('meta_l+spc');vm.wait(f'monitor-before-{n}',app_checks.SEARCH_PATTERN,10,1);safe_frame(vm,f'monitor-before-{n}')
            trace=app_checks.monitor_input_trace(vm,n)
            row['input_trace']=trace
            for path in sorted(vm.out.glob(f'monitor-input-{n}-*.png')):safe_frame(vm,path.stem)
            time.sleep(.95);label=f'monitor-query-{n}';vm.capture(label);row['query_at_ms']=time.time_ns()//10**6;safe_frame(vm,label)
            with Image.open(vm.out/(label+'.png')) as im:state=app_checks.monitor_match_frame(im)
            row['preflight']=state
            if not trace[-1]['same_header'] or state!='ready':
                row['enter_sent']=False;row['first_pass']=False;save(vm,'search-prelaunch-failed');break
            time.sleep(.85);confirm=f'monitor-confirm-{n}';vm.capture(confirm);row['confirmed_at_ms']=time.time_ns()//10**6;safe_frame(vm,confirm)
            with Image.open(vm.out/(label+'.png')) as a,Image.open(vm.out/(confirm+'.png')) as b:stable=app_checks.monitor_same_surface(a,b)
            if not stable:row['enter_sent']=False;row['first_pass']=False;save(vm,'search-surface-shifted');break
            row['enter_sent']=True;vm.key('ret');row['enter_at_ms']=vm.report['fixed_input'][-1]['at_ms']
            try:
                visible=vm.wait(f'monitor-visible-{n}',dict(app_checks.TARGETS)['monitor'],13,1.3);row['monitor_at_ms']=time.time_ns()//10**6;row['first_pass']=app_checks.monitor_window_text_ok(visible)
            except RuntimeError:row['first_pass']=False
            if (vm.out/f'monitor-visible-{n}.png').is_file():safe_frame(vm,f'monitor-visible-{n}')
            save(vm,'monitor-result')
            if not row['first_pass']:break
            time.sleep(.85);vm.key('alt+f4');time.sleep(2.5)
    except Exception as err:
        vm.report['fixed_failure_class']=type(err).__name__
    finally:
        vm.trace=False
        vm.call('system_powerdown');require(vm.proc.wait(timeout=145)==0);vm.stream.close();vm.sock.close()
        vm.report['clean_shutdown']=True;after_stop(vm)
        vm.report['passed']=len(vm.report['attempts'])==2 and all(a.get('first_pass') is True and a.get('lifecycle',{}).get('passed') is True for a in vm.report['attempts']) and vm.report['observer_search_seen'] and vm.report['observer_monitor_seen'] and vm.report['observer_care_seen']
        save(vm,'verified' if vm.report['passed'] else 'observed-failure')
    require(vm.report['passed'])

class TraceVM(run.VM):
    trace=False
    def key(self,chord):
        if self.trace:
            require(chord in KEYS and len(self.report['fixed_input'])<90)
            self.report['fixed_input'].append(dict(at_ms=time.time_ns()//10**6,key=chord))
        return super().key(chord)

def main(folder):
    require(sys.platform=='linux' and os.geteuid()==0 and os.environ.get('CI')==os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os' and os.environ.get('GITHUB_REF')=='refs/heads/dot/qa21-monitor-ocr-proof' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and Path('/dev/kvm').is_char_device() and owner_probe.private_network() and folder==Path('/home/runner/work/_temp'))
    num,sha,dig,size=pin((HERE/'request').read_text());build=json.loads((folder/'media/build.json').read_text());require(build['iso_size']==size and build['source_commit']==sha==os.environ['CANDIDATE_SHA'] and build['iso_sha256']==dig)
    iso=run.verified_iso(folder/'media');out=folder/'monitor21';require(out.is_dir() and not out.is_symlink())
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        work=Path(tmp);private=work/'private';private.mkdir(mode=0o700);shutil.copyfile(folder/'media/build.json',private/'build.json')
        vm=TraceVM(work,private,'uefi',2048);vm.owner_check=True;vm.extended=vm.interaction_check=vm.metrics=vm.observe_display=False
        vm.report=owner_probe.candidate(' '.join((num,sha,dig)),build,sha);vm.report.update(memory_mib=2048,firmware='uefi',network='none',fixed_input=[],attempts=[],product_replaced=False,real_accounts=False,passed=False);vm.report_path=out/'report.json'
        try:
            save(vm,'fresh-install')
            with patch.object(owner_probe,'exercise_owner',exercise):run.exercise(vm,iso,1)
            require(vm.report['passed'])
        except Exception as e:
            vm.report['host_failure']=type(e).__name__;vm.report['last_stage']=vm.report['stage'];save(vm,'incomplete');raise
        finally:vm.stop();save(vm,vm.report['stage'])
if __name__=='__main__':
    try:main(Path(sys.argv[1]).resolve())
    except Exception as exc:print('Monitor21 stopped:',type(exc).__name__,flush=True);raise SystemExit(1) from None
