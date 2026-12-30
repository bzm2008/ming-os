"""Root fixture setup/observer in one guarded disposable guest; no product replacement."""
import json, os, pwd, stat, subprocess, sys, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from case import *

HOME=Path('/home/mingtester')
LAB=Path(OUT)
DMI_PATH=Path('/sys/class/dmi/id')
ROOT_PATH=Path(ROOT)
READY=LAB/'ready.json'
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
    need(not path.exists() and not path.is_symlink(),'fixture')
    temp=path.with_suffix('.tmp')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(obj,f);f.flush();os.fsync(f.fileno())
        temp.replace(path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if temp.exists():temp.unlink()

def create():
    user=guarded();setup_phase('identity','package')
    need(not LAB.exists() and not Path(FAT).exists() and pkgstate()=='absent','fixture')
    LAB.mkdir(mode=0o755)
    staging=LAB/'package';(staging/'DEBIAN').mkdir(parents=True)
    (staging/'DEBIAN/control').write_text(f'Package: {APP}\nVersion: {VERSION}\nArchitecture: amd64\nInstalled-Size: 16\nMaintainer: Ming QA <qa@example.invalid>\nDescription: Synthetic read-only store inventory fixture\n')
    for target,body,mode in ((PROGRAM,b'#!/bin/sh\nexit 0\n',0o755),
            (DESKTOP,f'[Desktop Entry]\nType=Application\nName={TITLE}\nName[zh_CN]={TITLE}\nExec={PROGRAM}\nIcon=utilities-terminal\nCategories=Utility;\nTerminal=false\n'.encode(),0o644),
            (PAYLOAD,CONTENT,0o644)):
        p=staging/target.lstrip('/');p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(body);p.chmod(mode)
    archive=LAB/'tiny.deb'
    cmd('dpkg-deb','--root-owner-group','-Znone','--build',str(staging),str(archive),timeout=25)
    need(0<archive.stat().st_size<64*1024 and cmd('dpkg-deb','-f',str(archive),'Package')==APP,'fixture')
    # Test inventory only, not another user installation or any vendor package.
    cmd('dpkg','-i',str(archive),timeout=30)
    need(pkgstate()=='installed 1.0 amd64' and no_audit() and Path(PAYLOAD).read_bytes()==CONTENT,'fixture')
    setup_phase('package','devices')
    fat=safe_device(FAT_UUID,'MingQAFat19',64*MIB)
    setup_phase('devices','mounts');Path(FAT).mkdir(mode=0o755)
    cmd('mount','-t','vfat','-o',f'rw,nosuid,nodev,noexec,uid={user.pw_uid},gid={user.pw_gid},fmask=0077,dmask=0077',fat,FAT)
    need(Path(FAT).stat().st_uid==user.pw_uid,'fixture')
    fatdoc=Path(FAT)/'qa-office';fatdoc.mkdir();need(fatdoc.stat().st_uid==user.pw_uid,'fixture')
    setup_phase('mounts','ready')
    fat_path=Path(FAT)
    manifest=remaining_manifest({'tiny_archive_sha256':digest(archive),'tiny_archive_bytes':archive.stat().st_size,
                                 'fat_dev':fat_path.stat().st_dev,'fixture_preinstalled':True},
                                home_dev=HOME.stat().st_dev,fat_dev=fat_path.stat().st_dev,fat_mounted=fat_path.is_mount())
    fresh_json(READY,manifest)
    setup_phase('ready')

def teardown():
    # Only the exact disposable QEMU FAT fixture; never sync or unmount a
    # real user's volume or a guessed block device. No force/lazy unmount.
    user=guarded();fat=Path(FAT);dev=safe_device(FAT_UUID,'MingQAFat19',64*MIB)
    receipt={'uuid':FAT_UUID,'serial':'MingQAFat19','bytes':64*MIB,'stage':'identity','unmounted':False,'synced':False,'files':{}}
    try:
        m=remaining_manifest(json.loads(READY.read_text()),home_dev=HOME.stat().st_dev,fat_dev=fat.stat().st_dev,fat_mounted=fat.is_mount())
        need(fat.resolve()==fat and fat.stat().st_uid==user.pw_uid and m['fat_dev']==fat.stat().st_dev!=HOME.stat().st_dev,'fixture')
        src=cmd('findmnt','-nro','SOURCE','-M',FAT);fs=cmd('findmnt','-nro','FSTYPE','-M',FAT)
        need(src==dev and fs=='vfat','fixture');receipt.update(stage='mounted',device=dev,filesystem=fs,device_number=m['fat_dev'],mount_options=cmd('findmnt','-nro','OPTIONS','-M',FAT))
        root=fat/'qa-office';need(root.resolve()==root and root.stat().st_dev==m['fat_dev'],'fixture')
        allowed={STEMS[k]+'.'+k for k in MAIN}|{STEMS['docx']+' (2).docx'}
        children=list(root.iterdir());need(len(children)<=8 and all(x.name in allowed for x in children),'fixture')
        for path in children:
            st=path.lstat();need(stat.S_ISREG(st.st_mode) and path.resolve()==path and st.st_dev==m['fat_dev'] and 0<st.st_size<=128*1024,'fixture')
            receipt['files'][path.name]={'bytes':st.st_size,'sha256':digest(path),'device':st.st_dev}
        receipt['stage']='sync';cmd('sync','-f',FAT,timeout=25);receipt['synced']=True
        receipt['stage']='unmount';cmd('umount',FAT,timeout=25)
        need(not fat.is_mount() and fat.stat().st_dev!=m['fat_dev'],'fixture');receipt.update(stage='complete',unmounted=True)
        fresh_json(LAB/'fat-teardown.json',receipt)
    except Exception as exc:
        receipt['error_class']=diagnostic_result(exc)
        if not (LAB/'fat-teardown.json').exists():fresh_json(LAB/'fat-teardown.json',receipt)
        raise


if __name__=='__main__':
    try:
        need(sys.argv[1:] in (['setup'],['teardown']),'identity')
        if sys.argv[1]=='teardown':teardown()
        else:create()
    except Exception as e:
        if sys.argv[1:]==['setup']:serial_diag('setup',setup_stage,diagnostic_result(e))
        print('MING_FEEDBACK19_ROOT_FAILURE:'+diagnostic_result(e),flush=True)
        raise SystemExit(1) from None
