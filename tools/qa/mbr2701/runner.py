"""Fresh disk through the real installer. No physical devices, overlays, or pre-filled image."""
from pathlib import Path
from unittest.mock import patch
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]/"vm27"))
import run
import ab_probe
from update_fixture import require

BASE = ("52780378400", "aea70b2b6331f1e987dbbbea2c61446636e960e2",
        "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4", 1860247552)
PREVIEW = ("52245909844","840c035ac465630abb3e45ed395cd2292239c8bb",
           "83c3a882c04bce82d7240f577bceb927eeb97e04679dba4ba6710244879ad3ad",1859053568)
TARGETS = {"virtio": "/dev/vda", "sata": "/dev/sda", "scsi": "/dev/sda", "ide": "/dev/sda", "nvme": "/dev/nvme0n1"}


def pin():
    mode = os.environ.get("MING_MBR_SMALL","")
    require(mode in ("","base23","preview","patch"),"unknown audit")
    if mode in ("base23","preview"):
        require(re.fullmatch(r"audit [0-9]{2}\n",(HERE/"small-request").read_text()),"unknown small-disk request")
        return BASE if mode=="base23" else PREVIEW
    which = "nvme-request" if os.environ.get("MING_MBR_NVME_ONLY")=="1" else ("small-request" if mode=="patch" else "request")
    if os.environ.get('MING_UEFI_NVME')=='1':
        which='control-request'
    value = (HERE/which).read_text()
    if re.fullmatch(r"base23 [0-9]{2}\n", value):
        return BASE
    result = re.fullmatch(r"patch ([0-9]{7,14}) ([0-9a-f]{40}) ([0-9a-f]{64}) ([1-9]\d{9}) [0-9]{2}\n",value)
    require(result and result[1]!=BASE[0] and result[2]!=BASE[1] and result[3]!=BASE[2], 'pin')
    return (*result.groups()[:3],int(result[4]))


def decode_mbr(data):
    require(len(data)==512 and data[510:]==b'\x55\xaa', 'boot record')
    rows=[]
    for index in range(4):
        entry=data[446+16*index:462+16*index]
        lba, sectors=struct.unpack_from('<II',entry,8)
        rows.append(dict(number=index+1,boot=entry[0],kind=hex(entry[4]),lba=lba,sectors=sectors))
    return rows


def check_rows(rows, total):
    end=1
    require(len(rows)==4, 'not four entries')
    for i,row in enumerate(rows,1):
        require(row['number']==i and row['kind']=='0x83' and row['boot'] in (0,128)
                and row['sectors']>0 and row['lba']>=end,'primary identity')
        end=row['lba']+row['sectors']
    require(end*512 <= total,'partition bounds')


def save(vm,stage):
    vm.report['stage']=stage
    pending = vm.proof/'pending'
    pending.write_text(json.dumps(vm.report,indent=2)+'\n')
    pending.chmod(0o644)
    pending.replace(vm.proof/'report.json')
    print("BIOS / MBR",vm.bus,vm.disk_gib,stage,flush=True)


def live_observation(vm):
    # Only issue fixed read-only commands in the Live user's own terminal.
    # Never submit an elevation request or export raw logs or terminal frames.
    from performance_beta2 import frame
    from update_gui import ocr
    report=vm.report['live_observation']={'terminal_prompt':False}
    if not vm.report.get('whole_disk_selected') or vm.proc.poll() is not None:
        return
    initial=frame(vm)
    if initial.size!=(1280,800):
        return
    # Confirm the terminal icon's dark top and cyan prompt. Some earlier
    # layouts put it at x=734 instead. Leave unknown layouts untouched.
    candidates = []
    for x in (708,734):
        a = initial.getpixel((x-8,746))[:3]
        b = initial.getpixel((x+8,761))[:3]
        if max(abs(i-j) for i,j in zip(a,(45,71,92)))<9 and max(abs(i-j) for i,j in zip(b,(114,225,194)))<14:
            candidates.append(x)
    if len(candidates)!=1:
        return
    vm.click(candidates[0],754)
    def visible():
        return ocr(frame(vm),(24,34,1256,695),'eng',11,2).lower()
    for _ in range(6):
        time.sleep(1.2)
        txt=visible()
        if 'minglive' in txt and 'password' not in txt and 'passphrase' not in txt:
            break
    else:
        return
    report['terminal_prompt']=True
    names={'/':'slash',' ':'spc','-':'minus','.':'dot',',':'comma'}
    def send(cmd):
        for ch in cmd:vm.key(names.get(ch,ch))
        vm.key('ret')
        time.sleep(.55)
    send('lsblk -nrpo name,type,partn,parttype '+vm.mbr_target)
    send('grep -ic primary /run/ming-installer/target.log')
    send('grep -ic ming-target27 /run/ming-installer/calamares.log')
    readout=visible()
    report.update(
        lsblk_device=vm.mbr_target in readout,
        type83_hits=len(re.findall('0x83',readout)),
        part_hits=len(re.findall('part[1-4]',readout)),
        log_access_denied='permissiondenied' in readout,
        log_missing='nosuchfile' in readout,
        target_log_primary_counts=re.findall(r'target[.]log([0-9]{1,3})(?=minglive|[a-z]*@)',readout),
        calamares_target_counts=re.findall(r'calamares[.]log([0-9]{1,3})(?=minglive|[a-z]*@)',readout))
    if 'minglive' in readout and 'password' not in readout:
        vm.key('alt+f4')
        time.sleep(1.5)


