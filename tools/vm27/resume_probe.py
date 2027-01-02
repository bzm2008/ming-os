"""One GUI suspend and QMP wake on the original, disconnected CI installation."""
import json
import os
import re
import time

from PIL import Image

from coordinates import box, layout, settings_origin, power_tiles
from interaction_gui import difference, empty_lock, visible
from run import normal_power
from update_fixture import appliance, identity, require
from update_gui import color


def check_vm(vm):
    identity(vm)
    require(os.environ.get('CI') == 'true' and vm.resume_check is True
            and vm.firmware in ('bios','uefi') and vm.memory == 4096 and vm.size == (1280, 800)
            and not any((vm.metrics, vm.extended, vm.observe_display))
            and not any(value for key, value in vars(vm).items()
                        if key.endswith('_check') and key != 'resume_check'),
            'unexpected resume VM')
    args = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', '4096',
            '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot',
            '-device', 'qemu-xhci', '-device', 'usb-tablet',
            '-qmp', f'unix:{vm.work}/qmp,server=on,wait=off',
            '-drive', f'file={vm.disk},if=virtio,format=qcow2',
            '-serial', f'file:{vm.work}/installed.serial', '-boot', 'order=c']
    if vm.firmware=='bios' and os.environ.get('SLEEP_VARIANT')=='legacy_pc':
        args[args.index('-machine')+1]='pc,accel=kvm'
    if vm.firmware=='uefi':
        args[-2:-2]=['-drive','if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
                     '-drive',f'if=pflash,format=raw,unit=1,file={vm.work}/nvram.fd']
    media = json.loads((vm.out/'installed-media.json').read_bytes())
    require(vm.proc.args == args and vm.sock.getpeername() == str(vm.work/'qmp')
            and media == dict(phase='installed', firmware=vm.firmware, memory_mib=4096, network='none',
                              drives=[dict(name='disposable.qcow2', type='qcow2', readonly=False)])
            and json.loads((vm.out/'live-media.json').read_bytes())['network'] == 'none',
            'unexpected resume hardware or QMP endpoint')
    vm.alive()


def sleep_enabled(im):
    tiles = power_tiles(im)
    if set(tiles) != {"lock", "suspend", "reboot", "shutdown"}:
        return False
    lock, y = tiles["lock"]
    moon, _ = tiles["suspend"]
    return (color(im, (lock-24, y-26, lock+24, y+26), (49, 128, 111), 4)[1] > 40
            and color(im, (moon-25, y-26, moon+25, y+26), (28, 53, 51), 22)[1] > 35
            and color(im, (moon-26, y+50, moon+26, y+82), (28, 53, 51), 5)[1] > 100)


def wait_state(vm, target, timeout):
    deadline = time.monotonic() + timeout
    while True:
        vm.alive()
        state = vm.call('query-status')['status']
        if state == target:
            return
        require(state in ('running', 'suspended') and time.monotonic() < deadline,
                f'expected QMP {target}, observed {state}')
        time.sleep(.2)


def observe(vm, name, matches, timeout):
    # A mode switch can briefly change the display geometry. Only retain a
    # known screen. Never save unmatched frames or OCR the authentication UI.
    deadline = time.monotonic() + timeout
    path = vm.work/'resume.ppm'
    while time.monotonic() < deadline:
        time.sleep(.4)
        vm.alive()
        vm.call('screendump', filename=str(path))
        with Image.open(path) as source:
            im = source.convert('RGB')
        path.unlink()
        if im.size == (1280, 800) and matches(im):
            im.save(vm.out/('resume-' + name + '.png'))
            return im
    raise RuntimeError('missing resume screen: ' + name)


def pending(vm, index, started):
    """Observe the existing wait loop only. No extra wake or power request."""
    row = dict(index=index, elapsed_ms=round((time.monotonic()-started)*1000))
    try:
        status = vm.call('query-status')
        row['status'] = status['status'] if status['status'] in (
            'running', 'paused', 'suspended', 'shutdown', 'io-error', 'guest-panicked',
            'internal-error', 'watchdog') else 'other'
        row['running'] = status['running'] is True
        if index > 0 and vm.proc.poll() is None:
            disks = vm.call('query-blockstats')
            for key in ('rd_bytes', 'wr_bytes', 'flush_operations'):
                row[key] = sum(d['stats'].get(key, 0) for d in disks
                               if type(d['stats'].get(key)) is int)
    except (OSError, RuntimeError, KeyError, ValueError, TypeError):
        # A guest can exit between capture and query. The original wait and
        # guest-shutdown evidence requirements remain authoritative.
        row['query_interrupted'] = True
    (vm.out/f'resume-pending-{index}.json').write_text(json.dumps(row, indent=2))
    print('Shutdown observation', row, flush=True)


