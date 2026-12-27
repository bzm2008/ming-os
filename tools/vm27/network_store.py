"""Install and launch a Debian package through the real store in a fresh guest.

Installation of Ming itself is offline. Only this opt-in cold boot uses QEMU
user-mode networking. No guest command runner, host shares, or incoming ports.
"""
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image


def authenticate(vm, secret):
    from performance_beta2 import frame
    from update_gui import auth_bar, color
    from PIL import ImageChops
    # Verify the prompt belongs to the expected disposable user and helper.
    text = vm.wait('online-auth',r'需要授权|认证以|需要认证|认证身份|认证您|密码[：:]|[Aa]uthentication|[Pp]assword',50,1)
    assert vm.size==(1280,800) and 'mingtester' in text.lower()
    with Image.open(vm.out/'online-auth.png') as im:
        bar=auth_bar(im,narrow=True)
        assert bar and 233 <= bar[2]-bar[0] <= 261
        challenge=im.crop((512,275,768,349)).convert("RGB")
        fragment=vm.work/'prompt.png'
        im.crop((512,275,768,349)).resize((768,222)).save(fragment)
        caption=subprocess.check_output(['tesseract',str(fragment),'stdout','-l','chi_sim+eng','--psm','6'],
                                        universal_newlines=True,stderr=subprocess.DEVNULL,timeout=12)
        assert re.search('管理员授权|更改系统软件',re.sub(r'\s+','',caption+text))
        assert 'filezilla' in text.lower() and 'mingtester' in text.lower()
        confirm=(bar[0]+bar[2]-1)//2+75
    vm.click(644,365)
    vm.call('input-send-event',events=[
        {'type':'abs','data':{'axis':axis,'value':512}} for axis in ('x','y')])
    time.sleep(.5)
    active=frame(vm)
    if (auth_bar(active,focused=True,narrow=True)!=bar
            or ImageChops.difference(challenge,active.crop((512,275,768,349))).getbbox()
            or color(active,(bar[0]+80,357,bar[2]-31,386),(255,255,255))[1] < (bar[2]-bar[0]-111)*29-50):
        raise RuntimeError('Store authorization was not active, unchanged and empty')
    for ch in secret:
        vm.key(ch)
    vm.click(confirm,441)
    time.sleep(4)


def inspect(vm):
    """Confirm the installed file, package status, apt log and desktop launcher on disk."""
    assert vm.proc.poll()==0 and vm.disk==vm.work/'disposable.qcow2' and not vm.disk.is_symlink()
    with tempfile.TemporaryDirectory(dir=vm.work) as scratch:
        raw=Path(scratch)/'guest.raw'
        subprocess.run(['qemu-img','convert','-O','raw',vm.disk,raw],check=True,timeout=120)
        table=json.loads(subprocess.check_output(['sfdisk','--json',raw]))['partitiontable']
        assert table['unit']=='sectors'
        size=table['sectorsize']
        for i,p in enumerate(table['partitions']):
            if p['size']*size<5*1024**3:
                continue
            fs=Path(scratch)/('fs-%d.raw'%i)
            opts='driver=raw,file.driver=file,file.filename=%s,offset=%d,size=%d'%(
                raw,p['start']*size,p['size']*size)
            subprocess.run(['qemu-img','convert','--image-opts','-O','raw',opts,fs],check=True,timeout=110)
            def read(path):
                return subprocess.check_output(['debugfs','-R','cat '+path,fs],
                                                stderr=subprocess.DEVNULL,timeout=25)
            if not read('/etc/ming-version'):
                continue
            build=json.loads((vm.out/'build.json').read_text())
            assert json.loads(read('/etc/ming-os-build.json'))['build_id']==build['build_id']
            records=read('/var/lib/dpkg/status').decode().split('\n\n')
            record,=[r for r in records if r.startswith('Package: filezilla\n')]
            assert 'Status: install ok installed' in record
            version=re.search('^Version: (.*)$',record,re.M)[1]
            assert 'filezilla:amd64 ('+version in read('/var/log/apt/history.log').decode()
            assert read('/usr/bin/filezilla').startswith(b'\x7fELF')
            assert b'Exec=filezilla' in read('/usr/share/applications/filezilla.desktop')
            return dict(package='filezilla', version=version, installed=True, launcher=True,
                        launch_observed=True, store='ming-store', network='user-nat',
                        build_id=build['build_id'])
    raise RuntimeError('no installed system found')


