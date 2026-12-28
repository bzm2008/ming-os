"""Test Pinyin and the local search route on the actual offline desktop."""
import hashlib
import json
from PIL import Image
from update_gui import ocr
import os
import re
import time

from run import AMD_PROFILES, normal_power
from update_fixture import identity, require


def exercise(vm):
    identity(vm)
    require(os.environ.get('CI')=='true' and vm.input_check and not vm.extended and not vm.metrics
            and vm.size==(1280,800) and vm.memory==4096 and vm.firmware=='bios' and not vm.flags
            and not any((vm.online_check,vm.usb_check,vm.wifi_check,vm.update_check,vm.interaction_check,
                         vm.lightweight_check,vm.storage_check)), 'expected private input CI VM')
    for phase in ('live','installed'):
        require(json.loads((vm.out/(phase+'-media.json')).read_bytes())['network']=='none', 'network present')
    pinyin(vm)
    normal_power(vm,'shutdown')
    (vm.out/'passed.txt').write_text('Pinyin to Ming local search to Network Settings, via QMP keys only\n')


def pinyin(vm):
    """Commit a real Chinese query on the original offline desktop."""
    build = identity(vm)
    require(build["version"] == "27.0.0-rc.3" and build["profile"] == "beta-candidate"
            and build["release_eligible"] is True and build["architecture"] == "amd64"
            and re.fullmatch("[0-9a-f]{40}", build["source_commit"])
            and re.fullmatch("2700-rc3-"+build["source_commit"][:12]+r"-[0-9]{8}T[0-9]{6}Z", build["build_id"]),
            "incorrect input candidate")
    uefi = (vm.firmware == "uefi" and vm.compat_check in AMD_PROFILES and not vm.input_check
            and os.environ.get("CI") == "true"
            and vm.flags == ["-drive", "if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
                             "-drive", f"if=pflash,format=raw,unit=1,file={vm.work/'nvram.fd'}"])
    require(vm.size==(1280,800) and ((vm.firmware=='bios' and not vm.flags) or uefi) and
            (vm.input_check or vm.compat_check) and vm.memory in (2048,4096),
            'unexpected display for input lab')
    require(json.loads((vm.out/'installed-media.json').read_bytes())['network']=='none',
            'unexpected network for input lab')
    vm.key('meta_l+spc')
    vm.wait('input-search', '智能搜索|本机检索|询问AI|查应用|总结文档', 22,1)
    vm.key('ctrl+spc')
    time.sleep(.8)
    # Cancelling composition must not close the search window, switch
    # categories or submit stale text. Continue in the same instance.
    for k in 'zhong':
        vm.key(k)
    time.sleep(.55)
    vm.capture('input-before-cancel')
    vm.key('esc')
    vm.wait('input-cancelled', '智能搜索|本机检索|询问AI|查应用|总结文档', 12,1)
    for k in 'wangluo':
        vm.key(k)
    time.sleep(1.1)
    vm.capture('input-candidates')
    vm.key('spc')
    time.sleep(1.1)
    # The Pinyin preedit, caret and small mixed-script lines confuse
    # full-screen OCR. These two immutable label regions were reviewed on
    # this ISO. Exclude the blinking cursor and the surrounding clock.
    with Image.open(vm.capture('input-result')) as frame:
        im=frame.convert('RGB')
    from coordinates import box
    def matches(rect, text, reference, origin):
        rect=box(origin,rect)
        digest=hashlib.sha256(im.crop(rect).tobytes()).hexdigest()
        return digest==reference or text in ocr(im,rect,'chi_sim',7,5)
    # Test the translated regions of the two legitimate placements using
    # one common origin. Do not accept a matching term elsewhere in the screen.
    def committed(origin):
        return (matches((65,62,101,96),'网络',
                  'c8b6a9e1d405c2f58711318ff44407fbbc6b061b4828ca6b5abd64e2d15eadf5',origin)
                and matches((80,183,163,209),'网络与蓝牙',
                  '8e838e4acc69c94b8b33e0f07a6289c9e87292825f686e257f3425c88ea565d5',origin))
    require(any(committed(pos) for pos in ((0,0),(292,99),(292,137))),
            'missing Chinese query or network settings top result')
    vm.key('ret')
    vm.wait('input-settings', '管理已保存的网络|修复无线网络|重新扫描|打开蓝牙设备|无线网络开关|无线网络不可用', 28,1)
    vm.key('alt+f4')
    time.sleep(1.3)
    (vm.out/'input-proof.json').write_text(json.dumps(dict(offline=True, shortcut=True,
        typed='wangluo', converted='网络', opened='network', method='ctrl+space'),ensure_ascii=False))
