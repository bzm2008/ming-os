"""One ordinary installed owner. Real GUI, synthetic files, no network."""
import hashlib,json,os,pwd,re,runpy,socket,stat,struct,subprocess,sys,time,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from case import *
import ui_evidence as visual

HOME=Path('/home/mingtester')
CACHE=HOME/'.cache'
REPORT=CACHE/'ming-qa-feedback19.json'
READY=Path(OUT)/'ready.json'
WIRE='/run/ming-qa-feedback19/events'
PROBE=Path(ROOT)/'guest.py'
TEMPLATE_ROOT=Path('/usr/share/ming-os/office-templates')
TEMPLATE_OWNER=0
APPIMAGE_INSTALLER=Path('/usr/local/bin/ming-appimage-installer')
PROC=Path('/proc')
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
    write_checkpoint(PARTIAL,data,UID)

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
    need(not REPORT.exists() and not REPORT.is_symlink(),'fixture')
    write_checkpoint(REPORT,data,UID)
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

def saved_screen(label,path):
    ready();need(label in SHOTS and label not in data['screenshots'],'fixture')
    source=Path(path);info=source.lstat()
    need(stat.S_ISREG(info.st_mode) and not source.is_symlink() and info.st_uid==UID and 0<info.st_size<=8*MIB,'fixture')
    dest=CACHE/('ming-qa-feedback19-'+label+'.png')
    fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as out:out.write(source.read_bytes());out.flush();os.fsync(out.fileno())
    data['screenshots'][label]=digest(dest);checkpoint()


def menu_ocr_run(png,psm):
    cp=subprocess.run(['tesseract','stdin','stdout','-l','chi_sim+eng','--psm',str(psm),'-c','tessedit_create_tsv=1'],
                      input=png,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=18)
    need(cp.returncode==0,'office-failed');return cp.stdout.decode('utf-8')


def choose_context(kind,points,location,action,witness):
    label=LABELS[kind];prefix=location+'-'+action
    # The first real point already opened the correct popup in all three
    # exact candidate22 originals; never retry a wrong physical click.
    x,y=points[0]
    with tempfile.TemporaryDirectory(prefix='ming-qa-office-frame-',dir=CACHE) as t:
        root=Path(t);before=root/'before.png';opened=root/'opened.png';confirm=root/'confirm.png'
        ready();command('scrot',str(before));saved_screen(prefix+'-before',before)
        click(x,y,3)
        hits=wait(lambda:rects(label),3.5)
        need(len(hits)==1,'office-failed')
        ready();command('scrot',str(opened));saved_screen(prefix+'-menu',opened)
        frame=visual.menu_frame(before,opened)
        semantic=[{'name':label,'point':list(hits[0])}]
        need(frame is not None,'office-failed')
        primary,second=visual.menu_ocr(opened,frame,menu_ocr_run)
        selected=visual.dual_menu_target(kind,frame,primary,second,semantic)
        need(selected is not None,'office-failed')
        ready();command('scrot',str(confirm));saved_screen(prefix+'-confirm',confirm)
        need(visual.stable_menu(before,opened,confirm,frame) and len(rects(label))==1,'office-failed')
        selected.update(before_sha=digest(before),menu_sha=digest(opened),confirm_sha=digest(confirm),stable=True)
        witness(selected)
        click(*selected['point'])

def safe_diagnostic_screen(label):
    # Evidence capture failure must not hide the product/fixture error.
    try:screen(label)
    except Exception as exc:
        data.setdefault('diagnostic_errors',{})[label]=diagnostic_result(exc);checkpoint()


def office_status(location,phase,**details):
    need(location in OFFICE_LOCATIONS,'fixture')
    row=data.setdefault('office_progress',{}).setdefault(location,{})
    row['phase']=phase;row.update(details);checkpoint()
    return row


def directory_identity(location,directory):
    row=office_status(location,'verify-directory',directory=fixture_directory_receipt(directory,UID))
    need(row['directory']['safe'],'office-failed')
    row['write_probe']=probe_directory_write(directory,UID);checkpoint()
    receipt=template_receipt(TEMPLATE_ROOT,TEMPLATE_OWNER)
    data.setdefault('office_templates',receipt);checkpoint()
    need(receipt['root_safe'] and all(x.get('safe') is True for x in receipt['templates'].values()),'office-failed')
    return row


def office_witness(location,directory,action):
    row=office_status(location,'wait-document',action=action)
    try:row['observed_files']=office_snapshot(directory);checkpoint()
    except Exception as exc:row['inventory_error']=diagnostic_result(exc);checkpoint()


def capture_office_failure(location,directory):
    office_witness(location,directory,data.get('office_progress',{}).get(location,{}).get('action','none'))
    safe_diagnostic_screen(location+'-failure')


def active_window():
    return command('xdotool','getactivewindow',limit=3)

def wm_close(wid):
    command('wmctrl','-ic',hex(int(wid)))
    wait(lambda:wid not in command('xdotool','search','--onlyvisible','--name','.',allowed=(0,1)).splitlines(),10)