def completed(vm, has_open_button, left, top):
    # The sidebar always contains "已安装". Check only the product row.
    # Large isolated text helps Tesseract with two-character GTK buttons.
    deadline=time.monotonic()+210
    while time.monotonic()<deadline:
        time.sleep(3)
        frame=vm.capture('online-install')
        with Image.open(frame) as im:
            assert im.size==(1280,800)
            def read(rect, mode=7):
                shift=-126 if rect[0]>=850 else -25
                image=im.crop((rect[0]+shift+left,rect[1]+top,rect[2]+shift+left,rect[3]+top))
                tmp=vm.work/'detail.png'
                image.resize((image.width*4,image.height*4)).save(tmp)
                text=subprocess.check_output(['tesseract',str(tmp),'stdout','-l','chi_sim',
                            '--psm',str(mode)],timeout=12,universal_newlines=True,stderr=subprocess.DEVNULL)
                return re.sub(r'\s+','',text)
            action=read((1022,148,1070,181))
            detail=read((329,124,733,198),6)
            contents=read((876,129,1090,202),6)
            if '重试' in action or '重试' in contents:
                raise RuntimeError('The store reported a failed installation')
            title=read((337,133,564,165))
            if ('卸载' in action+contents or '软件操作已完成' in detail or '已安装' in title+detail):
                if has_open_button and ('已安装' not in detail+title or
                             ('打开' not in contents and '打开' not in read((912,144,1006,187)))):
                    continue
                return
    raise RuntimeError('No verified installed row')


def exercise(vm,secret):
    from run import normal_power
    assert vm.size==(1280,800)
    vm.click(75,262)
    vm.wait('online-store','下载管理|软件源|装机必备|商店设置|本地安装',32,1.5)
    from coordinates import app_origin
    time.sleep(.65)
    path = vm.capture('online-store')
    left,top=app_origin(path,1010)
    version=json.loads((vm.out/'build.json').read_text())['version']
    if version.startswith('27.0.0-rc.'):
        from qinglan_pixels import brand
        with Image.open(path) as image:
            if not brand(image, 'store', (left, top)):
                raise RuntimeError('unverified Store header')
    vm.click(left+420,top+36)
    vm.key('ctrl+a')
    for letter in 'filezilla':
        vm.key(letter)
    vm.wait('online-search','搜索结果',35,2)
    time.sleep(2)
    vm.capture('online-results')
    vm.click(left+350,top+147)
    text=vm.wait('online-detail','安装前检查|软件介绍|Linux原生',18,1)
    assert re.search('filezilla|filezil|filezi',text,re.I)
    time.sleep(4)
    vm.capture('online-plan')
    vm.click(left+927,top+151)
    authenticate(vm,secret)
    has_open_button = '-beta.' in version or version.startswith('27.0.0-rc.')
    completed(vm,has_open_button,left,top)
    if has_open_button:
        vm.click(left+834,top+164)
    else:
        vm.click(left+969,top+36)
        time.sleep(1.5)
        vm.click(103,754)
        vm.wait('online-finder',r'智能搜索|本机检索|搜索应用、文件|整理桌面图片|总结文档',20,1)
        for letter in 'filezilla':
            vm.key(letter)
        time.sleep(1)
        vm.capture('online-launcher')
        vm.key('ret')
    vm.wait('online-open','欢迎使用FileZilla|快速连接|Quickconnect|本地站点|站点管理|远程站点|LocalSite|RemoteSite|连接到服务器',30,2)
    time.sleep(2)
    vm.capture('online-app')
    vm.key('esc')
    time.sleep(.5)
    vm.key('alt+f4')
    time.sleep(2)
    normal_power(vm,'shutdown')
    proof=inspect(vm)
    (vm.out/'network-install.json').write_text(json.dumps(proof,indent=2))
    print('Verified graphical store installation and startup',proof,flush=True)