class CapacityRefusal(Exception):
    """Stop before sending any disk-selection click or account input."""


def unchanged(vm):
    # Compare logical blocks, including unused space and sector zero.
    require(vm.proc.poll() is not None and vm.disk.resolve()==vm.disk and vm.disk.is_file()
            and vm.disk.parent==vm.work and vm.work.parent==Path("/tmp"),'unsafe disk')
    pristine=vm.work/'empty.qcow2'
    require(not pristine.exists(),'duplicate control')
    subprocess.run(['qemu-img','create','-f','qcow2',str(pristine),str(vm.disk_gib)+'G'],
                   stdin=subprocess.DEVNULL,check=True,timeout=30)
    subprocess.run(['qemu-img','compare','-f','qcow2','-F','qcow2',str(pristine),str(vm.disk)],
                   stdin=subprocess.DEVNULL,check=True,timeout=110)
    vm.report['disk_identical_to_blank']=True


class Probe(run.VM):
    mbr_probe=True
    ab_check="mbr-qa"
    def configure_mbr(self,name,iso,args):
        uefi=os.environ.get('MING_UEFI_NVME')=='1'
        if uefi:
            require(self.bus=='nvme' and self.disk_gib==64 and self.firmware=='uefi' and self.flags and pin() not in (BASE,PREVIEW),'not the UEFI control')
        require((uefi or (self.firmware=='bios' and not self.flags)) and self.work.parent==Path('/tmp')
                and self.disk==self.work/'disposable.qcow2' and self.disk.is_file()
                and self.disk.resolve()==self.disk and self.disk.stat().st_nlink==1
                and name==('live' if iso else 'installed') and args[args.index('-nic')+1]=='none'
                and args[args.index('-machine')+1]=='q35,accel=kvm','bad guest')
        i=args.index(f'file={self.disk},if=virtio,format=qcow2')-1
        require(args[i+1]==f'file={self.disk},if=virtio,format=qcow2','unexpected disk')
        if self.bus=='ide':
            args[args.index('-machine')+1]='pc,accel=kvm'
        config={'nvme':['-device','nvme,drive=target,serial=MINGMBR'],
                'ide':['-device','ide-hd,bus=ide.0,drive=target,serial=MINGMBR'],
                'virtio':['-device','virtio-blk-pci,drive=target,serial=MINGMBR'],
                'scsi':['-device','virtio-scsi-pci,id=scsi0','-device','scsi-hd,bus=scsi0.0,drive=target,serial=MINGMBR'],
                'sata':['-device','ide-hd,bus=ide.0,drive=target,serial=MINGMBR']}
        if os.environ.get("MING_MBR_NVME_ONLY")=="1":
            require(self.bus=="nvme" and self.disk_gib==64 and pin() not in (BASE,PREVIEW),'unexpected NVMe witness')
            if iso is None:
                config['nvme'][-1]+=',bootindex=1'
                self.bootindex_only=True
                self.report['explicit_firmware_priority']=True
        args[i:i+2]=['-drive',f'file={self.disk},if=none,format=qcow2,id=target',*config[self.bus]]
        self.mbr_target=TARGETS[self.bus]

    def boot(self,name,iso=None):
        save(self,'boot-'+name)
        super().boot(name,iso)
        media=[x['inserted'] for x in self.call('query-block') if 'inserted' in x]
        if self.firmware=='uefi':
            firmware=[x for x in media if x['file'].endswith('.fd')]
            require(len(firmware)==2 and [d['file'] for d in firmware if not d['ro']]==[str(self.work/'nvram.fd')],'firmware')
            media=[x for x in media if not x['file'].endswith('.fd')]
        require(self.call('query-kvm')['enabled'] and len(media)==1+int(bool(iso)) and
                [(d['file'],d['image']['virtual-size']) for d in media if not d['ro']]==[(str(self.disk),self.disk_gib*1024**3)]
                and [d['file'] for d in media if d['ro']]==([str(iso)] if iso else []),'untrusted disk')
        self.report[name+'_media']=json.loads((self.out/(name+'-media.json')).read_bytes())
        save(self,name+'-qmp')

    def wait(self,name,*args,**kwargs):
        if name=='finished':
            require(json.loads((self.out/'wizard.json').read_bytes())['chosen']=='clean','wrong policy')
            self.report['whole_disk_selected']=True
            save(self,'installer-running')
        try:
            if name=="partition" and os.environ.get("MING_MBR_SMALL")=="patch":
                result=super().wait(name,r'目标磁盘太小|整盘安装至少需要|扩容虚拟硬盘|尚未更改磁盘|32Gi[B8]|/dev/[vs]da|抹除磁盘',45)
            else:
                result=super().wait(name,*args,**kwargs)
        except (RuntimeError,TimeoutError):
            if name=='greeter' and self.bus=='nvme':
                # No login has been attempted. Classify only known firmware
                # or kernel errors; do not export raw console data.
                from update_gui import ocr
                from PIL import Image
                with Image.open(self.out/'greeter.png') as image:
                    text=' '.join(ocr(image,(0,0,*image.size),'eng',mode,2) for mode in (6,11)).lower()
                self.report['prelogin']=dict(
                    geometry=list(self.size), bios='seabios' in text, grub='grub' in text, missing='nosuch' in text,
                    noboot=bool(re.search('nobootable|bootfailed|notabootable|bootingfromharddisk',text)),
                    rescue='rescue' in text, initramfs='initramfs' in text, root_missed='alert!' in text or 'rootdevice' in text,
                    panic='kernelpanic' in text, hardware='nvme' in text, busybox='busybox' in text,
                    emergency='emergency' in text, locked='locked' in text, grub_prompt='grub>' in text)
                print('PRELOGIN',self.report['prelogin'],flush=True)
            if name=='finished':
                from update_gui import ocr
                from PIL import Image
                with Image.open(self.out/'finished.png') as pic:
                    txt=ocr(pic,(0,0,*pic.size),'eng',11,2).lower()
                    txt+=' '+ocr(pic,(0,0,*pic.size),'eng',6,2).lower()
                    cn=ocr(pic,(0,0,*pic.size),'chi_sim+eng',11,2)
                    if re.search('安装失败|InstallationFailed|InstallationError',cn,re.I) or 'ming-target27' in txt:
                        pic.save(self.proof/'installer-error.png')
                self.report['error_dialog']={k:bool(re.search(pattern,txt)) for k,pattern in (
                        ('target',r'ming.target27'),('exit30',r'30'),('four_primary',r'fourprimarypartitions'))}
                self.report['capacity_gate_seen']=bool(re.search('磁盘容量不足|目标磁盘太小|至少需要32|空间不足',cn))
                save(self,'installer-stopped')
                live_observation(self)
            raise
        if name=='partition' and os.environ.get('MING_MBR_SMALL')=='patch':
            require(json.loads((self.out/'wizard.json').read_bytes())['chosen']=='clean','wrong policy')
            self.report['whole_disk_selected']=True
            self.report['rejected_before_account']=False
            from update_gui import ocr
            from PIL import Image
            from installer_view import disk_option
            time.sleep(2)
            with Image.open(self.capture('partition')) as pic:
                im=pic.convert('RGB')
                text=' '.join(ocr(im,(260,58,1150,580),'chi_sim+eng',psm,2) for psm in (11,6))
                text+=' '+ocr(im,(260,58,1150,580),'eng',11,3)
                self.report['capacity_gate_seen']=bool(re.search('目标磁盘太小|整盘安装至少需要|扩容虚拟硬盘|尚未更改磁盘',text))
                self.report['minimum_label_seen']=bool(re.search(r'32Gi[B8]',text,re.I))
                try:
                    disk_option(im)
                    self.report['erase_control_hidden']=False
                except RuntimeError:
                    self.report['erase_control_hidden']=True
            save(self,'before-capacity-gate')
            require(self.report['capacity_gate_seen'] and self.report['minimum_label_seen']
                    and self.report['erase_control_hidden'],'missing early warning')
            self.report['rejected_before_account']=not (self.out/'account.png').exists()
            require(self.report['rejected_before_account'],'unexpected account screen')
            self.call('system_powerdown')
            for _ in range(10):
                try:
                    require(self.proc.wait(timeout=10)==0,'shutdown')
                    break
                except subprocess.TimeoutExpired:
                    self.key('ret')
            require(self.proc.poll()==0,'no shutdown')
            self.stream.close()
            self.sock.close()
            raise CapacityRefusal()
        if name=='finished':
            self.report['finished_screen']=True
            save(self,'installer-finished')
            live_observation(self)
        return result


