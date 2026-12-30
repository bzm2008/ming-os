"""Only immutable candidate21, bounded synthetic test objects and evidence."""
import hashlib
import io
import json
import os
import stat
from pathlib import Path
import re
from zipfile import ZipFile, BadZipFile
SOURCE='e3501aef77d875a821be303857087dfcc8965f16'
RUN='52762630776'
ISO_SHA='6bba8009167d08dccd5dbf487a099a684f288ea7af5e168b9235628b870acfc8'
ISO_BYTES=1837950976
MIB=1024**2
APP='ming-qa-remaining21'
VERSION='1.0'
TITLE='00 Ming QA small local'
FAT_UUID='194B-0019'
FAT='/mnt/ming-qa19-fat'
ROOT='/usr/local/lib/ming-qa-feedback19'
OUT='/var/lib/ming-qa-feedback19'
DMI='MingQAFeedback19'
# The Q35 pcie.0 root bus is not a hotplug bus. Match the existing
# storage_replacement QA's pre-allocated real root-port pattern.
PORTS={'qa-fat':('qa-fat-port',28,8,'MingQAFat19')}
EVENTS=('session','desktop','files','fat','portable','manager','workload','done')
REMAIN_STAGES=EVENTS[1:-1]
BUDGETS={'session':90,'desktop':130,'files':155,'fat':155,'portable':110,'manager':210,'workload':300,'done':25}
CHECKPOINT='ming-qa-feedback19-partial.json'
STAGE_STATES=('running','passed','failed')

def stage_receipt(previous,stage,status):
    need(stage in REMAIN_STAGES and status in STAGE_STATES,'fixture')
    old=previous.get(stage)
    need((status=='running' and old is None) or (status!='running' and old=='running'),'fixture')
    previous[stage]=status
ERRORS=('identity','fixture','office-failed','review-failed','authorize-failed','install-failed','manager-failed','workload-failed','unexpected')
OFFICE_LOCATIONS=('desktop','files','fat')
OFFICE_ACTIONS=('docx','xlsx','pptx','docx-repeat')
MAIN_SHOTS=('desktop-office','files-office','fat-office','manager','manager-detail','portable-manager','portable-cancel','workload-browser','workload')
SHOTS=MAIN_SHOTS+tuple(f'{loc}-{action}-{phase}' for loc in OFFICE_LOCATIONS for action in OFFICE_ACTIONS
    for phase in ('before','menu','confirm','postclick','result','failure'))+tuple(f'{loc}-failure' for loc in OFFICE_LOCATIONS)+('workload-failure','workload-doc-preflight','workload-browser-preflight','portable-store-row','portable-manager-open','portable-cancel-return','portable-confirm','portable-removed','manager-failure','workload-papyrus-desk','workload-papyrus-main')

MAIN={'docx':'word/document.xml','xlsx':'xl/workbook.xml','pptx':'ppt/presentation.xml'}
LABELS={'docx':'新建 Word 文档','xlsx':'新建 Excel 表格','pptx':'新建 PowerPoint 演示文稿'}
STEMS={'docx':'新建文档','xlsx':'新建表格','pptx':'新建演示文稿'}
PROGRAM='/usr/bin/'+APP
DESKTOP='/usr/share/applications/'+APP+'.desktop'
CONTENT=b'Ming QA large document synthetic file\n'
PAYLOAD='/usr/share/'+APP+'/sample.bin'
STORE='/usr/local/bin/ming-store'
INSTALLER='/usr/local/sbin/ming-package-installer'
SHA=re.compile('[0-9a-f]{64}')

def need(ok, stage):
    if not ok: raise RuntimeError(stage)

def wire_ready(path):
    # Keep the address as the str required by socket.bind/sendto, but
    # inspect it using pathlib. Merely having a regular file is not readiness.
    need(isinstance(path,str),'fixture')
    socket_path=Path(path)
    return not socket_path.is_symlink() and socket_path.is_socket()

def port_args():
    rows=[]
    for bus,chassis,slot,_ in PORTS.values():
        rows.extend(['-device','pcie-root-port,id=%s,chassis=%d,slot=%d' % (bus,chassis,slot)])
    return rows

def attach_args(name,serial):
    need(name in PORTS and PORTS[name][3]==serial,'fixture')
    return dict(driver='virtio-blk-pci',drive=name,id=name,serial=serial,bus=PORTS[name][0])

