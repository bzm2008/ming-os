"""Install the exact image with a restricted instruction set, then exercise X11."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
from dataclasses import dataclass, replace
from run import signin,desktop_checks,normal_power,ready_after_close
from update_fixture import appliance, identity, require

# CPUID masking on KVM exercises instruction dispatch. It cannot reproduce
# the speed, firmware, silicon quirks or thermals of a physical machine.
MODELS={'opteron':('Opteron_G3','std',False,False,False),
        'core2':('core2duo','std',False,False,False),
        'westmere':('Westmere','virtio',True,False,False),
        'sandy':('SandyBridge','qxl',True,True,False),
        'haswell':('Haswell-noTSX','std',True,True,True)}


@dataclass(frozen=True)
class AmdProfile:
    cpu: str
    adapter: str
    family: int
    # SSSE3, SSE4a, SSE4.1, SSE4.2, AVX, AVX2, FMA, F16C, POPCNT.
    features: tuple
    description: str


AMD_FLAGS = ('ssse3', 'sse4a', 'sse4_1', 'sse4_2', 'avx', 'avx2',
             'fma', 'f16c', 'popcnt')
# QEMU 8.2 named models. TCG can execute the tested ISA on either an Intel or
# AMD host. Nested virtualization is deliberately off; TCG does not implement
# FMA4/XOP/TBM, so those extensions are explicitly excluded from the FX models.
# QEMU issue 4750 prevents the unmodified TCG G4/G5 CPU from starting Linux.
# Mark the extra XSAVEOPT bit and require guest readback. These two profiles
# are instruction subsets, not evidence for the original G4/G5 model.
AMD_MODELS = {
    'amd-k8': AmdProfile('Opteron_G2-v1,svm=off', 'std', 15,
                         (False, False, False, False, False, False, False, False, False),
                         'Later AMD64 K8 (Athlon 64/X2 ISA proxy)'),
    'amd-k10': AmdProfile('phenom-v1,svm=off', 'std', 16,
                          (False, True, False, False, False, False, False, False, True),
                          'Phenom/K10 and a subset of Llano CPU instructions'),
    'amd-bobcat': AmdProfile('phenom-v1,svm=off,ssse3=on', 'std', 16,
                             (True, True, False, False, False, False, False, False, True),
                             'Bobcat-like ISA subset on a K10 CPU model'),
    'amd-fx': AmdProfile('Opteron_G4-v1,svm=off,fma4=off,xop=off,xsaveopt=on', 'qxl', 21,
                         (True, True, True, True, True, False, False, False, True),
                         'Family 15h Bulldozer/FX general ISA subset'),
    'amd-piledriver': AmdProfile('Opteron_G5-v1,svm=off,fma4=off,xop=off,tbm=off,xsaveopt=on', 'std', 21,
                                 (True, True, True, True, True, False, True, True, True),
                                 'Piledriver/Trinity/Vishera general ISA subset'),
    'amd-zen': AmdProfile('EPYC-v1,svm=off', 'virtio', 23,
                          (True, True, True, True, True, True, True, True, True),
                          'First Zen (early Ryzen ISA proxy)'),
}
QABIN='/usr/lib/ming-os/compat-check.py'
RESULT='/home/mingtester/.cache/compat-seen.json'
READY='/home/mingtester/.cache/compat-video-ready'
VIDEO_PLAYING_MARKER='/home/mingtester/.cache/compat-video-playing'
VIDEO_SAMPLE_MARKERS=tuple(f'/home/mingtester/.cache/compat-video-sample-{i}' for i in range(3))
VIDEO_SAMPLE_MS=(320,1520,2680)
VIDEO_SAMPLE_SCENES=('compat-video','compat-motion-a','compat-motion-b')
RECORD_READY='/home/mingtester/.cache/compat-recorder-ready'
EXPORT_READY='/home/mingtester/.cache/compat-recorder-exported'
EXPORT_FAILED='/home/mingtester/.cache/compat-recorder-export-failed'
RECORD_SCRIPT='/usr/lib/ming-os/compat-recorder-check.py'
FAMILY21=('amd-fx','amd-piledriver')
UNIT='/etc/systemd/system/ming-cpu-observe'


def check_rc2(build, env):
    """Reject historical/foreign/release media even if its own receipt agrees."""
    sha = env.get('CANDIDATE_SHA', '')
    digest = env.get('CANDIDATE_DIGEST', '')
    size = env.get('CANDIDATE_BYTES', '')
    require(env.get('CI') == 'true' and env.get('GITHUB_ACTIONS') == 'true'
            and env.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and env.get('GITHUB_REF') == 'refs/heads/codex/ming-os-27-rc2'
            and re.fullmatch(r'[a-f0-9]{40}', sha)
            and re.fullmatch(r'[a-f0-9]{64}', digest)
            and re.fullmatch(r'[1-9][0-9]{8,9}', size), 'invalid RC2 candidate binding')
    require(build.get('version') == '27.0.0-rc.2'
            and build.get('architecture') == 'amd64'
            and build.get('profile') == 'vm-test'
            and build.get('release_eligible') is False
            and build.get('source_commit') == sha
            and build.get('iso_sha256') == digest
            and type(build.get('iso_size')) is int and build['iso_size'] == int(size)
            and re.fullmatch(r'2700-rc2-'+sha[:12]+r'-[0-9]{8}T[0-9]{6}Z',
                             build.get('build_id', '')), 'wrong RC2 image receipt')


def check_rc3(build, env):
    """Only the pinned internal beta candidate in the dedicated CI branch."""
    sha = env.get('CANDIDATE_SHA', '')
    digest = env.get('CANDIDATE_DIGEST', '')
    size = env.get('CANDIDATE_BYTES', '')
    require(env.get('CI') == env.get('GITHUB_ACTIONS') == 'true'
            and env.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and env.get('GITHUB_REF') == 'refs/heads/codex/ming-os-27-rc3'
            and re.fullmatch(r'[a-f0-9]{40}', sha) and re.fullmatch(r'[a-f0-9]{64}', digest)
            and re.fullmatch(r'[1-9][0-9]{8,9}', size), 'invalid RC3 candidate binding')
    require(build.get('version') == '27.0.0-rc.3' and build.get('architecture') == 'amd64'
            and build.get('profile') == 'beta-candidate' and build.get('release_eligible') is True
            and build.get('xiahai_included') is False and build.get('source_commit') == sha
            and build.get('iso_sha256') == digest and type(build.get('iso_size')) is int
            and build['iso_size'] == int(size)
            and re.fullmatch(r'2700-rc3-'+sha[:12]+r'-[0-9]{8}T[0-9]{6}Z', build.get('build_id', '')),
            'wrong RC3 image receipt')


def check_release(build, env):
    from candidate_identity import RELEASE, match
    require(env.get('CI') == env.get('GITHUB_ACTIONS') == 'true'
            and env.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and env.get('GITHUB_REF') == 'refs/heads/codex/ming-os-27-release'
            and build.get('version') == RELEASE and match(build, env.get('CANDIDATE_SHA'))
            and re.fullmatch('[0-9a-f]{64}', env.get('CANDIDATE_DIGEST', ''))
            and build.get('iso_sha256') == env['CANDIDATE_DIGEST']
            and type(build.get('iso_size')) is int
            and re.fullmatch('[1-9][0-9]{8,9}', env.get('CANDIDATE_BYTES', ''))
            and str(build['iso_size']) == env['CANDIDATE_BYTES'], 'invalid release candidate receipt')


def lab_identity(vm):
    build = identity(vm)
    if build['version'] == '27.0.0':
        check_release(build, os.environ)
    elif build['version'] == '27.0.0-rc.3':
        check_rc3(build, os.environ)
    elif vm.compat_check in AMD_MODELS or build['version'] == '27.0.0-rc.2':
        check_rc2(build, os.environ)
    return build


def host_vendor():
    match = re.search(r'^vendor_id\s*:\s*(\S+)', Path('/proc/cpuinfo').read_text(), re.M)
    vendor = match.group(1) if match else ''
    return vendor if vendor in ('AuthenticAMD', 'GenuineIntel') else 'other-or-unknown'


def configure(vm,name,args):
    build = lab_identity(vm)
    amd = AMD_MODELS.get(vm.compat_check)
    if amd:
        cpu, vga, accelerator = amd.cpu, amd.adapter, 'tcg'
        supported = (vm.memory in (2048, 4096) and vm.firmware in ('bios', 'uefi')
                     and bool(vm.flags) == (vm.firmware == 'uefi'))
    else:
        cpu,vga,*_=MODELS[vm.compat_check]
        accelerator = 'kvm'
        supported = vm.memory==2048 and vm.firmware=='bios' and not vm.flags
    require(name in ('live','installed','compat-hardware') and supported
            and not vm.extended and not vm.metrics and args[args.index('-nic')+1]=='none',
            'wrong CPU lab state')
    args[args.index('-smp')+1]='2'
    args[args.index('-cpu')+1]=cpu
    scheduler = os.environ.get('MING_CPU_SCHEDULER', 'default')
    require(scheduler in ('default','single'), 'unknown scheduling mode')
    if scheduler=='single':
        require(amd and vm.compat_check in ('amd-fx','amd-piledriver')
                and accelerator=='tcg' and '-accel' not in args, 'invalid TCG scheduler override')
        # Preserve both guest CPUs and every model flag. Limit only the
        # execution of translated blocks to a single QEMU thread.
        args[args.index('-machine')+1]='q35'
        args.extend(['-accel','tcg,thread=single'])
    else:
        args[args.index('-machine')+1]='q35,accel='+accelerator
    # Keep the original VGA profile separate from two opt-in comparisons.
    # A virtual GL adapter on every boot is never reported as standard VGA.
    guest_display=os.environ.get('MING_CPU_LIVE_DISPLAY','std')
    require(guest_display in ('std','virtio-vga-gl'), 'unexpected guest display request')
    follow=os.environ.get('MING_CPU_GUEST_DISPLAY','matrix')
    require(follow in ('matrix','std','virgl') and (follow=='matrix' or vm.compat_check in FAMILY21)
            and (follow!='virgl' or guest_display=='virtio-vga-gl')
            and (follow!='std' or guest_display=='std')
            and (follow=='matrix' or os.environ.get('MING_CPU_BOOT','normal')=='normal'),
            'unsupported full-boot display experiment')
    if build['version'] in ('27.0.0-rc.3', '27.0.0'):
        require(scheduler=='default' and os.environ.get('MING_CPU_BOOT','normal')=='normal'
                and (guest_display=='std' or follow=='virgl')
                and (os.environ.get('MING_CPU_CAPTURE')=='1') == (vm.compat_check in FAMILY21)
                and (os.environ.get('MING_CPU_VIDEO')=='reference') == (vm.compat_check in FAMILY21),
                'RC3 requires the default boot and full Family 15h media checks')
    vm.virgl_phase=None
    if guest_display!='std':
        require(vm.compat_check in ('amd-fx','amd-piledriver') and accelerator=='tcg'
                and scheduler=='default' and os.geteuid()!=0 and os.environ.get('DISPLAY','').startswith(':')
                and args[args.index('-vga')+1]=='std' and args[args.index('-display')+1]=='none',
                'virgl requires an isolated unprivileged local display')
        if name=='live' or follow=='virgl':
            vm.virgl_phase=name
            args[args.index('-vga')+1]='none'
            args[args.index('-display')+1]='sdl,gl=on,full-screen=on,window-close=off'
            args.extend(['-device','virtio-vga-gl,id=minglivegpu,xres=1280,yres=800'])
    if name=='compat-hardware':
        args[args.index('-nic')+1]='user,restrict=yes,model=virtio-net-pci,ipv6=off'
        if not vm.virgl_phase:
            args[args.index('-vga')+1]='std' if follow=='std' else vga
        args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQACpu'])
    if build['version'] in ('27.0.0-rc.2','27.0.0-rc.3','27.0.0'):
        report = dict(source_commit=build['source_commit'], build_id=build['build_id'],
                      iso_sha256=build['iso_sha256'], cpu_profile=cpu,
                      accelerator_requested=accelerator, runner_cpu_vendor=host_vendor(),
                      tcg_scheduler=scheduler,
                      firmware=vm.firmware, memory_mib=vm.memory, cores=2,
                      adapter=guest_display if vm.virgl_phase else args[args.index('-vga')+1],
                      network=args[args.index('-nic')+1])
        (vm.out/f'compat-{name}-machine.json').write_text(json.dumps(report, indent=2))


def stage(vm):
    build=lab_identity(vm)
    recording=os.environ.get('MING_CPU_CAPTURE')=='1'
    with appliance(vm,False) as (g,_):
        def deploy(name,content):
            require(not g.exists(name) and not g.is_symlink(name),'lab fixture collision')
            g.write(name,content.encode())
            g.chmod(0o644,name)
        def signal(unit, path, marker):
            deploy(unit+'.path',f'''[Unit]
Description=Observe disposable CPU probe progress
[Path]
PathExists={path}
''')
            deploy(unit+'.service',f'''[Unit]
Description=Signal disposable virtual CPU probe progress
ConditionVirtualization=vm
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQACpu && echo {marker} >/dev/ttyS0'
''')
            g.ln_s('../'+Path(unit).name+'.path',
                   '/etc/systemd/system/multi-user.target.wants/'+Path(unit).name+'.path')
        require(not g.exists(RESULT) and not g.exists(READY),'previous probe')
        deploy(QABIN,Path(__file__).with_name('compat_guest.py').read_text())
        if os.environ.get('MING_CPU_VIDEO')=='reference':
            require(vm.compat_check in FAMILY21 and (build['version'] in ('27.0.0-rc.3', '27.0.0') or
                    os.environ.get('MING_CPU_GUEST_DISPLAY')=='virgl'),'wrong playback comparison')
            from playback_proof import make_reference
            make_reference(vm,g)
        tcg_arg = ' --tcg' if vm.compat_check in AMD_MODELS else ''
        if recording:
            require(build['version'] in ('27.0.0-rc.3', '27.0.0') and vm.compat_check in FAMILY21
                    and not g.exists(RECORD_READY) and not g.is_symlink(RECORD_READY)
                    and not g.exists(EXPORT_READY) and not g.is_symlink(EXPORT_READY)
                    and not g.exists(EXPORT_FAILED) and not g.is_symlink(EXPORT_FAILED), 'wrong recorder fixture scope')
            deploy(RECORD_SCRIPT,Path(__file__).with_name('compat_recorder_guest.py').read_text())
            tcg_arg += ' --record'
            require(not g.exists(VIDEO_PLAYING_MARKER) and not g.is_symlink(VIDEO_PLAYING_MARKER),'previous playing marker')
            signal(UNIT+'-video-playing',VIDEO_PLAYING_MARKER,'MING_CPU_VIDEO_PLAYING')
            for index,path in enumerate(VIDEO_SAMPLE_MARKERS):
                require(not g.exists(path) and not g.is_symlink(path),'previous video sample marker')
                signal(UNIT+f'-video-sample-{index}',path,f'MING_CPU_VIDEO_SAMPLE_{index}')
            signal(UNIT+'-recording', RECORD_READY, 'MING_CPU_RECORDER_READY')
            signal(UNIT+'-export', EXPORT_READY, 'MING_CPU_EXPORT_READY')
            signal(UNIT+'-export-failed',EXPORT_FAILED,'MING_CPU_EXPORT_FAILED')
        deploy('/etc/xdg/autostart/ming-compat-check.desktop',f'''[Desktop Entry]
Type=Application
OnlyShowIn=Ming;
Name=Ming compatibility test
Exec=/usr/bin/python3 -IB {QABIN}{tcg_arg}
''')
        signal(UNIT, RESULT, 'MING_CPU_OBSERVED')
        if vm.compat_check in AMD_MODELS:
            signal(UNIT+'-video', READY, 'MING_CPU_VIDEO_READY')


def move_guest_pointer(vm,x,y):
    width,height=vm.size
    require((width,height) in ((1280,800),(1024,768)) and 0<x<width and 0<y<height,
            'unexpected disposable pointer coordinates')
    vm.call('input-send-event',events=[dict(type='abs',data=dict(axis=axis,value=round(32767*pos/limit)))
            for axis,pos,limit in (('x',x,width-1),('y',y,height-1))])


def observe_marker(vm, markers, deadline, active_recording=False):
    serial=vm.work/'compat-hardware.serial'
    next_activity=time.monotonic()+20
    movement=0
    while time.monotonic()<deadline:
        vm.alive()
        data=serial.read_bytes()
        for marker in markers:
            if marker in data:
                return marker
        if active_recording and time.monotonic()>=next_activity:
            # Simulate the test operator's activity during a long synthetic
            # recording/export only. Leave the actual idle-lock policy intact.
            move_guest_pointer(vm,20+20*(movement%2),20)
            movement+=1
            next_activity=time.monotonic()+20
        time.sleep(.2)
    return None


def capture_fixed_video_samples(vm,first_deadline):
    """Capture each predeclared, paused browser frame once before advancing it."""
    import hashlib
    started=time.monotonic()
    entries=[]
    done=b'MING_CPU_OBSERVED'
    observed=None
    continuous={}
    try:
        expected=b'MING_CPU_VIDEO_PLAYING'
        observed=observe_marker(vm,(expected,done),first_deadline)
        if observed!=expected:
            return False,observed
        continuous=dict(scene='compat-playing.png',marker=expected.decode(),
                        marker_elapsed_ms=round(1000*(time.monotonic()-started)))
        path=vm.capture('compat-playing')
        continuous['capture_elapsed_ms']=round(1000*(time.monotonic()-started))
        continuous['sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
        vm.key('n')
        continuous['ack_elapsed_ms']=round(1000*(time.monotonic()-started))
        for index,(scene,requested) in enumerate(zip(VIDEO_SAMPLE_SCENES,VIDEO_SAMPLE_MS)):
            expected=f'MING_CPU_VIDEO_SAMPLE_{index}'.encode()
            deadline=time.monotonic()+95
            observed=observe_marker(vm,(expected,done),deadline)
            if observed!=expected:
                return False,observed
            entry=dict(index=index,requested_ms=requested,scene=scene+'.png',
                       marker=expected.decode(),marker_elapsed_ms=round(1000*(time.monotonic()-started)))
            entries.append(entry)
            path=vm.capture(scene)
            entry['capture_elapsed_ms']=round(1000*(time.monotonic()-started))
            entry['sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
            # The private local page advances only on this explicit key. Do
            # not retry or wait for a more colorful or more different frame.
            vm.key('n')
            entry['ack_elapsed_ms']=round(1000*(time.monotonic()-started))
        return True,observed
    finally:
        (vm.out/'compat-video-observation.json').write_text(json.dumps(dict(
            method='paused-presented-fixed-times',continuous=continuous,samples=entries),indent=2))


def save_shutdown(vm, phase, method, events, elapsed):
    """Preserve each installed boot's own shutdown receipt before the next boot."""
    require(phase in ('installed','compat-hardware') and vm.proc.returncode==0
            and any(event.get('event')=='SHUTDOWN' and
                    event.get('data')==dict(guest=True,reason='guest-shutdown') for event in events),
            'missing clean guest shutdown for '+phase)
    output=vm.out/f'compat-{phase}-shutdown.json'
    with output.open('x') as stream:
        json.dump(dict(phase=phase,method=method,returncode=0,seconds=elapsed,events=events),stream,indent=2)


