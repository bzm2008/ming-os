"""Exactly one 2 GiB UEFI offline install; short real care→search→monitor witness."""
from pathlib import Path
import hashlib,json,os,re,shutil,socket,stat,subprocess,sys,tempfile,time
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
ENTRY='/etc/xdg/autostart/ming-qa-monitor22.desktop'; SCRIPT=LIB+'/guest.py'; CASE=LIB+'/case.py'; SEMANTIC=LIB+'/semantic.py'
RULE='/etc/udev/rules.d/99-ming-qa-focus22.rules'

def save(vm,stage):
    vm.report['stage']=stage
    p=vm.report_path.with_suffix('.tmp');p.write_text(json.dumps(vm.report,indent=2)+'\n');p.replace(vm.report_path)
    print('Monitor22 QA:',stage,flush=True)

def verify_product(g):
    hashes={}
    for src,dst in PRODUCT.items():
        root=REPO/'pinned-core-source'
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
        require(not any(g.exists(p) or g.is_symlink(p) for p in (LIB,SCRIPT,CASE,SEMANTIC,ENTRY,STATE,PARTIAL_STATE,RULE)) and g.realpath('/usr/local/lib')=='/usr/local/lib')
        g.mkdir_mode(LIB,0o755)
        for name,file in ((SCRIPT,'guest.py'),(CASE,'case.py'),(SEMANTIC,'semantic.py')):
            g.write(name,(HERE/file).read_bytes());g.chmod(0o644,name);require(g.statns(name)['st_uid']==0)
        g.write(ENTRY,f'[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Offline monitor observer\nExec=/usr/bin/python3 -IB {SCRIPT}\n'.encode());g.chmod(0o644,ENTRY)
        require(g.realpath('/etc/udev/rules.d')=='/etc/udev/rules.d')
        rule=f'SUBSYSTEM=="virtio-ports", ATTR{{name}}=="{PORT_NAME}", OWNER:="mingtester", MODE:="0600"\n'
        g.write(RULE,rule.encode());g.chmod(0o644,RULE);require(g.statns(RULE)['st_uid']==0)

def after_stop(vm):
    with appliance(vm,True) as (g,_):
        require(verify_product(g)==vm.original)
        uid=g.statns('/home/mingtester')['st_uid']
        log='/home/mingtester/.xsession-errors'
        if g.is_file(log) and g.filesize(log)<4*1024**2:
            raw=g.read_file(log);vm.report['wm_counts']={x:raw.count(x.encode()) for x in ('keybind <Super>space','launcher.search','keybind <Alt>F4','window.close','keybind <Super>a','window.toggle_above','focus fallback','Traceback (most recent call last)','Gtk-WARNING')}
        if g.is_file(PARTIAL_STATE):
            info=g.statns(PARTIAL_STATE)
            require(g.realpath(PARTIAL_STATE)==PARTIAL_STATE and info['st_uid']==uid and info['st_nlink']==1 and stat.S_IMODE(info['st_mode'])==0o600 and 0<g.filesize(PARTIAL_STATE)<=128*1024)
            partial=g.read_file(PARTIAL_STATE);(vm.report_path.parent/'guest-monotonic-partial.json').write_bytes(partial)
            vm.report['guest_partial_sha256']=hashlib.sha256(partial).hexdigest()
        if not g.is_file(STATE):
            vm.report['guest_record_missing']=True;return
        info=g.statns(STATE)
        require(g.realpath(STATE)==STATE and info['st_uid']==uid and info['st_nlink']==1 and stat.S_IMODE(info['st_mode'])==0o600 and 0<g.filesize(STATE)<=512*1024)
        raw=g.read_file(STATE)
        (vm.report_path.parent/'guest-monotonic.jsonl').write_bytes(raw)
        vm.report['guest_record_sha256']=hashlib.sha256(raw).hexdigest()
        rows=parse(raw);vm.report['observer']=rows
        requests=vm.report['guest_requests'];acks=vm.report['guest_acks']
        require(len(rows)<=len(requests) and len(acks)<=len(rows))
        for r,request in zip(rows,requests):
            require(r['seq']==request['seq'] and r['action']==request['action'] and r['frame_sha']==request['frame_sha'])
            frame=vm.report_path.parent/(request['frame_label']+'.png')
            require(hashlib.sha256(frame.read_bytes()).hexdigest()==r['frame_sha'])
        for r,a in zip(rows,acks):
            require(r['seq']==a['seq'] and r['action']==a['action'] and r['frame_sha']==a['frame_sha'] and r['status']==a['status'])
        snapshots=[x for r in rows for x in [r['before'],*r['after']]]
        vm.report['observer_search_seen']=any(owns(x,'search') and x['visible_search'] and x['search_owner_generation']>0 for x in snapshots)
        vm.report['observer_monitor_seen']=any(owns(x,'monitor') for x in snapshots)
        vm.report['observer_care_seen']=any(owns(x,'care') for x in snapshots)
        for a in vm.report['attempts']:
            a['lifecycle']=lifecycle(a,rows,acks)