def qmp_class(exc):
    # Only fixed diagnostic categories; QMP descriptions may include paths.
    row=exc.args[0] if exc.args and isinstance(exc.args[0],dict) else {}
    kind=row.get('class','unknown')
    if kind not in ('GenericError','DeviceNotFound','CommandNotFound','DeviceInUse','InvalidParameter','unknown'):
        kind='other'
    text=str(row.get('desc','')).casefold()
    reason=next((key for key in ('hotplug','bus','device','node','permission','format') if key in text),'other')
    return dict(error_class=kind,reason=reason)


# Independent, finite diagnostic channel. It never authorizes input or marks
# an application/fixture test successful. No arbitrary exception strings.
DIAGNOSTIC_PHASES={'setup':('identity','package','devices','mounts','space','ready'),
                   'relay':('identity','wire','first-message'),
                   'client':('identity','imports','helpers','bus','wait-ready','ready','session')}
DIAGNOSTIC_RESULTS=('ok','RuntimeError','OSError','FileNotFoundError','PermissionError','ImportError','ModuleNotFoundError',
                    'ValueError','KeyError','TypeError','AttributeError','TimeoutError','CalledProcessError','TimeoutExpired','other')

def diagnostic_result(exc):
    kind=type(exc).__name__
    return kind if kind in DIAGNOSTIC_RESULTS and kind!='ok' else 'other'

def diagnostic_fields(component,stage,result):
    need(component in DIAGNOSTIC_PHASES and stage in DIAGNOSTIC_PHASES[component]
         and result in DIAGNOSTIC_RESULTS,'invalid diagnostic')
    return dict(component=component,stage=stage,result=result)

def serial_diagnostics(raw):
    found=re.findall(rb'MING_FB_DIAG:([^;\r\n]{1,180});',raw)
    need(len(found)<=24,'invalid diagnostic')
    rows=[]
    for record in found:
        fields=record.decode('ascii').split(':')
        need(len(fields)==3 and fields[0] in ('setup','relay'),'invalid diagnostic')
        row=diagnostic_fields(*fields)
        need(not any((x['component'],x['stage'])==(row['component'],row['stage']) for x in rows),'invalid diagnostic')
        rows.append(row)
    return rows

def client_diagnostics(raw):
    need(0<len(raw)<=2048,'invalid diagnostic')
    rows=[]
    for record in raw.decode('ascii').splitlines():
        fields=record.split(':')
        need(len(fields)==2,'invalid diagnostic')
        row=diagnostic_fields('client',*fields)
        del row['component']
        need(len(rows)<len(DIAGNOSTIC_PHASES['client']) and row['stage'] not in {previous['stage'] for previous in rows},'invalid diagnostic')
        rows.append(row)
    return rows

def serial_diag(component,stage,result='ok'):
    diagnostic_fields(component,stage,result)
    print('MING_FB_DIAG:'+component+':'+stage+':'+result+';',flush=True)

def pin(text):
    need(text.rstrip('\n')==f'{RUN} {SOURCE} {ISO_SHA} {ISO_BYTES}' and text.count('\n')<=1,'identity')
    return RUN,SOURCE,ISO_SHA,str(ISO_BYTES)


def remaining_manifest(obj,*,home_dev=None,fat_dev=None,fat_mounted=None):
    # Single shared writer/reader schema. Host offline readback validates the
    # exact fields; guest/root additionally check real mounted FAT st_dev.
    need(type(obj) is dict and set(obj)=={'tiny_archive_sha256','tiny_archive_bytes','fat_dev','fixture_preinstalled'},'fixture')
    need(type(obj['tiny_archive_sha256']) is str and SHA.fullmatch(obj['tiny_archive_sha256'])
         and type(obj['tiny_archive_bytes']) is int and 0<obj['tiny_archive_bytes']<64*1024
         and type(obj['fat_dev']) is int and obj['fat_dev']>0 and obj['fixture_preinstalled'] is True,'fixture')
    if any(x is not None for x in (home_dev,fat_dev,fat_mounted)):
        need(type(home_dev) is int and home_dev>0 and type(fat_dev) is int
             and fat_dev==obj['fat_dev']!=home_dev and fat_mounted is True,'fixture')
    return obj


