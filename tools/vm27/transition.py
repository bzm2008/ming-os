"""Offline, disposable guest lab for a real one-shot GRUB slot transition.

Only accepts a disk created in this run by vm27. Nothing mounts on the host.
The original Preview does the actual staging. Its download service is not used
or modified: the exact CI artifact is injected as an offline trusted input.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time
import guestfs
from PIL import Image

from run import verified_iso, normal_power

# Transfer only a public build and a disposable test identity. No credentials
# are read back from the guest, printed to logs or included in the artifacts.
DOC = b'Ming QA: keep this personal document through rollback and confirmation.\n'
UNIT = """[Unit]
Description=Disposable old-system application of preverified, local test media
After=local-fs.target
Before=display-manager.service
ConditionPathExists=/var/lib/ming-acceptance/pending
[Service]
Type=oneshot
ExecStart=/bin/bash /var/lib/ming-acceptance/test
TimeoutStartSec=720
StandardOutput=null
StandardError=null
[Install]
WantedBy=multi-user.target
"""
DRIVER = r"""#!/bin/bash
set -Eeuo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd /var/lib/ming-acceptance
[[ -f pending && $(cat /sys/class/dmi/id/product_name) == MingQAUpgrade ]]
mv pending started
step=preconditions
report(){ echo "MING_QA:$step" >/dev/ttyS0; }
finish() {
    r=$?
    if ((r)); then step=failed-$step; fi
    report
    sync
    systemctl poweroff --no-block
}
trap finish EXIT
[[ $(cat /etc/ming-version) == 26.4.5* && $(cat /etc/ming-ota-slot) == A ]]
[[ $(findmnt -nro SOURCE -T /) == /dev/vda* && $(findmnt -nro SOURCE -T /home) == /dev/vda* ]]
[[ $(ming-ota-ab status | jq -r .active_slot) == A ]]
step=fixture
report
! id aaccept >/dev/null 2>&1 || exit 6
! getent passwd 19872 >/dev/null || exit 7
! getent group 19872 >/dev/null || exit 8
[[ ! -e /home/aaccept ]]
newusers account
rm -f account
usermod -a -G sudo,video,audio,netdev aaccept
install -d -o aaccept -g 19872 -m700 /home/aaccept/Documents
install -m600 -o aaccept -g 19872 sample /home/aaccept/Documents/fixture.txt
[[ $(id -u aaccept) == 19872 && $(passwd -S aaccept|awk '{print $2}') == P ]]
step=stage
report
export MING_OTA_AB_TRUSTED_STAGING_ROOT=/home/.ming-ota/verified-media
/usr/local/sbin/ming-ota-ab-stage --iso /home/.ming-ota/verified-media/next.iso \
   --version @VERSION@ --build-id @BUILD@ --checksum @DIGEST@ >stage.log 2>&1