def classify(im):
    # Only the known no-input power surface or an entirely black display may
    # leave this CI runner. An error or busy reason shifts the panel vertically.
    if im.getbbox() is None:
        return 'black'
    if im.size == (1280, 800):
        avatar, n = color(im, (593, 122, 692, 285), (16, 94, 82), 15)
        title, count = color(im, (560, 190, 720, 333), (28, 53, 51), 5)
        if (540 <= n <= 710 and 1100 <= count <= 1430
                and 17 <= title[1]-avatar[3] <= 26
                and color(im, (606, 510, 673, 685), (28, 53, 51), 5)[1] > 70):
            if color(im, (550, 396, 730, 524), (8, 115, 88), 4)[1] > 4000:
                return 'confirmation'
            return 'panel'
        if empty_lock(im):
            return 'locked'
        if visible(im):
            return 'desktop'
    return 'other'


def export_shutdown(vm):
    screens = {}
    for path in sorted(vm.out.glob('shutdown-*.png')):
        if not re.fullmatch(r'shutdown-(?:panel|confirmation|pending-[0-6])', path.stem):
            continue
        with Image.open(path) as source:
            im = source.convert('RGB')
        kind = classify(im)
        screens[path.stem] = dict(kind=kind, size=im.size)
        if kind in ('confirmation', 'panel', 'black'):
            if kind != 'black':
                im = im.crop((277, 124, 1003, 681))
            im.save(vm.out/('resume-' + path.name))
    (vm.out/'resume-screens.json').write_text(json.dumps(screens, indent=2))


def power_events(raw):
    events = []
    for line in raw.decode(errors='replace').splitlines():
        match = re.match(r'[0-9T:.-]+ event=([a-z-]+) component=session detail=(\S+)', line)
        if not match:
            continue
        name, detail = match.groups()
        if name == 'ipc-request' and detail in ('shutdown', 'suspend'):
            events.append('request-' + detail)
        elif name in ('suspend', 'suspend-backend', 'suspend-failed', 'power-signal',
                      'ipc-denied', 'ipc-not-authorized', 'ipc-write-failed', 'power-accepted',
                      'power-rejected', 'shutdown', 'exit'):
            events.append(name)
    return events[-48:]


def diagnose_timeout(vm):
    # The original terminal failure has already occurred. Perform the same
    # disposable QEMU cleanup as run.main before opening the disk read-only.
    vm.stop()
    with appliance(vm, True) as (g, _):
        path = '/home/mingtester/.local/state/ming/session.log'
        require(g.is_file(path) and g.realpath(path) == path and g.filesize(path) <= 1024*1024,
                'missing session events')
        events = power_events(g.read_file(path))
    (vm.out/'resume-session.json').write_text(json.dumps(dict(events=events), indent=2))


