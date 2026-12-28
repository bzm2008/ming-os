"""Run the official player in a fresh QA desktop without recording the broadcast.

The ISO and the installed browser are never modified. A temporary XDG entry
launches a single test process in this disposable VM's second login only.
"""
import json
import math
import os
from pathlib import Path
import re
import time

from PIL import Image
from run import normal_power
from update_fixture import appliance, identity, require
from update_gui import color


ROOT='/usr/lib/ming-os/player-qa'
HOME='/home/mingtester/.cache/'
DONE=HOME+'ming-player-check.json'
BEGIN=HOME+'ming-player-ready'
CHANNELS=('cctv1','cctv13')


def setup(vm):
    build=identity(vm)
    require(vm.player_check in CHANNELS and vm.firmware=='bios' and vm.memory==4096
            and not any([vm.online_check, vm.usb_check, vm.wifi_check, vm.update_check, vm.interaction_check,
                         vm.lightweight_check, vm.storage_check, vm.metrics, vm.extended, vm.flags])
            and os.environ.get('CI')=='true', 'requires isolated media VM')
    with appliance(vm,False) as (g,attached):
        require(attached==build and not any(g.exists(p) for p in (ROOT,BEGIN,DONE)), 'unexpected media profile')
        g.mkdir(ROOT)
        g.chmod(0o755,ROOT)
        here=Path(__file__).parent
        lab=here.parent/'beta27/media'
        for file in (here/'player_guest.py',lab/'playback.py',lab/'fixture.html',lab/'sample.js'):
            g.write(ROOT+'/'+file.name, file.read_bytes())
            g.chmod(0o644,ROOT+'/'+file.name)
        entry='/etc/xdg/autostart/ming-qa-player.desktop'
        require(not g.exists(entry),'duplicate player')
        g.write(entry, ('''[Desktop Entry]
Type=Application
OnlyShowIn=Ming;
Name=Ming QA player observation
Exec=/usr/bin/python3 -IB /usr/lib/ming-os/player-qa/player_guest.py '''+vm.player_check+'\n').encode())
        g.chmod(0o644,entry)
        # Signal only a fixed lifecycle event. No page or program data
        # goes to the serial port. The guest cannot pass a host command.
        for label,path in (('started',BEGIN),('finished',DONE)):
            name='ming-player-'+label
            unit='/etc/systemd/system/'+name
            symlink='/etc/systemd/system/multi-user.target.wants/'+name+'.path'
            require(not any(g.exists(p) for p in (unit+'.path',unit+'.service',symlink)), 'duplicate observer')
            g.write(unit+'.path',f'''[Unit]
Description=Notify the lifecycle of an isolated player guest
ConditionPathExists={ROOT}/player_guest.py
[Path]
PathExists={path}
'''.encode())
            g.write(unit+'.service',f'''[Unit]
Description=Report one fixed player lifecycle event
ConditionVirtualization=vm
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQAPlayer && echo MING_PLAYER_{label.upper()} >/dev/ttyS0'
'''.encode())
            g.ln_s(unit+'.path',symlink)


def signal(vm, label, timeout):
    path=vm.work/'playing.serial'
    start=last=time.monotonic()
    while time.monotonic()-start<timeout:
        vm.alive()
        if b'MING_PLAYER_'+label in path.read_bytes():
            return
        if label==b'FINISHED' and time.monotonic()-last>42:
            # Normal unlocked playback, without overriding the OS idle policy.
            vm.key('shift')
            last=time.monotonic()
            print('Observing installed browser, elapsed s',int(last-start),flush=True)
        time.sleep(2)
    raise RuntimeError('missing guest player lifecycle event '+label.decode())


def login(vm,secret):
    # Only submit once on the positively identified empty Ming password card.
    require(vm.proc.args[vm.proc.args.index('-nic')+1]=='user,model=virtio-net-pci,ipv6=off'
            and 'type=1,manufacturer=QEMU,product=MingQAPlayer' in vm.proc.args
            and 'hda-output,audiodev=silent' in vm.proc.args
            and 'none,id=silent' in vm.proc.args,'wrong guest display or audio hardware')
    vm.wait('test-login', 'mingtester|欢迎回来', 105,2)
    time.sleep(2)
    with Image.open(vm.capture('test-login')) as frame:
        require(frame.size==(1280,800)
                and color(frame,(747,455,804,504),(8,115,88),7)[1]>900
                and color(frame,(525,468,628,495),(132,148,146),20)[1]>120, 'no empty login')
    for char in secret:
        vm.key(char)
    vm.key('ret')
    # No screenshots, sound capture or guest input text during the test.
    signal(vm,b'STARTED',95)
    signal(vm,b'FINISHED',2210)


METRICS=set(('video_has_layout video_onscreen covered_player visible_play_action '
             'http_status declared_scripts loaded_scripts large_iframes video_elements visible_video_area document_complete '
             'document_loading document_interactive external_script_count media_element_error '
             'cover_images cover_canvases cover_controls cover_center_inside cover_dialog cover_visible_text '
             'cover_busy cover_sensitive_notice '
             'status seconds width height frames dropped first_frame_ms tone_hits output_samples state notice '
             'source center trigger activated controls muted track ready startup_frames hovered clicked_play '
             'clicked_unmute play_result first_progress_s live_start_s elapsed_s samples progressing_samples '
             'progress_s drop_pct stalls longest_stall_s live_timeline audio_track media_error').split())


def inspect(vm):
    with appliance(vm,True) as (g,build):
        require(g.realpath(DONE)==DONE and g.is_file(DONE) and 2<g.filesize(DONE)<=8192,'missing playback metrics')
        data=json.loads(g.read_file(DONE))
    require(set(data)=={'status','passed','fixture','ruoheng_active','ublock_active','policy_present',vm.player_check},
            'unexpected playback report')
    for key in ('fixture',vm.player_check):
        require(type(data[key]) is dict and set(data[key])<=METRICS,'unexpected fields')
        for field,v in data[key].items():
            require(type(v) is bool or (type(v) in (float,int) and math.isfinite(v))
                    or (field in ('status','state','notice','source','center','trigger','play_result')
                        and isinstance(v,str) and re.fullmatch('[a-zA-Z_0-9]{1,64}',v)), 'unexpected counter')
    require(type(data['passed']) is bool and all(data[k] is None or type(data[k]) is bool
            for k in ('ruoheng_active','ublock_active','policy_present'))
            and re.fullmatch('[a-z_0-9]{1,72}',data['status']),'bad playback result')
    (vm.out/'media.json').write_text(json.dumps(data,indent=2))
    report=data[vm.player_check]
    print('Installed player', vm.player_check, data['status'],data['fixture']['status'],report['status'],flush=True)
    require(data['passed'] and data['ruoheng_active'] and data['policy_present']
            and data['fixture']['status']=='passed' and report['status']=='passed'
            and report['progress_s']>=1800 and report['live_timeline']
            and report['output_samples']>=.95*report['samples'], 'live check incomplete')
    (vm.out/'passed.txt').write_text('Installed browser, real live timeline and virtual HDA activity for 30 minutes\n')


def exercise(vm,secret):
    identity(vm)
    normal_power(vm,'shutdown')
    setup(vm)
    vm.boot('playing')
    login(vm,secret)
    vm.call('system_powerdown')
    require(vm.proc.wait(timeout=120)==0,'player guest did not close cleanly')
    vm.stream.close()
    vm.sock.close()
    inspect(vm)
