"""Boot an authenticated legacy preview against *only* the disposable guest disk."""
from pathlib import Path
import argparse
import hashlib
import re
import subprocess
import tempfile
import time
from run import VM
from PIL import Image

LEGACY_SHA='b81e2ffc02336b297a2a470df57dfd4f315a985325ee6ebaf645c51ac78c629c'


def preview_button(image, finished=False):
    # Xfwm may maximize. In the compact mode Qt also increases the frame
    # height when changing to the summary, so locate the footer on each page.
    assert image.size==(1280,800)
    if max(image.getpixel((1120,15))[:3]) < 135:
        return (1232 if finished else 1137),714
    edges=[y for y in range(510,716) if all(
        image.getpixel((x,y))[:3]==(47,52,63) for x in (3,100,450,870,1028))]
    if not edges or not 541<=max(edges)<=715:
        raise RuntimeError('cannot verify the preview installer frame')
    return (979 if finished else 882),max(edges)-21


def old_install(vm,iso):
    assert iso.is_file() and not iso.is_symlink()
    with iso.open('rb') as stream:
        assert hashlib.file_digest(stream,'sha256').hexdigest()==LEGACY_SHA
    (vm.out/'legacy.sha256').write_text(LEGACY_SHA+'  '+iso.name+'\n')
    vm.boot('preview',iso)
    time.sleep(17)
    page=vm.wait('old-live',r'安装模式|选择安装方式|空白盘|整块磁盘|保留双系统|自动配置系统',165)
    time.sleep(1.8)
    vm.capture('old-mode')
    assert vm.firmware=='uefi' and vm.size==(1280,800)
    vm.key('spc')
    time.sleep(5)
    vm.capture('old-selected')
    disk=vm.wait('old-partition',rf'/dev/vda|{vm.disk_gib}[.,]00GiB|抹除磁盘|引导加载程序',40)
    assert re.search(rf'{vm.disk_gib}[.,]00|/dev/vda',disk)
    # This preview maximizes Calamares. Only one blank target and its automatically selected layout.
    assert 'vda' in disk.lower() and str(vm.disk_gib) in disk and vm.size==(1280,800)
    time.sleep(2)
    with Image.open(vm.capture('old-layout')) as image:
        next_button=preview_button(image)
    vm.click(*next_button)
    vm.wait('old-summary',r'创建分区|/dev/vda[123]|将安装|安装到|以下操作|Erase disk|MING-ROOT-A.*MING-ROOT-B.*安装|将要执行|下一步操作|摘要',22,2)
    with Image.open(vm.out/'old-summary.png') as image:
        next_button=preview_button(image)
    vm.click(*next_button)
    time.sleep(3)
    vm.capture('old-install-start')
    text = subprocess.check_output(['tesseract',str(vm.out/'old-install-start.png'),'stdout','-l','chi_sim+eng','--psm','11'],stderr=subprocess.DEVNULL,universal_newlines=True)
    if re.search('确定安装|立即安装|现在安装|Installnow|InstallNow|不能撤销|不可撤消|无法撤销',re.sub(r'\s+','',text),re.I):
        vm.key('ret')
        time.sleep(4)
        vm.capture('old-progress')
    vm.wait('old-finished','安装完成|安装完毕|安装成功|已安装到|安装过程已结束|已安装在|一切就绪|alreadyinstalled|已经安装|安装已完成|现在重启|AllDone|installationhasfinished|finishedinstalling',420,8)
    with Image.open(vm.out/'old-finished.png') as image:
        end_button=preview_button(image,finished=True)
    vm.click(*end_button)
    time.sleep(1.5)
    vm.call('system_powerdown')
    for _ in range(14):
        try:
            if vm.proc.wait(timeout=12)!=0:
                raise RuntimeError('old preview did not exit cleanly')
            break
        except subprocess.TimeoutExpired:
            vm.capture('old-live-poweroff')
            vm.key('ret')
    else:
        raise RuntimeError('old live shutdown timeout')
    vm.stream.close()
    vm.sock.close()
    vm.boot('legacy-installed')
    vm.wait('old-cold-boot',r'欢迎|账户|密码|用户名|语言|桌面|应用商店|安装完成|MingOS设置|首次使用|用户设置',130)
    time.sleep(4)
    vm.capture('old-session')


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('iso',type=Path)
    ap.add_argument('out',type=Path)
    ap.add_argument('--media',type=Path)
    ap.add_argument('--public-c04', action='store_true')
    args=ap.parse_args()
    if args.public_c04:
        import transition
        if not args.media or not transition.runner_guard(public=True):
            ap.error('public C04 needs the dedicated isolated runner')
    args.out.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='ming-legacy-',dir='/tmp') as tmp:
        vm=VM(Path(tmp),args.out,'uefi',disk_gib=64 if args.public_c04 else 48)
        try:
            old_install(vm,args.iso)
            if args.media:
                import transition
                transition.run(vm,args.media,public=args.public_c04)
        finally:
            vm.stop()