step=receipt
report
[[ $(jq -r .status /home/.ming-ota/ab-transaction.json) == pending ]]
[[ $(jq -r .target_slot /home/.ming-ota/ab-transaction.json) == B ]]
step=staged
"""


@contextlib.contextmanager
def appliance(vm, *, readonly=False):
    if (os.getenv('GITHUB_ACTIONS') != 'true' or vm.proc.poll() is None
            or vm.work.parent!=Path('/tmp') or not vm.work.name.startswith('ming-legacy-')
            or vm.disk.parent!=vm.work or not vm.disk.is_file() or vm.disk.is_symlink()
            or vm.disk.name not in ('disposable.qcow2','failure.qcow2')):
        raise RuntimeError('expected private stopped guest')
    g=guestfs.GuestFS(python_return_dict=True)
    g.set_backend('direct')
    g.set_network(False)
    g.add_drive_opts(str(vm.disk),format='qcow2',readonly=readonly)
    g.launch()
    try:
        disks=g.list_devices()
        if len(disks)!=1 or g.blockdev_getsize64(disks[0])!=48*1024**3:
            raise RuntimeError('unexpected lab volume')
        mapping={}
        for dev in g.list_partitions():
            if g.vfs_type(dev)=='ext4':
                uid=g.vfs_uuid(dev)
                if not uid or uid in mapping: raise RuntimeError('ambiguous filesystem')
                mapping[uid]=dev
        if len(mapping)!=4:
            raise RuntimeError('incomplete managed layout')
        old=None
        for dev in mapping.values():
            g.mount_ro(dev,'/')
            if g.is_file('/etc/ming-ota-slot') and g.read_file('/etc/ming-ota-slot').strip()==b'A':
                old=json.loads(g.read_file('/etc/ming-update/slots.json'))
                assert g.read_file('/etc/ming-version').strip().startswith(b'26.4.5')
            g.umount_all()
        assert old
        parts={key:mapping[item['uuid']] for key,item in {
            **old['slots'],'home':old['home'],'boot':old['boot']}.items()}
        assert len(set(parts.values()))==4
        yield g,parts
    finally:
        g.umount_all()
        g.shutdown()
        g.close()


def wait_exit(vm, seconds):
    if vm.proc.wait(timeout=seconds)!=0:
        raise RuntimeError('guest shutdown failed')
    events=[]
    for line in vm.stream:
        row=json.loads(line)
        if row.get('event')=='SHUTDOWN' and row.get('data',{}).get('guest'):
            events.append(row['data']['reason'])
    vm.stream.close()
    vm.sock.close()
    if not events:
        raise RuntimeError('no guest exit event')
    return events


def shutdown_old(vm):
    vm.call('system_powerdown')
    # 26.4.5 Preview's default XFCE power manager opens a choice panel
    # on ACPI. Verify its red shutdown item in the disposable guest only.
    try:
        return wait_exit(vm,5)
    except subprocess.TimeoutExpired:
        pass
    if vm.proc.poll() is not None:
        return wait_exit(vm,5)
    path=vm.capture('old-power-choice')
    with Image.open(path) as im:
        if im.size==(1280,800):
            red=[(x,y) for x in range(674,748) for y in range(254,351)
                 if (im.getpixel((x,y))[0]>155 and max(im.getpixel((x,y))[1:3])<85)]
            if len(red)>350:
                print('Preview power menu detected',flush=True)
                vm.click(sum(x for x,y in red)//len(red),sum(y for x,y in red)//len(red))
    try:
        return wait_exit(vm,135)
    except subprocess.TimeoutExpired:
        vm.capture('old-shutdown-delay')
        raise


def inspect(vm, name, layout, receipt):
    with appliance(vm,readonly=True) as (g,parts):
        assert parts==layout
        g.mount_ro(parts['home'],'/')
        transaction=json.loads(g.read_file('/.ming-ota/ab-transaction.json'))
        doc=g.read_file('/aaccept/Documents/fixture.txt')
        assert doc==DOC
        assert transaction['checksum']==receipt['iso_sha256']
        assert transaction['previous_slot']=='A' and transaction['target_slot']=='B'
        assert transaction['build_id']==receipt['build_id']
        g.umount_all()
        g.mount_ro(parts['boot'],'/')
        saved=g.read_file('/grub/grubenv').decode(errors='replace')
        default=re.search(r'^saved_entry=.*Ming OS slot ([AB])$',saved,re.M)
        once=re.search(r'^next_entry=.*Ming OS slot ([AB])$',saved,re.M)
        record={'state':transaction['status'],'next':once[1] if once else None,
                'default':default[1] if default else None,'build':transaction['build_id'],
                'document_sha256':hashlib.sha256(doc).hexdigest()}
        (vm.out/(name+'.json')).write_text(json.dumps(record,indent=2))
        print(name,record,flush=True)
        return record


def run(vm,media):
    image=verified_iso(media)
    receipt=json.loads((media/'build.json').read_text())
    shutil.copyfile(media/'build.json',vm.out/'build.json')
    assert re.fullmatch(r'27\.0\.0-(?:alpha|beta)\.[0-9]+',receipt['version'])
    assert re.fullmatch(r'2700-[a-z]+[0-9]+-[a-f0-9]{12}-[0-9]{8}T[0-9]{6}Z',receipt['build_id'])
    shutdown_old(vm)
    password=secrets.token_hex(12)
    print('Preparing disposable slot fixture',flush=True)
    with appliance(vm) as (g,parts):
        g.mount(parts['A'],'/')
        g.mount(parts['home'],'/home')
        g.mount_ro(parts['B'],'/mnt')
        if set(g.ls('/mnt'))-{'lost+found'}:
            raise RuntimeError('fresh standby filesystem is not empty')
        g.umount('/mnt')
        root='/var/lib/ming-acceptance'
        g.mkdir_mode(root,0o700)
        g.write(root+'/pending',b'yes')
        g.write(root+'/account',('aaccept:'+password+':19872:19872:Aaccept:/home/aaccept:/bin/bash\n').encode())
        g.chmod(0o600,root+'/account')
        g.write(root+'/sample',DOC)
        script=DRIVER.replace('@VERSION@',receipt['version']).replace('@BUILD@',receipt['build_id']).replace('@DIGEST@',receipt['iso_sha256'])
        g.write(root+'/test',script.encode())
        unit='/etc/systemd/system/ming-acceptance.service'
        g.write(unit,UNIT.encode())
        g.ln_s('../ming-acceptance.service','/etc/systemd/system/multi-user.target.wants/ming-acceptance.service')
        dest='/home/.ming-ota/verified-media'
        g.mkdir_p(dest)
        g.chmod(0o700,'/home/.ming-ota')
        g.chmod(0o700,dest)
        g.upload(str(image),dest+'/next.iso')
        g.chmod(0o600,dest+'/next.iso')
        assert g.checksum('sha256',dest+'/next.iso')==receipt['iso_sha256']
    vm.flags.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAUpgrade'])
    vm.boot('legacy-stage')
    try:
        events=wait_exit(vm,760)
    finally:
        text=(vm.work/'legacy-stage.serial').read_text(errors='replace')
        phases=re.findall(r'MING_QA:([a-z-]+)',text)
        print('Stage markers',phases,flush=True)
        (vm.out/'stage-markers.json').write_text(json.dumps(phases))
    if not phases or phases[-1]!='staged':
        with appliance(vm,readonly=True) as (g,_):
            g.mount_ro(parts['A'],'/')
            if g.is_file(root+'/stage.log'):
                log=g.read_file(root+'/stage.log').decode(errors='replace')
                summaries=[row[:180] for row in log.splitlines() if row.startswith(('ming-ota-ab:', 'ming-ota-ab-stage:', 'unsquashfs:', 'grub-reboot:','FATAL ERROR:'))]
                print('stage diagnostics',summaries[-3:],flush=True)
        raise RuntimeError('legacy staging not complete')
    staged=inspect(vm,'pending',parts,receipt)
    assert staged['state']=='pending' and staged['next']=='B'
    staged_disk=vm.disk
    clean_nvram=vm.work/'clean.nvram'
    shutil.copyfile(vm.work/'nvram.fd',clean_nvram)
    vm.disk=vm.work/'failure.qcow2'
    subprocess.run(['qemu-img','create','-f','qcow2','-F','qcow2','-b',staged_disk,vm.disk],check=True)
    with appliance(vm) as (g,copy_parts):
        assert parts==copy_parts
        g.mount(copy_parts['B'],'/')
        assert json.loads(g.read_file('/etc/ming-os-build.json'))['build_id']==receipt['build_id']
        # Deliberately fail the build identity check in this disposable overlay only.
        g.write('/etc/ming-os-build.json',b'{"build_id":"rehearsal-fault"}\n')
    vm.boot('rejected')
    try:
        events=wait_exit(vm,200)
    except subprocess.TimeoutExpired:
        vm.capture('failed-boot-still-running')
        raise
    assert 'guest-reset' in events
    rejected=inspect(vm,'rollback-requested',parts,receipt)
    assert rejected['state']=='rollback_required' and rejected['default']=='A' and rejected['next']=='A'
    vm.boot('recovered')
    vm.wait('returned-to-preview',r'欢迎|账户|密码|用户名|安装完成|首次使用|下一步将|显示名称',115)
    time.sleep(5)
    vm.capture('recovered-preview')
    shutdown_old(vm)
    back=inspect(vm,'rollback-complete',parts,receipt)
    assert back['state']=='rolled_back' and back['default']=='A' and not back['next']
    vm.disk=staged_disk
    shutil.copyfile(clean_nvram,vm.work/'nvram.fd')
    vm.boot('upgraded')
    current=vm.wait('upgrade-login',r'选择登录账户|切换用户|欢迎回来|输入登录密码|aaccept|登录密码',100)
    if 'aaccept' not in current.lower() or '-beta.' in receipt['version']:
        vm.key('f2')
        vm.wait('upgrade-switch',r'选择登录账户|输入用户名',20,1)
        vm.key('ctrl+a')
        for c in 'aaccept':
            vm.key(c)
        vm.key('ret')
    # The short grey greeting is not consistently recognized by OCR. The
    # login field gains a green focus ring only once the challenge is ready.
    current=vm.wait('upgrade-account',r'aaccept',35,1)
    assert 'aaccept' in current.lower() and vm.size==(1280,800)
    for _ in range(15):
        vm.click(608,482)
        time.sleep(.75)
        with Image.open(vm.capture('upgrade-account')) as im:
            if all(max(abs(a-b) for a,b in zip(im.getpixel((473,y)),(217,233,225)))<6
                   for y in (476,480,484)):
                break
    else:
        raise RuntimeError('the selected test account never received an active challenge')
    for c in password:
        vm.key(c)
    vm.key('ret')
    vm.wait('upgrade-welcome',r'欢迎使用MingOS|稍后设置|认识.*存储|选择桌面外观',70)
    vm.key('esc')
    vm.wait('upgrade-desktop',r'我的存储|应用商店|若蘅浏览器|铭荼',60)
    time.sleep(60)
    normal_power(vm,'shutdown')
    result=inspect(vm,'confirmed',parts,receipt)
    assert result['state']=='confirmed' and result['default']=='B' and not result['next']
    (vm.out/'passed.txt').write_text('old install, actual staging, rejected B, restored A, clean B login, confirmed, unchanged fixture\n')