def exercise(vm, secret):
    check_vm(vm)
    require(re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret),
            'expected single-use installer account')
    trace=os.environ.get('MING_SLEEP_TRACE')=='console'
    idle=os.environ.get('MING_IDLE_MODE')
    if idle:
        from idle_wake_probe import stage as idle_stage
        idle_stage(vm,secret,idle)
        check_vm(vm)
    if trace:
        from resume_trace import stage as stage_kernel
        stage_kernel(vm,secret)
        check_vm(vm)
    start = time.monotonic()
    records = []

    def stage(name, **fields):
        row = dict(stage=name, elapsed_ms=round((time.monotonic()-start)*1000), **fields)
        records.append(row)
        (vm.out/'resume-stages.json').write_text(json.dumps(records, indent=2))
        print('Resume', row, flush=True)

    wait_state(vm, 'running', 0)
    stage('installed', qmp='running', firmware=vm.firmware,
          chipset=vm.proc.args[vm.proc.args.index('-machine')+1].split(',')[0],
          kernel_diagnostics=trace)
    # Preserve a non-default Settings page and compare its content, excluding
    # the titlebar, pointer, sidebar and clock. Do not toggle any controls.
    plan = layout(vm)
    vm.click(*plan.center(8))
    vm.wait('resume-settings', '网络与蓝牙|高级设置|显示与无障碍|硬件与诊断', 35, 1)
    time.sleep(1)
    with Image.open(vm.capture('resume-settings')) as image:
        origin = settings_origin(image)
    left, top = origin
    content = box(origin, (277, 116, 1070, 610))
    vm.click(left+88, top+571)
    vm.wait('resume-before', '桌面轻量|老电脑|减少桌面动效|多任务切换只显示', 25, 1)
    time.sleep(1.6)
    with Image.open(vm.capture('resume-before')) as image:
        before = image.convert('RGB')
    require(visible(before) and settings_origin(before) == origin, 'expected Settings over Dock')
    stage('settings-open')
    vm.click(*plan.start)
    vm.wait('resume-menu', '常用应用|最近使用|全部应用|电源', 15, 1)
    vm.click(*plan.power)
    vm.wait('resume-panel', '电源与会话|保存正在编辑|请先保存', 15, 1)
    observe(vm, 'sleep-enabled', sleep_enabled, 15)
    wait_state(vm, 'running', 0)
    stage('sleep-request', qmp='running')
    with Image.open(vm.capture("resume-verified-target")) as im:
        require(sleep_enabled(im), "sleep menu changed before request")
        vm.click(*power_tiles(im)["suspend"])
    if idle:
        from idle_wake_probe import wake
        wake(vm,stage)
    else:
        wait_state(vm, 'suspended', 60)
        stage('suspended', qmp='suspended')
        time.sleep(2)
        wait_state(vm, 'suspended', 0)
        stage('wake-request', qmp='suspended')
        vm.call('system_wakeup')
        wait_state(vm, 'running', 20)
        stage('awake', qmp='running')

    # Do not rely on a stale VGA buffer from just before sleep. Wait for the
    # display to settle and recheck the empty lock before sending any input.
    time.sleep(3)
    observe(vm, 'locked', empty_lock, 45)
    stage('locked')
    time.sleep(1.5)
    check_vm(vm)
    wait_state(vm, 'running', 0)
    observe(vm, 'ready', empty_lock, 2)
    stage('unlock-once')
    try:
        for char in secret:
            vm.key(char)
        vm.key('ret')
    except Exception:
        raise RuntimeError('guest unlock interrupted') from None
    time.sleep(3)

    def restored(im):
        if not visible(im) or difference(before, im, content) >= 1.5:
            return False
        try:
            return settings_origin(im) == origin
        except ValueError:
            return False

    after = observe(vm, 'restored', restored, 60)
    stage('restored', content_delta=difference(before, after, content))
    # Require live input in the original window, not a frozen pre-sleep frame.
    vm.click(left+102, top+269)
    vm.wait('resume-responsive', '管理已保存的网络|修复无线网络|重新扫描|打开蓝牙设备|无线网络开关|无线网络不可用', 30, 1)
    with Image.open(vm.out/'resume-responsive.png') as image:
        delta = difference(before, image.convert('RGB'), content)
    require(delta > 2, 'Settings content did not change after wake')
    stage('responsive', content_delta=delta)
    vm.key('alt+f4')
    time.sleep(1.5)
    check_vm(vm)
    stage('shutdown-start')
    try:
        normal_power(vm, 'shutdown')
    except RuntimeError as exc:
        if str(exc) == 'shutdown not completed after confirmation':
            stage('shutdown-timeout')
            try:
                diagnose_timeout(vm)
            except Exception as error:
                stage('session-diagnostic-unavailable', error=type(error).__name__)
        raise
    finally:
        if trace:
            from resume_trace import summarize
            summarize(vm)
        try:
            export_shutdown(vm)
        except (OSError, ValueError) as error:
            stage('screen-diagnostic-unavailable', error=type(error).__name__)
    stage('guest-shutdown')
    if idle:
        from idle_wake_probe import verify
        verify(vm,idle)
        (vm.out/'passed.txt').write_text('Kernel s2idle, virtual power button wake, lock, unlock, Settings and power off.\n')
        return
    (vm.out/'passed.txt').write_text(
        'GUI Sleep, QMP suspended and system_wakeup, lock, single unlock, Settings continuity, '
        'navigation and confirmed guest shutdown\n')
