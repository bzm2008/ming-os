"""Only immutable candidate21, bounded synthetic test objects and evidence."""
import hashlib
import io
import json
from pathlib import Path
import re
from zipfile import ZipFile
SOURCE='88076bee2dadcfba1982806bf683d6c0692c1ca5'
RUN='52740452920'
MIB=1024**2
ARCHIVE=160*MIB
APP='ming-qa-remaining21'
VERSION='1.0'
TITLE='00 Ming QA small local'
DATA_UUID='1e6ae5a9-aba4-4bed-8883-346a74186c19'
FAT_UUID='194B-0019'
DATA='/mnt/ming-storage/'+DATA_UUID
FAT='/mnt/ming-qa19-fat'
ROOT='/usr/local/lib/ming-qa-feedback19'
OUT='/var/lib/ming-qa-feedback19'
DMI='MingQAFeedback19'
# The Q35 pcie.0 root bus is not a hotplug bus. Match the existing
# storage_replacement QA's pre-allocated real root-port pattern.
PORTS={'qa-data':('qa-data-port',27,7,'MingQAData19'), 'qa-fat':('qa-fat-port',28,8,'MingQAFat19')}
EVENTS=('session','desktop','files','fat','portable','manager','workload','done')
REMAIN_STAGES=EVENTS[1:-1]
BUDGETS={'session':80,'desktop':85,'files':85,'fat':95,'portable':100,'manager':210,'workload':280,'done':25}
CHECKPOINT='ming-qa-feedback19-partial.json'
STAGE_STATES=('running','passed','failed')

def stage_receipt(previous,stage,status):
    need(stage in REMAIN_STAGES and status in STAGE_STATES,'fixture')
    old=previous.get(stage)
    need((status=='running' and old is None) or (status!='running' and old=='running'),'fixture')
    previous[stage]=status
ERRORS=('identity','fixture','office-failed','review-failed','authorize-failed','install-failed','manager-failed','workload-failed','unexpected')
SHOTS=('desktop-office','files-office','fat-office','negative-refused','before-install','installed','manager','manager-detail','portable-manager','portable-cancel','workload-browser','workload')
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
    require=re.fullmatch(r'([1-9][0-9]{5,15}) ([a-f0-9]{40}) ([a-f0-9]{64}) ([1-9][0-9]{8,9})\n?',text)
    need(require and require.group(1)==RUN and require.group(2)==SOURCE and 1024**3<int(require.group(4))<4*1024**3,'identity')
    return require.groups()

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

def bounded_progress(obj):
    need(type(obj) is dict and set(obj)=={'path_kind','max_bytes','mount_id','device','mode','clean','caps','fixture_sha256'},'fixture')
    need(obj['path_kind']=='approved-data' and ARCHIVE<=obj['max_bytes']<=ARCHIVE+2*MIB
         and type(obj['mount_id']) is int and obj['mount_id']>0 and type(obj['device']) is int and obj['device']>0
         and obj['mode']==0o600 and obj['clean'] is True and SHA.fullmatch(obj['fixture_sha256'])
         and set(obj['caps'])=={'cache','tmp','data'} and all(type(v) is int and v>=0 for v in obj['caps'].values())
         and obj['caps']['cache']<ARCHIVE+64*MIB and obj['caps']['tmp']<ARCHIVE+64*MIB
         and obj['caps']['data']>=ARCHIVE+64*MIB,'fixture')
    return obj
