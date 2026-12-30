"""Root fixture setup/observer in one guarded disposable guest; no product replacement."""
import json, os, pwd, random, stat, subprocess, sys, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from case import *

HOME=Path('/home/mingtester')
LAB=Path(OUT)
DMI_PATH=Path('/sys/class/dmi/id')
ROOT_PATH=Path(ROOT)
CACHE=HOME/'.cache'
REPORT=CACHE/'ming-qa-feedback19.json'
READY=LAB/'ready.json'
MARKER=LAB/'root-observation.json'
ENROLL=CACHE/'ming-qa-feedback19-enroll'
ENROLLED=LAB/'enrolled'
CONF=Path('/etc/ming-os/storage27.json')
setup_stage='identity'

def setup_phase(done,next_stage=None):
    global setup_stage
    serial_diag('setup',done)
    if next_stage is not None:setup_stage=next_stage


def cmd(*a,timeout=25):
    return subprocess.check_output(a,stderr=subprocess.DEVNULL,timeout=timeout,universal_newlines=True).strip()

def guarded():
    obj=json.loads(Path('/etc/ming-os-build.json').read_text())
    p=pwd.getpwnam('mingtester')
    need(sys.platform=='linux' and sys.flags.isolated and os.geteuid()==0 and HOME==Path(p.pw_dir)
         and 1000<=p.pw_uid<60000 and Path(__file__).resolve()==ROOT_PATH/'setup.py'
         and (DMI_PATH/'sys_vendor').read_text().strip()=='QEMU' and (DMI_PATH/'product_name').read_text().strip()==DMI
         and set(os.listdir('/sys/class/net'))=={'lo'} and Path('/etc/ming-ota-slot').read_text().strip()=='A'
         and not Path('/run/live').exists() and obj['source_commit']==SOURCE and obj['version']=='27.0.0'
         and obj['profile']=='release-candidate' and obj['architecture']=='amd64'
         and obj['release_eligible'] is True and obj['xiahai_included'] is False,'identity')
    need(cmd('findmnt','-nro','SOURCE','-T','/').startswith('/dev/vda')
         and cmd('findmnt','-nro','SOURCE','-T','/home').startswith('/dev/vda'),'identity')
    return p

def safe_device(uuid,serial,length):
    by=Path('/dev/disk/by-uuid')/uuid
    end=time.monotonic()+35
    while not by.exists() and time.monotonic()<end:time.sleep(.1)
    target=by.resolve(strict=True)
    name=target.name
    need(target.parent==Path('/dev') and re.fullmatch('vd[b-z]',name)
         and stat.S_ISBLK(target.stat().st_mode) and (Path('/sys/class/block')/name/'serial').read_text().strip()==serial
         and int(cmd('blockdev','--getsize64',str(target)))==length,'fixture')
    need(not cmd('findmnt','-nro','SOURCE','-T','/').startswith(str(target)),'fixture')
    return str(target)

def fresh_json(path,obj,mode=0o644):
    with path.open('x') as f:
        json.dump(obj,f);f.flush();os.fsync(f.fileno())
    path.chmod(mode)

