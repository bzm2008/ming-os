"""Boot the unmodified ISO in its optional recovery graphics mode; never install."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import Image
from run import VM, verified_iso
from update_fixture import identity, require


def english(path):
    return re.sub(r'\s+', '',subprocess.check_output(
        ['tesseract',str(path),'stdout','-l','eng','--psm','6'],
        stderr=subprocess.DEVNULL,timeout=8,universal_newlines=True)).lower()


def select_graphics(vm, timeout=26):
    start=time.monotonic()
    # The bootloader menu is textual. Restrict input to the time when the
    # matching menu is visible, before the kernel or the installer has started.
    while time.monotonic()-start<timeout:
        frame=vm.capture('graphics-menu')
        text=english(frame)
        if 'compatib' in text and ('install' in text or 'graphics' in text):
            vm.key('down')
            break
        time.sleep(.08)
    else:
        raise RuntimeError('GRUB compatibility menu not observed')
    time.sleep(.3)
    vm.capture('graphics-selected')
    vm.key('ret')


def probe(vm,iso):
    identity(vm)
    vm.boot('graphics',iso)
    receipt=json.loads((vm.out/'graphics-media.json').read_text())
    require(receipt['network']=='none' and vm.memory==2048
            and len(receipt['drives'])==2,'expected offline live CD')
    select_graphics(vm)
    result=vm.wait('graphics-desktop','选择安装方式|选择安装位置|继续试用|当前不会写入磁盘',150,2)
    time.sleep(1.8)
    frame=vm.capture('graphics-installer')
    with Image.open(frame) as im:
        rgb=im.convert('RGB')
        colors=rgb.getcolors(1<<22)
        require(rgb.width>=640 and rgb.height>=480 and len(colors)>100,'no usable recovery display')
    require('cairo' in result.casefold() or 'cairo' in english(frame),
            'missing explicit software renderer confirmation')
    # Only a close accelerator on the Live wizard. Neither a disk nor a
    # destructive action is selected. Observe a usable live desktop.
    vm.key('alt+f4')
    vm.wait('graphics-trial','我的存储|应用商店|若蘅浏览器|铭荼',35,1)
    (vm.out/'graphics.json').write_text(json.dumps(dict(compatibility=True,
        gtk_renderer='cairo',boot='grub',live=True,size=vm.size,disk_install=False,
        firmware=vm.firmware,memory=vm.memory),indent=2))
    (vm.out/'passed.txt').write_text('GRUB recovery graphics, active software rendering in the Live installer, trial desktop.\n')


if __name__=='__main__':
    require(os.environ.get('CI')=='true' and sys.argv[3] in ('bios','uefi'),'CI guest only')
    iso=verified_iso(Path(sys.argv[1]).resolve())
    out=Path(sys.argv[2]).resolve()
    out.mkdir(exist_ok=False)
    shutil.copyfile(iso.parent/'build.json',out/'build.json')
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        vm=VM(Path(tmp),out,sys.argv[3],2048)
        try:
            probe(vm,iso)
        finally:
            vm.stop()