def preserve_gui_shutdown(vm,phase):
    events=json.loads((vm.out/'shutdown-events.json').read_bytes())
    timing=json.loads((vm.out/'shutdown-timing.json').read_bytes())
    require(timing['action']=='shutdown','wrong GUI power receipt')
    save_shutdown(vm,phase,'gui-power-menu',events,timing['seconds'])



def restored_media_desktop(vm):
    """Require a real, unoccluded desktop before the normal GUI power flow."""
    from PIL import Image
    from paint import change
    from coordinates import layout
    import qinglan_pixels as pixels
    size=vm.size
    w,h=size
    with Image.open(vm.out/'desktop-again.png') as image:
        require(image.size==size,'third login changed resolution before shutdown')
        baseline=image.convert('RGB')
    box=(round(w*248/1280),round(h*110/800),round(w*965/1280),round(h*620/800))
    def interior(image):
        return image.crop(box).convert('RGB').resize((182,129))
    target=interior(baseline)
    move_guest_pointer(vm,w-68,h-119)
    until=time.monotonic()+70
    stable=None
    while time.monotonic()<until:
        source=vm.work/'frame.ppm'
        vm.call('screendump',filename=str(source))
        with Image.open(source) as raw:
            image=raw.convert('RGB')
        if image.size!=size:
            raise RuntimeError('unexpected display change after capture')
        delta=change(interior(image),target)
        desktop_ok=delta<2
        if size==(1280,800):
            plan=layout(vm)
            desktop_ok=desktop_ok and pixels.desktop_icons(image) and pixels.dock_icons(
                image,plan.center(0),plan.center(8),plan.icon)
        if desktop_ok:
            if stable is None:
                stable=time.monotonic()
            elif time.monotonic()-stable>=1.2:
                image.save(vm.out/'compat-desktop-restored.png')
                (vm.out/'compat-desktop-restored.json').write_text(json.dumps(dict(
                    baseline='desktop-again.png',display=list(size),stable_seconds=round(time.monotonic()-stable,2),
                    central_delta=round(delta,3),dock_icons_verified=size==(1280,800),passed=True)))
                return
        else:
            stable=None
        time.sleep(.4)
    image.save(vm.out/'compat-desktop-restoration-failed.png')
    raise RuntimeError('desktop did not recover after browser and recorder exit')