def load_remaining_ready(path,home,fat,owner_uid):
    path,home,fat=map(Path,(path,home,fat))
    info=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(info.st_mode) and info.st_uid==owner_uid
         and info.st_nlink==1 and not info.st_mode&0o022 and 0<info.st_size<=4096
         and home.resolve()==home and fat.resolve()==fat and home.is_dir() and fat.is_dir(),'fixture')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        now=os.fstat(f.fileno())
        need((now.st_dev,now.st_ino)==(info.st_dev,info.st_ino),'fixture')
        raw=f.read(4097)
    need(len(raw)<=4096,'fixture')
    return remaining_manifest(json.loads(raw),home_dev=home.stat().st_dev,
                              fat_dev=fat.stat().st_dev,fat_mounted=fat.is_mount())


def write_checkpoint(path,obj,uid):
    # All data are synthetic. Preserve the previous receipt on serialization,
    # size or write error, and never follow a pre-existing scratch symlink.
    path=Path(path);parent=path.parent;tmp=path.with_suffix('.tmp')
    need(parent.resolve()==parent and parent.stat().st_uid==uid and
         (not path.exists() or (not path.is_symlink() and path.is_file() and path.stat().st_uid==uid)),'identity')
    raw=(json.dumps(obj,ensure_ascii=False)+'\n').encode('utf-8')
    need(0<len(raw)<=131072,'fixture')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(raw);f.flush();os.fsync(f.fileno())
        tmp.replace(path)
        d=os.open(parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(d)
        finally:os.close(d)
    finally:
        # Only the temp created by our successful O_EXCL may be removed.
        if tmp.exists():tmp.unlink()


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024**2),b''): h.update(b)
    return h.hexdigest()

def office(data,kind):
    need(kind in MAIN and 0<len(data)<=128*1024,'office-failed')
    with ZipFile(io.BytesIO(data)) as z:
        members=z.infolist(); names={i.filename for i in members}
        need(len(members)<=256 and len(names)==len(members) and sum(i.file_size for i in members)<=2*MIB
             and {'[Content_Types].xml',MAIN[kind]}<=names and not any('vbaproject' in i.lower() for i in names)
             and z.testzip() is None,'office-failed')
    return hashlib.sha256(data).hexdigest()

def template_receipt(directory,owner=0):
    """Inspect actual installed templates as the ordinary user, not a mocked label."""
    d=Path(directory);info=d.lstat()
    result={'root_mode':stat.S_IMODE(info.st_mode),'root_uid':info.st_uid,'root_dev':info.st_dev,
            'root_safe':d.resolve()==d and stat.S_ISDIR(info.st_mode) and info.st_uid==owner and not info.st_mode&0o022,
            'templates':{}}
    for kind in MAIN:
        p=d/('blank.'+kind)
        try:
            f=p.lstat();row={'mode':stat.S_IMODE(f.st_mode),'uid':f.st_uid,'device':f.st_dev,'bytes':f.st_size}
            safe=stat.S_ISREG(f.st_mode) and f.st_uid==owner and not f.st_mode&0o022 and f.st_nlink==1 and 0<f.st_size<=128*1024
            if safe and p.resolve()==p:
                row['sha256']=office(p.read_bytes(),kind)
            row['safe']=bool(safe and 'sha256' in row)
        except (OSError,RuntimeError,ValueError,BadZipFile) as exc:
            row={'safe':False,'error':diagnostic_result(exc)}
        result['templates'][kind]=row
    return result


def fixture_directory_receipt(path,uid):
    d=Path(path);info=d.lstat();v=os.statvfs(d)
    return {'uid':info.st_uid,'mode':stat.S_IMODE(info.st_mode),'device':info.st_dev,
            'free_bytes':v.f_bavail*(v.f_frsize or v.f_bsize),
            'safe':d.resolve()==d and stat.S_ISDIR(info.st_mode) and info.st_uid==uid and os.access(d,os.W_OK|os.X_OK)}


