"""One ordinary installed owner. Real GUI, synthetic files, no network."""
import hashlib,json,os,pwd,re,runpy,socket,stat,struct,subprocess,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from case import *

HOME=Path('/home/mingtester')
CACHE=HOME/'.cache'
REPORT=CACHE/'ming-qa-feedback19.json'
READY=Path(OUT)/'ready.json'
WIRE='/run/ming-qa-feedback19/events'
PROBE=Path(ROOT)/'guest.py'
UID=os.getuid()
data=dict(events=[],screenshots={},flags={},failures={},stages={})
portable=None
DIAG=CACHE/'ming-qa-feedback19-client-phase'
PARTIAL=CACHE/CHECKPOINT
client_stage='identity'
relay_stage='identity'
client_identity_valid=False

def client_phase(done,next_stage=None,result='ok'):
    global client_stage
    diagnostic_fields('client',done,result)
    need(client_identity_valid and CACHE.resolve()==CACHE and CACHE.stat().st_uid==UID,'identity')
    flags=os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW|os.O_CREAT
    if done=='identity':flags|=os.O_EXCL
    with os.fdopen(os.open(DIAG,flags,0o600),'ab') as f:
        info=os.fstat(f.fileno());need(stat.S_ISREG(info.st_mode) and info.st_uid==UID and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600 and info.st_size<2048,'identity')
        f.write((done+':'+result+'\n').encode('ascii'));f.flush();os.fsync(f.fileno())
    if next_stage is not None:client_stage=next_stage

def identity():
    p=pwd.getpwuid(UID)
    receipt=json.loads(Path('/etc/ming-os-build.json').read_text())
    dmi=Path('/sys/class/dmi/id')
    need(sys.platform=='linux' and sys.flags.isolated and UID==os.geteuid() and 1000<=UID<60000
         and p.pw_name=='mingtester' and Path(p.pw_dir)==HOME and HOME.resolve()==HOME
         and Path(__file__).resolve()==PROBE and (dmi/'sys_vendor').read_text().strip()=='QEMU'
         and (dmi/'product_name').read_text().strip()==DMI
         and set(os.listdir('/sys/class/net'))=={'lo'} and not Path('/run/live').exists()
         and Path('/etc/ming-ota-slot').read_text().strip()=='A' and receipt['source_commit']==SOURCE
         and receipt['profile']=='release-candidate' and receipt['architecture']=='amd64'
         and receipt['version']=='27.0.0' and receipt['release_eligible'] is True
         and receipt['xiahai_included'] is False,'identity')
    return receipt