def create_all(directory,points,shot):
    directory=Path(directory);location=shot.split('-',1)[0]
    row=directory_identity(location,directory)
    entries={}
    def create(kind,action,dest):
        row=office_status(location,'open-menu',action=action,expected=dest.name)
        try:
            need(not dest.exists() and not dest.is_symlink(),'office-failed')
            def witness(selection):
                data.setdefault('office_clicks',{}).setdefault(location,{})[action]=selection
                office_status(location,'exact-menu-selected',action=action,selection=selection)
            choose_context(kind,points,location,action,witness)
            office_status(location,'clicked',action=action)
            time.sleep(.3);safe_diagnostic_screen(location+'-'+action+'-postclick')
            wait(dest.is_file)
            office_status(location,'file-present',action=action)
            body=dest.read_bytes();h=office(body,kind)
            expected=TEMPLATE_ROOT/('blank.'+kind)
            need(digest(expected)==h and dest.stat().st_dev==directory.stat().st_dev,'office-failed')
            row['observed_files']=office_snapshot(directory);checkpoint()
            screen(location+'-'+action+'-result')
            office_status(location,'file-verified',action=action)
            return h
        except Exception as exc:
            row['failure_phase']=row['phase'];row['failure_class']=diagnostic_result(exc);checkpoint()
            try:row['observed_files']=office_snapshot(directory);checkpoint()
            except Exception as e:row['inventory_error']=diagnostic_result(e);checkpoint()
            safe_diagnostic_screen(location+'-'+action+'-failure')
            raise
    for kind in MAIN:
        dest=directory/(STEMS[kind]+'.'+kind)
        h=create(kind,kind,dest);entries[kind]={'sha256':h,'device':dest.stat().st_dev}
    other=directory/(STEMS['docx']+' (2).docx')
    h=create('docx','docx-repeat',other)
    need(h==entries['docx']['sha256'] and digest(directory/(STEMS['docx']+'.docx'))==h
         and not any(directory.glob('.ming-office-*')),'office-failed')
    screen(shot);office_status(location,'complete')
    return entries