def gui_shutdown_evidence(vm,phase):
    """Retain this phase's actual GUI observations, even when shutdown fails."""
    start=time.time_ns()
    try:
        normal_power(vm,'shutdown')
        preserve_gui_shutdown(vm,phase)
    finally:
        for label in ('start','panel','confirmation'):
            path=vm.out/f'shutdown-{label}.png'
            if path.is_file() and path.stat().st_mtime_ns>=start:
                with (vm.out/f'compat-{phase}-shutdown-{label}.png').open('xb') as target:
                    target.write(path.read_bytes())


def empty_test_card(im):
    # Accounts can have different avatars. Check the synthetic account and
    # the field itself, including its hint, eye icon and right-hand button.
    # When LightDM is still preparing, the button is on the left instead.
    from update_gui import color, ocr
    # The second QXL boot may negotiate XGA instead of WXGA. This card
    # stays centred in logical pixels. Do not resize or hunt for a similar
    # field anywhere else on the screen.
    if im.size not in ((1280, 800), (1024, 768)):
        return False
    dx, dy = (im.size[0]-1280)//2, (im.size[1]-800)//2

    def box(x, y, right, bottom):
        return x+dx, y+dy, right+dx, bottom+dy

    if (color(im, box(747, 455, 804, 504), (8, 115, 88), 7)[1] <= 900
            or color(im, box(525, 468, 628, 495), (132, 148, 146), 20)[1] <= 120
            or color(im, box(640, 468, 720, 495), (255, 255, 255), 3)[1] <= 2080
            or color(im, box(724, 456, 754, 503), (77, 95, 90), 25)[1] <= 35):
        return False
    return ocr(im, box(454, 350, 825, 400), "eng", 7, 3).lower() == "mingtester"


