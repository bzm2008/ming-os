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
        rect = (0, 233, 352, 682) if name == 'mingtest' else (196, 76, 1180, 460)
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
        # The removable row can move with window placement. Do not issue a
        # blind click if the synthetic volume's label is not visible.
    result = subprocess.check_output(['tesseract', str(path), 'stdout', '-l', 'eng',
                                      '--psm', '11', 'tsv'], universal_newlines=True, timeout=12)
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
    if vm.size != (1280,800):
        raise RuntimeError('unexpected guest dimensions')
    from download_gui import confirm_local_prompt
    from performance_beta2 import frame
    from update_gui import auth_bar
    bar = auth_bar(frame(vm))
    if not bar or not 695 < bar[2]-bar[0] < 860:
        raise RuntimeError('unexpected local authorization geometry')
    vm.click(644,365)
    confirm_local_prompt(vm,bar)
    for ch in secret:
        vm.key(ch)
    vm.click(bar[2]-51,441)
    for _ in range(12):
        time.sleep(3)
        frame = vm.work/'auth-result.ppm'
        vm.call('screendump', filename=str(frame))
        # Read only the footer, far below the authentication fields.
        with Image.open(frame) as im:
            strip = im.crop((280,478,855,655))
            strip.save(vm.out/'usb-footer.png')
            strip.resize((1150,354)).save(vm.work/'footer.png')
        text = subprocess.check_output(['tesseract', str(vm.work/'footer.png'), 'stdout',
                                        '-l', 'chi_sim+eng', '--psm','11'],text=True,timeout=15)
        if re.search('软件已安装|安装成功|完成|重试安装', re.sub(r'\s+', '',text)):
            break
    vm.call('system_powerdown')
    if vm.proc.wait(timeout=155) != 0:
        raise RuntimeError('guest shutdown failed')
    # Inspect only the offline disposable disk. No host device or mount.
    image = vm.work/'offline.raw'
    subprocess.run(['qemu-img','convert','-O','raw',vm.disk,image],check=True)
    table = json.loads(subprocess.check_output(['sfdisk','--json',image]))['partitiontable']
    assert table['unit'] == 'sectors'
    sector = table['sectorsize']
    for index, part in enumerate(table['partitions']):
        if part['size']*sector < 5*1024**3:
            continue
        fs = vm.work/('partition-%d.raw'%index)
        opts = 'driver=raw,file.driver=file,file.filename=%s,offset=%d,size=%d'%(
            image, part['start']*sector, part['size']*sector)
        subprocess.run(['qemu-img','convert','--image-opts','-O','raw',opts,fs],check=True)
        def read(name):
            return subprocess.check_output(['debugfs','-R','cat '+name,fs], stderr=subprocess.DEVNULL)
        if read('/usr/share/doc/mingcheck/README') != b'Ming OS VM-only package verification.\n':
            continue
        records = read('/var/lib/dpkg/status').decode().split('\n\n')
        record, = [r for r in records if r.startswith('Package: mingcheck\n')]
        assert 'Status: install ok installed' in record and 'Version: 1.0' in record
        (vm.out/'gui-passed.txt').write_text(record+'\n')
        print('Verified graphical DEB installation on disk',flush=True)
        return
    raise RuntimeError('guest did not install the fixture')
