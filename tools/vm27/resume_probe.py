"""One GUI suspend and QMP wake on the original, disconnected CI installation."""
import json
import os
import re
import time

from PIL import Image

from coordinates import box, layout, settings_origin
from interaction_gui import difference, empty_lock, visible
from run import normal_power
from update_fixture import identity, require
from update_gui import color


def check_vm(vm):
    identity(vm)
    require(os.environ.get('CI') == 'true' and vm.resume_check is True
            and vm.firmware == 'bios' and vm.memory == 4096 and vm.size == (1280, 800)
            and not any((vm.flags, vm.metrics, vm.extended, vm.observe_display))
            and not any(value for key, value in vars(vm).items()
                        if key.endswith('_check') and key != 'resume_check'),
            'unexpected resume VM')
    args = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', '4096',
            '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot',
            '-device', 'qemu-xhci', '-device', 'usb-tablet',
            '-qmp', f'unix:{vm.work}/qmp,server=on,wait=off',
            '-drive', f'file={vm.disk},if=virtio,format=qcow2',
            '-serial', f'file:{vm.work}/installed.serial', '-boot', 'order=c']
    media = json.loads((vm.out/'installed-media.json').read_bytes())
    require(vm.proc.args == args and vm.sock.getpeername() == str(vm.work/'qmp')
            and media == dict(phase='installed', firmware='bios', memory_mib=4096, network='none',
                              drives=[dict(name='disposable.qcow2', type='qcow2', readonly=False)])
            and json.loads((vm.out/'live-media.json').read_bytes())['network'] == 'none',
            'unexpected resume hardware or QMP endpoint')
    vm.alive()


def sleep_enabled(im):
    # On this disk-only build Hibernate is hidden. Require the five-button
    # layout, active moon and opaque Sleep label before the only power click.
    return (color(im, (342, 400, 386, 450), (49, 128, 111), 4)[1] > 40
            and color(im, (615, 400, 666, 452), (28, 53, 51), 22)[1] > 35
            and color(im, (614, 478, 668, 507), (28, 53, 51), 4)[1] > 100
            and color(im, (900, 480, 936, 508), (28, 53, 51), 4)[1] > 75)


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


def exercise(vm, secret):
    check_vm(vm)
    require(re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret),
            'expected single-use installer account')
    start = time.monotonic()
    records = []

    def stage(name, **fields):
        row = dict(stage=name, elapsed_ms=round((time.monotonic()-start)*1000), **fields)
        records.append(row)
        (vm.out/'resume-stages.json').write_text(json.dumps(records, indent=2))
        print('Resume', row, flush=True)

    wait_state(vm, 'running', 0)
    stage('installed', qmp='running')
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
    vm.click(641, 425)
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
    normal_power(vm, 'shutdown')
    stage('guest-shutdown')
    (vm.out/'passed.txt').write_text(
        'GUI Sleep, QMP suspended and system_wakeup, lock, single unlock, Settings continuity, '
        'navigation and confirmed guest shutdown\n')