def shutdown_after_input(vm):
    # Input opens Settings again after desktop_checks has already verified
    # and closed it once. Under TCG Alt+F4 can still be draining when the
    # first Start click arrives. Verify the real desktop before *any* click.
    if vm.compat_check in AMD_MODELS:
        start = time.monotonic()
        ready_after_close(vm, "input-settings")
        proof = dict(same_desktop=True, dock_icons_verified=True, before_start_click=True,
                     seconds=round(time.monotonic()-start, 3))
        with (vm.out/"compat-after-input.json").open("x") as handle:
            json.dump(proof, handle)
    gui_shutdown_evidence(vm, "installed")


def exercise(vm,secret):
    build=lab_identity(vm)
    amd=AMD_MODELS.get(vm.compat_check)
    persistent_gl=os.environ.get('MING_CPU_GUEST_DISPLAY','matrix')=='virgl'
    if persistent_gl:
        require(vm.compat_check in ('amd-fx','amd-piledriver') and
                vm.virgl_phase=='installed','wrong installed GPU profile')
        amd=replace(amd,adapter='virtio-vga-gl')
    elif os.environ.get('MING_CPU_GUEST_DISPLAY')=='std':
        require(vm.compat_check in FAMILY21,'unexpected standard VGA override')
        amd=replace(amd,adapter='std')
    if amd:
        cpu,display=amd.cpu,amd.adapter
        expected_kvm=False
    else:
        cpu,display,sse,avx,avx2=MODELS[vm.compat_check]
        expected_kvm=True
    require(vm.call('query-kvm')['enabled'] is expected_kvm, 'wrong installed guest accelerator')
    desktop_checks(vm,'compat-')
    from input_gui import pinyin
    pinyin(vm)
    shutdown_after_input(vm)
    stage(vm)
    vm.boot('compat-hardware')
    signin(vm,secret,False)
    kvm_enabled=vm.call('query-kvm')['enabled']
    require(kvm_enabled is expected_kvm,'wrong hardware guest accelerator')
    color_probe=os.environ.get('MING_CPU_VIDEO')=='reference'
    recording=os.environ.get('MING_CPU_CAPTURE')=='1'
    deadline=time.monotonic()+(570 if color_probe else (420 if amd else 150))
    ready=b'MING_CPU_VIDEO_READY'
    done=b'MING_CPU_OBSERVED'
    if recording:
        complete,marker=capture_fixed_video_samples(vm,deadline)
        if complete:
            recorder_ready=b'MING_CPU_RECORDER_READY'
            marker=observe_marker(vm,(recorder_ready,done),time.monotonic()+180)
            if marker==recorder_ready:
                vm.capture('compat-recorder-screen')
                export_ready=b'MING_CPU_EXPORT_READY'
                export_failed=b'MING_CPU_EXPORT_FAILED'
                marker=observe_marker(vm,(export_ready,export_failed,done),time.monotonic()+540,active_recording=True)
                if marker in (export_ready,export_failed):
                    vm.capture('compat-recorder-export' if marker==export_ready else 'compat-recorder-export-failed')
                    marker=observe_marker(vm,(done,),time.monotonic()+35)
    else:
        marker=observe_marker(vm,(ready,done) if amd else (done,),deadline)
        vm.capture('compat-video')
        if amd and marker==ready:
            if color_probe:
                for label in ('compat-motion-a','compat-motion-b'):
                    time.sleep(.74)
                    vm.capture(label)
            marker=observe_marker(vm,(done,),deadline)
        else:
            time.sleep(10)
    vm.capture('compat-after-video')
    size=vm.size
    if recording and marker==done:
        restored_media_desktop(vm)
    if size==(1280,800):
        gui_shutdown_evidence(vm,'compat-hardware')
    else:
        # A new video adapter can negotiate a different display. Never send
        # absolute clicks to an unrecognized geometry.
        start=time.monotonic()
        vm.call('system_powerdown')
        require(vm.proc.wait(timeout=120)==0,'ACPI shutdown failed')
        events=list(vm.terminal_events)
        for line in vm.stream:
            event=json.loads(line)
            if event.get('event') in ('SHUTDOWN','RESET'):
                events.append(event)
        from run import finish_power_monitor
        finish_power_monitor(vm,'shutdown',events)
        save_shutdown(vm,'compat-hardware','acpi-system-powerdown',events,round(time.monotonic()-start,2))
    require(marker==done,'no probe response')
    with appliance(vm,True) as (g,_):
        require(g.is_file(RESULT) and not g.is_symlink(RESULT) and g.filesize(RESULT)<2048,'unexpected record')
        row=json.loads(g.read_file(RESULT))
        if color_probe:
            from playback_proof import observe
            picture_ok=observe(vm,g,row)
        if recording:
            from playback_proof import observe_recording
            recording_ok=observe_recording(vm,g,row)
        if build['version'] in ('27.0.0-rc.3', '27.0.0'):
            from compat_signals import observe_signals
            signals_ok=observe_signals(vm,g)
    require(set(row)<=set('phase cores amd_vendor cpu_family long_mode nx pni cx16 lahf_lm sse2 ssse3 sse4a sse4_1 sse4_2 avx avx2 fma fma4 f16c xop tbm popcnt bmi1 bmi2 aes xsave xsaveopt private_dhcp default_route netdev detached cairo render_node drm compat mesa_software frames_lower_bound browser_signal elapsed_ms browser_window_closed browser_exit_code fault_line fault_code efi memory_kib radeon_module_available amdgpu_module_available radeon_firmware_present amdgpu_firmware_present radeon_loaded amdgpu_loaded virtual_graphics_driver virtio_gpu_bound virgl_renderer native_1280x800 independent_clip control_color_portable control_color_native reference_color_portable reference_color_native recorder_exit_code'.split())
            and all(type(v) in (bool,int) for k,v in row.items() if k!='phase')
            and row.get('phase') in 'session cpu network graphics synthetic_media firefox recorder done'.split(),'unexpected probe data')
    row['ime']=json.loads((vm.out/'input-proof.json').read_bytes()).get('converted')=='网络'
    row.update(cpu_profile=cpu,adapter=display,display=list(size),private_network=True,first_boot_std=not persistent_gl,
               first_boot_adapter='virtio-vga-gl' if persistent_gl else 'std')
    if amd or build['version'] in ('27.0.0-rc.2','27.0.0-rc.3','27.0.0'):
        row.update(profile=vm.compat_check, firmware=vm.firmware, memory_mib=vm.memory,
                   source_commit=build['source_commit'], build_id=build['build_id'],
                   iso_sha256=build['iso_sha256'], qemu_version=subprocess.check_output(
                       ['qemu-system-x86_64','--version'],universal_newlines=True,timeout=10).splitlines()[0],
                   executor='kvm-cpuid-mask' if kvm_enabled else 'tcg-isa-emulation',
                   runner_cpu_vendor=host_vendor(), physical_hardware_tested=False,
                   tcg_scheduler=os.environ.get('MING_CPU_SCHEDULER','default'),
                   live_boot={'graphics':'compatibility-graphics','legacy-fpu':'temporary-live-noxsave','normal':'default'}[
                       os.environ.get('MING_CPU_BOOT','normal')],
                   live_adapter=os.environ.get('MING_CPU_LIVE_DISPLAY','std'),
                   installed_boot='default',amd_graphics_hardware_tested=False, tcg_xsaveopt_added=bool(amd and 'xsaveopt=on' in cpu),
                   desktop_apps_observed=[
                       'files','store','recorder','papyrus','settings','search','mingtea'],
                   desktop_input_action='pinyin committed and opened Network Settings')
    (vm.out/'compat.json').write_text(json.dumps(row,indent=2))
    print('Profile measurements',row,flush=True)
    require(row['phase']=='done' and row['cores']==2 and row['sse2'], 'wrong CPU or phase')
    if amd:
        if os.environ.get('MING_CPU_BOOT')=='legacy-fpu':
            option=json.loads((vm.out/'live-cpu-option.json').read_text())
            require(option['submitted'] and option['persistent'] is False and option['cpu_profile']==cpu
                    and row['avx'] is True and row['xsave'] is True and row['xsaveopt'] is True
                    and row['live_adapter']=='std' and row['installed_boot']=='default',
                    'installed machine must restore its full virtual CPU features')
        if persistent_gl:
            for phase in ('live','installed','compat-hardware'):
                receipt=json.loads((vm.out/('compat-'+phase+'-gpu.json')).read_text())
                require(receipt==dict(device='virtio-vga-gl',phase=phase,physical_gpu=False,
                        isolated=True,verified_by='QMP'), 'incomplete virtual GPU readback')
        validate_amd(row, amd, vm.memory, vm.firmware)
        require(row.get('browser_window_closed') is True and type(row.get('browser_exit_code')) is int
                and row['browser_exit_code'] == 0,
                'Firefox did not close its synthetic media window normally')
    else:
        require((row['sse4_2'],row['avx'],row['avx2'])==(sse,avx,avx2),'wrong CPU capabilities')
    require(row.get('private_dhcp') and row['ime'] and row['browser_signal']==0
            and row['frames_lower_bound']>=60,'no DHCP, IME or local 720p playback')
    if color_probe:
        require(picture_ok and row['independent_clip'] and row['reference_color_portable'],
                'no independently verified moving color video on the real guest display')
    if recording:
        require(recording_ok and row.get('recorder_exit_code')==0, 'actual recorder or export color/motion failed')
    if build['version'] in ('27.0.0-rc.3', '27.0.0'):
        require(signals_ok and row.get('live_boot')==row.get('installed_boot')=='default'
                and not row.get('compat'), 'illegal instruction or nondefault boot observed')
        if vm.compat_check in FAMILY21:
            startup=json.loads((vm.out/'compat-live-startup.json').read_bytes())
            require(startup.get('explicit_failure') is False and startup.get('retried') is False,
                    'default installer did not start without retry')
    (vm.out/'passed.txt').write_text('Isolated two-core CPU and graphics profile passed.\n')


