"""Compare normal and lightweight task view on one newly installed offline guest."""
import json
import os
import time

from PIL import Image

from coordinates import layout, settings_origin, box
from run import normal_power, signin
from update_fixture import identity, require
from slot_check import check
from interaction_gui import blue, difference, visible


def task_card(vm, label, light):
    vm.click(74, 65)
    vm.wait(label+'-files', '最近使用|新建文件夹|管理空间|所有文件', 30, 1)
    vm.click(*layout(vm).overview)
    vm.wait(label+'-tasks', '多任务切换|切换窗口|显示桌面|Alt.*Tab', 15, 1)
    time.sleep(1)
    with Image.open(vm.capture(label+'-tasks')) as frame:
        icon = blue(frame.convert('RGB'), (592, 323, 688, 423))
    # A real scaled preview of the file manager has tiny toolbar icons.
    # The lightweight card has its large blue application icon in the middle.
    require((icon > 1200) if light else (icon < 350), 'unexpected task card')
    vm.key('esc')
    time.sleep(.9)
    vm.key('alt+f4')
    time.sleep(1.2)
    return icon


def change_mode(vm):
    vm.click(*layout(vm).center(8))
    vm.wait('light-settings', '网络与蓝牙|高级设置|显示与无障碍|硬件与诊断', 30, 1)
    with Image.open(vm.out/'light-settings.png') as screen:
        left,top=settings_origin(screen)
    vm.click(left+88, top+571)
    vm.wait('light-off', '桌面轻量|老电脑|减少桌面动效|多任务切换只显示', 20, 1)
    time.sleep(1.6)
    with Image.open(vm.capture('light-off')) as frame:
        before = frame.convert('RGB')
    require(visible(before), 'Settings screen moved')
    # The action row and its switch are a single control. Click the text
    # once, away from the adjacent animation switch and from the sidebar.
    vm.click(left+477, top+352)
    time.sleep(2.5)
    with Image.open(vm.capture('light-on')) as frame:
        after = frame.convert('RGB')
    delta = difference(before, after, box((left,top),(1008,307,1098,430)))
    require(delta > 1.0, 'light mode switch did not change')
    vm.key('alt+f4')
    time.sleep(1.5)
    return delta


def exercise(vm, secret):
    identity(vm)
    require(vm.lightweight_check and vm.metrics and not vm.extended and not vm.flags
            and os.environ.get('CI')=='true' and vm.size==(1280,800) and vm.firmware=='bios'
            and vm.memory in (2048,4096), 'unexpected lightweight VM')
    for name in ('live', 'installed'):
        require(json.loads((vm.out/(name+'-media.json')).read_bytes())['network']=='none',
                'unexpected network')
    normal = task_card(vm, 'normal', False)
    delta = change_mode(vm)
    live = task_card(vm, 'light', True)
    normal_power(vm,'reboot')
    if vm.metrics:
        from metrics_probe import prepare
        prepare(vm)
    vm.boot('restarted')
    signin(vm, secret, False)
    time.sleep(70)
    cold = task_card(vm, 'light-cold', True)
    normal_power(vm,'shutdown')
    check(vm)
    require(not list(vm.out.glob('*-slow.json')), 'slow transition')
    prefs=json.loads((vm.out/'light-settings.json').read_bytes())
    require(prefs['enabled'] is True, 'preference was not retained')
    result=dict(normal_icon_pixels=normal, after_icon_pixels=live, cold_icon_pixels=cold,
                toggle_delta=delta, enabled=prefs['enabled'])
    (vm.out/'light-proof.json').write_text(json.dumps(result,indent=2))
    (vm.out/'passed.txt').write_text('Task view, enable lightweight mode in Settings, restart, sample and recheck\n')
