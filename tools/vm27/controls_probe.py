"""Test automatic time repair and actual Shell volume writes in a fresh virtual machine."""
import json
import os
from pathlib import Path
import time

from run import normal_power,signin
from coordinates import layout,settings_origin
from update_fixture import require,appliance,identity
from PIL import Image

DIR='/var/lib/ming-control-qa'
CACHE='/home/mingtester/.cache'
BIN='/usr/lib/ming-os/qa-controls'
UNITS='/etc/systemd/system'


def prepare(vm):
    require(os.environ.get('CI')=='true' and vm.controls_check and vm.firmware=='bios'
            and vm.memory==4096 and not any((vm.flags,vm.metrics,vm.extended,vm.update_check,
                vm.player_check,vm.wifi_check,vm.usb_check,vm.online_check,vm.storage_check,vm.input_check,
                vm.lightweight_check,vm.interaction_check)), 'unexpected device VM')
    here=Path(__file__).resolve().parent
    with appliance(vm,False) as (g,_):
        require(not any(g.exists(p) for p in (DIR,BIN,CACHE+'/probe-levels.json',
                    CACHE+'/probe-levels-ready')),'unexpected installation layout')
        g.mkdir(DIR)
        g.mkdir(BIN)
        g.chmod(0o755,BIN)
        def deploy(path,body):
            require(not g.exists(path),'fixture collision')
            g.write(path,body.encode() if isinstance(body,str) else body)
            g.chmod(0o644,path)
        deploy(BIN+'/check-clock.py',(here/'time_guest.py').read_bytes())
        deploy(BIN+'/check-audio.py',(here/'audio_guest.py').read_bytes())
        deploy(BIN+'/controls.py',(here.parents[1]/'desktop/shell/tests/levels27_acceptance.py').read_bytes())
        # Only the isolated clock source exists on the dummy interface in this VM.
        deploy('/etc/systemd/timesyncd.conf.d/99-qa.conf','[Time]\nNTP=\nNTP=192.0.2.123\nFallbackNTP=\n')
        deploy(UNITS+'/ming-device-clock.service',f'''[Unit]
Description=Isolated offline time verification
After=NetworkManager.service systemd-timesyncd.service ming-clock-check.service
Before=display-manager.service
ConditionPathExists={BIN}/check-clock.py
ConditionVirtualization=vm
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IB {BIN}/check-clock.py
TimeoutStartSec=160
StandardOutput=null
StandardError=null
''')
        g.ln_s('../ming-device-clock.service',UNITS+'/multi-user.target.wants/ming-device-clock.service')
        deploy('/etc/xdg/autostart/ming-device-audio.desktop',f'''[Desktop Entry]
Type=Application
OnlyShowIn=Ming;
Name=Ming virtual audio test
Exec=/usr/bin/python3 -IB {BIN}/check-audio.py
''')
        for key,file in (('start','probe-levels-ready'),('end','probe-levels.json')):
            unit='ming-device-'+key
            deploy(UNITS+'/'+unit+'.path',f'''[Unit]
Description=Observe synthetic audio phase
[Path]
PathExists={CACHE}/{file}
''')
            deploy(UNITS+'/'+unit+'.service',f'''[Unit]
Description=Report fixed device observation
ConditionVirtualization=vm
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQAControls && echo MING_AUDIO_{key.upper()} >/dev/ttyS0'
''')
            g.ln_s('../'+unit+'.path',UNITS+'/multi-user.target.wants/'+unit+'.path')