def readback(vm):
    import guestfs
    require(vm.proc is not None and vm.proc.poll() is not None, 'still running')
    g=guestfs.GuestFS(python_return_dict=True)
    try:
        g.add_drive_opts(str(vm.disk),readonly=1,format='qcow2')
        g.launch()
        disk,=g.list_devices()
        total=g.blockdev_getsize64(disk)
        require(total==vm.disk_gib*1024**3,'bad capacity')
        raw=g.pread_device(disk,512,0)
        fact=vm.report['disk_readback']=dict(total=total,sector_sha256=hashlib.sha256(raw).hexdigest(),
            grub=b'GRUB' in raw[:446],signature=raw[510:].hex(),origin='read-only guestfs after shutdown')
        save(vm,vm.report['stage'])
        fact['table']=g.part_get_parttype(disk)
        if vm.firmware=='uefi':
            require(fact['table']=='gpt' and raw[510:]==b'\x55\xaa','not GPT')
            parts=g.list_partitions()
            bindings={g.vfs_uuid(p):p for p in parts if g.vfs_type(p)=='ext4'}
            require(len(bindings)==4 and all(bindings),'unexpected filesystem layout')
            roots=[]
            for vol in bindings.values():
                g.mount_ro(vol,'/')
                if g.is_file('/etc/ming-update/slots.json'):roots.append(vol)
                g.umount_all()
            main,=roots
            g.mount_ro(main,'/')
            require(json.loads(g.read_file('/etc/ming-update/install-mode.json'))['mode']=='blank_ab','unexpected mode')
            require(json.loads(g.read_file('/etc/ming-os-build.json'))['source_commit']==vm.report['source_commit'],'build')
            layout=json.loads(g.read_file('/etc/ming-update/slots.json'))
            ids=[e['uuid'] for e in (layout['boot'],layout['slots']['A'],layout['slots']['B'],layout['home'])]
            require(set(ids)==set(bindings) and bindings[ids[1]]==main,'slot layout')
            g.mount_ro(bindings[ids[0]],'/boot')
            esp,=[p for p in parts if g.vfs_type(p)=='vfat']
            g.mount_ro(esp,'/boot/efi')
            paths=g.find('/boot/efi/EFI')
            names=[name.lower() for name in paths]
            require(any(name.endswith('/bootx64.efi') for name in names) and any(name.endswith('/grubx64.efi') for name in names),'UEFI files')
            fact.update(verified=True,efi=True,policy='blank_ab',system_volumes=4)
            return
        rows=fact['primary']=decode_mbr(raw)
        fact['enumerated']=g.part_list(disk)
        # The helper has a separate device namespace. Do not label these as
        # Live lsblk names or assume every appliance contains util-linux.
        try:
            ls=g.debug('sh',['lsblk -bnrpo NAME,TYPE,PARTN,PARTTYPE,SIZE '+disk])
            fact['appliance_lsblk']=[line for line in ls.splitlines() if
                  re.fullmatch(r'/dev/[sv]d[a-z][0-9]* +(disk|part) +[0-9xa-f ]+',line)]
        except RuntimeError:
            fact['appliance_lsblk']=None
        parts=g.list_partitions()
        fact['filesystems']=[g.vfs_type(p) for p in parts]
        save(vm,vm.report['stage'])
        if len(parts)>=2 and fact['filesystems'][1]=='ext4':
            g.mount_ro(parts[1],'/')
            if g.is_file('/etc/ming-update/install-mode.json'):
                stamp=json.loads(g.read_file('/etc/ming-update/install-mode.json'))
                require(stamp['mode']=='legacy_mbr','unexpected installer')
                fact['policy']=stamp['mode']
            g.umount_all()
        check_rows(rows,total)
        require(fact['table']=='msdos' and len(parts)==len(fact['enumerated'])==4,'non-MBR partition table')
        for r,device,physical in zip(rows,parts,fact['enumerated']):
            n=r['number']
            require(g.part_to_partnum(device)==physical['part_num']==n and g.part_get_mbr_id(disk,n)==0x83
                    and physical['part_start']==r['lba']*512 and physical['part_size']==r['sectors']*512,'table mismatch')
        require(fact['filesystems']==['ext4']*4,'wrong filesystems')
        uuids=[g.vfs_uuid(p) for p in parts]
        require(all(uuids) and len(set(uuids))==4,'filesystem identity')
        g.mount_ro(parts[1],'/')
        policy=json.loads(g.read_file('/etc/ming-update/install-mode.json'))
        fact['policy']=policy['mode']
        fact['installer_logs']={}
        for path in ('/var/log/Calamares.log','/var/log/calamares.log','/var/log/installer/calamares.log',
                     '/var/log/ming-installer.log','/var/log/installer/target.log'):
            if g.is_file(path) and g.realpath(path)==path and g.filesize(path)<16777216:
                data=g.read_file(path)
                fact['installer_logs'][path]=dict(sha256=hashlib.sha256(data).hexdigest(),
                    target_mentions=data.count(b'ming-target27'),
                    partition_error=b'MBR A/B target must contain exactly four primary partitions' in data)
        require(policy['mode']=='legacy_mbr' and policy['major_ota']=='ab_slot','unexpected policy')
        ident=json.loads(g.read_file('/etc/ming-os-build.json'))
        require(ident['source_commit']==vm.report['source_commit'] and ident['version']==vm.report['version'],'wrong build')
        slots=json.loads(g.read_file('/etc/ming-update/slots.json'))
        require([v['uuid'] for v in (slots['boot'],slots['slots']['A'],slots['slots']['B'],slots['home'])]==uuids,'wrong slot order')
        fact['slot_order']=['boot','A','B','home']
        g.mount_ro(parts[0],'/boot')
        cfg=g.read_file('/boot/grub/grub.cfg')
        require(fact['grub'] and b'boot=live' not in cfg and all(uuid.encode() in cfg for uuid in uuids[1:3]),'wrong boot')
        fact['grub_sha256']=hashlib.sha256(cfg).hexdigest()
        for name in ('vmlinuz','initrd.img'):
            left,right=[g.checksum('sha256','/boot/ming-slots/'+slot+'/'+name) for slot in ('A','B')]
            require(left==right,'boot payload differs')
            fact[name]=left
        fact['verified']=True
        print('MBR_RECEIPT',json.dumps(dict(bus=vm.bus,gib=vm.disk_gib,policy=fact['policy'],table=fact['table'],
              primary=rows,grub=fact['grub'],slots=fact['slot_order'],disk_only_login=vm.report.get('disk_only_login'))),flush=True)
    finally:
        g.close()


