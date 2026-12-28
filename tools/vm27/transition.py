"""Offline, disposable guest lab for a real one-shot GRUB slot transition.

Only accepts a disk created in this run by vm27. Nothing mounts on the host.
The default lab stages the CI artifact directly. The dedicated public run
feeds recorded production bytes to the installed Preview CLI instead.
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
import sys
import time
import guestfs
from PIL import Image

import public_client
from candidate_identity import match
from run import verified_iso, normal_power
from update_gui import color

# Transfer only a public build and a disposable test identity. No credentials
# are read back from the guest, printed to logs or included in the artifacts.
DOC = b'Ming QA: keep this personal document through rollback and confirmation.\n'
UNIT = """[Unit]
Description=Disposable old-system application of preverified, local test media
After=local-fs.target
After=ming-autologin-setup.service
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
# A completed 26.4.5 enrollment uses password authentication. Set up
# only this disposable disk, before the original OS stages the upgrade.
mapfile -t owners < <(awk -F: '$3>=1000 && $3<60000 && $6=="/home/"$1 {print $1}' /etc/passwd)
[[ ${#owners[@]} == 1 && ${owners[0]} =~ ^[a-z_][a-z0-9_-]*$ ]]
owner=${owners[0]}
[[ $(id -u "$owner") == 1000 && -d /home/$owner ]]
python3 -I -c 'import secrets,sys; print(sys.argv[1]+":"+secrets.token_hex(24))' "$owner" | chpasswd
# The 26.4.5 service re-enables passwordless groups at every boot, even
# after a password is set. Provision the password-protected legacy
# scenario persistently on the synthetic guest, including after rollback.
[[ -f /etc/systemd/system/ming-autologin-setup.service ]]
install -d -m755 /etc/systemd/system/ming-autologin-setup.service.d
printf '%s\n' '[Unit]' 'ConditionKernelCommandLine=boot=live' \
    >/etc/systemd/system/ming-autologin-setup.service.d/90-ming-protect-login.conf
for group in autologin nopasswdlogin; do
    if id -nG "$owner" | tr ' ' '\n' | grep -Fx "$group" >/dev/null; then
        gpasswd -d "$owner" "$group" >/dev/null
    fi
done
for file in /etc/lightdm/lightdm.conf /etc/lightdm/lightdm.conf.d/*.conf; do
    [[ -f "$file" ]] || continue
    [[ ! -L "$file" ]]
    sed -i '/^[[:space:]]*autologin-user[[:space:]]*=/d' "$file"
done
[[ $(passwd -S "$owner"|awk '{print $2}') == P ]]
runuser -u "$owner" -- sh -ec '
    cd "$HOME"
    umask 077
    mkdir -p .config/ming-os
    printf "%s\n" configured >.config/ming-os/oobe-account-done
    printf "%s\n" "original owner data" >qa-owner-note.txt'
groupadd -g 19872 aaccept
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


def runner_guard(public=False):
    branch = "codex/qa-public-c04" if public else "codex/ming-os-27-rc3"
    from owner_probe import private_network
    return (__debug__ and sys.platform == "linux" and os.geteuid() == 0
            and os.getenv("GITHUB_ACTIONS") == "true" and private_network()
            and os.getenv("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.getenv("GITHUB_REF") == "refs/heads/" + branch
            and Path("/dev/kvm").is_char_device() and os.getenv("LIBGUESTFS_BACKEND") == "direct")


@contextlib.contextmanager
def appliance(vm, *, readonly=False):
    if (not runner_guard(getattr(vm,"public_c04",False)) or vm.proc.poll() != 0
            or vm.work.parent != Path('/tmp') or not re.fullmatch(r'ming-legacy-[a-z0-9_]{8}',vm.work.name)
            or vm.work.resolve() != vm.work or vm.work.stat().st_uid != 0
            or vm.work.stat().st_mode & 0o777 != 0o700
            or vm.disk.name not in ('disposable.qcow2','failure.qcow2','login.qcow2')
            or vm.disk.parent != vm.work):
        raise RuntimeError('expected private stopped guest')
    base = vm.work/'disposable.qcow2'
    for disk in {base, vm.disk}:
        assert disk.is_file() and not disk.is_symlink() and disk.stat().st_nlink == 1
        assert disk.stat().st_uid == os.geteuid() == 0
        info = json.loads(subprocess.check_output(
            ['qemu-img','info','-f','qcow2','--output=json',disk],timeout=15))
        assert info['format']=='qcow2' and info['virtual-size']==(64 if getattr(vm,'public_c04',False) else 48)*1024**3
        assert not info.get('snapshots') and not info['format-specific']['data'].get('data-file')
        assert info.get('backing-filename') == (None if disk == base else str(base))
    g=guestfs.GuestFS(python_return_dict=True)
    g.set_backend('direct')
    g.set_network(False)
    g.add_drive_opts(str(vm.disk),format='qcow2',readonly=readonly)
    g.launch()
    try:
        disks=g.list_devices()
        if len(disks)!=1 or g.blockdev_getsize64(disks[0])!=(64 if getattr(vm,'public_c04',False) else 48)*1024**3:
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


# Installed only in the failure overlay. ACPI at the old login screen
# opens no desktop power dialog and the greeter ignores a synthetic power key.
# Observe the real protected return and transaction before requesting an
# orderly shutdown. This observer never logs in, writes a receipt or selects a slot.
RETURN_UNIT = """[Unit]
Description=Disposable legacy return observation
After=local-fs.target
[Service]
Type=simple
ExecStart=/bin/bash /var/lib/ming-acceptance/return-check
TimeoutStopSec=4
[Install]
WantedBy=multi-user.target
"""
RETURN_CHECK = r"""#!/bin/bash
set -euo pipefail
[[ $(cat /sys/class/dmi/id/product_name) == MingQAUpgrade && $(cat /etc/ming-ota-slot) == A ]]
[[ $(cat /etc/ming-version) == 26.4.5* && ! -d /run/live/medium ]]
[[ $(findmnt -nro SOURCE -T /) == /dev/vda* && $(findmnt -nro SOURCE -T /home) == /dev/vda* ]]
for ((i=0;i<80;i++)); do
    if systemctl is-active --quiet display-manager.service &&
       [[ $(jq -er .status /home/.ming-ota/ab-transaction.json) == rolled_back ]]; then
        # The host has time to verify the graphical challenge twice.
        sleep 30
        if loginctl list-sessions --no-legend --no-pager | awk '$2==1000 || $2==19872 {seen=1} END {exit !seen}'; then
            exit 2
        fi
        echo MING_RETURN_VERIFIED >/dev/ttyS0
        sync
        systemctl poweroff --no-block
        exit 0
    fi
    sleep 2
done
exit 1
"""


def protected_return(vm):
    deadline = time.monotonic() + 145
    frames = 0
    while time.monotonic() < deadline:
        path = vm.capture('returned-to-preview')
        with Image.open(path) as raw:
            if raw.size == (1280, 800):
                im = raw.convert('RGB')
                # The signed 26.4.5 LightDM theme after normal login is enabled.
                avatar = color(im, (494,350,567,427), (83,147,226), tolerance=15)[1]
                fields = color(im, (586,352,794,419),(255,255,255),tolerance=4)[1]
                if avatar > 1380 and fields > 6600:
                    frames += 1
                    if frames >= 2:
                        vm.capture('recovered-preview')
                        break
                else:
                    frames = 0
        time.sleep(1)
    else:
        raise RuntimeError("legacy protected greeter was not painted")
    assert 'guest-shutdown' in wait_exit(vm,205)
    assert (vm.work/'recovered.serial').read_bytes().count(b'MING_RETURN_VERIFIED') == 1


def verify_target_root(g, receipt):
    build = json.loads(g.read_file('/etc/ming-os-build.json'))
    assert receipt['version'] == '27.0.0-rc.3' and match(build, receipt['source_commit'])
    assert all(build[key] == receipt[key] for key in ('version','source_commit','build_id','profile','architecture'))
    assert g.read_file('/etc/ming-version').strip().decode() == receipt['version']
    assert g.read_file('/etc/ming-ota-slot').strip() == b'B'


def inspect(vm, name, layout, receipt):
    with appliance(vm,readonly=True) as (g,parts):
        assert parts==layout
        g.mount_ro(parts['home'],'/')
        transaction=json.loads(g.read_file('/.ming-ota/ab-transaction.json'))
        doc=g.read_file('/aaccept/Documents/fixture.txt')
        assert doc==DOC
        info=g.stat('/aaccept/Documents/fixture.txt')
        assert info['uid']==info['gid']==19872 and info['mode'] & 0o7777 == 0o600
        owners=g.glob_expand('/*/qa-owner-note.txt')
        assert len(owners)==1 and g.read_file(owners[0])==b'original owner data\n'
        owner_info=g.stat(owners[0])
        assert owner_info['uid']==1000 and owner_info['mode'] & 0o7777 == 0o600
        if name=='login-rejected':
            assert '自动登录' in transaction.get('failure_reason','')
        if name in ('confirmed','persisted'):
            assert not g.exists('/.ming-first-run')
            xlog=g.read_file('/aaccept/.xsession-errors') if g.exists('/aaccept/.xsession-errors') else b''
            assert b'oobe: launched' not in xlog
        assert transaction['checksum']==receipt['iso_sha256']
        assert transaction['previous_slot']=='A' and transaction['target_slot']=='B'
        assert transaction['build_id']==receipt['build_id'] and transaction['version']==receipt['version']
        if getattr(vm, 'public_c04', False):
            public_client.audit(vm, g, name, parts['A'])
        g.umount_all()
        if name in ('pending','login-rejected','confirmed','persisted'):
            g.mount_ro(parts['B'],'/')
            verify_target_root(g, receipt)
            g.umount_all()
        if name == 'rollback-complete':
            g.mount_ro(parts['A'],'/')
            users = {b'aaccept', b'user'}
            for line in g.read_file('/etc/group').splitlines():
                key, _, _, members = line.split(b':')
                if key in (b'autologin', b'nopasswdlogin'):
                    assert not users.intersection(members.split(b','))
            assert not g.exists('/etc/lightdm/lightdm.conf.d/99-legacy-fixture.conf')
            for path in g.glob_expand('/etc/lightdm/lightdm.conf.d/*.conf'):
                assert not re.search(rb'(?m)^[ \t]*autologin-user[ \t]*=[ \t]*\S',
                                     g.read_file(path))
            g.umount_all()
        g.mount_ro(parts['boot'],'/')
        saved=g.read_file('/grub/grubenv').decode(errors='replace')
        default=re.search(r'^saved_entry=.*Ming OS slot ([AB])$',saved,re.M)
        once=re.search(r'^next_entry=.*Ming OS slot ([AB])$',saved,re.M)
        record={'state':transaction['status'],'next':once[1] if once else None,
                'default':default[1] if default else None,'build':transaction['build_id'],
                'document_sha256':hashlib.sha256(doc).hexdigest(),
                'two_owner_documents_verified': True, 'private_permissions': True}
        (vm.out/(name+'.json')).write_text(json.dumps(record,indent=2))
        print(name,record,flush=True)
        return record


# The optional diagnostic is run by a separate temporary QA unit. It reads
# only boolean readiness, no credentials, session environment or command lines.
OBSERVER = r"""#!/bin/bash
set -u
[[ $(cat /sys/class/dmi/id/product_name) == MingQAUpgrade && $(cat /etc/ming-ota-slot) == B ]] || exit 10
[[ $(cat /sys/class/dmi/id/sys_vendor) == QEMU && ! -e /run/live/medium && $(ls /sys/class/net) == lo ]] || exit 10
[[ $(cat /etc/ming-version) == '@VERSION@' ]] || exit 10
jq -e --arg sha '@SOURCE@' --arg build '@BUILD@' --arg version '@VERSION@' '
    .source_commit==$sha and .version==$version and .build_id==$build and .architecture=="amd64" and
    .profile=="beta-candidate" and .release_eligible==true and .xiahai_included==false
' /etc/ming-os-build.json >/dev/null || exit 10
yesno(){ if "$@" >/dev/null 2>&1; then printf 1; else printf 0; fi; }
observe_readiness() {
for ((n=0; n<24; n++)); do
    sleep 6
    system=$(systemctl is-system-running 2>/dev/null || true)
    state=$(systemctl show -p ActiveState --value ming-ota-ab-health.service)
    timer=$(systemctl show -p SubState --value ming-ota-ab-health.timer)
    exitcode=$(systemctl show -p ExecMainStatus --value ming-ota-ab-health.service)
    seen=$(loginctl list-users --no-legend --no-pager | awk '$1==19872{found=1}END{print (found ? 1 : 0)}')
    dm=$(yesno systemctl is-active --quiet display-manager.service)
    session=$(yesno pgrep -u 19872 -x ming-session)
    wm=$(yesno pgrep -u 19872 -x ming-wm)
    shmain=$(yesno pgrep -u 19872 -f '^((/usr/bin/)?python3[^ ]* )?(/usr/bin/)?ming-shell( |$)')
    path=$(yesno pgrep -u 19872 -f '(^|/| )ming-shell( |$)')
    files=$(yesno test -x /usr/local/bin/ming-files)
    net=$(yesno systemctl is-active --quiet NetworkManager)
    migrated=$(yesno test -f /etc/ming-update/account-migration.json)
    stamp=$(cut -d. -f1 /proc/uptime)
    tx=$(jq -r .status /home/.ming-ota/ab-transaction.json)
    echo "MING_READY:$stamp $system $state $timer $exitcode $seen$dm$session$wm$shmain$path$files$net$migrated $tx" >/dev/ttyS0
done
}
observe_readiness &
exec /usr/bin/python3 -IB -c 'import runpy; runpy.run_path("/var/lib/ming-qa-watch.py")["observe_oobe"]()' >/dev/ttyS0
"""
OBSERVER_UNIT = """[Unit]
Description=Read only disposable VM startup observations
ConditionPathExists=/var/lib/ming-qa-check
After=local-fs.target ming-slot-users.service
Before=display-manager.service
[Service]
ExecStart=/bin/bash /var/lib/ming-qa-check
StandardOutput=null
StandardError=null
[Install]
WantedBy=multi-user.target
"""


def no_welcome(vm, boot):
    data = (vm.work/(boot+'.serial')).read_bytes()
    assert data.count(b'PREVIOUS_WATCH_READY') == 1 and data.count(b'PREVIOUS_WATCH_END') == 1
    assert b'PREVIOUS_OOBE_OPEN' not in data
    (vm.out/(boot+'-first-run.json')).write_text(json.dumps({
        'started_before_login': True, 'observed_until_shutdown': True, 'launches': 0}))


def readiness(vm):
    data=(vm.work/'upgraded.serial').read_text(errors='replace')
    rows=re.findall(r'MING_READY:(\d+) ([a-z-]+) ([a-z-]+) ([a-z-]+) (\d+) ([01]{9}) ([a-z_]+)', data)
    fields=['listed','display_manager','session','wm','shell','shell_program','files','network_manager','migrated']
    report=[dict(uptime=int(stamp),system=system,health=health,timer=timer,code=int(code),
                 **dict(zip(fields,[v=='1' for v in bits])),transaction=state)
            for stamp,system,health,timer,code,bits,state in rows]
    (vm.out/'readiness.json').write_text(json.dumps(report,indent=2))
    return report


def run(vm,media,*,public=False):
    vm.public_c04 = public
    if not runner_guard(public):
        raise RuntimeError('requires isolated RC3 GitHub runner')
    image=verified_iso(media)
    receipt=json.loads((media/'build.json').read_text())
    assert receipt['version']=='27.0.0-rc.3' and match(receipt, os.environ['CANDIDATE_SHA'])
    shutil.copyfile(media/'build.json',vm.out/'build.json')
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
        driver = DRIVER
        if public:
            public_client.prepare(g, media, 'A')
            driver = public_client.driver(DRIVER)
        script=driver.replace('@VERSION@',receipt['version']).replace('@BUILD@',receipt['build_id']).replace('@DIGEST@',receipt['iso_sha256'])
        g.write(root+'/test',script.encode())
        unit='/etc/systemd/system/ming-acceptance.service'
        g.write(unit,UNIT.encode())
        g.ln_s('../ming-acceptance.service','/etc/systemd/system/multi-user.target.wants/ming-acceptance.service')
        if public:
            public_client.preload(g, image, receipt)
        else:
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
                summaries=[row[:180] for row in log.splitlines() if row.startswith(('ming-ota-ab:', 'ming-ota-ab-stage:', 'unsquashfs:', 'grub-reboot:','FATAL ERROR:', '[ERROR] '))]
                print('stage diagnostics',summaries[-3:],flush=True)
        raise RuntimeError('legacy staging not complete')
    staged=inspect(vm,'pending',parts,receipt)
    assert staged['state']=='pending' and staged['next']=='B'
    if not public:
        fault_overlays(vm, parts, receipt)
    with appliance(vm) as (g,copy_parts):
        assert parts==copy_parts
        g.mount(copy_parts['B'],'/')
        assert not g.exists('/var/lib/ming-qa-check')
        g.write('/var/lib/ming-qa-watch.py',Path(__file__).with_name('continuity_guest.py').read_bytes())
        verify_target_root(g, receipt)
        observer = OBSERVER.replace('@VERSION@',receipt['version']).replace('@SOURCE@',receipt['source_commit'])
        observer = observer.replace('@BUILD@',receipt['build_id'])
        if public:
            public_client.prepare(g, media, 'B')
            observer = observer.replace('observe_readiness &', 'observe_readiness &\n/bin/bash /var/lib/ming-public-qa/check &')
        g.write('/var/lib/ming-qa-check',observer.encode())
        g.chmod(0o700,'/var/lib/ming-qa-check')
        g.write('/etc/systemd/system/ming-lab-observer.service',OBSERVER_UNIT.encode())
        g.ln_s('../ming-lab-observer.service','/etc/systemd/system/multi-user.target.wants/ming-lab-observer.service')
    vm.boot('upgraded')
    current=vm.wait('upgrade-login',r'选择登录账户|切换用户|欢迎回来|输入登录密码|aaccept|登录密码',100)
    if 'aaccept' not in current.lower() or re.search(r'-(beta|rc)\.',receipt['version']):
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
            # Check the focused edge, prompt, empty input area and enabled
            # button. The outer translucent halo varies with the wallpaper.
            if (color(im, (474,468,477,496), (114,180,159), 12)[1] >= 22
                    and color(im, (747,455,804,504), (8,115,88), 7)[1] > 900
                    and color(im, (525,468,628,495), (132,148,146), 20)[1] > 120
                    and color(im, (640,468,720,495), (255,255,255), 3)[1] > 2080):
                break
    else:
        raise RuntimeError('the selected test account never received an active challenge')
    for c in password:
        vm.key(c)
    vm.key('ret')
    desktop = vm.wait('upgrade-desktop',r'我的存储|应用商店|若蘅浏览器|铭荼|稍后设置|选择桌面外观',75)
    assert not re.search('欢迎使用MingOS|稍后设置|选择桌面外观',desktop)
    for _ in range(26):
        time.sleep(5)
        rows=readiness(vm)
        if rows and rows[-1]['transaction']=='confirmed':
            break
        if vm.proc.poll() is not None:
            raise RuntimeError('unexpected shutdown during desktop readiness check')
    print('Desktop observations',rows[-2:],flush=True)
    normal_power(vm,'reboot')
    no_welcome(vm,'upgraded')
    result=inspect(vm,'confirmed',parts,receipt)
    assert result['state']=='confirmed' and result['default']=='B' and not result['next']
    vm.boot('confirmed-return')
    page=vm.wait('confirmed-greeter',r'aaccept',105,2)
    assert vm.size==(1280,800) and 'aaccept' in page.lower()
    vm.click(608,482)
    time.sleep(1)
    for c in password:
        vm.key(c)
    vm.key('ret')
    vm.wait('confirmed-desktop',r'我的存储|应用商店|若蘅浏览器|铭荼',75,2)
    time.sleep(3)
    normal_power(vm,'shutdown')
    no_welcome(vm,'confirmed-return')
    persisted=inspect(vm,'persisted',parts,receipt)
    assert result==persisted
    if public:
        for label in ('upgrade-desktop', 'confirmed-desktop'):
            shutil.copyfile(vm.out/(label+'.png'), vm.out/('accepted-'+label+'.png'))
        (vm.out/'passed.txt').write_text(
            'Installed legacy preview, signed production HTTPS captures replayed offline, '
            'verified R2 ISO cache, installed client apply A -> B, confirmed and rebooted, '
            'two protected logins, no OOBE, two documents and preview preferences retained, '
            'same-version check suppressed, higher-version route rejected.\n')
        return
    (vm.out/'passed.txt').write_text('real preview install, unsafe login blocked, actual staging, rejected B, restored A, two logins without first-run, both profiles retained\n')


def fault_overlays(vm, parts, receipt):
    staged_disk=vm.disk
    clean_nvram=vm.work/'clean.nvram'
    shutil.copyfile(vm.work/'nvram.fd',clean_nvram)
    # An independent copy with an unresolved legacy auto-login setting
    # must reject migration before LightDM or the account writer can run.
    vm.disk=vm.work/'login.qcow2'
    subprocess.run(['qemu-img','create','-f','qcow2','-F','qcow2','-b',staged_disk,vm.disk],check=True)
    with appliance(vm) as (g,copy_parts):
        assert parts==copy_parts
        g.mount(copy_parts['A'],'/')
        conf='/etc/lightdm/lightdm.conf.d/99-legacy-fixture.conf'
        assert not g.exists(conf)
        g.write(conf,b'[Seat:*]\nautologin-user=aaccept\n')
    vm.boot('unsafe-login')
    assert 'guest-reset' in wait_exit(vm,200)
    login=inspect(vm,'login-rejected',parts,receipt)
    assert login['state']=='rollback_required' and login['default']==login['next']=='A'
    with appliance(vm,readonly=True) as (g,copy_parts):
        g.mount_ro(copy_parts['B'],'/')
        assert not g.exists('/etc/ming-update/account-migration.json')
    shutil.copyfile(clean_nvram,vm.work/'nvram.fd')
    vm.disk=vm.work/'failure.qcow2'
    subprocess.run(['qemu-img','create','-f','qcow2','-F','qcow2','-b',staged_disk,vm.disk],check=True)
    with appliance(vm) as (g,copy_parts):
        assert parts==copy_parts
        g.mount(copy_parts['B'],'/')
        verify_target_root(g, receipt)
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
    with appliance(vm) as (g,copy_parts):
        assert parts==copy_parts and vm.disk==vm.work/'failure.qcow2'
        g.mount(parts['A'],'/')
        g.write('/var/lib/ming-acceptance/return-check', RETURN_CHECK.encode())
        g.write('/etc/systemd/system/ming-qa-return.service', RETURN_UNIT.encode())
        g.ln_s('../ming-qa-return.service', '/etc/systemd/system/multi-user.target.wants/ming-qa-return.service')
    vm.boot('recovered')
    protected_return(vm)
    back=inspect(vm,'rollback-complete',parts,receipt)
    assert back['state']=='rolled_back' and back['default']=='A' and not back['next']
    vm.disk=staged_disk
    shutil.copyfile(clean_nvram,vm.work/'nvram.fd')