def check_records(vm):
    results={}
    with appliance(vm,True) as (g,build):
        for key,path in [('time',DIR+'/time.json'),('audio',CACHE+'/probe-levels.json')]:
            if g.is_file(path) and g.realpath(path)==path and g.filesize(path)<4096:
                result=json.loads(g.read_file(path))
                require(isinstance(result,dict) and set(result)<=set('''passed offline_ms manual_persisted
                        zone_round_trip initial_error_s received state network source_local
                        seconds final_error_s zone_unchanged last_sync_saved resume_hook failure exception
                        lines virtual_hda backlight_missing isolated_sinks_and_signal initial up down
                        toggle_confirmed panel_high panel_low guard restored_mute setter_rc backend_pulse initial_ok simulated_backlight pulse_restart reference_peak'''.split()) |
                        {field+'_'+level for field in ('read','stable','signal','ok','muted','same','hda','after','hda_ok')
                         for level in ('0','25','75','mute')},'unexpected probe metadata')
                for name,value in result.items():
                    if name=='lines':
                        require(isinstance(value,list) and all(type(item)==int for item in value),'invalid lines')
                    else:
                        require(type(value) in (bool,int,float) or
                                (isinstance(value,str) and len(value)<60 and value.replace('_','').isalnum()),
                                'not a measurement')
                results[key]=result
    print('Readback', results, flush=True)
    (vm.out/'control-readback.json').write_text(json.dumps(results,indent=2))
    require(all(results.get(k,{}).get('passed') is True for k in ('time','audio')),
            'incomplete device measurement')


def marker(vm, labels, duration):
    serial=vm.work/'control-check.serial'
    deadline=time.monotonic()+duration
    while time.monotonic()<deadline:
        vm.alive()
        data=serial.read_bytes()
        for label in labels:
            if label.encode() in data:
                return label
        time.sleep(.25)
    raise RuntimeError('timed out waiting for device phase')


def exercise(vm,secret):
    identity(vm)
    out=vm.out
    vm.out=out/'before-controls'
    vm.out.mkdir()
    try:
        normal_power(vm,'shutdown')
    finally:
        vm.out=out
    prepare(vm)
    vm.boot('control-check')
    require(vm.proc.args[vm.proc.args.index('-nic')+1]=='none'
            and 'none,id=silent' in vm.proc.args and 'hda-output,audiodev=silent' in vm.proc.args
            and 'type=1,manufacturer=QEMU,product=MingQAControls' in vm.proc.args,'wrong virtual devices')
    try:
        clock=marker(vm,('MING_CONTROLS_CLOCK=passed','MING_CONTROLS_CLOCK=failed'),176)
        print('Clock phase',clock,flush=True)
        signin(vm,secret,False)
        ready=marker(vm,('MING_AUDIO_START','MING_AUDIO_END'),96)
        print('Audio phase',ready,flush=True)
        plan=layout(vm)
        if ready=='MING_AUDIO_START':
            # Interaction with the real slider, not a local IPC request.
            vm.click(*plan.control)
            vm.wait('controls-before','控制中心|全部设置|勿扰模式',15,1)
            time.sleep(1)
            vm.click(1089,622)
            time.sleep(2)
            vm.capture('controls-high')
            vm.click(1008,622)
            time.sleep(2)
            vm.capture('controls-low')
            vm.key('esc')
            time.sleep(1)
        vm.click(*plan.center(8))
        vm.wait('controls-settings','网络与蓝牙|显示与无障碍|硬件与诊断',30,1)
        with Image.open(vm.capture('controls-settings')) as image:
            left,top=settings_origin(image)
        # Navigate via the actual search field in the settings window.
        for query,page,pattern in [
                ('ntp','time','最近成功校时|自动设置时间|当前时区|立即同步'),
                ('ddc','levels','外接显示器|设备与修复|选择设备|内屏背光|通话与诊断'),
                ('energy','energy','电源模式|合上笔记本盖子|电源状态|电池信息')]:
            vm.click(left+413,top+38)
            vm.key('ctrl+a')
            for char in query:
                vm.key(char)
            time.sleep(1)
            vm.key('ret')
            vm.wait('controls-'+page,pattern,20,1)
            time.sleep(2)
            vm.capture('controls-'+page)
        vm.key('alt+f4')
        time.sleep(1.5)
        marker(vm,('MING_AUDIO_END',),95)
        normal_power(vm,'shutdown')
    finally:
        if vm.proc.poll() is None:
            vm.call('system_powerdown')
            vm.proc.wait(timeout=120)
        if vm.proc.returncode==0:
            check_records(vm)
    (out/'passed.txt').write_text('Isolated virtual time source, manual mode, zone retention, route guard, HDA and real Dock slider readback\n')
