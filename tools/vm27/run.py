"""Boot the unmodified ISO offline with a single new disposable image."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
from PIL import Image
from coordinates import layout, power_tiles
from candidate_identity import INSTALLER_ISOS, PROFILES

# QEMU and OCR share a small runner. Do not let Tesseract starve the VM.
os.environ['OMP_THREAD_LIMIT'] = '1'


def verified_iso(folder):
    receipt = json.loads((folder/'build.json').read_text())
    iso, = folder.glob('*.iso')
    from candidate_identity import match, verify_profile
    if (not iso.is_file() or iso.is_symlink() or receipt['iso_size'] != iso.stat().st_size or
            not match(receipt, os.environ['CANDIDATE_SHA']) or
            iso.name != 'ming-os-' + receipt['version'] + '-amd64.iso'):
        raise ValueError('invalid test media identity')
    verify_profile(folder, receipt)
    with iso.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != receipt['iso_sha256']:
            raise ValueError('media digest mismatch')
    return iso


AMD_PROFILES = ('amd-k8','amd-k10','amd-bobcat','amd-fx','amd-piledriver','amd-zen')


class VM:
    def __init__(self, work, evidence, firmware, memory=4096, *, disk_gib=48):
        if type(disk_gib) is not int or disk_gib not in ((20, 24, 32, 48, 64) if getattr(self, 'mbr_probe', False) else (48, 64)):
            raise ValueError('unsupported disposable disk size')
        self.disk_gib = disk_gib
        self.memory = memory
        self.work, self.out, self.firmware = work, evidence, firmware
        self.disk = work/'disposable.qcow2'
        self.proc = None
        self.seq = 0
        self.monitor = work/'qmp'
        subprocess.run(['qemu-img','create','-f','qcow2',str(self.disk),f'{self.disk_gib}G'],check=True)
        self.flags = []
        if firmware == 'uefi':
            ovmf = Path('/usr/share/OVMF')
            code = ovmf/'OVMF_CODE_4M.fd'
            nvram = work/'nvram.fd'
            shutil.copyfile(ovmf/'OVMF_VARS_4M.fd',nvram)
            self.flags = ['-drive',f'if=pflash,format=raw,unit=0,readonly=on,file={code}',
                          '-drive',f'if=pflash,format=raw,unit=1,file={nvram}']

    def boot(self, name, iso=None):
        if self.proc and self.proc.poll() is None:
            raise RuntimeError('VM is already running')
        self.terminal_events = []
        self.virgl_phase = None
        self.monitor.unlink(missing_ok=True)
        net = getattr(self,'online_check',False) and name == 'installed' and iso is None
        player = name=='playing' and getattr(self,'player_check',None) in ('cctv1','cctv13')
        if player:
            assert iso is None and not net and os.environ.get('GITHUB_ACTIONS')=='true'
            net=True
        update = getattr(self,'update_check',False) and name=='update-check' and iso is None
        nic = 'user,model=virtio-net-pci,ipv6=off' if net else 'none'
        if update:
            nic = 'user,restrict=yes,model=virtio-net-pci,ipv6=off'
        args = ['qemu-system-x86_64','-machine','q35,accel=kvm','-cpu','host','-m',str(self.memory),
                '-smp','4','-vga','std','-display','none','-nic',nic,'-no-reboot',
                '-device','qemu-xhci','-device','usb-tablet','-qmp',f'unix:{self.monitor},server=on,wait=off',
                '-drive',f'file={self.disk},if=virtio,format=qcow2',
                '-serial',f'file:{self.work}/{name}.serial',*self.flags]
        if getattr(self, 'native_secure_boot', False):
            if self.firmware != 'uefi' or nic != 'none':
                raise ValueError('enrolled OVMF may only run within the private UEFI test')
            args[args.index('-machine') + 1] = 'q35,accel=kvm,smm=on'
        if (getattr(self,'resume_check',False) and self.firmware=='bios'
                and os.environ.get('SLEEP_VARIANT')=='legacy_pc'):
            args[args.index('-machine')+1]='pc,accel=kvm'
        if getattr(self, 'mbr_probe', False):
            self.configure_mbr(name, iso, args)
        if name == "vendor-session":
            from vendor_probe import configure as vendor_machine
            vendor_machine(self, iso, args)
        if getattr(self,"compat_check",False):
            from compat_probe import configure
            configure(self,name,args)
        if player:
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAPlayer',
                         '-audiodev','none,id=silent','-device','intel-hda','-device','hda-output,audiodev=silent'])
        extra=0
        if getattr(self, 'preservation_media', None) is not None:
            from preservation_pin import windows_arguments
            if nic != 'none' or iso is not None or self.firmware != 'uefi' or self.disk_gib != 64:
                raise ValueError('expected an offline installed preservation guest')
            args.extend(windows_arguments(self))
            extra=1
        writable_lab = getattr(self, 'cow_check', False)
        probe_disks = name in ('live', 'installed') and getattr(self, 'storage_check', False)
        # Only the writable-secondary witness disconnects all data disks
        # before the very first cold boot. Keep its primary serial stable.
        writable_live = writable_lab and name == 'live'
        if probe_disks or name.startswith('storage-'):
            # Give the new QCOW2 an explicit controller before any data image.
            # Implicit virtio disks can be enumerated after explicit devices.
            boot_disk = args.index('-drive')
            assert args[boot_disk + 1] == f'file={self.disk},if=virtio,format=qcow2'
            order = '' if iso else ',bootindex=1'
            args[boot_disk:boot_disk+2] = [
                '-drive', f'file={self.disk},if=none,format=qcow2,id=installed',
                '-device', 'virtio-blk-pci,drive=installed,serial=MingSystem' + order]
        if probe_disks:
            from storage_probe import windows_arguments, windows_count
            if nic != 'none' or bool(iso) != (name == 'live') or self.firmware not in ('bios', 'uefi'):
                raise ValueError('unexpected multi-disk fixture environment')
            if writable_live:
                from storage_cow import prepare
                prepare(self, args, boot_disk)
                if getattr(self, "replacement_check", False):
                    from storage_replacement import arm
                    arm(self,args)
                extra = windows_count(self)
            elif not writable_lab:
                args.extend(windows_arguments(self))
                extra = windows_count(self)
        if name.startswith('storage-'):
            from storage_probe import arguments, extra_devices, PHASES
            phase = name[8:]
            if not getattr(self, 'storage_check',False) or iso or phase not in PHASES or nic!='none':
                raise ValueError('expected disconnected storage test')
            args.extend(arguments(self, phase))
            extra=extra_devices(self, phase)
        if name=='performance':
            if not (self.performance_check in ('short','hour','limited','pilot') and iso is None and nic=='none'):
                raise ValueError('performance test requires an isolated offline guest')
            if self.performance_check=='limited':
                from performance_beta2 import THROTTLE
                args[args.index('-drive')+1]+=THROTTLE
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAPerformance'])
        if name in ('owner-check','owner-reboot'):
            if not (getattr(self, 'owner_check', False) and iso is None and nic == 'none'):
                raise RuntimeError('owner checks require an offline disposable guest')
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAOwner'])
        if name=='authlab':
            if not (getattr(self, 'authlab_check', False) and iso is None and nic == 'none'):
                raise RuntimeError('account checks require a private offline test session')
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAAuthLab'])
        if name=='typing':
            if not (getattr(self, 'typing_check', False) and iso is None and nic == 'none'):
                raise RuntimeError('typing checks require a private offline test session')
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQATyping'])
        if name == 'ab':
            if not (getattr(self, 'ab_check', False) and iso is None and nic == 'none'):
                raise RuntimeError('application benchmarks require an offline disposable guest')
            args.extend(['-smbios', 'type=1,manufacturer=QEMU,product=MingQAApps'])
        if name=='workspace':
            if not (getattr(self, 'workspace_check', False) and iso is None and nic == 'none'):
                raise RuntimeError('desktop workspace checks require an offline disposable guest')
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAWorkspace'])
        if name=='control-check':
            if not (self.controls_check and iso is None and nic=='none'):
                raise ValueError('system controls require a guest with no network')
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAControls',
                         '-audiodev','none,id=silent','-device','intel-hda','-device','hda-output,audiodev=silent'])
        if name=='wifi-local':
            if not (getattr(self,'wifi_check',False) and iso is None and nic=='none'):
                raise RuntimeError('virtual radio test requires a disconnected CI guest')
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAWifi'])
        if update:
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQAUpdate'])
        if name == 'restarted' and getattr(self, 'observe_display',False):
            assert self.interaction_check and not self.metrics and nic=='none' and not iso
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingQADisplay'])
        if name == 'restarted' and getattr(self,'metrics',False):
            args.extend(['-smbios','type=1,manufacturer=QEMU,product=MingLabBeta'])
        if iso:
            args.extend(['-cdrom',str(iso),'-boot','order=d'])
        elif probe_disks or name.startswith('storage-') or (
                getattr(self, 'mbr_probe', False) and getattr(self, 'bootindex_only', False)):
            args.extend(['-boot','strict=on'])
        else:
            args.extend(['-boot','order=c'])
        self.proc = subprocess.Popen(args)
        for _ in range(100):
            if self.monitor.exists():
                break
            self.alive()
            time.sleep(.1)
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(15)
        self.sock.connect(str(self.monitor))
        self.stream = self.sock.makefile('rwb')
        assert 'QMP' in json.loads(self.stream.readline())
        self.call('qmp_capabilities')
        if getattr(self, 'compat_check', None):
            path = self.out/f'compat-{name}-machine.json'
            machine = json.loads(path.read_bytes())
            query = self.call('query-kvm')
            actual = {key:query[key] for key in ('enabled', 'present')}
            machine['query_kvm'] = actual
            path.write_text(json.dumps(machine, indent=2))
            if (machine['accelerator_requested'] not in ('tcg', 'kvm') or
                    any(type(v) is not bool for v in actual.values()) or
                    actual['enabled'] != (machine['accelerator_requested'] == 'kvm') or
                    (actual['enabled'] and not actual['present'])):
                raise RuntimeError('QEMU accelerator differs from requested mode')
        if self.virgl_phase is not None:
            devices=self.call('qom-list',path='/machine/peripheral')
            if ([d['type'] for d in devices if d['name']=='minglivegpu']!=['child<virtio-vga-gl>'] or
                    self.call('query-kvm')['enabled'] is not False or self.compat_check not in ('amd-fx','amd-piledriver')
                    or name!=self.virgl_phase or args[args.index('-nic')+1]!=('none' if name!='compat-hardware'
                                  else 'user,restrict=yes,model=virtio-net-pci,ipv6=off')):
                raise RuntimeError('unverified GL console or network mode')
            from isolated_display import ready_window
            ready_window(self.proc)
            (self.out/('compat-'+name+'-gpu.json')).write_text(json.dumps(dict(device='virtio-vga-gl',
                 phase=name,physical_gpu=False,isolated=True,verified_by='QMP')))
        disks = [d['inserted'] for d in self.call('query-block') if 'inserted' in d]
        disks = [d for d in disks if not d['file'].endswith('.fd')]
        if writable_live:
            from storage_cow import connected
            connected(self, disks, iso)
        elif probe_disks:
            writable = [item['file'] for item in disks if not item['ro']]
            large_disks = [item["file"] for item in disks
                           if item["image"]["virtual-size"] == self.disk_gib * 1024**3]
            if writable != [str(self.disk)] or large_disks != writable:
                raise RuntimeError('the disposable system disk must be the only writable disk')
        expected = (['qcow2'] * 4 + ['raw'] if writable_live
                    else ['qcow2'] + ['raw'] * (extra + int(bool(iso))))
        if sorted(d['drv'] for d in disks) != expected:
            raise RuntimeError('unexpected virtual media')
        (self.out/f'{name}-media.json').write_text(json.dumps({
            'phase':name,'firmware':self.firmware,'memory_mib':self.memory,'network':'restricted' if update or name in ('compat-hardware','vendor-session') else ('user-nat' if net else 'none'),
            'drives':[{'name':Path(d['file']).name,'type':d['drv'],'readonly':d['ro']} for d in disks]},indent=2))

    def alive(self):
        if self.proc.poll() is not None:
            raise RuntimeError('guest exited early')

    def call(self,command,**args):
        self.stream.write((json.dumps({'execute':command,'arguments':args})+'\n').encode())
        self.stream.flush()
        while True:
            item = self.stream.readline()
            if not item:
                raise ConnectionError('QMP monitor closed before replying')
            data = json.loads(item)
            # The guest can shut down while a diagnostic screendump is
            # outstanding. Keep terminal events received before its response.
            if data.get('event') in ('SHUTDOWN','RESET'):
                self.terminal_events.append(data)
            if 'error' in data:
                if (command=='screendump' and getattr(self,'virgl_phase',None) and
                        data['error']=={'class':'GenericError','desc':'no surface'}):
                    from isolated_display import present
                    return present(self,args['filename'])
                raise RuntimeError(data['error'])
            if 'return' in data:
                return data['return']

    def key(self,chord):
        keys = [{'type':'qcode','data':x} for x in chord.split('+')]
        if getattr(self, "compat_check", None) in AMD_PROFILES:
            # A held key is released on QEMU's virtual timer. During TCG
            # startup it may still be down when another monitor request
            # arrives. Explicit release is independent of timer progress.
            self.call("input-send-event",events=[
                {"type":"key","data":{"down":state,"key":key}}
                for state, sequence in ((True,keys),(False,reversed(keys))) for key in sequence])
            time.sleep(.27)
        else:
            self.call('send-key', keys=keys, **{'hold-time':65})
            time.sleep(.15)

    def click(self,x,y):
        w,h=self.size
        if not (0<x<w and 0<y<h):
            raise ValueError('outside guest')
        events = [{'type':'abs','data':{'axis':k,'value':round(32767*v/(n-1))}}
                  for k,v,n in [('x',x,w),('y',y,h)]]
        self.call('input-send-event',events=events)
        time.sleep(.25)
        for pressed in (True,False):
            self.call('input-send-event',events=[{'type':'btn','data':{'button':'left','down':pressed}}])
            if not pressed:
                self.released=time.monotonic()
            time.sleep(.12)

    def capture(self,name):
        self.alive()
        raw=self.work/'frame.ppm'
        self.call('screendump',filename=str(raw))
        with Image.open(raw) as im:
            self.size=im.size
            im.save(self.out/(name+'.png'))
        return self.out/(name+'.png')

    def wait(self,name,pattern,timeout=100,interval=3):
        # Instruction-level emulation takes longer than hardware virtualization.
        # Preserve the content assertions and the measured power-off budget.
        if getattr(self, "compat_check", None) in AMD_PROFILES:
            timeout = {'finished':2040,'partition':300}.get(name, min(timeout * 3, 960))
        if (getattr(self,'compat_check',None) in ('amd-fx','amd-piledriver') and
                name in ('live','partition','account','finished','greeter','greeter-again','installed')):
            (self.out/'compat-wait.json').write_text(json.dumps({'last_wait':name,'timeout_seconds':timeout}))
        deadline=time.monotonic()+timeout
        second_tcg = name == 'restarted' and getattr(self, 'compat_check', None) in AMD_PROFILES
        last_state = 'unreadable'
        while time.monotonic()<deadline:
            time.sleep(interval)
            p=self.capture(name)
            try:
                text=subprocess.check_output(['tesseract',str(p),'stdout','-l','chi_sim+eng','--psm','11'],
                                             stderr=subprocess.DEVNULL,universal_newlines=True,timeout=15)
            except subprocess.TimeoutExpired:
                print('OCR timeout, observing the next frame', name, flush=True)
                continue
            text=re.sub(r'\s+','',text)
            if second_tcg:
                last_state = relogin_state(text)
            if re.search(pattern,text,re.I):
                print('Observed',name,self.size,flush=True)
                return text
            if re.search('安装失败|InstallationFailed|InstallationError',text,re.I):
                raise RuntimeError('Calamares reported failure')
            if name=='finished' and re.search('输入密码.*解锁|密码不正确.*重试',text):
                raise RuntimeError('unexpected idle lock on the unattended live installer')
        if second_tcg:
            # This frame may still be a login prompt. Do not export pixels,
            # OCR output, serial content or any authentication data.
            with (self.out/'compat-relogin-timeout.json').open('x') as stream:
                json.dump(dict(last_observation=last_state, timeout_seconds=timeout), stream)
        if name=='greeter' and os.environ.get('MING_PRELOGIN_EVIDENCE')=='1':
            from compat_login_failure import before_first_input
            before_first_input(self)
        raise RuntimeError('timed out at '+name)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=20)


def relogin_state(text):
    """A finite diagnosis only. The normal desktop and OOBE gates remain mandatory."""
    if re.search('密码不正确|登录失败|密码错误|认证失败',text):
        return 'login-rejected'
    if re.search('欢迎使用MingOS|稍后设置|选择桌面外观',text):
        return 'first-run'
    if re.search('欢迎回来|输入登录密码|mingtester',text,re.I):
        return 'greeter'
    return 'other' if text else 'unreadable'


def await_empty_card(read_empty, clock=time.monotonic, pause=time.sleep):
    # TCG can stop painting between the login card and its active entry.
    # Observe the known empty account card twice, with no clicks or input.
    start = clock()
    prior = False
    while clock() - start < 28:
        found = read_empty()
        if found and prior == found and clock() - start < 28:
            return found
        prior = found
        pause(1)
    raise RuntimeError('no stable empty card before the disposable account login')


def signin(vm, secret, first):
    from initial_owner import fresh, inspect_screen, provision
    if fresh(vm):
        if first:
            provision(vm,secret)
        else:
            inspect_screen(vm,False)
        time.sleep(.5)
    else:
        page=vm.wait("greeter" if first else "greeter-again",r"mingtester|切换用户|欢迎回来|输入登录密码|登录密码|输入您的密码|请输入您的密码|选择登录账户|输入用户名|ming-pc|mingpc|取消.*登录",90)
        # The AMD lab always creates its exact single owner. An early OCR
        # result must not cause even a username to be typed into its password box.
        guarded = getattr(vm, 'compat_check', None) in AMD_PROFILES
        if not guarded and not re.search('欢迎回来|mingtester|切换用户',page,re.I):
            for c in "mingtester":
                vm.key(c)
            if re.search('输入您的密码|取消.*登录|ming-pc|mingpc',page,re.I):
                vm.key('tab')
            else:
                vm.key('ret')
            time.sleep(1.5)
            vm.capture('username' if first else 'username-again')
        time.sleep(2)
        if first and getattr(vm, 'interaction_check', False):
            # The first OCR hit may be during LightDM's account selection.
            # Require the settled, empty password field before both submissions.
            from interaction_gui import ready_login
            ready_login(vm)
        if guarded:
            from owner_probe import frame
            from compat_probe import empty_test_card

            def observation():
                image = frame(vm)
                return image.size if empty_test_card(image) else False

            size = await_empty_card(observation)
            role = "first" if first else "again"
            with (vm.out / ("compat-empty-card-" + role + ".json")).open("x") as out:
                json.dump(dict(geometry=list(size), same_size_consecutive_samples=2,
                               empty=True, exact_test_owner=True, pre_input=True), out)
            print('Verified empty test account card on consecutive samples', size, flush=True)
    for c in secret:
        vm.key(c)
    vm.key('ret')
    if first:
        vm.wait('welcome',r'欢迎使用MingOS|稍后设置|认识.*存储|选择桌面外观',75)
        if getattr(vm, "layout_check", False):
            from layout_probe import onboarding
            from owner_probe import login as private_login
            onboarding(vm, lambda: private_login(vm, secret))
        else:
            vm.key("esc")
    screen=vm.wait('installed' if first else 'restarted', r'我的存储|应用商店|若蘅浏览器|铭荼',65)
    if not first and re.search('欢迎使用MingOS|稍后设置|选择桌面外观',screen):
        raise RuntimeError('initial setup unexpectedly repeated on subsequent login')
    time.sleep(3)
    vm.capture('desktop' if first else 'desktop-again')


def ready_after_close(vm, step):
    """In TCG the window can outlive Alt+F4 by seconds. Never click a moving Dock."""
    if getattr(vm, "compat_check", None) not in AMD_PROFILES:
        return
    import qinglan_pixels as pixels
    from paint import change
    from performance_beta2 import frame
    from interaction_gui import move
    # A pointer over the just-closed Settings icon masks its gear. Park it on
    # the wallpaper without a click before confirming all four pinned icons.
    move(vm, 1211, 681)
    plan = layout(vm)
    def area(image):
        return image.crop((248, 110, 965, 620)).convert("RGB").resize((182, 129))
    with Image.open(vm.out/"desktop.png") as image:
        baseline = area(image)
    stamp = time.monotonic()
    stable = None
    while time.monotonic()-stamp < 42:
        im = frame(vm)
        delta = change(area(im),baseline)
        if (delta < 2 and pixels.desktop_icons(im)
                and pixels.dock_icons(im,plan.center(0),plan.center(8),plan.icon)):
            if stable is None:
                stable = time.monotonic()
            elif time.monotonic()-stable > 1.2:
                print("Restored desktop and pinned Dock after",step,round(time.monotonic()-stamp,2),flush=True)
                return
        else:
            stable = None
        time.sleep(.28)
    state = dict(after=step, delta=round(delta,3), icons=pixels.desktop_icons(im),
                 dock=pixels.dock_icons(im,plan.center(0),plan.center(8),plan.icon))
    (vm.out/"compat-restoration.json").write_text(json.dumps(state))
    raise RuntimeError("desktop or pinned Dock did not settle after "+step)


def desktop_checks(vm, prefix=""):
    w,h=vm.size
    from paint import open_window
    open_window(vm,prefix+'files',74,65,'最近使用|新建文件夹|管理空间|所有文件')
    plan=layout(vm)
    vm.click(*plan.overview)
    time.sleep(1.3)
    vm.capture(prefix+'tasks')
    vm.key('esc')
    time.sleep(.6)
    vm.key('alt+f4')
    time.sleep(.9)
    ready_after_close(vm,'files')
    vm.click(75,262)
    vm.wait(prefix+'store','下载管理|软件源|装机必备|商店设置|本地安装',25,2)
    vm.key('alt+f4')
    time.sleep(.9)
    ready_after_close(vm,'store')
    # Pinned application coordinates on the verified 1280x800 desktop.
    if (w,h) != (1280,800):
        raise RuntimeError('unexpected dock layout')
    for app, index, pattern in [
            ('recorder',6,'开始录屏|准备录制|屏幕录制|录屏文件夹|录制声音'),
            ('papyrus',4,'新建文档|全部草稿|搜索草稿|草稿保存在|最近编辑'),
            ('settings',8,'网络与蓝牙|显示与亮度|硬件与诊断|系统还原|声音与音频')]:
        x,y=plan.center(index)
        if app=='settings':
            open_window(vm,prefix+app,x,y,pattern)
        else:
            vm.click(x,y)
            vm.wait(prefix+app,pattern,32,2)
        vm.key('alt+f4')
        time.sleep(1.6)
        ready_after_close(vm,app)
    vm.key('meta_l+spc')
    vm.wait(prefix+'search',r'智能搜索|本机检索|搜索应用、文件|整理桌面图片|试试.*Wi-Fi|总结文档',22,1)
    vm.key('esc')
    time.sleep(1.2)
    ready_after_close(vm,'search')
    if getattr(vm, 'extended', False):
        from app_checks import verify_apps
        verify_apps(vm)
    vm.click(74,390)
    vm.wait(prefix+'tea','与铭荼的对话|从一句话开始|定一个小目标|MingTea|新建对话|新对话|登录铭荼|了解铭荼|交给铭荼|今天.*先做点什么',55,3)
    vm.key('alt+f4')
    time.sleep(2)
    ready_after_close(vm,'tea')
    vm.click(*layout(vm).start)
    vm.wait(prefix+'menu','常用应用|最近使用|全部应用|电源',15,1)
    vm.key('esc')
    time.sleep(1)


def finish_power_monitor(vm, action, events):
    """Close QMP only after a clean exit with the matching guest event."""
    if vm.proc.returncode != 0:
        raise RuntimeError("guest failed while powering down")
    expected = {'shutdown': 'guest-shutdown', 'reboot': 'guest-reset'}[action]
    if not any(e.get('event') in ('SHUTDOWN', 'RESET') and
               e.get('data', {}).get('guest') is True and e['data'].get('reason') == expected
               for e in events):
        raise RuntimeError('missing '+expected+' QMP evidence: '+str(events))
    try:
        vm.stream.close()
    except BrokenPipeError:
        # BufferedRWPair.close() retries a pending diagnostic write that
        # may have raced QEMU's exit. It cannot establish either condition
        # checked above. Keep the interrupted diagnostic and terminal record.
        print('QMP closed during post-exit cleanup', action, flush=True)
    finally:
        vm.sock.close()


def normal_power(vm,action,plan=None):
    w,h=vm.size
    plan = plan or layout(vm)
    vm.click(*plan.start)
    vm.wait(action+'-start','常用应用|最近使用|全部应用|电源',15,1)
    vm.click(*plan.power)
    vm.wait(action+'-panel','电源与会话|保存正在编辑|请先保存',15,1)
    # Do not send a click before the initial read-only session probe has
    # enabled the panel. Never retry the confirmation or power action.
    waiting=time.monotonic()
    while True:
        with Image.open(vm.out/(action+'-panel.png')) as im:
            tiles = power_tiles(im)
        if action in ("reboot", "shutdown") and action in tiles:
            break
        if time.monotonic()-waiting>12:
            raise RuntimeError('power menu remained unavailable')
        time.sleep(.3)
        vm.capture(action+'-panel')
    menu_wait=round(time.monotonic()-waiting,2)
    vm.click(*tiles[action])
    vm.wait(action+'-confirmation','确定|确认|将关闭|未保存|即将',15,1)
    # Read the GTK confirmation button, never click a destructive action
    # on the host. This runs only in the isolated QEMU display.
    snap=vm.out/(action+'-confirmation.png')
    with Image.open(snap) as im:
        ys=[]
        for y in range(h//2+10,h//2+128):
            r,g,b=im.getpixel((w//2-21,y))
            if abs(r-8)<=5 and abs(g-115)<=5 and abs(b-88)<=5:
                ys.append(y)
    if not 30 <= len(ys) <= 62 or ys[-1]-ys[0] > 63:
        raise RuntimeError("confirmation button not located")
    vm.click(w//2,ys[len(ys)//2])
    started = time.monotonic()
    # Preserve the original diagnostic frames. Observe past a 90s stop job
    # without ever sending a second command or treating a black screen as success.
    for index, seconds in enumerate((.65, 1.5, 4, 25, 55, 38, 45)):
        try:
            vm.proc.wait(timeout=seconds)
            break
        except subprocess.TimeoutExpired:
            if vm.proc.poll() is None:
                try:
                    vm.capture(action+'-pending-'+str(index))
                    if getattr(vm,'resume_check',False) and action=='shutdown':
                        from resume_probe import pending
                        pending(vm,index,started)
                except (ConnectionError, RuntimeError, ValueError):
                    # QEMU sometimes closes QMP just before the process exits.
                    # A clean exit and the original guest event are BOTH still
                    # required below. Never treat a broken pipe as a power event.
                    try:
                        vm.proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        raise RuntimeError('monitor unavailable with VM still running')
                    break
    else:
        raise RuntimeError(action+' not completed after confirmation')
    elapsed = round(time.monotonic() - started, 2)
    (vm.out/(action+'-timing.json')).write_text(json.dumps({
        "seconds": elapsed, "slow": elapsed > 10, "action": action, "ready_wait_seconds": menu_wait
    }))
    print("Guest transition", action, elapsed, "seconds", flush=True)
    if vm.proc.returncode!=0:
        raise RuntimeError("guest failed while powering down")
    events = list(vm.terminal_events)
    for line in vm.stream:
        event = json.loads(line)
        if event.get('event') in ('SHUTDOWN', 'RESET'):
            events.append(event)
    (vm.out/(action+'-events.json')).write_text(json.dumps(events, indent=2))
    finish_power_monitor(vm, action, events)
    if elapsed > 10:
        from slow_power import collect
        try:
            report = collect(vm, action)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            report = {'action':action, 'log_found':False, 'diagnostic_error':type(exc).__name__}
        (vm.out/(action+'-slow.json')).write_text(json.dumps(report,indent=2))
    print('QEMU exited after guest action',action,flush=True)


def repeat_power(vm, secret, cycles):
    """Boot the same installed drive twice per pair. Keep evidence even on failure."""
    root = vm.out
    for number in range(2, cycles + 1):
        for action in ('reboot', 'shutdown'):
            label = 'cycle-%02d-%s' % (number, action)
            print('Starting', label, flush=True)
            with tempfile.TemporaryDirectory(dir=vm.work) as temp:
                vm.out = Path(temp)
                try:
                    vm.boot(label)
                    signin(vm, secret, False)
                    normal_power(vm, action)
                    # Avoid hundreds of duplicate frames. Keep one complete pair
                    # at the end, plus media identity, timing and QMP events for all.
                    dest = root / label
                    dest.mkdir()
                    for path in vm.out.iterdir():
                        if (path.suffix == '.json' or number == cycles
                                or (vm.out/(action+'-slow.json')).exists()):
                            shutil.copyfile(path, dest/path.name)
                except Exception:
                    shutil.copytree(vm.out, root/(label+'-failed'))
                    raise
                finally:
                    vm.out = root
    (root/'cycles.json').write_text(json.dumps({'pairs':cycles,'boots':cycles*2}))


def cold_boot(vm,secret,cycles):
    # The installer's final screen is shown only after the umount step.
    # Ask the live system to shut down cleanly before removing the medium.
    # Calamares has already unmounted the target. Close its finished page
    # before the ACPI signal. Live shutdown can request media removal after
    # draining the overlay and the delay varies with firmware.
    vm.click(1103,633)
    time.sleep(1.5)
    vm.call('system_powerdown')
    for attempt in range(12):
        try:
            result = vm.proc.wait(timeout=12)
            if result != 0:
                raise RuntimeError('live VM failed to shut down')
            break
        except subprocess.TimeoutExpired:
            vm.capture('live-poweroff')
            vm.key('ret')
    else:
        raise RuntimeError('live shutdown exceeded 144 seconds')
    if getattr(vm, 'compat_check', None):
        events = list(vm.terminal_events)
        for line in vm.stream:
            event = json.loads(line)
            if event.get('event') in ('SHUTDOWN', 'RESET'):
                events.append(event)
        (vm.out/'compat-live-shutdown-events.json').write_text(json.dumps(events, indent=2))
        finish_power_monitor(vm, 'shutdown', events)
    else:
        vm.stream.close()
        vm.sock.close()
    if getattr(vm, 'storage_check', False):
        from storage_probe import verify_windows
        verify_windows(vm, 'after-live')
        if getattr(vm, 'cow_check', False):
            from storage_cow import compare
            compare(vm, 'after-live')
    vm.boot('installed')
    signin(vm,secret,True)
    if getattr(vm, "vendor_check", False):
        from vendor_probe import exercise_vendor
        exercise_vendor(vm, secret)
        return
    if getattr(vm, "owner_check", False):
        from owner_probe import exercise_owner
        exercise_owner(vm, secret)
        return
    if getattr(vm, "authlab_check", False):
        from authlab_probe import exercise_authlab
        exercise_authlab(vm, secret)
        return
    if getattr(vm, "typing_check", False):
        from typing_probe import exercise_typing
        exercise_typing(vm, secret)
        return
    if getattr(vm, "ab_check", False):
        from ab_probe import exercise_apps
        exercise_apps(vm, secret)
        return
    if getattr(vm, "workspace_check", False):
        from workspace_probe import exercise_workspace
        exercise_workspace(vm, secret)
        return
    if getattr(vm, "layout_check", False):
        from layout_probe import exercise as check_layout
        check_layout(vm, secret)
        return
    if getattr(vm, 'tinglan_check', False):
        from tinglan_probe import install_and_measure
        install_and_measure(vm, secret)
        return
    if getattr(vm, 'coco_check', False):
        from coco_probe import install_and_measure
        install_and_measure(vm, secret)
        return
    if vm.resume_check:
        from resume_probe import exercise as resume
        resume(vm,secret)
        return
    if vm.compat_check:
        from compat_probe import exercise as compatibility
        compatibility(vm,secret)
        return
    if vm.performance_check:
        from performance_beta2 import exercise as performance
        performance(vm,secret)
        return
    if vm.controls_check:
        from controls_probe import exercise as controls
        controls(vm,secret)
        return
    if vm.player_check:
        from player_probe import exercise as check_player
        check_player(vm,secret)
        return
    if vm.input_check:
        from input_gui import exercise as check_input
        check_input(vm)
        return
    if getattr(vm, 'cow_check', False):
        from storage_cow import verify_alone
        verify_alone(vm)
        return
    if getattr(vm, 'storage_check', False):
        from storage_probe import exercise as check_storage
        check_storage(vm, secret)
        return
    if vm.lightweight_check:
        from lightweight_gui import exercise as check_lightweight
        check_lightweight(vm,secret)
        return
    if vm.interaction_check:
        from interaction_gui import exercise as check_interactions
        check_interactions(vm,secret)
        return
    if vm.wifi_check:
        from wifi_gui import exercise as check_wireless
        check_wireless(vm,secret)
        return
    if vm.update_check:
        from update_gui import exercise as application_update
        application_update(vm,secret)
        return
    if vm.online_check:
        from network_store import exercise as install_from_store
        install_from_store(vm,secret)
        return
    if vm.usb_check:
        from usb_deb import install
        install(vm, secret)
        return
    try:
        desktop_checks(vm)
    except RuntimeError:
        if vm.extended and vm.proc.poll() is None:
            try:
                vm.call('system_powerdown')
                if not vm.proc.wait(timeout=65):
                    vm.metrics = False
                    from slot_check import check
                    check(vm)
            except Exception as error:
                print('Failed to inspect stopped guest',type(error).__name__,flush=True)
        raise
    normal_power(vm,'reboot')
    if vm.metrics:
        from metrics_probe import prepare
        prepare(vm)
    vm.boot('restarted')
    signin(vm,secret,False)
    if vm.metrics:
        time.sleep(70)
    # Later cycles exercise power during the first supervision interval.
    normal_power(vm,'shutdown')
    if vm.metrics and vm.extended and json.loads((vm.out/'build.json').read_bytes())['version'] in PROFILES:
        from metrics_probe import read_cleanup_control
        read_cleanup_control(vm)
    from slot_check import check
    check(vm)
    if list(vm.out.glob('shortcut-retry-*.png')):
        raise RuntimeError('a required search shortcut did not open the launcher')
    repeat_power(vm, secret, cycles)
    if list(vm.out.rglob('*-slow.json')):
        raise RuntimeError('a confirmed restart or power-off exceeded the ten-second test budget')
    if vm.extended and json.loads((vm.out/'shortcut-counts.json').read_text()).get('errors'):
        raise RuntimeError('unhandled desktop error on the first login')
    (vm.out/'passed.txt').write_text('live, installer, disk-only login, files, store, search, apps, reboot, second login, shutdown, all requested cycles\n')


def exercise(vm,iso,cycles):
    from initial_owner import detect
    vm.fresh_owner = detect(iso)
    vm.boot('live',iso)
    mode=os.environ.get('MING_CPU_BOOT','normal')
    if mode not in ('normal','graphics','legacy-fpu'):
        raise ValueError('unknown temporary Live boot variant')
    if mode=='legacy-fpu':
        from grub_fpu_trial import once
        once(vm)
    recovery = mode == 'graphics'
    if recovery:
        from graphics_probe import select_graphics, english
        from update_fixture import require, identity
        require(getattr(vm,'compat_check',None) in ('amd-fx','amd-piledriver')
                and identity(vm)['version'] in ('27.0.0-rc.3', '27.0.0') and vm.call('query-kvm')['enabled'] is False,
                'unexpected recovery validation')
        select_graphics(vm,65)
    live_text=vm.wait('live','选择安装方式|继续试用|选择安装位置|未分配空间',120)
    if recovery:
        require('cairo' in live_text.casefold() or 'cairo' in english(vm.out/'live.png'),
                'missing explicit live graphics mode confirmation')
        (vm.out/'compat-graphics-boot.json').write_text(json.dumps(
            dict(live='grub-compatibility',software_renderer='cairo',installed='default')))
    if vm.size != (1280,800):
        raise RuntimeError('unexpected Live display size')
    # The immutable previous media uses a different installer layout.
    earlier = {'aa069a3a652acc5d463b9c81f6e3cc7a6b2cd52c','1b86ff53f6cb8b0d342b9064e197e452a8614bc0'}
    if iso.name in INSTALLER_ISOS and os.environ.get('CANDIDATE_SHA') not in earlier:
        from installer_view import select
        select(vm,iso)
    else:
        # First X11 click can be consumed to focus a new window. Check actual
        # button colour after each click, never apply the same toggle blindly.
        for step in range(3):
            if step == 0:
                vm.click(533,267)
            elif step == 1:
                vm.key('down')
                vm.key('spc')
            else:
                vm.key('tab')
                vm.key('down')
                vm.key('spc')
            time.sleep(1)
            with Image.open(vm.capture('mode-'+str(step))) as im:
                r,g,b=im.getpixel((851,497))
                if g>r+35 and g<180:
                    break
        else:
            raise RuntimeError('whole disk policy was not selected')
        if step == 0:
            vm.click(810,507)
        else:
            vm.key('tab')
            vm.key('tab')
            vm.key('spc')
    time.sleep(4)
    vm.capture('after-mode')
    if getattr(vm,'compat_check',None) in ('amd-fx','amd-piledriver'):
        from live_startup_observer import observe
        observe(vm)
    gib = str(vm.disk_gib)
    target = vm.mbr_target if getattr(vm, "mbr_probe", False) else "/dev/vda"
    partitions=rf'{target}|{gib}[.,]00GiB|引导加载程序|抹除磁盘'
    if getattr(vm,'storage_check',False) and vm.fresh_owner:
        # A 48 MiB decoy may be the initial selection. The capacity guard
        # hides the erase and loader controls. Recognize that page, then
        # still require the full 48 GiB target and independent loader match.
        partitions += r'|选择存储器|目标磁盘太小|尚未更改磁盘|扩容虚拟硬盘|选择存储设备'
    disk=vm.wait('partition',partitions,50 if getattr(vm,'storage_check',False) else 30)
    if getattr(vm, "storage_check", False):
        from installer_view import select_disposable_storage
        disk, target = select_disposable_storage(vm)
    if not re.search(rf'{gib}[.,]00|{target}',disk) or vm.size!=(1280,800):
        raise RuntimeError(f'no verified blank {gib} GiB device in Calamares')
    if getattr(vm, 'storage_check', False):
        from installer_view import disk_option
        with Image.open(vm.capture('storage-unselected')) as frame:
            center = disk_option(frame.convert('RGB'))
        vm.click(*center)
    else:
        vm.click(334,133)
    time.sleep(1.7)
    vm.capture('layout')
    if getattr(vm, 'c04_layout_only', False):
        # The published ISO is a witness only. Do not even open the account form.
        from installer_view import historical_loader
        historical_loader(vm, target)
        return
    if getattr(vm, 'storage_check', False):
        from installer_view import check_loader_target
        check_loader_target(vm, target)
    vm.click(1009,632)
    # Only a disposable local test account. Never persist its input or the filled form.
    import secrets
    secret = ''.join(secrets.choice('abcdefghjkmnpqrstuvwx23456789') for _ in range(20))
    emulated = getattr(vm, "compat_check", None) in AMD_PROFILES
    if vm.fresh_owner:
        # No username, hostname or password events before disk confirmation.
        # The unchanged summary and target identity gates are still mandatory.
        time.sleep(2)
    else:
        form=vm.wait('account',r'姓名|名字|登录名|密码|全名|password|[Uu]sername',15)
        if not re.search(r'密码|password',form,re.I):
            raise RuntimeError('not a user form')
        print('Calamares user form detected',flush=True)
        if emulated:
            time.sleep(2)
        vm.key('ctrl+a')
        for c in 'mingtester':
            vm.key(c)
        time.sleep(.8)
        vm.capture('account-name')
        if emulated:
            from installer_view import confirm_entry, field_origin
            form_origin=field_origin(vm)
            confirm_entry(vm,form_origin,0)
        else:
            for _ in range(3):
                vm.key('tab')
        for c in secret:
            vm.key(c)
        if emulated:
            confirm_entry(vm,form_origin,1)
        else:
            vm.key('tab')
        for c in secret:
            vm.key(c)
        if emulated:
            confirm_entry(vm,form_origin,2)
        time.sleep(2 if emulated else 1)
        vm.click(1009,632)
        if emulated:
            from installer_view import await_summary
            await_summary(vm)
        else:
            time.sleep(2)
    # Do not write potentially incomplete account forms to the evidence directory.
    p=vm.work/'check.ppm'
    vm.call('screendump',filename=str(p))
    def recognize(path):
        text=subprocess.check_output(['tesseract',str(path),'stdout','-l','chi_sim+eng','--psm','11'],
                                    stderr=subprocess.DEVNULL,universal_newlines=True,timeout=15)
        return re.sub(r'\s+','',text)
    summary=recognize(p)
    markers='Erasedisk|清空磁盘|上的全部数据|无法撤销|安装引导|以下操作|安装到|创建分区|/dev/vda[123]'
    if not re.search(markers,summary,re.I) or target not in summary:
        # A short red warning at 13 px is easy to miss. Enlarge only
        # the heading for OCR inside private scratch; it is not exported.
        with Image.open(p) as image:
            heading=vm.work/'review-heading.png'
            image.crop((320,64,1140,176)).resize((2460,336)).save(heading)
        summary += recognize(heading)
    # TCG may still be redrawing. Wait for the actual summary without
    # replaying the submit click, copying the account form or logging text.
    if emulated and not (re.search(markers,summary,re.I) and '/dev/vda' in summary):
        until=time.monotonic()+25
        while time.monotonic()<until:
            time.sleep(2)
            vm.call('screendump',filename=str(p))
            summary=recognize(p)
            if re.search(markers,summary,re.I) and '/dev/vda' in summary:
                break
    if not re.search(markers,summary,re.I):
        raise RuntimeError('summary not reached; review the unfilled form')
    nvme_verified = False
    if getattr(vm,'mbr_probe',False) and target not in summary and target == '/dev/nvme0n1':
        # Do not guess at 0/O or 1/l. Require the literal node from a
        # second OCR pass over the same confirmed summary on the only disk.
        from update_gui import ocr
        with Image.open(p) as image:
            for mode in (6,11):
                observed = ocr(image, (285,50,1148,581), 'eng',mode,3)
                if target in observed:
                    summary += observed
                    break
            if target not in summary and vm.firmware=='uefi' and vm.disk_gib==64:
                # The fixed QMP target is the only writable drive. The red
                # erasure warning and separate GPT creation row both name
                # /dev/nvme0n1. Compare the exact reviewed pixels (52942930624)
                # when text extraction confuses a one with a lower-case L.
                reference = {
                    (360,141,862,161):'d1332e877a2d42b1d1cafa0e9053a2ecb8ddb9a0b141beeea7be4d989195268b',
                    (361,330,704,350):'04c0a92986e2e3dfbb5ab7bbdbc7ec82fa5669894efb8525996347eb3699246c'}
                nvme_verified = image.size==(1280,800) and all(
                    hashlib.sha256(image.crop(region).convert('RGB').tobytes()).hexdigest()==want
                    for region,want in reference.items())
                if nvme_verified:
                    vm.report['reviewed_nvme_pixels']=list(reference.values())
        if target not in summary and not nvme_verified:
            vm.capture('nvme-review')
    if (target not in summary and not nvme_verified) or gib not in disk:
        raise RuntimeError('target not confirmed in summary')
    if vm.fresh_owner and re.search('设置密码|登录名|您的姓名|自动登录|[Uu]sername',summary):
        raise RuntimeError('unexpected legacy account fields')
    vm.capture('summary')
    if getattr(vm, 'storage_check', False):
        # The isolated machine has exactly two virtio disks, one NVMe and
        # one USB drive. OCR normalizes whitespace before Chinese/English
        # captions, so "/dev/vda ext4" must not become a phantom "vdaext".
        from installer_view import summary_devices
        nodes = summary_devices(summary)
        (vm.out/'storage-summary.json').write_text(json.dumps(dict(
            system_target=target, observed=sorted(nodes), match=nodes=={target})))
        if nodes != {target}:
            raise RuntimeError('installation summary includes an unselected disk')
    if getattr(vm, 'replacement_check', False):
        from storage_replacement import exercise as check_replacement
        check_replacement(vm, target)
        return
    print('Confirmed installer summary on the single empty virtual disk',flush=True)
    vm.click(1010,632)
    time.sleep(3)
    vm.capture('install-start')
    time.sleep(5)
    vm.capture('progress')
    vm.wait('finished','安装完成|安装完毕|安装成功|已安装到|安装完毕|安装过程已结束|已安装在|一切就绪|alreadyinstalled|已经安装|安装已完成|已成功安装|现在重启|安装程序完成|AllDone|installationhasfinished|finishedinstalling',320,8)
    cold_boot(vm,secret,cycles)

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('media',type=Path)
    ap.add_argument('out',type=Path)
    ap.add_argument('firmware',choices=['bios','uefi'])
    ap.add_argument('--cycles', type=int, choices=range(1,21), default=1)
    ap.add_argument('--memory',type=int,choices=[2048,4096],default=4096)
    ap.add_argument('--metrics',action='store_true')
    ap.add_argument('--extended',action='store_true')
    specialized=ap.add_mutually_exclusive_group()
    specialized.add_argument('--usb-check', action='store_true')
    specialized.add_argument('--online-check', action='store_true')
    specialized.add_argument('--update-check', action='store_true')
    specialized.add_argument('--layout-check', action='store_true')
    specialized.add_argument('--wifi-check', action='store_true')
    specialized.add_argument('--interaction-check', action='store_true')
    specialized.add_argument('--resume-check', action='store_true')
    specialized.add_argument('--compat-check',choices=('core2','westmere','sandy','haswell','opteron')+AMD_PROFILES)
    specialized.add_argument('--controls-check',action='store_true')
    specialized.add_argument('--performance-check',choices=('short','hour','limited','pilot'))
    specialized.add_argument('--player-check', choices=('cctv1','cctv13'))
    specialized.add_argument('--input-check', action='store_true')
    specialized.add_argument('--storage-check', action='store_true')
    specialized.add_argument('--c04-layout-only', action='store_true')
    specialized.add_argument('--cow-check', action='store_true')
    specialized.add_argument('--replacement-check', action='store_true')
    specialized.add_argument('--storage-recovery-only', action='store_true')
    specialized.add_argument('--lightweight-check', action='store_true')
    args=ap.parse_args()
    iso=verified_iso(args.media.resolve())
    out=args.out.resolve()
    out.mkdir(exist_ok=False)
    shutil.copyfile(iso.parent/'build.json',out/'build.json')
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        vm=VM(Path(tmp),out,args.firmware,args.memory)
        vm.performance_check = args.performance_check
        vm.resume_check = args.resume_check
        vm.compat_check = args.compat_check
        vm.controls_check = args.controls_check
        vm.player_check = args.player_check
        vm.input_check = args.input_check
        vm.c04_layout_only = args.c04_layout_only
        vm.replacement_check = args.replacement_check
        vm.cow_check = args.cow_check or args.replacement_check
        vm.storage_recovery_only = args.storage_recovery_only
        vm.storage_check = args.storage_check or args.c04_layout_only or vm.cow_check or args.storage_recovery_only
        if vm.storage_recovery_only and (vm.firmware != 'bios' or vm.memory != 4096 or
                json.loads((out/'build.json').read_bytes())['iso_sha256'] !=
                '1d230811671eb807d04e2300f40319a35f012c813eb2b27505fed54406b2eee6'):
            raise RuntimeError('recovery-only diagnostics are restricted to integration 02')
        if args.c04_layout_only:
            from ab_probe import BASE
            expected = json.loads((out/'build.json').read_bytes())
            if (args.firmware != 'bios' or args.memory != 4096 or
                    expected['source_commit'] != BASE[1] or expected['iso_sha256'] != BASE[2]
                    or expected['iso_size'] != BASE[3] or expected['version'] != '27.0.0-rc.3'):
                raise RuntimeError('wrong historical media or firmware')
        vm.lightweight_check = args.lightweight_check
        vm.interaction_check = args.interaction_check
        vm.observe_display = args.interaction_check and os.environ.get("OBSERVE_DISPLAY")=="1"
        vm.layout_check = args.layout_check
        vm.wifi_check = args.wifi_check
        vm.update_check = args.update_check
        vm.snooze_check = args.update_check and os.environ.get("MING_QA_SNOOZE")=="1"
        vm.online_check = args.online_check
        vm.usb_check = args.usb_check
        vm.metrics = args.metrics
        vm.extended = args.extended
        try:
            exercise(vm,iso,args.cycles)
        finally:
            vm.stop()
            if vm.storage_check and hasattr(vm, 'original_windows'):
                from storage_probe import verify_windows
                verify_windows(vm, 'final')
                if vm.cow_check and getattr(vm, 'cow_prepared', False) and not (vm.out/'storage-logical-final.json').exists():
                    from storage_cow import compare
                    compare(vm, 'final')
            for serial in vm.work.glob('*.serial'):
                rows=[s[:220] for s in serial.read_text(errors='replace').splitlines()
                      if re.search(r'Linux version|panic|error|failed|MING27|Unable to|squashfs|live-boot',s,re.I)]
                (out/serial.name).write_text('\n'.join(rows[-60:]))


if __name__=='__main__':
    main()
