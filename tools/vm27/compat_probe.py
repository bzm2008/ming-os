"""Install the exact image with a restricted instruction set, then exercise X11."""
import json
from pathlib import Path
import time
from run import signin,desktop_checks,normal_power
from update_fixture import appliance, identity, require

# CPUID masking on KVM exercises instruction dispatch. It cannot reproduce
# the speed, firmware, silicon quirks or thermals of a physical machine.
MODELS={'opteron':('Opteron_G3','std',False,False,False),
        'core2':('core2duo','std',False,False,False),
        'westmere':('Westmere','virtio',True,False,False),
        'sandy':('SandyBridge','qxl',True,True,False),
        'haswell':('Haswell-noTSX','std',True,True,True)}
QABIN='/usr/lib/ming-os/compat-check.py'
RESULT='/home/mingtester/.cache/compat-seen.json'
UNIT='/etc/systemd/system/ming-cpu-observe'


def configure(vm,name,args):
    cpu,vga,*_=MODELS[vm.compat_check]
    require(name in ('live','installed','compat-hardware') and vm.memory==2048 and vm.firmware=='bios'
            and not vm.extended and not vm.metrics and not vm.flags and args[args.index('-nic')+1]=='none',
            'wrong CPU lab state')
    args[args.index('-smp')+1]='2'
    args[args.index('-cpu')+1]=cpu
    if name=='compat-hardware':
        args[args.index('-nic')+1]='user,restrict=yes,model=virtio-net-pci,ipv6=off'
        args[args.index('-vga')+1]=vga
        args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQACpu'])


def stage(vm):
    with appliance(vm,False) as (g,_):
        def deploy(name,content):
            require(not g.exists(name) and not g.is_symlink(name),'lab fixture collision')
            g.write(name,content.encode())
            g.chmod(0o644,name)
        require(not g.exists(RESULT),'previous probe')
        deploy(QABIN,Path(__file__).with_name('compat_guest.py').read_text())
        deploy('/etc/xdg/autostart/ming-compat-check.desktop',f'''[Desktop Entry]
Type=Application
OnlyShowIn=Ming;
Name=Ming compatibility test
Exec=/usr/bin/python3 -IB {QABIN}
''')
        deploy(UNIT+'.path',f'''[Unit]
Description=Observe the local decode check
[Path]
PathExists={RESULT}
''')
        deploy(UNIT+'.service','''[Unit]
Description=Signal completion of the local virtual CPU probe
ConditionVirtualization=vm
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQACpu && echo MING_CPU_OBSERVED >/dev/ttyS0'
''')
        g.ln_s('../ming-cpu-observe.path','/etc/systemd/system/multi-user.target.wants/ming-cpu-observe.path')


def exercise(vm,secret):
    identity(vm)
    cpu,display,sse,avx,avx2=MODELS[vm.compat_check]
    desktop_checks(vm,'compat-')
    from input_gui import pinyin
    pinyin(vm)
    normal_power(vm,'shutdown')
    stage(vm)
    vm.boot('compat-hardware')
    signin(vm,secret,False)
    deadline=time.monotonic()+150
    seen=False
    while time.monotonic()<deadline:
        vm.alive()
        if b'MING_CPU_OBSERVED' in (vm.work/'compat-hardware.serial').read_bytes():
            seen=True
            break
        time.sleep(.2)
    vm.capture('compat-video')
    time.sleep(10)
    vm.capture('compat-after-video')
    size=vm.size
    if size==(1280,800):
        normal_power(vm,'shutdown')
    else:
        # A new video adapter can negotiate a different display. Never send
        # absolute clicks to an unrecognized geometry.
        vm.call('system_powerdown')
        require(vm.proc.wait(timeout=120)==0,'ACPI shutdown failed')
    require(seen,'no probe response')
    with appliance(vm,True) as (g,_):
        require(g.is_file(RESULT) and not g.is_symlink(RESULT) and g.filesize(RESULT)<2048,'unexpected record')
        row=json.loads(g.read_file(RESULT))
    require(set(row)<=set('phase cores sse2 ssse3 sse4_1 sse4_2 avx avx2 private_dhcp default_route netdev detached cairo render_node drm compat mesa_software frames_lower_bound browser_signal elapsed_ms fault_line fault_code'.split())
            and all(type(v) in (bool,int) for k,v in row.items() if k!='phase')
            and row.get('phase') in 'session cpu network graphics synthetic_media firefox done'.split(),'unexpected probe data')
    row['ime']=json.loads((vm.out/'input-proof.json').read_bytes()).get('converted')=='网络'
    row.update(cpu_profile=cpu,adapter=display,display=list(size),private_network=True,first_boot_std=True)
    (vm.out/'compat.json').write_text(json.dumps(row,indent=2))
    print('Profile measurements',row,flush=True)
    require(row['phase']=='done' and row['cores']==2 and row['sse2']
            and (row['sse4_2'],row['avx'],row['avx2'])==(sse,avx,avx2),'wrong CPU capabilities or phase')
    require(row.get('private_dhcp') and row['ime'] and row['browser_signal']==0
            and row['frames_lower_bound']>=60,'no DHCP, IME or local 720p playback')
    (vm.out/'passed.txt').write_text('Isolated two-core CPU and graphics profile passed.\n')