def files(directory,shot):
    location=shot.split('-',1)[0];office_status(location,'launch-files')
    proc=subprocess.Popen(['/usr/local/bin/ming-files','--new-window',str(directory)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    wid=None;problem=None
    try:
        wid=wait(lambda:next(iter(command('xdotool','search','--onlyvisible','--pid',str(proc.pid),allowed=(0,1)).splitlines()),None),24)
        office_status(location,'files-window-seen')
        command('wmctrl','-ia',hex(int(wid)));office_status(location,'activate-files')
        wait(lambda:active_window()==wid)
        office_status(location,'files-window-active')
        geo=command('xdotool','getwindowgeometry','--shell',wid)
        d=dict(re.findall(r'(?m)^(X|Y|WIDTH|HEIGHT)=(\d+)',geo))
        need(len(d)==4,'office-failed');x,y,w,h=[int(d[k]) for k in ('X','Y','WIDTH','HEIGHT')]
        pts=[(min(1240,x+int(w*.82)),min(750,y+int(h*f))) for f in (.75,.62,.87)]
        return create_all(directory,pts,shot)
    except Exception as exc:
        problem=exc;row=data.setdefault('office_progress',{}).setdefault(location,{})
        row.setdefault('failure_phase',row.get('phase','unknown'));row.setdefault('failure_class',diagnostic_result(exc));checkpoint()
        try:row['observed_files']=office_snapshot(directory);checkpoint()
        except Exception as e:row['inventory_error']=diagnostic_result(e);checkpoint()
        safe_diagnostic_screen(location+'-failure');raise
    finally:
        if wid is not None:
            try:wm_close(wid);need(proc.wait(timeout=20)==0,'office-failed')
            except Exception as exc:
                data.setdefault('office_progress',{}).setdefault(location,{})['cleanup_error']=diagnostic_result(exc);checkpoint()
                if problem is None:raise


def mem():
    psi=Path('/proc/pressure/memory')
    return read_mem(Path('/proc/meminfo').read_text(),psi.read_text() if psi.exists() else '')





def main_window():
    return next((w for w in Gtk.Window.list_toplevels() if w.get_mapped() and isinstance(w,Adw.ApplicationWindow)),None)

def labels(w):
    return ui['labels'](w)

def button(w,title):
    return ui['button'](w,title)




def portable_phase(name,**details):
    row=data.setdefault('portable_progress',{'milestones':[]})
    row['phase']=name;row['milestones'].append(name);row.update(details);checkpoint()


def portable_install():
    global portable,portable_source,portable_config
    portable_phase('source-identity')
    fixture=Path(ROOT)/'QA19 Portable.AppImage';info=fixture.lstat()
    need(fixture.resolve()==fixture and stat.S_ISREG(info.st_mode) and info.st_uid==TEMPLATE_OWNER
         and not info.st_mode&0o022 and 0<info.st_size<2*MIB,'fixture')
    source_sha=digest(fixture)
    portable_phase('installer-identity',source_sha256=source_sha,source_bytes=info.st_size)
    binary=APPIMAGE_INSTALLER;info=binary.lstat()
    need(binary.resolve()==binary and stat.S_ISREG(info.st_mode) and info.st_uid==TEMPLATE_OWNER
         and not info.st_mode&0o022 and os.access(binary,os.X_OK),'fixture')
    portable_phase('lookup-download-directory',installer_sha256=digest(binary),installer_mode=stat.S_IMODE(info.st_mode))
    raw=command('xdg-user-dir','DOWNLOAD')
    download,method=safe_download_directory(raw,HOME,UID)
    portable_source=download/'QA19 Portable.AppImage'
    rel=str(portable_source.relative_to(HOME));need(checked_relative(rel,HOME)==portable_source,'fixture')
    portable_phase('copy-source',download_method=method,download_relative=rel,download_directory=fixture_directory_receipt(download,UID))
    fd=os.open(portable_source,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as out:
        out.write(fixture.read_bytes());out.flush();os.fsync(out.fileno())
    sha=digest(portable_source);need(sha==source_sha and portable_source.stat().st_uid==UID,'fixture')
    portable_phase('inspect')
    plan=json.loads(command(str(binary),'inspect','--',str(portable_source),limit=30))
    need(plan['ok'] is True and plan['sha256']==sha and plan['publisher_verified'] is False,'manager-failed')
    portable_phase('install',inspect_ok=True)
    result=json.loads(command(str(binary),'install','--sha256',sha,'--',str(portable_source),limit=40))
    need(result['ok'] is True and result['app_id']==sha and result['name']=='QA19 Portable','manager-failed')
    portable=result;portable_phase('verify-installed',install_ok=True)
    install_path=Path(portable['installed_file']);desktop_path=Path(portable['desktop_file'])
    need(install_path.is_relative_to(HOME) and desktop_path.is_relative_to(HOME) and install_path.resolve()==install_path
         and desktop_path.resolve()==desktop_path and digest(install_path)==sha and desktop_path.is_file()
         and install_path.stat().st_uid==UID and desktop_path.stat().st_uid==UID,'manager-failed')
    portable_config=HOME/'.config/QA19Portable/user.txt'
    need(not portable_config.parent.exists() and not portable_config.parent.is_symlink(),'manager-failed')
    portable_config.parent.mkdir(mode=0o700,parents=True)
    need(portable_config.parent.resolve()==portable_config.parent and portable_config.parent.stat().st_uid==UID,'manager-failed')
    portable_config.write_bytes(CONTENT)
    data['portable']={'source_sha256':sha,'download_relative':rel,'download_method':method,'cancel_preserved':False,'removed':False,'user_config_preserved':False,
                      'installed_relative':str(install_path.relative_to(HOME)),'desktop_relative':str(desktop_path.relative_to(HOME)),
                      'installed_sha256':digest(install_path),'desktop_sha256':digest(desktop_path)}
    # Prior exact22 real launch + normal exit was verified twice. This fresh
    # managed copy is only the indispensable fixture for the untested removal.
    data['portable']['setup_only']=True;data['portable']['launch_repeated']=False
    portable_phase('ready-for-management')


def process_identity(pid):
    try:
        if not str(pid).isdigit():return None
        p=PROC/str(pid);raw=p.joinpath('stat').read_text();start=raw.rsplit(')',1)[1].split()[19]
        if p.stat().st_uid!=UID or not start.isdigit():return None
        return (p.joinpath('cmdline').read_bytes().split(b'\0'),start)
    except (OSError,ValueError,IndexError):return None


def live_owned_windows(predicate):
    # Only known synthetic application identities; never read arbitrary
    # document contents or expose raw titles/cmdline to the report.
    out=[]
    for wid in command('xdotool','search','--onlyvisible','--name','.',allowed=(0,1),limit=5).splitlines():
        try:
            pid=command('xdotool','getwindowpid',wid,limit=3);proc=process_identity(pid)
            if not proc:continue
            title=command('xdotool','getwindowname',wid,limit=3)
            if predicate(title,proc[0]):
                h=hashlib.sha256(f'{UID}:{pid}:{proc[1]}:{wid}'.encode()).hexdigest()
                out.append({'wid':wid,'pid':pid,'identity':h})
        except (RuntimeError,subprocess.SubprocessError,OSError):pass
    return out


def package_args(parts,app_id):
    return (re.fullmatch(r'[0-9a-f]{64}',app_id) and
            any(x in (b'/usr/local/bin/ming-open-package',b'/usr/local/lib/ming-os/ming-compat/center.py') for x in parts) and
            any(parts[i:i+2]==[b'--manage-appimage',app_id.encode()] for i in range(len(parts)-1)))


def package_window(app_id):
    rows=live_owned_windows(lambda title,parts: title.strip()=='软件安装' and package_args(parts,app_id))
    return rows[0] if len(rows)==1 else None


def package_process_count(app_id):
    count=0
    for p in PROC.iterdir():
        if not p.name.isdigit():continue
        proc=process_identity(p.name)
        if proc and package_args(proc[0],app_id):count+=1
    return count


def management_semantic_buttons(bound,label):
    # Gtk.Button uses a nested Gtk.Label rather than a button label property.
    # Bind visible real button roles in the exact child application; accept
    # an exact visible direct-label witness, never arbitrary text nodes.
    expected=next(x for x in visual.MANAGER_LAYOUTS if label in x)
    desktop=Atspi.get_desktop(0);todo=[]
    for i in range(desktop.get_child_count()):
        node=desktop.get_child_at_index(i)
        try:
            if node and int(node.get_process_id())==int(bound['pid']):todo.append(node)
        except (GLib.Error,AttributeError,TypeError,ValueError):pass
    if len(todo)!=1:return []
    roots=[];left=900
    while todo and left:
        node=todo.pop();left-=1
        try:
            if not node or int(node.get_process_id())!=int(bound['pid']) or node.get_role()==Atspi.Role.PASSWORD_TEXT:continue
            st=node.get_state_set();role=node.get_role()
            if role in (Atspi.Role.FRAME,Atspi.Role.WINDOW) and node.get_name()=='软件安装' and st.contains(Atspi.StateType.SHOWING):
                roots.append(node);continue
            todo.extend(node.get_child_at_index(i) for i in range(min(80,node.get_child_count())))
        except (GLib.Error,AttributeError,TypeError,ValueError):pass
    if len(roots)!=1:return []
    todo=roots;left=600;rows=[]
    while todo and left:
        node=todo.pop();left-=1
        try:
            if not node or int(node.get_process_id())!=int(bound['pid']) or node.get_role()==Atspi.Role.PASSWORD_TEXT:continue
            role=node.get_role();children=[node.get_child_at_index(i) for i in range(min(80,node.get_child_count()))];todo.extend(children)
            if role!=Atspi.Role.PUSH_BUTTON:continue
            st=node.get_state_set();names={node.get_name()} & set(expected)
            for child in children:
                if not child or int(child.get_process_id())!=int(bound['pid']) or child.get_role()!=Atspi.Role.LABEL:continue
                cs=child.get_state_set()
                if not cs.contains(Atspi.StateType.SHOWING):continue
                value=child.get_name() or ''
                iface=child.get_text_iface()
                if not value and iface and 0<iface.get_character_count()<=32:value=iface.get_text(0,iface.get_character_count())
                if value in expected:names.add(value)
            if not names:continue
            # Contradictory child/parent names are not a semantic match.
            if len(names)!=1:return []
            component=node.get_component_iface()
            def rect(kind):
                try:
                    r=component.get_extents(kind);return [int(r.x),int(r.y),int(r.width),int(r.height)]
                except (GLib.Error,AttributeError,TypeError,ValueError):return None
            rows.append({'name':next(iter(names)),'owner':bound['identity'],
                         'visible':bool(st.contains(Atspi.StateType.SHOWING) and st.contains(Atspi.StateType.VISIBLE)),
                         'enabled':bool(st.contains(Atspi.StateType.ENABLED) or st.contains(Atspi.StateType.SENSITIVE)),
                         'screen_rect':rect(Atspi.CoordType.SCREEN),'window_rect':rect(Atspi.CoordType.WINDOW)})
        except (GLib.Error,AttributeError,TypeError,ValueError):pass
    return sorted(rows,key=lambda item:item['name'])


def manager_control(bound,label,shot):
    wid=bound['wid'];need(active_window()==wid and package_window(portable['app_id'])==bound,'manager-failed')
    diag=data.setdefault('manager_diagnostics',{});probes=diag.setdefault('control_probes',{})
    def probe(path):
        if active_window()!=wid or package_window(portable['app_id'])!=bound:return None
        frame=visual.managed_frame_from_xwininfo(command('xwininfo','-id',wid,'-stats',limit=4))
        semantic=management_semantic_buttons(bound,label)
        ready();command('scrot',str(path))
        visible=visual.manager_button_regions(path,frame) if frame else []
        probes[shot]={'frame':frame,'semantic':semantic,'pixel_regions':visible};checkpoint()
        return visual.manager_button_target(path,frame,label,bound['identity'],semantic)
    with tempfile.TemporaryDirectory(prefix='ming-qa-manager-',dir=CACHE) as tmp:
        first=Path(tmp)/'first.png';second=Path(tmp)/'second.png'
        a=probe(first)
        if not a:return None
        time.sleep(.18);b=probe(second)
        if not visual.stable_manager_button(first,second,a,b):return None
        # Retain both independently observed screenshots before the only
        # physical click. Host replays all geometry and pixel evidence.
        saved_screen(shot,first);saved_screen(shot+'-recheck',second)
        a.update(before_sha=digest(first),after_sha=digest(second),stable=True)
        diag.setdefault('controls',{})[shot]=a;checkpoint()
        need(active_window()==wid and package_window(portable['app_id'])==bound
             and management_semantic_buttons(bound,label)==a['semantic']
             and visual.managed_frame_from_xwininfo(command('xwininfo','-id',wid,'-stats',limit=4))==a['frame'],'manager-failed')
        click(*a['point']);return 'owner-atspi-full-layout+two-screen-pixel-frames'


def management_context(bound,phrases):
    # Prove this real child page is the expected synthetic application or
    # its removal-confirmation page, not a similarly named unrelated button.
    wid=bound['wid'];need(active_window()==wid and package_window(portable['app_id'])==bound,'manager-failed')
    try:
        if all(content_visible(wid,p) for p in phrases):return 'owner-atspi'
    except Exception:pass
    with tempfile.TemporaryDirectory(prefix='ming-qa-management-context-',dir=CACHE) as tmp:
        img=Path(tmp)/'context.png';ready();command('scrot',str(img))
        # Full actual foreground screenshot; exact expected synthetic text,
        # not a filename-only or button-only match. No OCR text is logged.
        cp=subprocess.run(['tesseract',str(img),'stdout','-l','chi_sim+eng','--psm','11'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=12)
        if cp.returncode!=0:return None
        rendered=visual.norm(cp.stdout.decode('utf-8'))
        return 'owner-ocr' if all(visual.norm(p) in rendered for p in phrases) else None


def scroll_management_row(window,row,button):
    # GTK widgets can be mapped and grab_focus() can return true while the
    # actual focus remains on the top Refresh row. Use the real scroll
    # viewport and exact selected ActionRow instead of relying on focus.
    scroller=button.get_ancestor(Gtk.ScrolledWindow)
    if not scroller:return None
    ok,bounds=row.compute_bounds(scroller);bok,bb=button.compute_bounds(scroller)
    if not ok or not bok:return None
    adj=scroller.get_vadjustment();page=min(adj.get_page_size(),scroller.get_height())
    decision=visual.scroll_decision(adj.get_value(),adj.get_lower(),adj.get_upper(),page,bounds.get_y(),bounds.get_height())
    if not decision:return None
    if not decision['visible']:
        adj.set_value(decision['value']);return {'visible':False,'scroll':round(decision['value'],2)}
    r=[round(x,2) for x in (bounds.get_x(),bounds.get_y(),bounds.get_width(),bounds.get_height())]
    b=[round(x,2) for x in (bb.get_x(),bb.get_y(),bb.get_width(),bb.get_height())]
    need(r[1]>=0 and r[1]+r[3]<=page and r[0]<=b[0]<b[0]+b[2]<=r[0]+r[2] and r[1]<=b[1]<b[1]+b[3]<=r[1]+r[3] and button.get_mapped() and button.is_sensitive(),'manager-failed')
    return {'visible':True,'row':r,'button':b,'page':round(page,2),'scroll':round(adj.get_value(),2),'selected_name':row.get_title()}


def verify_portable_retained():
    q=data['portable'];installed=Path(portable['installed_file']);desktop=Path(portable['desktop_file'])
    for path,sha in ((installed,q['installed_sha256']),(desktop,q['desktop_sha256']),(portable_source,q['source_sha256'])):
        st=path.lstat();need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==UID and digest(path)==sha,'manager-failed')
    cfg=portable_config.lstat();need(stat.S_ISREG(cfg.st_mode) and portable_config.resolve()==portable_config and cfg.st_uid==UID and portable_config.read_bytes()==CONTENT,'manager-failed')


def manage():
    state={'step':'nav','start':time.monotonic(),'visited':False}
    errors=[]
    def tick():
        try:
            if data.get('manager_stage')!=state['step']:
                data['manager_stage']=state['step'];checkpoint()
            need(time.monotonic()-state['start']<175,'manager-failed')
            if state['step'] in ('portable-open','portable-cancel','portable-open-again','portable-confirm','portable-removed'):
                bound=package_window(portable['app_id']);diag=data.setdefault('manager_diagnostics',{})
                diag['last_phase']=state['step'];diag['matching_processes']=package_process_count(portable['app_id']);diag['exact_owned_window']=bool(bound)
                if not bound:
                    checkpoint();return True
                previous=state.get('package_identity')
                need(previous in (None,bound['identity']),'manager-failed');state['package_identity']=bound['identity'];diag['owned_window_identity']=bound['identity']
                wid=bound['wid']
                if active_window()!=wid:activate(wid)
                if 'portable-manager-open' not in data['screenshots']:screen('portable-manager-open')
                if state['step']=='portable-open':
                    if time.monotonic()<state.get('next_probe',0):return True
                    state['next_probe']=time.monotonic()+1
                    context=management_context(bound,('QA19 Portable','AppImage'))
                    if not context:return True
                    diag['manager_context']=context
                    selected=manager_control(bound,'卸载…','portable-manager')
                    if not selected:return True
                    diag['open_method']=selected;state['step']='portable-cancel';checkpoint();return True
                if state['step']=='portable-cancel':
                    verify_portable_retained()
                    context=management_context(bound,('移除这个应用','QA19 Portable','保留个人配置与原下载文件'))
                    if not context:return True
                    diag['cancel_context']=context
                    selected=manager_control(bound,'取消','portable-cancel')
                    if not selected:return True
                    diag['cancel_method']=selected;state['step']='portable-open-again';checkpoint();return True
                if state['step']=='portable-open-again':
                    verify_portable_retained()
                    context=management_context(bound,('QA19 Portable','AppImage'))
                    if not context:return True
                    diag['cancel_return_context']=context
                    selected=manager_control(bound,'卸载…','portable-cancel-return')
                    if not selected:return True
                    data['portable']['cancel_preserved']=True;data['portable']['cancel_exact_bytes_preserved']=True;diag['reopen_method']=selected;state['step']='portable-confirm';checkpoint();return True
                if state['step']=='portable-confirm':
                    context=management_context(bound,('移除这个应用','QA19 Portable','保留个人配置与原下载文件'))
                    if not context:return True
                    diag['confirm_context']=context
                    selected=manager_control(bound,'移除应用','portable-confirm')
                    if not selected:return True
                    diag['confirm_method']=selected;state['step']='portable-removed';checkpoint();return True
                if any(path.exists() or path.is_symlink() for path in map(Path,(portable['desktop_file'],portable['installed_file']))):return True
                need(portable_config.read_bytes()==CONTENT and digest(portable_source)==data['portable']['source_sha256'],'manager-failed')
                screen('portable-removed');data['portable'].update(removed=True,user_config_preserved=True)
                data['flags']['portable_management_lifecycle']=True;diag['completed']=True;checkpoint()
                wm_close(wid)
                w=main_window()
                need(w is not None,'manager-failed')
                state['visited']=True;w.close();return False
            w=main_window()
            if not w or not w.is_active():return True
            values=labels(w)
            if state['step']=='nav':
                rows=[x for x in ui['mapped'](w) if isinstance(x,Gtk.ListBoxRow) and getattr(x,'page_name',None)=='installed']
                if len(rows)!=1:return True
                data['store_first_window_ms']=round((time.monotonic()-state['start'])*1000)
                state.update(step='portable-find',nav_at=time.monotonic())
                need(rows[0].activate(),'manager-failed');return True
            if state['step']=='portable-find':
                rows=[x for x in ui['mapped'](w) if isinstance(x,Adw.ActionRow) and x.get_title()==portable['name']]
                if len(rows)!=1:return True
                need('本机托管文件' in rows[0].get_subtitle() and any('AppImage' in v for v in values) and button(rows[0],'管理'),'manager-failed')
                data['store_inventory_ms']=round((time.monotonic()-state['nav_at'])*1000);state['step']='portable-dispatch';return True
            if state['step']=='portable-dispatch':
                # Rebind the real row after asynchronous refresh, not a stale
                # widget reference. Continue only with the exact visible row.
                rows=[x for x in ui['mapped'](w) if isinstance(x,Adw.ActionRow) and x.get_title()==portable['name']]
                if len(rows)!=1:return True
                row=rows[0];b=button(row,'管理');need(b and '本机托管文件' in row.get_subtitle(),'manager-failed')
                info=scroll_management_row(w,row,b)
                if not info:return True
                data.setdefault('manager_diagnostics',{})['store_row']=info;checkpoint()
                if not info['visible']:return True
                need(info['selected_name']==portable['name'],'manager-failed')
                screen('portable-store-row');state['step']='portable-open';ui['activate'](b);return True
            return True
        except Exception as exc:
            errors.append(True);data['manager_error_class']=diagnostic_result(exc);checkpoint();safe_diagnostic_screen('manager-failure')
            w=main_window()
            if w:w.close()
            return False
    GLib.timeout_add(200,tick)
    sys.argv=[STORE]
    try:runpy.run_path(STORE,run_name='__main__')
    except SystemExit as exc:need(exc.code==0,'manager-failed')
    need(state['visited'] and not errors and no_audit() and pkgstate()=='installed 1.0 amd64','manager-failed')
    need(portable is not None and data.get('flags',{}).get('portable_management_lifecycle') is True,'manager-failed')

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

def window_identity(wid,needle):
    # Bind real window to the same ordinary user's process and its kernel
    # starttime, not the mutable title after switching/editing a document.
    if not str(wid).isdigit():return None
    try:
        pid=command('xdotool','getwindowpid',str(wid),limit=3)
        if not pid.isdigit():return None
        p=PROC/pid;raw=p.joinpath('stat').read_text()
        start=raw.rsplit(')',1)[1].split()[19]
        if not start.isdigit() or p.stat().st_uid!=UID or needle not in p.joinpath('cmdline').read_bytes():return None
        visible=command('xdotool','search','--onlyvisible','--pid',pid,allowed=(0,1),limit=3).splitlines()
        if str(wid) not in visible:return None
        # No raw cmdlines, actual user content or arbitrary title logged.
        return hashlib.sha256(f'{UID}:{pid}:{start}:{wid}'.encode()).hexdigest()
    except (OSError,RuntimeError,ValueError,IndexError,subprocess.SubprocessError):return None


def workload_phase(name,**details):
    data['workload_progress']=name
    row=data.setdefault('workload_steps',{})
    row.update(details);row['phase']=name;checkpoint()


def observe_content(wid,phrases,shot):
    # First the real owned accessibility tree, then actual window screenshot
    # with strict known synthetic heading/paragraph. Filename alone is not
    # document content. Do not use arbitrary UI text or save OCR raw text.
    try:
        if any(content_visible(wid,p) for p in phrases):
            screen(shot);return 'atspi'
    except Exception:pass
    activate(wid);screen(shot)
    img=CACHE/('ming-qa-feedback19-'+shot+'.png')
    text=command('tesseract',str(img),'stdout','-l','chi_sim+eng','--psm','11',limit=10)
    clean=lambda value:re.sub(r'\s+','',value)
    return 'ocr' if any(clean(p) in clean(text) for p in phrases) else None


def observe_native_writer(writer,recheck,work,sha):
    # Never dismiss/enable the delayed macro warning. Wait for the real
    # owned window to show it, then prove stable same-position document pixels.
    wid=writer['wid']
    def frame():
        if recheck()!=writer or active_window()!=wid or digest(work)!=sha:return None
        return visual.writer_frame_from_xwininfo(command('xwininfo','-id',wid,'-stats',limit=4))
    def ocr(png,language,psm):
        need((language,psm) in (('chi_sim+eng',6),('chi_sim',7)),'workload-failed')
        cp=subprocess.run(['tesseract','stdin','stdout','-l',language,'--psm',str(psm)],input=png,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=20)
        need(cp.returncode==0,'workload-failed');return cp.stdout.decode('utf-8')
    with tempfile.TemporaryDirectory(prefix='ming-qa-writer-',dir=CACHE) as tmp:
        f=frame();need(f is not None,'workload-failed');started=time.monotonic();deadline=started+15
        prev=None;pair=None;before_warning=False
        for n in range(18):
            need(frame()==f and time.monotonic()<deadline,'workload-failed')
            shot=Path(tmp)/('probe-'+str(n)+'.png');ready();command('scrot',str(shot))
            q=visual.writer_warning_region(shot,f);need(q is not None,'workload-failed')
            workload_phase('observe-native-document',writer_warning_probe={'frame':f,'region':q,'attempt':n+1})
            if q['warning_band'] is None:
                need(prev is None,'workload-failed') # warning must not disappear
                if not before_warning:saved_screen('workload-doc-before-warning',shot);before_warning=True
                time.sleep(.45);continue
            if prev is None:prev=shot;time.sleep(.6);continue
            # After the warning is visible in both frames, any instability
            # other than the strictly bounded caret edge is a genuine reject.
            need(visual.writer_warned_stable(prev,shot,f),'workload-failed');pair=(prev,shot);break
        need(pair is not None and time.monotonic()<deadline,'workload-failed')
        before,after=pair;waited=round((time.monotonic()-started)*1000)
        saved_screen('workload-doc-preflight',before);saved_screen('workload-doc-preflight-recheck',after)
        pa=visual.writer_warned_content_proof(before,f,ocr);pb=visual.writer_warned_content_proof(after,f,ocr)
        need(pa and pb and frame()==f,'workload-failed')
        final=Path(tmp)/'final.png';ready();command('scrot',str(final));saved_screen('workload-doc-preflight-final',final)
        need(visual.writer_warned_stable(after,final,f) and frame()==f,'workload-failed')
        proof=dict(first=pa,second=pb,frame=f,owner=writer['identity'],working_sha256=sha,
                   before_sha=digest(before),after_sha=digest(after),final_sha=digest(final),stable=True,
                   wait_elapsed_ms=waited,before_warning_observed=before_warning)
        workload_phase('observe-native-document',writer_visual_proof=proof)
        return 'owned-writer-warning-body-dual-exact'


def workload():
    ready();data['idle_before_workload']=mem();workload_phase('prepare-files',manager_residual_window=bool(portable is not None and package_window(portable['app_id'])))
    folder=HOME/'QA19-本地办公';folder.mkdir(mode=0o700)
    doc=folder/'合成中文工作稿.docx'
    import docx
    D=docx.Document()
    D.add_heading('铭 OS 27 中文日常办公验收',0)
    for i in range(80):D.add_paragraph(f'第{i+1}段：本地合成文字，仅用于检验浏览器与文档同时运行。')
    D.save(doc);dh=digest(doc)
    page=folder/'合成网页.html'
    page.write_text('<!doctype html><meta charset=utf-8><title>Ming QA Local 19</title><h1>本地中文页面</h1>'+('<p>离线阅读与办公测试。</p>'*100),encoding='utf-8');ph=digest(page)
    workload_phase('launchers',docx_sha256=dh,page_sha256=ph)
    br=Gio.DesktopAppInfo.new('ming-browser.desktop');pap=Gio.DesktopAppInfo.new('papyrus-workbench.desktop')
    need(br is not None and pap is not None,'workload-failed')
    start=time.monotonic();workload_phase('launch-browser')
    need(br.launch_uris([page.as_uri()],None),'workload-failed')
    workload_phase('wait-browser-window')
    bw=wait(lambda:owned_window('Ming QA Local 19',b'firefox'),55)
    browser_ms=round((time.monotonic()-start)*1000);bid=window_identity(bw,b'firefox');need(bid,'workload-failed')
    workload_phase('observe-browser-content',browser_identity=bid,browser_open_ms=browser_ms)
    browser_content=observe_content(bw,('本地中文页面','离线阅读与办公测试'),'workload-browser-preflight')
    need(browser_content,'workload-failed')
    workload_phase('launch-papyrus',browser_content=browser_content)
    # Papyrus opens an actual workbench plus FileDesk and hands only a private
    # work copy to LibreOffice. The old generic ^Papyrus single-window wait
    # could never distinguish the two legitimate Papyrus windows.
    xdg=Path(os.environ.get('XDG_DATA_HOME') or HOME/'.local/share')
    need(xdg.is_absolute() and xdg.is_relative_to(HOME) and xdg.resolve()==xdg,'workload-failed')
    library=xdg/'ming-papyrus';root=library/'documents';profile=library/'office-profile'
    previous={p.name for p in root.iterdir()} if root.is_dir() and root.resolve()==root else set()
    start=time.monotonic()
    old_umask=os.umask(0o002)
    try:need(pap.launch([Gio.File.new_for_path(str(doc))],None),'workload-failed')
    finally:os.umask(old_umask)
    workload_phase('wait-papyrus-main-and-filedesk')
    def papyrus_window(title):
        ms=live_owned_windows(lambda t,args:visual.norm(t)==visual.norm(title) and any(args[i:i+2]==[b'-m',b'workbench'] for i in range(len(args)-1)))
        return ms[0] if len(ms)==1 else None
    main=wait(lambda:papyrus_window('Papyrus · 文档工作台'),40)
    desk=wait(lambda:papyrus_window('Papyrus · 本地办公文件'),40)
    need(main['pid']==desk['pid'] and main['wid']!=desk['wid'] and main['identity']!=desk['identity'],'workload-failed')
    mode=re.search(r'(?m)^Umask:\s+([0-7]{4})$',(PROC/main['pid']/'status').read_text())
    need(mode and mode.group(1)=='0002','workload-failed')
    workload_phase('papyrus-copy-record',papyrus_main_identity=main['identity'],papyrus_desk_identity=desk['identity'],documents_relative=str(root.relative_to(HOME)),papyrus_process_umask='0002')
    def copy_or_probe():
        result=visual.papyrus_copy_record(HOME,root,previous,doc,dh,UID)
        probe=visual.papyrus_copy_probe(HOME,root,previous,doc,dh,UID)
        if data['workload_steps'].get('copy_probe')!=probe:workload_phase('papyrus-copy-record',copy_probe=probe)
        return result
    copy=wait(copy_or_probe,35)
    data['workload_copy']=copy;work=visual.papyrus_safe_path(copy['working_relative'],HOME,'working_relative');need(work is not None,'workload-failed');checkpoint()
    workload_phase('wait-native-writer')
    def writer_window():
        ms=live_owned_windows(lambda title,args:visual.writer_match(title,args,work,profile))
        return ms[0] if len(ms)==1 else None
    writer=wait(writer_window,55);pw=writer['wid'];pid=writer['identity'];need(pid not in (bid,main['identity'],desk['identity']),'workload-failed')
    papyrus_ms=round((time.monotonic()-start)*1000)
    workload_phase('observe-papyrus-filedesk',writer_identity=pid,papyrus_open_or_preview_ms=papyrus_ms)
    activate(main['wid']);screen('workload-papyrus-main')
    activate(desk['wid'])
    desk_content=observe_content(desk['wid'],(work.name,),'workload-papyrus-desk')
    need(desk_content,'workload-failed')
    workload_phase('observe-native-document',filedesk_content=desk_content,editor='LibreOffice Writer',papyrus_identity=pid)
    activate(pw)
    doc_content=observe_native_writer(writer,writer_window,work,dh)
    need(doc_content and digest(doc)==dh and visual.papyrus_copy_record(HOME,root,previous,doc,dh,UID)==copy,'workload-failed')
    workload_phase('sample-60s',document_content=doc_content)
    samples=[];latencies=[];sample_elapsed=[];began=time.monotonic();deadline=began+60
    while time.monotonic()<deadline:
        i=len(samples);workload_phase('sample-check-browser',sample_index=i)
        need(window_identity(bw,b'firefox')==bid,'workload-failed')
        workload_phase('sample-check-papyrus',sample_index=i)
        need(writer_window()==writer and papyrus_window('Papyrus · 本地办公文件')==desk and papyrus_window('Papyrus · 文档工作台')==main,'workload-failed')
        workload_phase('sample-activate-browser',sample_index=i)
        a=activate(bw);workload_phase('sample-activate-papyrus',sample_index=i,browser_activation_ms=a)
        b=activate(pw);workload_phase('sample-memory',sample_index=i,papyrus_activation_ms=b)
        sample=mem();latencies.extend([a,b]);samples.append(sample);sample_elapsed.append(round((time.monotonic()-began)*1000))
        data['workload_partial']={'ram':samples,'window_activation_ms':latencies,'elapsed_ms':sample_elapsed};checkpoint()
        time.sleep(min(4.6,max(0,deadline-time.monotonic())))
    elapsed=round((time.monotonic()-began)*1000)
    workload_phase('verify-originals',elapsed_ms=elapsed)
    need(elapsed>=60000 and len(samples)>=8 and no_audit() and digest(doc)==dh and digest(page)==ph,'workload-failed')
    workload_phase('final-browser');activate(bw);screen('workload-browser')
    workload_phase('final-papyrus');activate(pw);screen('workload')
    # Close only the exact user-owned windows we opened, never arbitrary apps.
    workload_phase('close-owned-windows')
    need(writer_window()==writer and window_identity(bw,b'firefox')==bid and papyrus_window('Papyrus · 本地办公文件')==desk and papyrus_window('Papyrus · 文档工作台')==main,'workload-failed')
    wm_close(pw);wm_close(bw)
    need(papyrus_window('Papyrus · 本地办公文件')==desk,'workload-failed');wm_close(desk['wid'])
    need(papyrus_window('Papyrus · 文档工作台')==main,'workload-failed');wm_close(main['wid'])
    need(digest(doc)==dh and digest(page)==ph and visual.papyrus_copy_record(HOME,root,previous,doc,dh,UID)==copy,'workload-failed')
    data['workload']={'duration_s':60,'elapsed_ms':elapsed,'browser_open_ms':browser_ms,'papyrus_open_or_preview_ms':papyrus_ms,
                      'ram':samples,'window_activation_ms':latencies,'sample_elapsed_ms':sample_elapsed,'offline':True,'original_docx_unchanged':True,
                      'input_to_frame_measured':False,'document_content_observed':True,'browser_content_observed':True,
                      'browser_identity':bid,'papyrus_identity':pid,'papyrus_main_identity':main['identity'],'papyrus_desk_identity':desk['identity'],'editor_identity':pid,'editor':'LibreOffice Writer','filedesk_copy_observed':True,'working_copy_sha256':dh,'docx_sha256':dh,'page_sha256':ph,'both_windows_closed':True,'papyrus_windows_closed':True}
    data['flags']['dual_workload']=True;workload_phase('complete')


def execute_stage(name,fn):
    stage_receipt(data['stages'],name,'running');checkpoint()
    try:fn();stage_receipt(data['stages'],name,'passed')
    except Exception as exc:
        data['failures'][name]=diagnostic_result(exc);stage_receipt(data['stages'],name,'failed')
        if name=='workload':safe_diagnostic_screen('workload-failure')
        if name=='manager' and portable is not None:
            # Preserve the recorded failure, close only the exact QA-owned
            # child dialog if it was left open, so workload can still run.
            try:
                bound=package_window(portable['app_id'])
                if bound:wm_close(bound['wid'])
                data.setdefault('manager_diagnostics',{})['failure_cleanup_window_closed']=package_window(portable['app_id']) is None
            except Exception:data.setdefault('manager_diagnostics',{})['failure_cleanup_window_closed']=False
        if name=='portable':data.setdefault('portable_progress',{})['failure_class']=diagnostic_result(exc)
        if name=='workload':data.setdefault('workload_steps',{})['failure_class']=diagnostic_result(exc)
        checkpoint()
        try:
            if not owner['focused_agent']():command('xdotool','key','Escape')
        except Exception:pass
    mark(name)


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
    manifest=load_remaining_ready(READY,HOME,0)
    client_phase('ready','session')
    time.sleep(3);ready()
    data['desktop_idle']=mem();mark('session');client_phase('session')
    need(manifest=={'workload_fixture':True,'source_commit':SOURCE} and pkgstate()=='absent','fixture')
    execute_stage('workload',workload)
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
