"""GUI-only package installation in an isolated, fresh QEMU guest."""
import csv
import hashlib
import io
import json
import re
import subprocess
import time
from PIL import Image


def fixture(vm):
    # No maintainer scripts or external package inputs. One data file only.
    package = vm.work / 'fixture'
    control = package / 'DEBIAN'
    control.mkdir(parents=True)
    (control / 'control').write_text(
        'Package: mingcheck\nVersion: 1.0\nArchitecture: all\n'
        'Maintainer: Ming QA <qa@example.invalid>\nDescription: Ming graphical installation test\n')
    payload = package / 'usr/share/doc/mingcheck'
    payload.mkdir(parents=True)
    (payload / 'README').write_text('Ming OS VM-only package verification.\n')
    files = vm.work / 'usb'
    files.mkdir()
    deb = files / 'mingcheck.deb'
    subprocess.run(['dpkg-deb', '--root-owner-group', '--build', package, deb], check=True)
    disk = vm.work / 'readonly.iso'
    subprocess.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-J', '-V', 'MINGTEST',
                    '-o', disk, files], check=True)
    vm.call('blockdev-add', driver='raw', file={'driver':'file', 'filename':str(disk)},
            **{'node-name':'qa-usb', 'read-only':True})
    vm.call('device_add', driver='usb-storage', drive='qa-usb', removable=True, id='qa-stick')
    assert any(node.get('node-name') == 'qa-usb' and node['ro']
               for node in vm.call('query-named-block-nodes'))
    (vm.out/'usb.json').write_text(json.dumps({'label':'MINGTEST', 'readonly':True,
        'sha256':hashlib.sha256(deb.read_bytes()).hexdigest()}))


def find_name(path, name):
    with Image.open(path) as source:
        rect = (37, 420, 205, 483) if name == 'mingtest' else (221, 80, 1010, 320)
        crop = source.crop(rect)
        crop = crop.resize((crop.width*3,crop.height*3))
        buf = io.BytesIO()
        crop.save(buf,format="PNG")
        result = subprocess.check_output(['tesseract', 'stdin', 'stdout', '-l', 'eng',
                                          '--psm', '11', 'tsv'],input=buf.getvalue(),timeout=12)
        for row in csv.DictReader(io.StringIO(result.decode()), delimiter='\t', quoting=csv.QUOTE_NONE):
            if name in (row.get('text') or '').lower():
                return (rect[0] + (int(row['left'])+int(row['width'])//2)//3,
                        rect[1] + (int(row['top'])+int(row['height'])//2)//3)
        if name == 'mingtest':
            # Fixed 1280x800 layout and one read-only fixture on this isolated VM.
            return 91,450
    result = subprocess.check_output(['tesseract', str(path), 'stdout', '-l', 'eng',
                                      '--psm', '11', 'tsv'], text=True, timeout=12)
    for row in csv.DictReader(io.StringIO(result), delimiter='\t', quoting=csv.QUOTE_NONE):
        if name in (row.get('text') or '').lower():
            return int(row['left'])+int(row['width'])//2, int(row['top'])+int(row['height'])//2
    raise RuntimeError('missing fixture label '+name)


def install(vm, secret):
    fixture(vm)
    time.sleep(4)
    vm.click(74,65)
    vm.wait('usb-files', '最近使用|新建文件夹|管理空间|所有文件',25,2)
    time.sleep(2)
    vm.click(*find_name(vm.capture('usb-sidebar'), 'mingtest'))
    time.sleep(4)
    vm.click(*find_name(vm.capture('usb-folder'), 'mingcheck'))
    vm.key('ret')
    review = vm.wait('usb-review', '授权并安装|请确认软件来源|安装大小|本地安装包',25,2)
    if 'mingcheck' not in review.lower():
        raise RuntimeError('unexpected package review')
    with Image.open(vm.out/'usb-review.png') as image:
        # The only solid green action in the lower half of the modal.
        points = [(x,y) for y in range(405,680,2) for x in range(450,880,2)
                  if image.getpixel((x,y))[:3] == (8,116,91)]
        if len(points) < 500:
            raise RuntimeError('missing install confirmation')
        vm.click(sum(p[0] for p in points)//len(points), sum(p[1] for p in points)//len(points))
    vm.wait('usb-auth',r'身份验证|需要认证|认证身份|认证以|认证您|认证密码|密码[：:]|[Aa]uthentication|[Pp]assword',25,1)
    # Only the random guest account. Do not export any input frames.
    for ch in secret:
        vm.key(ch)
    vm.key('ret')
    for _ in range(20):
        time.sleep(2)
        frame = vm.work/'auth-result.ppm'
        vm.call('screendump', filename=str(frame))
        text = subprocess.check_output(['tesseract', str(frame), 'stdout', '-l', 'chi_sim+eng',
                                        '--psm','11'],text=True,timeout=15)
        if re.search('软件已安装|安装成功', re.sub(r'\s+', '',text)):
            vm.capture('usb-installed')
            (vm.out/'gui-passed.txt').write_text('USB, package review, Polkit, installed\n')
            print('Verified graphical DEB installation',flush=True)
            return
    raise RuntimeError('no successful GUI install readback')
