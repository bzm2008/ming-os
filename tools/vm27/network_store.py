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


def prompt_checks(image, bar, origin):
    # Pixel references from the blank RC2 FileZilla challenge. These identify
    # the policy, disposable user, entry label and selected package, separately.
    from download_gui import matches
    from update_gui import auth_bar, color
    if not bar or not 233 <= bar[2]-bar[0] <= 261 or auth_bar(image,focused=True,narrow=True)!=bar:
        return {"active_frame":False}
    x=origin[0]
    y=origin[1]
    left,_,right,_=bar
    regions=(
        ((left+17,289,left+228,311),'494f913cd8859a8870e8aad146ebac6e39d2530ab7b9b9055909554d4026ffd0'),
        ((left+75,320,left+150,345),'fb61a120134af485c3d5b1babdfdd62b8d6deed59174faba60a8b27d725c2db7'),
        ((left+19,358,left+59,386),'a5e3aad6ea38fffceb9eedac97edcee2bbc11dabf98a888f79eb91a882e6c5d6'),
        # Preserve every FileZilla glyph (y+93..107). Exclude the unrelated
        # animated panel edge on y+111 which changes as the prompt opens.
        ((x+222,y+87,x+301,y+110),'94b4b8232d4dcf81fe533aa9f02b0cdc54a3ba4d9e9202250409c3316289213d'))
    checks={key:matches(image,box,ref) for key,(box,ref) in zip(
            ("policy","user","label","package"),regions)}
    checks["active_frame"]=True
    checks["entry_focus"]=color(image,(left+63,353,right-16,392),(53,132,228),0)[1]>=680
    checks["empty"]=color(image,(left+80,357,right-31,386),(255,255,255))[1] >= (right-left-111)*29-50
    return checks


def verified_request(image,bar,origin):
    return all(prompt_checks(image,bar,origin).values())


def authenticate(vm, secret, origin):
    from performance_beta2 import frame
    from update_gui import wait_for_prompt
    # A full-screen OCR of the translucent panel is sensitive to the store
    # text behind it. Require two settled observations of all four immutable
    # labels, the focused frame, the active input outline and an empty field.
    # The native agent focuses the entry itself. Do not issue a second click.
    _,bar=wait_for_prompt(vm,50,narrow=True)
    vm.call('input-send-event',events=[
        {'type':'abs','data':{'axis':axis,'value':512}} for axis in ('x','y')])
    end=time.monotonic()+10
    seen=0
    checks={}
    while time.monotonic()<end:
        time.sleep(.42)
        checks=prompt_checks(frame(vm),bar,origin)
        seen=seen+1 if all(checks.values()) else 0
        if seen==2:
            break
    if seen!=2:
        failed=','.join(k for k,v in checks.items() if not v) or 'not-stable'
        raise RuntimeError('Withholding one-shot store authorization: '+failed)
    print("Verified FileZilla action, owner and empty focused authorization twice",flush=True)
    for ch in secret:
        vm.key(ch)
    vm.click((bar[0]+bar[2]-1)//2+75,441)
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
        # Do not persist any full frame while an authorization window
        # could still be on screen. Inspect only the package detail row.
        from performance_beta2 import frame as current_frame
        from update_gui import auth_bar
        with current_frame(vm) as im:
            assert im.size==(1280,800)
            if auth_bar(im,narrow=True):
                continue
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
    authenticate(vm,secret,(left,top))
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