def validate_amd(row, profile, memory, firmware):
    require(row.get('amd_vendor') is True and row.get('cpu_family') == profile.family
            and row.get('long_mode') is True and row.get('nx') is True and row.get('pni') is True
            and row.get('cx16') is True and row.get('lahf_lm') is True
            and all(row.get(flag) is expected for flag, expected in zip(AMD_FLAGS, profile.features)),
            'wrong observed AMD instruction capabilities')
    if 'xsaveopt=on' in profile.cpu:
        require(row.get('xsave') is True and row.get('xsaveopt') is True,
                'TCG compatibility extension not observed on every CPU')
    require(all(row.get(flag) is False for flag in ('fma4', 'xop', 'tbm')),
            'unexpected unsupported AMD extension')
    require(row.get('efi') is (firmware == 'uefi') and type(row.get('memory_kib')) is int
            and memory*1024*0.8 < row['memory_kib'] <= memory*1024,
            'wrong installed firmware or available guest RAM')
    require(all(row.get(item) is True for item in ('radeon_module_available', 'amdgpu_module_available',
                                                    'radeon_firmware_present', 'amdgpu_firmware_present')),
            'missing Radeon or AMDGPU module/firmware inventory')
    if profile.adapter=='virtio-vga-gl':
        require(row.get('adapter')=='virtio-vga-gl' and not row['first_boot_std']
                and row.get('live_boot')==row.get('installed_boot')=='default'
                and all(row.get(k)=='virtio-vga-gl' for k in ('first_boot_adapter','live_adapter'))
                and all(row.get(k) is True for k in ('drm','render_node','virtual_graphics_driver','virtio_gpu_bound','virgl_renderer','native_1280x800')),
                'expected guest VirGL rendering on all three virtual boots')
    if profile.adapter == 'std':
        require(all(row.get(item) is True for item in ('cairo', 'mesa_software', 'drm')),
                'standard VGA software rendering not observed')