def probe_directory_write(path,uid):
    # A tiny independent safety probe only, NOT a successful right-click.
    d=Path(path);need(fixture_directory_receipt(d,uid)['safe'],'office-failed')
    parent=os.open(d,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    name='.ming-qa22-write-probe';fd=None
    try:
        fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
        try:
            body=b'ming synthetic directory probe\n';n=os.write(fd,body);os.fsync(fd)
            f=os.fstat(fd);need(n==len(body) and f.st_uid==uid and f.st_dev==d.stat().st_dev and f.st_nlink==1,'office-failed')
        finally:os.close(fd)
        os.unlink(name,dir_fd=parent);fd=None
        return True
    finally:
        if fd is not None:
            # This name was created by our successful O_EXCL in the isolated directory.
            try:os.unlink(name,dir_fd=parent)
            except FileNotFoundError:pass
        os.close(parent)


def office_snapshot(path):
    # Never enumerate/copy arbitrary user data: only fixed test document names,
    # duplicates and bounded temp-file count, on synthetic disposable folders.
    d=Path(path);need(d.is_dir() and d.resolve()==d,'office-failed')
    names={STEMS[k]+suffix+'.'+k for k in MAIN for suffix in ('',' (2)')}
    rows={}
    for name in sorted(names):
        p=d/name
        if not p.exists() and not p.is_symlink():continue
        st=p.lstat();safe=stat.S_ISREG(st.st_mode) and st.st_nlink==1 and 0<st.st_size<=128*1024 and p.resolve()==p
        row={'safe':bool(safe),'bytes':st.st_size,'device':st.st_dev,'uid':st.st_uid,'mode':stat.S_IMODE(st.st_mode)}
        if safe:
            row['sha256']=digest(p)
            try:row['format_ok']=office(p.read_bytes(),p.suffix[1:])==row['sha256']
            except (OSError,ValueError,RuntimeError,BadZipFile):row['format_ok']=False
        rows[name]=row
    return {'files':rows,'temp_count':sum(1 for _ in d.glob('.ming-office-*'))}


def safe_download_directory(raw,home,uid):
    # Use actual owned XDG_DOWNLOAD_DIR when available; otherwise a named
    # synthetic folder created by this test, not a claim about user Downloads.
    home=Path(home);path=Path(raw) if raw else None
    if path is not None and path.is_absolute() and path!=home and path.is_relative_to(home):
        if path.is_dir() and path.resolve()==path and path.stat().st_uid==uid and os.access(path,os.W_OK|os.X_OK):
            return path,'xdg'
    fallback=home/'QA22-本地下载'
    need(not fallback.exists() and not fallback.is_symlink(),'fixture')
    fallback.mkdir(mode=0o700)
    need(fallback.resolve()==fallback and fallback.stat().st_uid==uid,'fixture')
    return fallback,'synthetic-fallback'


def checked_relative(raw,home):
    # Both host post-shutdown and guest must authorize exact original test
    # payload, whether XDG localized or in the explicit fallback.
    rel=Path(raw)
    need(not rel.is_absolute() and len(rel.parts)>=2 and not any(x in ('','..','.') for x in rel.parts)
         and rel.name=='QA19 Portable.AppImage','manager-failed')
    return Path(home)/rel

def pkgstate():
    import subprocess
    cp=subprocess.run(['/usr/bin/dpkg-query','-W','-f=${db:Status-Status} ${Version} ${Architecture}',APP],
                      stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,universal_newlines=True,timeout=5)
    return cp.stdout.strip() if cp.returncode==0 else 'absent'

def no_audit():
    import subprocess
    cp=subprocess.run(['/usr/bin/dpkg','--audit'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10)
    return cp.returncode==0 and not cp.stdout

def read_mem(mem,psi=''):
    fields={}
    for line in mem.splitlines():
        m=re.fullmatch(r'(MemAvailable|MemTotal|SwapTotal|SwapFree):\s+(\d+) kB',line)
        if m: fields[m.group(1)]=int(m.group(2))*1024
    need(set(fields)=={'MemAvailable','MemTotal','SwapTotal','SwapFree'} and 0<fields['MemAvailable']<=fields['MemTotal'] and 0<=fields['SwapFree']<=fields['SwapTotal'],'workload-failed')
    delta={k:float(v) for k,v in re.findall(r'(?m)^(some|full) avg10=([\d.]+)',psi)}
    need(not any(v<0 or v>100 for v in delta.values()),'workload-failed')
    return dict(available=fields['MemAvailable'],total=fields['MemTotal'],swap_used=fields['SwapTotal']-fields['SwapFree'],psi_avg10=delta)
