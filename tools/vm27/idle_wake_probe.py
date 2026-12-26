"""Prove Linux suspend-to-idle, single unlock and subsequent BIOS guest poweroff."""
from pathlib import Path
import json
import os
import time
from run import normal_power, signin
from update_fixture import appliance, require

LAB='/var/lib/ming-qa-idle'
HOOK='/usr/lib/systemd/system-sleep/99-ming-test-wake'
ENGINE='/usr/local/lib/ming-os/standby27'
UNIT='/usr/lib/systemd/system/ming-standby-mode.service'
LINK='/etc/systemd/system/multi-user.target.wants/ming-standby-mode.service'


def stage(vm, secret, mode):
    require(vm.resume_check and vm.firmware=='bios' and mode in ('trial','installed')
            and os.environ.get('CI')=='true' and not os.environ.get('MING_SLEEP_TRACE'),
            'expected BIOS virtual machine only')
    out=vm.out
    vm.out=out/'idle-before'
    vm.out.mkdir()
    try:
        normal_power(vm,'shutdown')
    finally:
        vm.out=out
    src=Path(__file__).resolve().parent
    root=src.parents[1]/'assets/standby27'
    with appliance(vm,False) as (g,_):
        def add(name,content,perms):
            require(not g.exists(name) and not g.is_symlink(name),'fixture collision')
            g.write(name,content)
            g.chmod(perms,name)
        if mode=='trial':
            add(ENGINE,(root/'mode.py').read_bytes(),0o755)
            add(UNIT,(root/'ming-standby-mode.service').read_bytes(),0o644)
            require(not g.exists(LINK) and not g.is_symlink(LINK),'duplicate unit')
            g.ln_s(UNIT,LINK)
        require(g.read_file(ENGINE)==(root/'mode.py').read_bytes()
                and g.read_file(UNIT)==(root/'ming-standby-mode.service').read_bytes()
                and g.realpath(LINK)==UNIT,'installed standby profile mismatch')
        require(not g.exists(LAB) and not g.is_symlink(LAB),'previous observation')
        g.mkdir_mode(LAB,0o700)
        add(HOOK,(src/'idle_wake_guest.py').read_bytes(),0o755)
    vm.boot('installed')
    signin(vm,secret,False)


def wake(vm,stage):
    serial=vm.work/'installed.serial'
    start=time.monotonic()
    enter=None
    signal_sent=False
    hint=os.environ.get('MING_IDLE_WAKE','power')
    require(hint in ('keyboard','power'),'invalid virtual wake source')
    while time.monotonic()-start<65:
        vm.alive()
        data=serial.read_bytes()
        if b'MING_IDLE_ENTER' in data and enter is None:
            enter=time.monotonic()
            stage('kernel-pre',selected=b'MING_IDLE_KERNEL_SELECTED' in data)
        if enter and not signal_sent and time.monotonic()-enter>=7 and b'MING_IDLE_POST_HOOK' not in data:
            # QMP remains running during Linux s2idle. A paused VM would
            # imply real S3 and needs the separate suspend experiment.
            running=vm.call('query-status')['status']
            stage('wake-input',method=hint,vm_state=running)
            if running!='running':
                raise RuntimeError('unexpected platform sleep state: '+running)
            if hint=='keyboard':
                vm.key('shift')
            else:
                # A single ACPI power button event in the disposable guest.
                # It cannot make the check pass without a subsequent unlock,
                # Settings interaction and separate GUI-confirmed shutdown.
                vm.call('system_powerdown')
            signal_sent=True
        if b'MING_IDLE_EXIT' in data:
            require(enter is not None and 5<time.monotonic()-enter<45,'unexpected suspend duration')
            stage('kernel-post')
            return
        if b'MING_IDLE_NO_PROFILE' in data:
            raise RuntimeError('runtime standby profile was not selected')
        if b'MING_IDLE_ALARM_UNAVAILABLE' in data:
            raise RuntimeError('virtual RTC is unavailable')
        time.sleep(.2)
    stage('idle-timeout',post=b'MING_IDLE_POST_HOOK' in data,vm_state=vm.call('query-status')['status'])
    raise RuntimeError('kernel did not return from the isolated idle cycle')


def verify(vm,mode):
    with appliance(vm,True) as (g,_):
        name=LAB+'/observed.json'
        require(g.is_file(name) and g.realpath(name)==name and g.filesize(name)<512,'no standby observation')
        row=json.loads(g.read_file(name))
    require(set(row)=={'slept_s','elapsed_s','entry','exit','supported'} and
            all(type(a) in (int,bool,float) for a in row.values()),'invalid sample')
    row['profile']=mode
    (vm.out/'resume-idle.json').write_text(json.dumps(row,indent=2))
    print('Guest idle',row,flush=True)
    require(row['entry'] and row['exit'] and row['supported']
            and 5<=row['slept_s']<=row['elapsed_s']<=45,'no kernel idle evidence')