def safe_frame(vm,label):
    # No screenshots from sign-in or authorization. Only fixed app search
    # sequence on the synthetic ordinary desktop is copied.
    require(re.fullmatch(r'[a-z0-9-]{1,90}',label))
    src=vm.out/(label+'.png');require(src.is_file() and src.stat().st_size<8*1024**2)
    with Image.open(src) as im:
        require(im.size==(1280,800)); Image.frombytes('RGB',im.size,im.convert('RGB').tobytes()).save(vm.report_path.parent/(label+'.png'))

def channel_args(vm):
    port=vm.work/'focus-command.sock'
    require(not port.exists() and not port.is_symlink())
    vm.channel_path=port
    return ['-chardev',f'socket,id=qa-focus,path={port},server=on,wait=off',
            '-device','virtio-serial-pci,id=qa-virtio',
            '-device',f'virtserialport,bus=qa-virtio.0,chardev=qa-focus,name={PORT_NAME}']


def connect_channel(vm):
    deadline=time.monotonic()+12
    while time.monotonic()<deadline:
        if vm.channel_path.is_socket():
            info=vm.channel_path.lstat();require(not vm.channel_path.is_symlink() and info.st_uid==os.geteuid())
            channel=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);channel.settimeout(25)
            try:channel.connect(str(vm.channel_path));return channel
            except OSError:channel.close()
        time.sleep(.1)
    raise TimeoutError()


def read_ack(channel,expected):
    data=bytearray();deadline=time.monotonic()+25
    while len(data)<32:
        remain=deadline-time.monotonic();require(remain>0);channel.settimeout(remain)
        r=channel.recv(1);require(bool(r));data.extend(r)
        if r==b'\n':return decode_ack(bytes(data),expected)
    raise RuntimeError('invalid fixed acknowledgment')


def guest_action(vm,channel,action,label):
    frame=vm.report_path.parent/(label+'.png');require(frame.is_file())
    sha=hashlib.sha256(frame.read_bytes()).hexdigest()
    requests=vm.report['guest_requests'];acks=vm.report['guest_acks'];seq=len(requests)+1
    raw=encode_request(seq,action,sha)
    request={'seq':seq,'action':action,'frame_sha':sha,'frame_label':label}
    requests.append(request);save(vm,'guest-action-'+action)
    channel.sendall(raw);status=read_ack(channel,seq)
    a={**request,'status':status};acks.append(a);save(vm,'guest-receipt-'+action)
    require(status=='passed')


def check_private(vm):
    args=vm.proc.args;require(args.count('-nic')==1 and args[args.index('-nic')+1]=='none' and '-cdrom' not in args and '-netdev' not in args and '-virtfs' not in args and vm.call('query-kvm')['enabled'] is True)
    drive_set={args[i+1] for i,v in enumerate(args) if v=='-drive'}
    expected={f'file={vm.disk},if=virtio,format=qcow2','if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',f'if=pflash,format=raw,unit=1,file={vm.work}/nvram.fd'}
    require(drive_set==expected and vm.memory==2048 and vm.firmware=='uefi' and vm.disk_gib==48)
    vm.report['only_private_disk_and_firmware']=True
    expected=f'socket,id=qa-focus,path={vm.channel_path},server=on,wait=off'
    require(args.count('-chardev')==1 and args[args.index('-chardev')+1]==expected and
            'virtio-serial-pci,id=qa-virtio' in args and f'virtserialport,bus=qa-virtio.0,chardev=qa-focus,name={PORT_NAME}' in args
            and '-fsdev' not in args)
    vm.report['only_fixed_private_guest_action_channel']=True