def session(vm,secret):
    require(vm.report['finished_screen'] and vm.report['installed_media']['drives']==[
        dict(name='disposable.qcow2',type='qcow2',readonly=False)],'install media remained attached')
    vm.report['disk_only_login']=True
    save(vm,'desktop')
    run.normal_power(vm,'shutdown')
    vm.report['desktop_shutdown']=True
    save(vm,'shutdown')


def main():
    folder=Path(sys.argv[1]); bus=sys.argv[2]; capacity=int(sys.argv[3])
    require(__debug__ and sys.platform=='linux' and os.geteuid()==0 and sys.flags.isolated
            and folder==Path('/home/runner/work/_temp') and folder.resolve()==folder
            and socket.if_nameindex()==[(1,'lo')] and os.environ.get('CI')=='true'
            and os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os'
            and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and os.environ.get('GITHUB_REF')=='refs/heads/codex/ming-os-27-0-1'
            and Path('/dev/kvm').is_char_device() and bus in TARGETS and capacity in ((20,24) if os.environ.get('MING_MBR_SMALL') else (32,48,64)),'host boundary')
    number,src,digest,size=pin()
    os.environ['CANDIDATE_SHA']=src
    media=folder/'media'
    iso=run.verified_iso(media)
    info=json.loads((media/'build.json').read_bytes())
    require(info['iso_sha256']==digest and info['iso_size']==size and info['source_commit']==src
            and info['version']==('27.0.0-rc.3' if pin()==PREVIEW else '27.0.0' if pin()==BASE else '27.0.1'),'wrong disk')
    with tempfile.TemporaryDirectory(prefix="ming27-",dir="/tmp") as directory:
        work=Path(directory)
        private=work/'private'
        private.mkdir(mode=0o700)
        shutil.copyfile(media/'build.json',private/'build.json')
        vm=Probe(work,private,'uefi' if os.environ.get('MING_UEFI_NVME')=='1' else 'bios',4096,disk_gib=capacity)
        vm.bus=bus
        vm.proof=folder/'mbr-results'
        # A root-run offline lab exports only fixed public fields and
        # allowlisted screenshots. The separate private folder stays 0700.
        vm.proof.mkdir(mode=0o755)
        vm.proof.chmod(0o755)
        vm.report=dict(passed=False,firmware='OVMF' if vm.firmware=='uefi' else 'SeaBIOS',controller=bus,expected_device=TARGETS[bus],
                       gib=capacity,iso_run=number,**info,qa_commit=os.environ['GITHUB_SHA'],
                       physical=False,qa_run=os.environ['GITHUB_RUN_ID'],guest_network=False)
        vm.metrics=vm.extended=vm.interaction_check=vm.observe_display=False
        vm.performance_check=None
        save(vm,'verified')
        def error(where,err):
            vm.report[where]=dict(type=type(err).__name__,lines=[(Path(f.filename).name,f.lineno)
                for f in traceback.extract_tb(err.__traceback__)[-6:]])
        try:
            with patch.object(ab_probe,'exercise_apps',session):
                run.exercise(vm,iso,1)
        except CapacityRefusal:
            vm.report['blocked']=True
        except Exception as exc:
            error("installer_error",exc)
        finally:
            vm.stop()
            for name in ('live','mode-0','partition','layout','summary','finished','desktop','nvme-review'):
                if (private/(name+'.png')).is_file() and (name!='finished' or vm.report.get('finished_screen')):
                    shutil.copyfile(private/(name+'.png'),vm.proof/(name+'.png'))
                    (vm.proof/(name+'.png')).chmod(0o644)
            try:
                if os.environ.get('MING_MBR_SMALL')=='patch':
                    unchanged(vm)
                else:
                    readback(vm)
            except Exception as exc:error("readback_error",exc)
            save(vm,vm.report['stage'])
        if os.environ.get('MING_MBR_SMALL')=='patch':
            require(vm.report.get('blocked') and vm.report.get('disk_identical_to_blank')
                    and vm.report['rejected_before_account'] and vm.report['capacity_gate_seen']
                    and vm.report['minimum_label_seen'] and vm.report['erase_control_hidden'],'invalid protection')
            vm.report['passed']=True
            save(vm,'small-disk-rejected-before-write')
            return
        if os.environ.get('MING_MBR_SMALL') in ('base23','preview'):
            vm.report['diagnostic_only']=True
            vm.report['reproduced_exit30']=bool(vm.report.get('error_dialog',{}).get('four_primary')
                and vm.report.get('error_dialog',{}).get('exit30') and
                len(vm.report.get('disk_readback',{}).get('enumerated',[]))==3)
            save(vm,vm.report['stage'])
            require(vm.report.get('whole_disk_selected') and
                    (vm.report.get('error_dialog') or vm.report.get('disk_only_login')),'missing diagnostic')
            return
        require(not any(k in vm.report for k in ('installer_error','readback_error')) and
                vm.report.get('disk_only_login') and vm.report.get('desktop_shutdown') and
                vm.report['disk_readback'].get('verified'),'incomplete BIOS/MBR evidence')
        vm.report['passed']=True
        save(vm,'complete')


if __name__=='__main__':
    main()
