"""Test Pinyin and the local search route on the actual offline desktop."""
import json
import os
import time

from run import normal_power
from update_fixture import identity, require


def exercise(vm):
    identity(vm)
    require(os.environ.get('CI')=='true' and vm.input_check and not vm.extended and not vm.metrics
            and vm.size==(1280,800) and vm.memory==4096 and vm.firmware=='bios' and not vm.flags
            and not any((vm.online_check,vm.usb_check,vm.wifi_check,vm.update_check,vm.interaction_check,
                         vm.lightweight_check,vm.storage_check)), 'expected private input CI VM')
    for phase in ('live','installed'):
        require(json.loads((vm.out/(phase+'-media.json')).read_bytes())['network']=='none', 'network present')
    vm.key('meta_l+spc')
    vm.wait('input-search', '智能搜索|本机检索|询问AI|查应用|总结文档', 22,1)
    vm.key('ctrl+spc')
    time.sleep(.8)
    for k in 'wangluo':
        vm.key(k)
    time.sleep(1.1)
    vm.capture('input-candidates')
    vm.key('spc')
    time.sleep(1.1)
    result = vm.wait('input-result', '网络与蓝牙|查看无线诊断|连接Wi-Fi或配对设备', 12,1)
    require('wangluo' not in result.lower(), 'uncommitted Pinyin')
    vm.key('ret')
    vm.wait('input-settings', '管理已保存的网络|修复无线网络|重新扫描|打开蓝牙设备|无线网络开关|无线网络不可用', 28,1)
    vm.key('alt+f4')
    time.sleep(1.3)
    normal_power(vm,'shutdown')
    (vm.out/'input-proof.json').write_text(json.dumps(dict(offline=True, shortcut=True,
        typed='wangluo', converted='网络', opened='network', method='ctrl+space'),ensure_ascii=False))
    (vm.out/'passed.txt').write_text('Pinyin to Ming local search to Network Settings, via QMP keys only\n')