def relay():
    global relay_stage
    identity()
    serial_diag('relay','identity');relay_stage='wire'
    expected=[b'/usr/bin/python3',b'-IB',os.fsencode(PROBE),b'client',b'']
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
        channel.bind(WIRE);channel.settimeout(780)
        serial_diag('relay','wire');relay_stage='first-message'
        pid0=None
        for event in EVENTS:
            payload,meta,flags,_=channel.recvmsg(64,socket.CMSG_SPACE(12))
            need(not flags and len(meta)==1,'identity')
            level,kind,raw=meta[0]
            need(level==socket.SOL_SOCKET and kind==socket.SCM_CREDENTIALS,'identity')
            pid,uid,_gid=struct.unpack('iII',raw)
            need(uid==UID and pid>1 and pid0 in (None,pid)
                 and Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')==expected,'identity')
            if pid0 is None:
                serial_diag('relay','first-message');relay_stage=None
            pid0=pid
            key=payload.decode('ascii')
            need(key==event or key in ERRORS,'identity')
            print('MING_FEEDBACK19:'+key+';',flush=True)
            if key=='done' or key in ERRORS:return

def send(event):
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as channel:
        channel.sendto(event.encode('ascii'),WIRE)

def checkpoint():
    need(CACHE.resolve()==CACHE and CACHE.stat().st_uid==UID,'identity')
    tmp=PARTIAL.with_suffix('.tmp')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as f:json.dump(data,f);f.flush();os.fsync(f.fileno())
    tmp.replace(PARTIAL)

def mark(event):
    need(event==EVENTS[len(data['events'])],'identity')
    data['events'].append(event);checkpoint();send(event)


def finish(outcome):
    if outcome not in ERRORS+('done',):outcome='unexpected'
    data['outcome']=outcome
    if outcome=='done':
        need(data['events']==list(EVENTS[:-1]),'identity')
        data['events'].append('done')
    checkpoint()
    with REPORT.open('x') as f:
        json.dump(data,f);f.flush();os.fsync(f.fileno())
    if outcome=='done':send('done')
    else:send(outcome)
    time.sleep(1)
    os._exit(0 if outcome=='done' else 1)

def command(*a,limit=8,allowed=(0,)):
    cp=subprocess.run(a,timeout=limit,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,universal_newlines=True)
    need(cp.returncode in allowed,'unexpected')
    return cp.stdout.strip()

def wait(test,limit=18):
    end=time.monotonic()+limit
    while time.monotonic()<end:
        result=test()
        if result:return result
        time.sleep(.14)
    raise TimeoutError()

def ready():
    need(owner['session'](bus)[1] is False and not owner['focused_agent']()
         and set(os.listdir('/sys/class/net'))=={'lo'} and HOME==Path.home(),'identity')

def screen(label):
    ready();need(label in SHOTS and label not in data['screenshots'],'fixture')
    path=CACHE/('ming-qa-feedback19-'+label+'.png')
    need(not path.exists(),'fixture')
    command('scrot',str(path))
    data['screenshots'][label]=digest(path);checkpoint()

def rects(label):
    hits=[];desktop=Atspi.get_desktop(0)
    todo=[desktop];max_nodes=1300
    while todo and max_nodes:
        w=todo.pop();max_nodes-=1
        if not w:continue
        try:
            role=w.get_role()
            if role==Atspi.Role.PASSWORD_TEXT:continue
            if w.get_name()==label and role in (Atspi.Role.MENU_ITEM,Atspi.Role.PUSH_BUTTON,
                  Atspi.Role.TOGGLE_BUTTON,Atspi.Role.LIST_ITEM) and w.get_state_set().contains(Atspi.StateType.SHOWING):
                iface=w.get_component_iface()
                if iface:
                    r=iface.get_extents(Atspi.CoordType.SCREEN)
                    if 1<r.width<=1280 and 1<r.height<=800 and 0<=r.x<1280 and 0<=r.y<800:
                        hits.append((r.x+r.width//2,r.y+r.height//2))
            todo.extend(w.get_child_at_index(i) for i in range(min(w.get_child_count(),90)))
        except (GLib.Error,AttributeError,TypeError):continue
    return sorted(set(hits))

def control(label):
    hits=rects(label)
    if hits:return hits
    # Some private desktops disable individual GTK accessibility backends.
    # Fall back only to exact observed on-screen text, never a guessed row.
    img=CACHE/'ming-qa19-ocr.png'
    command('scrot','-o',str(img),limit=5)
    try:
        raw=command('tesseract',str(img),'stdout','-l','chi_sim+eng','--psm','11','tsv',limit=8)
        lines={}
        for row in raw.splitlines()[1:]:
            c=row.split('\t')
            if len(c)!=12 or c[0]!='5' or not c[11].strip():continue
            x,y,w,h=map(int,c[6:10]);key=tuple(c[1:5])
            lines.setdefault(key,[]).append((x,y,w,h,c[11]))
        norm=lambda s:re.sub(r'[\W_]','',s.casefold())
        target=norm(label);found=[]
        for chunks in lines.values():
            text=' '.join(k[4] for k in chunks)
            if norm(text)==target:
                left=min(c[0] for c in chunks);right=max(c[0]+c[2] for c in chunks)
                top=min(c[1] for c in chunks);bottom=max(c[1]+c[3] for c in chunks)
                found.append(((left+right)//2,(top+bottom)//2))
        return sorted(set(found))
    except (subprocess.SubprocessError,RuntimeError,ValueError):return []
    finally:
        if img.exists():img.unlink()

def content_visible(wid,phrase):
    # Read only the known synthetic application's accessibility text.
    pid=int(command('xdotool','getwindowpid',wid,limit=3));desk=Atspi.get_desktop(0)
    roots=[desk.get_child_at_index(i) for i in range(desk.get_child_count())]
    todo=[a for a in roots if a and a.get_process_id()==pid];limit=260
    while todo and limit:
        node=todo.pop();limit-=1
        try:
            if not node or node.get_role()==Atspi.Role.PASSWORD_TEXT:continue
            if node.get_state_set().contains(Atspi.StateType.SHOWING):
                if phrase in (node.get_name() or ''):return True
                text=node.get_text_iface()
                if text and phrase in text.get_text(0,min(4096,text.get_character_count())):return True
            todo.extend(node.get_child_at_index(i) for i in range(min(60,node.get_child_count())))
        except (GLib.Error,AttributeError,TypeError):pass
    return False

def click(x,y,button=1):
    need(0<x<1280 and 0<y<800,'office-failed')
    command('xdotool','mousemove',str(x),str(y),'click',str(button))
    time.sleep(.12)

def choose_context(label,points):
    for x,y in points:
        click(x,y,3)
        try:
            hits=rects(label) or control(label) or wait(lambda:rects(label),2.8)
            need(len(hits)==1,'office-failed')
            click(*hits[0]);return
        except TimeoutError:
            command('xdotool','key','Escape')
    raise RuntimeError('office-failed')

def active_window():
    return command('xdotool','getactivewindow',limit=3)

def wm_close(wid):
    command('wmctrl','-ic',hex(int(wid)))
    wait(lambda:wid not in command('xdotool','search','--onlyvisible','--name','.',allowed=(0,1)).splitlines(),10)

def create_all(directory,points,shot):
    directory=Path(directory)
    need(directory.is_dir() and directory.stat().st_uid==UID,'office-failed')
    entries={}
    for kind in MAIN:
        dest=directory/(STEMS[kind]+'.'+kind)
        need(not dest.exists(),'office-failed')
        choose_context(LABELS[kind],points)
        wait(dest.is_file)
        body=dest.read_bytes();h=office(body,kind)
        expected=Path('/usr/share/ming-os/office-templates')/('blank.'+kind)
        need(digest(expected)==h and dest.stat().st_dev==directory.stat().st_dev,'office-failed')
        entries[kind]={'sha256':h,'device':dest.stat().st_dev}
    # On a genuine repeated right-click, original bytes remain identical.
    choose_context(LABELS['docx'],points)
    other=directory/(STEMS['docx']+' (2).docx')
    wait(other.is_file)
    need(office(other.read_bytes(),'docx')==entries['docx']['sha256'] and
         digest(directory/(STEMS['docx']+'.docx'))==entries['docx']['sha256']
         and not any(directory.glob('.ming-office-*')),'office-failed')
    screen(shot)
    return entries

def files(directory,shot):
    proc=subprocess.Popen(['/usr/local/bin/ming-files','--new-window',str(directory)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    wid=wait(lambda:next(iter(command('xdotool','search','--onlyvisible','--pid',str(proc.pid),allowed=(0,1)).splitlines()),None),24)
    command('wmctrl','-ia',hex(int(wid)))
    wait(lambda:active_window()==wid)
    # Empty lower region of the directory view, not a row or sidebar.
    geo=command('xdotool','getwindowgeometry','--shell',wid)
    d=dict(re.findall(r'(?m)^(X|Y|WIDTH|HEIGHT)=(\d+)',geo))
    need(len(d)==4,'office-failed');x,y,w,h=[int(d[k]) for k in ('X','Y','WIDTH','HEIGHT')]
    pts=[(min(1240,x+int(w*.82)),min(750,y+int(h*f))) for f in (.75,.62,.87)]
    try:return create_all(directory,pts,shot)
    finally:wm_close(wid);need(proc.wait(timeout=20)==0,'office-failed')

def office_gui():
    path=Path(command('xdg-user-dir','DESKTOP'))
    need(path.is_absolute() and path.is_relative_to(HOME) and path.is_dir(),'office-failed')
    data['desktop']=create_all(path,[(900,430),(1100,550),(1000,370),(720,680)],'desktop-office')
    folder=HOME/'QA19-办公文件';folder.mkdir(mode=0o700)
    data['files']=files(folder,'files-office')
    fat=Path(FAT)/'qa-office'
    need(fat.stat().st_dev==manifest['fat_dev']!=HOME.stat().st_dev,'office-failed')
    data['fat']=files(fat,'fat-office')
    data['flags']['office_template_and_duplicate']=True

def mem():
    psi=Path('/proc/pressure/memory')
    return read_mem(Path('/proc/meminfo').read_text(),psi.read_text() if psi.exists() else '')

def roots():
    return (Path('/run/user')/str(UID),CACHE)

def stage_paths():
    return [p for base in roots() for sub in ('ming-os/store/local-deb','ming-local-deb-private')
            for p in (base/sub).glob('*.deb')]

def free(p):
    v=os.statvfs(p);return v.f_bavail*(v.f_frsize or v.f_bsize)

def snapshot():
    ready()
    need(pkgstate()=='absent' and no_audit() and not stage_paths(),'review-failed')
    return {str(p):digest(p) if p.is_file() else None for p in (
         Path('/var/lib/dpkg/status'),Path('/var/lib/apt/extended_states'),Path('/var/log/dpkg.log'),
         HOME/'.local/state/ming-os/store/transactions.jsonl')}

def main_window():
    return next((w for w in Gtk.Window.list_toplevels() if w.get_mapped() and isinstance(w,Adw.ApplicationWindow)),None)

def labels(w):
    return ui['labels'](w)

def button(w,title):
    return ui['button'](w,title)

def current_stage():
    paths=stage_paths()
    if len(paths)!=1:return None
    path,=paths
    if not path.is_relative_to(CACHE) or not path.is_file() or path.resolve()!=path:return None
    size=path.stat().st_size
    name=path.name
    token=hashlib.sha256((preview['digest']+':0').encode()).hexdigest()
    match=re.fullmatch(r'[a-f0-9]{32}-'+token+r'\.deb',name)
    if not match or size!=manifest['archive_bytes'] or not helpers['owned_pkexec']([INSTALLER,'install',path]):return None
    info=path.stat()
    need(info.st_uid==UID and stat.S_IMODE(info.st_mode)==0o600 and info.st_nlink==1
         and path.parent.stat().st_uid==UID and not path.parent.stat().st_mode&0o077 and digest(path)==manifest['archive_sha256'],'authorize-failed')
    return path

class Install:
    def __init__(self,approve,negative=False):
        self.approve=approve;self.negative=negative;self.state='review';self.t0=time.monotonic();self.error=None
    def tick(self):
        try:
            age=time.monotonic()-self.t0
            need(age<(190 if self.state=='after-auth' else 95),'install-failed' if self.approve else 'review-failed')
            w=main_window()
            if self.state=='review':
                if not w or not w.is_active():return True
                go,stop=button(w,'授权并安装'),button(w,'取消')
                if not go or not stop:return True
                txt='\n'.join(labels(w))
                need(source.name in labels(w) and '请确认软件来源' in txt and APP in txt and '依赖检查' in txt,'review-failed')
                if not self.approve:
                    self.state='cancelled';ui['activate'](stop);return False
                if self.negative:mark('before-negative')
                else:screen('before-install');mark('before-install')
                self.state='prompt';self.t0=time.monotonic();ui['activate'](go)
                return True
            if self.state=='prompt':
                if not owner['focused_agent']():
                    ui['focus_verified_agent']()
                    return True
                path=current_stage()
                if path is None:return True
                message=helpers['prompt_message']('old')
                if not message:return True
                state=owner['inspect_prompt'](message)
                if state=='no-entry':ui['entry_detail']();return True
                if state!='ready':return True
                need(owner['session'](bus)[1] is False and owner['focused_agent']()
                     and owner['inspect_prompt'](message)=='ready','authorize-failed')
                row={'cache':True,'bytes':path.stat().st_size,'device':path.stat().st_dev,
                     'runtime_free_before':runtime_free,'cache_free_before':cache_free}
                if self.negative:data['negative_personal_stage']=row
                else:data['personal_stage']=row
                self.state='after-auth';self.t0=time.monotonic();mark('negative-auth' if self.negative else 'authorization');return True
            if self.state=='after-auth':
                if owner['focused_agent']() or not w or not w.is_active():return True
                if self.negative:
                    retry=any(button(w,t) for t in ('重新检查','重试安装','重新读取'))
                    if not retry:return True
                    msg='\n'.join(labels(w));stop=button(w,'取消')
                    need(stop and '安装暂存空间不足' in msg and '需要' in msg and '可用' in msg
                         and pkgstate()=='absent' and no_audit() and not stage_paths(),'install-failed')
                    screen('negative-refused');self.state='done';ui['activate'](stop);return False
                if any(button(w,t) for t in ('重新检查','重试安装','重新读取')):raise RuntimeError('install-failed')
                go=button(w,'完成')
                if not go or '软件已安装。' not in labels(w):return True
                need(pkgstate()=='installed 1.0 amd64' and no_audit()
                     and digest(Path(PAYLOAD))==manifest['payload_sha256'] and not stage_paths()
                     and digest(source)==manifest['archive_sha256'],'install-failed')
                screen('installed');self.state='done';ui['activate'](go);return False
        except Exception:
            self.error='install-failed' if self.approve else 'review-failed'
            try:
                w=main_window()
                if w:w.close()
            except Exception:pass
            return False
    def run(self):
        timer=GLib.timeout_add(180,self.tick)
        sys.argv=[STORE,'--local-deb',str(source)]
        try:runpy.run_path(STORE,run_name='__main__')
        except SystemExit as e:need(e.code==0,'install-failed' if self.approve else 'review-failed')
        need(self.error is None and self.state==('done' if self.approve else 'cancelled'),'install-failed' if self.approve else 'review-failed')

def install():
    global source,preview,runtime_free,cache_free
    runtime=roots()[0]
    runtime_free=free(runtime);cache_free=free(CACHE)
    need(runtime_free < manifest['archive_bytes']+64*MIB <= cache_free,'review-failed')
    folder=HOME/'Downloads';folder.mkdir(exist_ok=True)
    source=folder/'QA19 大安装包.deb'
    need(not source.exists(),'fixture')
    import shutil
    with (Path(OUT)/'large.deb').open('rb') as src,source.open('xb') as dst:shutil.copyfileobj(src,dst,MIB)
    need(digest(source)==manifest['archive_sha256'],'fixture')
    preview=runpy.run_path('/usr/local/lib/ming-os/ming_apt_plan.py')['preview'](source,APP,VERSION,local=True)
    need(preview['ok'] and preview['primary']['sha256']==manifest['archive_sha256']
         and preview['primary']['archive_bytes']==manifest['archive_bytes'] and preview['download_bytes']==0
         and not preview['needs_network'] and preview['dependencies']==[],'review-failed')
    before=snapshot();Install(False).run()
    need(snapshot()==before and digest(source)==manifest['archive_sha256'],'review-failed')
    data['flags']['cancel_no_write']=True
    # The fixed prospective data disk is present but not approved yet. Both
    # root staging anchors lack capacity. A normal authorization must fail
    # safely, not write there or to an unknown filesystem.
    Install(True,negative=True).run()
    after_neg=snapshot()
    need(all(after_neg[k]==v for k,v in before.items() if '/transactions.jsonl' not in k)
         and not Path(PAYLOAD).exists() and digest(source)==manifest['archive_sha256'],'install-failed')
    data['flags']['all_system_stage_candidates_refused']=True
    mark('negative-refused')
    marker=CACHE/'ming-qa-feedback19-enroll'
    fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f:f.write(b'approved QA data only\n')
    confirmed=Path(OUT)/'enrolled';wait(lambda:confirmed.is_file(),10)
    need(confirmed.stat().st_uid==0 and json.loads(confirmed.read_text())=={'fixed_uuid':DATA_UUID},'fixture')
    Install(True).run()
    need(pkgstate()=='installed 1.0 amd64' and no_audit() and not stage_paths(),'install-failed')
    journal=HOME/'.local/state/ming-os/store/transactions.jsonl'
    rows=[r for r in map(json.loads,journal.read_text().splitlines()) if r.get('provider')=='local-deb' and r.get('app_id')==APP]
    installed=[r for r in rows if r.get('state')=='installed']
    need(len(installed)==1 and installed[0].get('version')==VERSION,'install-failed')
    data['flags']['normal_install_and_clean']=True
    mark('installed')

def portable_install():
    global portable,portable_source,portable_config
    portable_source=HOME/'Downloads/QA19 Portable.AppImage'
    import shutil
    shutil.copyfile(Path(ROOT)/'QA19 Portable.AppImage',portable_source)
    portable_source.chmod(0o600)
    sha=digest(portable_source)
    plan=json.loads(command('/usr/local/bin/ming-appimage-installer','inspect','--',str(portable_source),limit=30))
    need(plan['ok'] and plan['sha256']==sha and not plan['publisher_verified'],'manager-failed')
    result=json.loads(command('/usr/local/bin/ming-appimage-installer','install','--sha256',sha,'--',str(portable_source),limit=40))
    need(result['ok'] and result['app_id']==sha and result['name']=='QA19 Portable','manager-failed')
    portable=result
    need(digest(Path(portable['installed_file']))==sha and Path(portable['desktop_file']).is_file(),'manager-failed')
    portable_config=HOME/'.config/QA19Portable/user.txt';portable_config.parent.mkdir(mode=0o700)
    portable_config.write_bytes(CONTENT)
    install_path=Path(portable['installed_file']);desktop_path=Path(portable['desktop_file'])
    need(install_path.is_relative_to(HOME) and desktop_path.is_relative_to(HOME) and install_path.resolve()==install_path and desktop_path.resolve()==desktop_path,'manager-failed')
    data['portable']={'source_sha256':sha,'cancel_preserved':False,'removed':False,'user_config_preserved':False,
                      'installed_relative':str(install_path.relative_to(HOME)),'desktop_relative':str(desktop_path.relative_to(HOME))}
    marker=CACHE/'ming-qa-remaining-launch.txt';need(not marker.exists(),'manager-failed')
    env=dict(os.environ,MING_QA_RESULT=str(marker))
    cp=subprocess.run(['gio','launch',str(desktop_path)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=20)
    need(cp.returncode==0,'manager-failed')
    wait(lambda:marker.is_file() and marker.read_text().splitlines()==['version1',portable['run_mode']],20)
    def stopped():
        for proc in Path('/proc').iterdir():
            try:
                if proc.name.isdigit() and proc.stat().st_uid==UID and os.fsencode(install_path) in proc.joinpath('cmdline').read_bytes():return False
            except (OSError,PermissionError):pass
        return True
    wait(stopped,12);data['portable']['launch_marker_sha256']=digest(marker);data['portable']['launched_exit']=True;checkpoint()


def manage():
    state={'step':'nav','start':time.monotonic(),'visited':False}
    errors=[]
    def tick():
        try:
            if data.get('manager_stage')!=state['step']:
                data['manager_stage']=state['step'];checkpoint()
            need(time.monotonic()-state['start']<175,'manager-failed')
            if state['step'] in ('portable-open','portable-cancel','portable-open-again','portable-confirm','portable-removed'):
                wid=owned_window('^软件安装$',b'center.py')
                # UI launchers can execute the compatibility center through
                # its package wrapper; check the actual same-user X11 proc.
                if not wid:wid=owned_window('^软件安装$',b'ming-open-package')
                if not wid:return True
                if state['step'] in ('portable-open','portable-open-again'):
                    hits=control('卸载…')
                    if len(hits)!=1:return True
                    if state['step']=='portable-open':
                        screen('portable-manager');state['step']='portable-cancel'
                    else:state['step']='portable-confirm'
                    click(*hits[0]);return True
                if state['step']=='portable-cancel':
                    hits=control('取消')
                    if len(hits)!=1:return True
                    need(Path(portable['installed_file']).is_file() and portable_config.read_bytes()==CONTENT,'manager-failed')
                    screen('portable-cancel')
                    click(*hits[0]);state['step']='portable-open-again'
                    data['portable']['cancel_preserved']=True
                    return True
                if state['step']=='portable-confirm':
                    hits=control('移除应用')
                    if len(hits)!=1:return True
                    click(*hits[0]);state['step']='portable-removed';return True
                if Path(portable['desktop_file']).exists() or Path(portable['installed_file']).exists():return True
                need(portable_config.read_bytes()==CONTENT and digest(portable_source)==data['portable']['source_sha256'],'manager-failed')
                data['portable'].update(removed=True,user_config_preserved=True)
                data['flags']['portable_management_lifecycle']=True
                wm_close(wid)
                w=main_window()
                need(w is not None,'manager-failed')
                data['flags']['local_deb_inventory_readonly']=True
                state['visited']=True;w.close();return False
            w=main_window()
            if not w or not w.is_active():return True
            values=labels(w)
            if state['step']=='nav':
                rows=[x for x in ui['mapped'](w) if isinstance(x,Gtk.ListBoxRow) and getattr(x,'page_name',None)=='installed']
                if len(rows)!=1:return True
                data['store_first_window_ms']=round((time.monotonic()-state['start'])*1000)
                state.update(step='rows',nav_at=time.monotonic())
                # Activate the actual sidebar widget through GTK user semantics.
                need(rows[0].activate(),'manager-failed')
                return True
            if state['step']=='rows':
                rows=[x for x in ui['mapped'](w) if isinstance(x,Adw.ActionRow) and x.get_title()==TITLE]
                if len(rows)!=1:
                    more=button(w,'显示更多')
                    if more:ui['activate'](more)
                    return True
                sub=rows[0].get_subtitle()
                need('版本 '+VERSION in sub and '只读' in sub and any('Debian 软件包' in v for v in values)
                     and button(rows[0],'详情') and not button(rows[0],'卸载'),'manager-failed')
                screen('manager')
                data['store_inventory_ms']=round((time.monotonic()-state['nav_at'])*1000)
                state['step']='detail';ui['activate'](button(rows[0],'详情'));return True
            if state['step']=='detail':
                text='\n'.join(values)
                back=button(w,'返回')
                if APP not in text or not back:return True
                need('未能从受信任的商店目录核实来源' in text and not button(w,'卸载'),'manager-failed')
                data['flags']['local_deb_inventory_readonly']=True
                screen('manager-detail');state['step']='back';ui['activate'](back);return True
            if state['step']=='back':
                if not any('Debian 软件包' in v for v in values):return True
                refresh=button(w,'刷新')
                if not refresh:return True
                ui['activate'](refresh);state['step']='refreshed';return True
            if state['step']=='refreshed':
                if portable is None:
                    if not any('Debian 软件包' in v for v in values):return True
                    data['flags']['local_deb_inventory_readonly']=True
                    state['visited']=True;w.close();return False
                rows=[x for x in ui['mapped'](w) if isinstance(x,Adw.ActionRow) and x.get_title()==portable['name']]
                if len(rows)!=1:return True
                need('本机托管文件' in rows[0].get_subtitle() and any('AppImage' in v for v in values)
                     and button(rows[0],'管理'),'manager-failed')
                state['step']='portable-open';ui['activate'](button(rows[0],'管理'));return True
            return True
        except Exception as exc:
            errors.append(True);data['manager_error_class']=diagnostic_result(exc);checkpoint()
            w=main_window()
            if w:w.close()
            return False
    GLib.timeout_add(200,tick)
    sys.argv=[STORE]
    try:runpy.run_path(STORE,run_name='__main__')
    except SystemExit as exc:need(exc.code==0,'manager-failed')
    need(state['visited'] and not errors and no_audit() and pkgstate()=='installed 1.0 amd64','manager-failed')

def owned_window(pattern,needle):
    matches=command('xdotool','search','--onlyvisible','--name',pattern,allowed=(0,1)).splitlines()
    found=[]
    for w in matches:
        try:
            p=Path('/proc')/command('xdotool','getwindowpid',w)
            if p.stat().st_uid==UID and needle in p.joinpath('cmdline').read_bytes():found.append(w)
        except (OSError,RuntimeError):pass
    return found[0] if len(found)==1 else None

def activate(wid):
    start=time.monotonic();command('wmctrl','-ia',hex(int(wid)),limit=5)
    wait(lambda:active_window()==wid,5)
    return round((time.monotonic()-start)*1000)

def workload():
    ready();data['idle_before_workload']=mem();data['workload_progress']='launch-browser';checkpoint()
    folder=HOME/'QA19-本地办公';folder.mkdir(mode=0o700)
    doc=folder/'合成中文工作稿.docx'
    import docx
    D=docx.Document()
    D.add_heading('铭 OS 27 中文日常办公验收',0)
    for i in range(80):D.add_paragraph(f'第{i+1}段：本地合成文字，仅用于检验浏览器与文档同时运行。')
    D.save(doc);dh=digest(doc)
    page=folder/'合成网页.html'
    page.write_text('<!doctype html><meta charset=utf-8><title>Ming QA Local 19</title><h1>本地中文页面</h1>'+('<p>离线阅读与办公测试。</p>'*100),encoding='utf-8');ph=digest(page)
    br=Gio.DesktopAppInfo.new('ming-browser.desktop')
    pap=Gio.DesktopAppInfo.new('papyrus-workbench.desktop')
    need(br is not None and pap is not None,'workload-failed')
    start=time.monotonic()
    need(br.launch_uris([page.as_uri()],None),'workload-failed')
    bw=wait(lambda:owned_window('Ming QA Local 19',b'firefox'),55)
    browser_ms=round((time.monotonic()-start)*1000);data['workload_progress']='launch-papyrus';checkpoint()
    start=time.monotonic()
    need(pap.launch([Gio.File.new_for_path(str(doc))],None),'workload-failed')
    pw=wait(lambda:owned_window('^Papyrus',b'workbench'),55)
    # Papyrus may present an explicit preview. Accept only the fixed local
    # draft action and do not modify the original DOCX.
    try:
        match=wait(lambda:rects('新建本地草稿'),15)
        if len(match)==1:click(*match[0])
    except TimeoutError:pass
    papyrus_ms=round((time.monotonic()-start)*1000)
    need(digest(doc)==dh,'workload-failed');data['workload_progress']='observe-document';checkpoint()
    # A live app title alone is not proof of opening the supplied local DOCX.
    # Observe the exact synthetic heading via the owned Papyrus accessibility
    # tree, or fail without claiming content rendering.
    need(wait(lambda:content_visible(pw,'中文日常办公验收') or content_visible(pw,'合成中文工作稿'),35),'workload-failed')
    data['workload_progress']='sample-60s';checkpoint()
    samples=[];latencies=[];deadline=time.monotonic()+60
    while time.monotonic()<deadline:
        need(owned_window('Ming QA Local 19',b'firefox')==bw and owned_window('^Papyrus',b'workbench')==pw,'workload-failed')
        latencies.extend([activate(bw),activate(pw)])
        samples.append(mem());data['workload_partial']={'ram':samples,'window_activation_ms':latencies};checkpoint()
        time.sleep(min(4.6,max(0,deadline-time.monotonic())))
    need(len(samples)>=8 and no_audit() and digest(doc)==dh and digest(page)==ph,'workload-failed')
    activate(bw);screen('workload-browser')
    activate(pw);screen('workload')
    # Close only the exact user-owned windows we opened, never arbitrary apps.
    wm_close(pw);wm_close(bw)
    need(digest(doc)==dh and digest(page)==ph,'workload-failed')
    data['workload']={'duration_s':60,'browser_open_ms':browser_ms,'papyrus_open_or_preview_ms':papyrus_ms,
                      'ram':samples,'window_activation_ms':latencies,'offline':True,'original_docx_unchanged':True,
                      'input_to_frame_measured':False,'document_content_observed':True,'docx_sha256':dh,'page_sha256':ph,'both_windows_closed':True}
    # No network or cloud AI calls; never send captured account or credentials.
    data['flags']['dual_workload']=True;data['workload_progress']='complete';checkpoint()

def main():
    global owner,helpers,ui,bus,manifest,Gtk,Adw,Atspi,Gio,GLib,client_identity_valid
    identity()
    client_identity_valid=True
    client_phase('identity','imports')
    need(not REPORT.exists(),'fixture')
    import gi
    for lib,v in (('Gtk','4.0'),('Adw','1'),('Atspi','2.0')):gi.require_version(lib,v)
    from gi.repository import Gtk,Adw,Atspi,Gio,GLib
    client_phase('imports','helpers')
    owner=runpy.run_path(str(Path(ROOT)/'owner_guest.py'))
    check=runpy.run_path(str(Path(ROOT)/'check_session.py'))
    helpers=runpy.run_path(str(Path(ROOT)/'domestic_guest.py'),init_globals={'Atspi':Atspi,'owner':owner})
    ui=runpy.run_path(str(Path(ROOT)/'vendor_guest.py'),init_globals={'Gtk':Gtk,'Atspi':Atspi,'owner':owner,'check':check})
    client_phase('helpers','bus')
    Atspi.init();bus=owner['connect']()
    client_phase('bus','wait-ready')
    wait(lambda:READY.is_file() and wire_ready(WIRE),35)
    client_phase('wait-ready','ready')
    manifest=json.loads(READY.read_text())
    need(READY.stat().st_uid==0 and manifest['data_dev']!=HOME.stat().st_dev,'fixture')
    client_phase('ready','session')
    time.sleep(3);ready()
    data['desktop_idle']=mem();mark('session');client_phase('session')
    need(manifest['fixture_preinstalled'] is True and pkgstate()=='installed 1.0 amd64','fixture')
    def step(name,fn):
        stage_receipt(data['stages'],name,'running');checkpoint()
        try:fn();stage_receipt(data['stages'],name,'passed')
        except Exception as exc:
            data['failures'][name]=diagnostic_result(exc);stage_receipt(data['stages'],name,'failed')
            try:
                if not owner['focused_agent']():command('xdotool','key','Escape')
            except Exception:pass
        mark(name)
    def desktop_case():
        path=Path(command('xdg-user-dir','DESKTOP'));need(path.is_absolute() and path.is_relative_to(HOME) and path.is_dir(),'office-failed')
        need(path.name in ('Desktop','桌面'),'office-failed');data['desktop_folder']=path.name
        data['desktop']=create_all(path,[(900,430),(1100,550),(1000,370),(720,680)],'desktop-office')
    def files_case():
        folder=HOME/'QA19-办公文件';folder.mkdir(mode=0o700);data['files']=files(folder,'files-office')
    def fat_case():
        fat=Path(FAT)/'qa-office';need(fat.stat().st_dev==manifest['fat_dev']!=HOME.stat().st_dev,'office-failed');data['fat']=files(fat,'fat-office')
    step('desktop',desktop_case);step('files',files_case);step('fat',fat_case)
    data['flags']['office_template_and_duplicate']=all(data['stages'].get(x)=='passed' for x in ('desktop','files','fat'));checkpoint()
    step('portable',portable_install)
    step('manager',manage)
    step('workload',workload)
    finish('done')

if __name__=='__main__':
    try:
        need(sys.argv[1:] in (['client'],['relay']),'identity')
        if sys.argv[1]=='relay':relay()
        else:main()
    except Exception as e:
        if sys.argv[1:]==['relay'] and relay_stage in DIAGNOSTIC_PHASES['relay']:
            # Only first-message failures before success are distinct; later
            # relay failures continue to be reflected by the ordered gate.
            serial_diag('relay',relay_stage,diagnostic_result(e))
        if sys.argv[1:]==['client'] and client_identity_valid and not data['events']:
            try:client_phase(client_stage,result=diagnostic_result(e))
            except (OSError,RuntimeError):pass
        if sys.argv[1:] == ['client'] and wire_ready(WIRE) and not REPORT.exists():finish('unexpected')
        raise SystemExit(1) from None