def exercise(vm,secret):
    vm.report['installed_2g_uefi']=True
    run.normal_power(vm,'shutdown');save(vm,'prepare-observer');prepare(vm)
    vm.flags.extend(['-smbios','type=1,manufacturer=QEMU,product='+DMI,*channel_args(vm)]);vm.boot('monitor-observe');check_private(vm)
    owner_probe.login(vm,secret)
    # Use current actual owner desktop gate, not merely sending login input.
    vm.wait('monitor-current-desktop','我的存储|应用商店|若蘅浏览器',50,1)
    time.sleep(1.5);vm.trace=True;save(vm,'care-monitor');channel=None
    try:
        channel=connect_channel(vm)
        for n in (1,2):
            row={'attempt':n};vm.report['attempts'].append(row)
            vm.key('meta_l+spc');vm.wait('finder',app_checks.SEARCH_PATTERN,10,1)
            vm.key('ctrl+a')
            for letter in 'mingcare':vm.key(letter)
            time.sleep(.95);vm.capture(f'care-query-{n}');safe_frame(vm,f'care-query-{n}')
            guest_action(vm,channel,'care-enter',f'care-query-{n}');vm.wait(f'care-visible-{n}',dict(app_checks.TARGETS)['care'],13,1.3);row['care_at_ms']=time.time_ns()//10**6;safe_frame(vm,f'care-visible-{n}');time.sleep(.85)
            row['care_visible']=True;guest_action(vm,channel,'care-close',f'care-visible-{n}');time.sleep(2.5);vm.capture(f'care-dismissed-{n}');safe_frame(vm,f'care-dismissed-{n}')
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
            row['enter_requested']=True;guest_action(vm,channel,'monitor-enter',confirm);row['enter_sent']=True
            try:
                visible=vm.wait(f'monitor-visible-{n}',dict(app_checks.TARGETS)['monitor'],13,1.3);row['monitor_at_ms']=time.time_ns()//10**6;row['first_pass']=app_checks.monitor_window_text_ok(visible)
            except RuntimeError:row['first_pass']=False
            if (vm.out/f'monitor-visible-{n}.png').is_file():safe_frame(vm,f'monitor-visible-{n}')
            save(vm,'monitor-result')
            if not row['first_pass']:break
            time.sleep(.85);guest_action(vm,channel,'monitor-close',f'monitor-visible-{n}');time.sleep(2.5)
    except Exception as err:
        vm.report['fixed_failure_class']=type(err).__name__
    finally:
        vm.trace=False
        if channel is not None:channel.close()
        vm.call('system_powerdown');require(vm.proc.wait(timeout=145)==0);vm.stream.close();vm.sock.close()
        vm.report['clean_shutdown']=True;after_stop(vm)
        vm.report['passed']=len(vm.report['attempts'])==2 and all(a.get('first_pass') is True and a.get('lifecycle',{}).get('passed') is True for a in vm.report['attempts']) and vm.report.get('observer_search_seen') and vm.report.get('observer_monitor_seen') and vm.report.get('observer_care_seen') and len(vm.report['guest_acks'])==8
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
    require(sys.platform=='linux' and os.geteuid()==0 and os.environ.get('CI')==os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os' and os.environ.get('GITHUB_REF')=='refs/heads/dot/qa22-core' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and Path('/dev/kvm').is_char_device() and owner_probe.private_network() and folder==Path('/home/runner/work/_temp'))
    num,sha,dig,size=pin((HERE/'request').read_text());build=json.loads((folder/'media/build.json').read_text());require(build['iso_size']==size and build['source_commit']==sha==os.environ['CANDIDATE_SHA'] and build['iso_sha256']==dig)
    iso=run.verified_iso(folder/'media');out=folder/'monitor22';require(out.is_dir() and not out.is_symlink())
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        work=Path(tmp);private=work/'private';private.mkdir(mode=0o700);shutil.copyfile(folder/'media/build.json',private/'build.json')
        vm=TraceVM(work,private,'uefi',2048);vm.owner_check=True;vm.extended=vm.interaction_check=vm.metrics=vm.observe_display=False
        vm.report=owner_probe.candidate(' '.join((num,sha,dig)),build,sha);vm.report.update(memory_mib=2048,firmware='uefi',network='none',fixed_input=[],guest_requests=[],guest_acks=[],attempts=[],product_replaced=False,real_accounts=False,passed=False);vm.report_path=out/'report.json'
        try:
            save(vm,'fresh-install')
            with patch.object(owner_probe,'exercise_owner',exercise):run.exercise(vm,iso,1)
            require(vm.report['passed'])
        except Exception as e:
            vm.report['host_failure']=type(e).__name__;vm.report['last_stage']=vm.report['stage'];save(vm,'incomplete');raise
        finally:vm.stop();save(vm,vm.report['stage'])
if __name__=='__main__':
    try:main(Path(sys.argv[1]).resolve())
    except Exception as exc:print('Monitor22 stopped:',type(exc).__name__,flush=True);raise SystemExit(1) from None