def create():
    user=guarded()
    setup_phase('identity','package')
    need(not LAB.exists() and not Path(DATA).exists() and not Path(FAT).exists(),'fixture')
    LAB.mkdir(mode=0o755)
    staging=LAB/'package'; (staging/'DEBIAN').mkdir(parents=True)
    (staging/'DEBIAN/control').write_text(f'Package: {APP}\nVersion: {VERSION}\nArchitecture: amd64\nInstalled-Size: {ARCHIVE//1024+16}\nMaintainer: Ming QA <qa@example.invalid>\nDescription: Synthetic offline space QA\n')
    for target,data,mode in ((PROGRAM,b'#!/bin/sh\nexit 0\n',0o755),
                             (DESKTOP,f'[Desktop Entry]\nType=Application\nName={TITLE}\nName[zh_CN]={TITLE}\nExec={PROGRAM}\nIcon=utilities-terminal\nCategories=Utility;\nTerminal=false\n'.encode(),0o644)):
        p=staging/target.lstrip('/');p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data);p.chmod(mode)
    payload=staging/PAYLOAD.lstrip('/');payload.parent.mkdir(parents=True)
    generator=random.Random(19)
    with payload.open('xb') as f:
        for _ in range(ARCHIVE//MIB):f.write(generator.randbytes(MIB))
    payload_digest=digest(payload)
    archive=LAB/'large.deb'
    cmd('dpkg-deb','--root-owner-group','-Znone','--build',str(staging),str(archive),timeout=75)
    need(ARCHIVE<archive.stat().st_size<ARCHIVE+2*MIB and cmd('dpkg-deb','-f',str(archive),'Package')==APP,'fixture')
    archive.chmod(0o644)
    setup_phase('package','devices')
    # QMP hotplugs only two fixed, synthetic files AFTER normal installation.
    data=safe_device(DATA_UUID,'MingQAData19',1024*MIB)
    fat=safe_device(FAT_UUID,'MingQAFat19',64*MIB)
    setup_phase('devices','mounts')
    Path(DATA).mkdir(parents=True,mode=0o755,exist_ok=False)
    Path(FAT).mkdir(mode=0o755)
    cmd('mount','-t','ext4','-o','rw,nosuid,nodev,noexec',data,DATA)
    cmd('mount','-t','vfat','-o',f'rw,nosuid,nodev,noexec,uid={user.pw_uid},gid={user.pw_gid},fmask=0077,dmask=0077',fat,FAT)
    need(Path(DATA).stat().st_uid==0 and Path(FAT).stat().st_uid==user.pw_uid,'fixture')
    directory=Path(DATA)/user.pw_name;directory.mkdir(mode=0o700);os.chown(directory,user.pw_uid,user.pw_gid)
    if CONF.exists():
        need(CONF.is_file() and CONF.resolve()==CONF and CONF.stat().st_uid==0 and not CONF.stat().st_mode&0o022 and
             json.loads(CONF.read_text()).get('joined')==[],'fixture')
        CONF.write_text(json.dumps({'joined':[]}))
    else:fresh_json(CONF,{'joined':[]})
    # Only dedicated test VM. Deliberately limit both root staging anchors,
    # leave real /, /var, /home and the sole approved external ext4 ample.
    setup_phase('mounts','space')
    cmd('mount','-t','tmpfs','-o','size=96m,mode=0755,nosuid,nodev','ming-qa19-cache','/var/cache')
    cmd('mount','-t','tmpfs','-o','size=96m,mode=1777,nosuid,nodev','ming-qa19-tmp','/var/tmp')
    apt=Path('/var/cache/apt/archives/partial');apt.mkdir(parents=True,mode=0o700)
    au=pwd.getpwnam('_apt');os.chown(apt,au.pw_uid,0)
    caps={k:free(p) for k,p in (('cache','/var/cache'),('tmp','/var/tmp'),('data',DATA))}
    need(caps['cache']<ARCHIVE+64*MIB and caps['tmp']<ARCHIVE+64*MIB and caps['data']>ARCHIVE+64*MIB,'fixture')
    fatdoc=Path(FAT)/'qa-office';fatdoc.mkdir()
    need(fatdoc.stat().st_uid==user.pw_uid,'fixture')
    manifest={'archive_bytes':archive.stat().st_size,'archive_sha256':digest(archive),'payload_sha256':payload_digest,
              'data_dev':Path(DATA).stat().st_dev,'fat_dev':Path(FAT).stat().st_dev,'caps':caps}
    setup_phase('space','ready')
    fresh_json(READY,manifest)
    setup_phase('ready')

def free(p):
    v=os.statvfs(p);return v.f_bavail*(v.f_frsize or v.f_bsize)

def roots():
    return (Path('/var/cache'),Path('/var/tmp'),Path(DATA))

def watch():
    user=guarded()
    obj=json.loads(READY.read_text())
    cap=obj['caps']
    seen=dict(path_kind='none',max_bytes=0,mount_id=0,device=0,mode=0,clean=False,caps=cap,fixture_sha256=obj['archive_sha256'])
    deadline=time.monotonic()+770
    finish=None
    while time.monotonic()<deadline:
        files=[]
        for root,label in zip(roots(),('cache','tmp','approved-data')):
            for p in root.glob('ming-install27-*-*/reviewed.deb'):
                try:
                    need(p.resolve()==p and p.parent.stat().st_uid==0 and not p.parent.stat().st_mode&0o077,'fixture')
                    info=p.stat()
                    need(stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_nlink==1,'fixture')
                    files.append(p)
                    if info.st_size>=seen['max_bytes']:
                        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
                        try:
                            rows=Path(f'/proc/self/fdinfo/{fd}').read_text()
                            mid=int(re.search(r'(?m)^mnt_id:\s*(\d+)',rows)[1])
                        finally:os.close(fd)
                        seen.update(path_kind=label,max_bytes=info.st_size,mount_id=mid,device=info.st_dev,mode=stat.S_IMODE(info.st_mode))
                except FileNotFoundError:pass
        if ENROLL.is_file() and not ENROLLED.exists():
            info=ENROLL.lstat()
            need(ENROLL.resolve()==ENROLL and info.st_uid==user.pw_uid and info.st_nlink==1 and
                 stat.S_IMODE(info.st_mode)==0o600 and ENROLL.read_bytes()==b'approved QA data only\n'
                 and not files and json.loads(CONF.read_text())=={'joined':[]},'fixture')
            CONF.write_text(json.dumps({'joined':[DATA_UUID]}))
            fresh_json(ENROLLED,{'fixed_uuid':DATA_UUID})
        if REPORT.is_file() and REPORT.stat().st_uid==user.pw_uid:
            finish = finish or time.monotonic()
            if not files and time.monotonic()-finish>=1:
                seen['clean']=not any(any(root.glob('ming-install27-*')) for root in roots())
                break
        time.sleep(.025)
    fresh_json(MARKER,seen,0o600)
    print('MING_FEEDBACK19_ROOT_DONE',flush=True)

if __name__=='__main__':
    try:
        need(sys.argv[1:] in (['setup'],['watch']),'identity')
        (create if sys.argv[1]=='setup' else watch)()
    except Exception as e:
        if sys.argv[1:]==['setup']:serial_diag('setup',setup_stage,diagnostic_result(e))
        print('MING_FEEDBACK19_ROOT_FAILURE:'+diagnostic_result(e),flush=True)
        raise SystemExit(1) from None
