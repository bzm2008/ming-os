"""Separate defer test. Keep it independent of badge clearance after install."""
import json
from pathlib import Path
import time

from PIL import Image
from run import signin, normal_power
from update_fixture import appliance, require, version, OLD, NEW, APP, MARKER, CACHE
from update_gui import wait_badge, badge, color, center


def saved(vm, before):
    with appliance(vm,True) as (g,build):
        path=CACHE+'summary-v1.json'
        require(g.realpath(path)==path and g.is_file(path) and g.filesize(path)<65536,
                'missing local update summary')
        data=json.loads(g.read_file(path))
        require(build['build_id']==before['build_id'] and version(g)==OLD and not g.exists(MARKER),
                'a deferred update must not install automatically')
        require(data['schema']==1 and data['count']==1 and data['restart_required'] is False
                and data['notified'] is False and len(data['apps'])==1,'unexpected deferred update status')
        row,=data['apps']
        require((row['name'],row['installed'],row['candidate'])==(APP,OLD,NEW),'unexpected package')
        deadline=data['snoozed_until']
        require(type(deadline) is int and deadline>0,'no future reminder saved')
        return dict(deadline=deadline,written=g.statns(path)['st_mtime_sec'],installed=OLD,pending=NEW)


def defer(vm, secret, before, point, stage):
    require(vm.update_check and vm.snooze_check and vm.size==(1280,800) and
            vm.proc.args[vm.proc.args.index('-nic')+1]=='user,restrict=yes,model=virtio-net-pci,ipv6=off',
            'expected the isolated signed test source')
    stage('postpone')
    vm.click(*point)
    time.sleep(1.3)
    with Image.open(vm.capture('update-options')) as im:
        bounds,n=color(im,(1030,500,1280,711),(12,121,98))
        require(5400<n<9100 and 100<=bounds[2]-bounds[0]<=140,'missing update menu')
        x,y=center(bounds)
        require(1160<=x<1240 and 550<y<692,'unexpected update menu position')
    # The left secondary action is "remind later". No approval, install
    # or other action is sent. The old version must remain on disk.
    vm.click(x-105,y)
    wait_badge(vm,False)
    out=vm.out
    vm.out=out/'after-snooze'
    vm.out.mkdir()
    try:
        normal_power(vm,'shutdown')
    finally:
        vm.out=out
    first=saved(vm,before)
    duration=first['deadline']-first['written']
    require(abs(duration-14400)<=3,'expected a four-hour deferral')
    stage('cold-start-offline')
    vm.boot('deferred')
    require(vm.proc.args[vm.proc.args.index('-nic')+1]=='none','offline boot required')
    signin(vm,secret,False)
    stage('verify-deferral')
    began=activity=time.monotonic()
    samples=0
    while time.monotonic()-began<180:
        if time.monotonic()-activity>40:
            vm.key('shift')
            activity=time.monotonic()
        with Image.open(vm.capture('update-postponed')) as frame:
            require(not badge(frame),'duplicate badge appeared after a reboot')
        samples+=1
        time.sleep(3)
    duration_observed=round(time.monotonic()-began,2)
    normal_power(vm,'shutdown')
    second=saved(vm,before)
    require(first['deadline']==second['deadline'],'reboot changed the stored reminder time')
    report=dict(requested_seconds=duration,observed_seconds=duration_observed,observations=samples,
                before=first,after=second,reminder_absent_after_login=True)
    (out/'snooze-proof.json').write_text(json.dumps(report,indent=2))
    stage('passed')
    (out/'passed.txt').write_text('Deferred from Dock, persisted for four hours, offline observation after reboot, no install\n')
