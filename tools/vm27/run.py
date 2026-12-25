"""Boot the unmodified ISO in a networkless VM with a single new disposable image."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
from PIL import Image


def verified_iso(folder):
    receipt = json.loads((folder/'build.json').read_text())
    iso, = folder.glob('ming-os-27.0.0-*-amd64.iso')
    if (not iso.is_file() or iso.is_symlink() or receipt['release_eligible'] is not False or
            receipt['profile'] != 'vm-test' or receipt['iso_size'] != iso.stat().st_size or
            receipt['source_commit'] != os.environ['CANDIDATE_SHA']):
        raise ValueError('invalid test media identity')
    with iso.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != receipt['iso_sha256']:
            raise ValueError('media digest mismatch')
    return iso


class VM:
    def __init__(self, work, evidence, firmware):
        self.work, self.out, self.firmware = work, evidence, firmware
        self.disk = work/'disposable.qcow2'
        self.proc = None
        self.seq = 0
        self.monitor = work/'qmp'
        subprocess.run(['qemu-img','create','-f','qcow2',str(self.disk),'48G'],check=True)
        self.flags = []
        if firmware == 'uefi':
            ovmf = Path('/usr/share/OVMF')
            code = ovmf/'OVMF_CODE_4M.fd'
            nvram = work/'nvram.fd'
            shutil.copyfile(ovmf/'OVMF_VARS_4M.fd',nvram)
            self.flags = ['-drive',f'if=pflash,format=raw,unit=0,readonly=on,file={code}',
                          '-drive',f'if=pflash,format=raw,unit=1,file={nvram}']

    def boot(self, name, iso=None):
        if self.proc and self.proc.poll() is None:
            raise RuntimeError('VM is already running')
        self.monitor.unlink(missing_ok=True)
        args = ['qemu-system-x86_64','-machine','q35,accel=kvm','-cpu','host','-m','4096',
                '-smp','4','-vga','std','-display','none','-nic','none','-no-reboot',
                '-device','qemu-xhci','-device','usb-tablet','-qmp',f'unix:{self.monitor},server=on,wait=off',
                '-drive',f'file={self.disk},if=virtio,format=qcow2',
                '-serial',f'file:{self.work}/{name}.serial',*self.flags]
        if iso:
            args.extend(['-cdrom',str(iso),'-boot','order=d'])
        else:
            args.extend(['-boot','order=c'])
        self.proc = subprocess.Popen(args)
        for _ in range(100):
            if self.monitor.exists():
                break
            self.alive()
            time.sleep(.1)
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(15)
        self.sock.connect(str(self.monitor))
        self.stream = self.sock.makefile('rwb')
        assert 'QMP' in json.loads(self.stream.readline())
        self.call('qmp_capabilities')
        disks = [d['inserted'] for d in self.call('query-block') if 'inserted' in d]
        disks = [d for d in disks if not d['file'].endswith('.fd')]
        if sorted(d['drv'] for d in disks)!= (['qcow2','raw'] if iso else ['qcow2']):
            raise RuntimeError('unexpected virtual media')
        (self.out/f'{name}-media.json').write_text(json.dumps({
            'phase':name,'firmware':self.firmware,'memory_mib':4096,'network':'none',
            'drives':[{'name':Path(d['file']).name,'type':d['drv'],'readonly':d['ro']} for d in disks]},indent=2))

    def alive(self):
        if self.proc.poll() is not None:
            raise RuntimeError('guest exited early')

    def call(self,command,**args):
        self.stream.write((json.dumps({'execute':command,'arguments':args})+'\n').encode())
        self.stream.flush()
        while True:
            data = json.loads(self.stream.readline())
            if 'error' in data:
                raise RuntimeError(data['error'])
            if 'return' in data:
                return data['return']

    def key(self,chord):
        keys = [{'type':'qcode','data':x} for x in chord.split('+')]
        self.call('send-key', keys=keys, **{'hold-time':65})
        time.sleep(.15)

    def click(self,x,y):
        w,h=self.size
        if not (0<x<w and 0<y<h):
            raise ValueError('outside guest')
        events = [{'type':'abs','data':{'axis':k,'value':round(32767*v/(n-1))}}
                  for k,v,n in [('x',x,w),('y',y,h)]]
        self.call('input-send-event',events=events)
        time.sleep(.25)
        for pressed in (True,False):
            self.call('input-send-event',events=[{'type':'btn','data':{'button':'left','down':pressed}}])
            time.sleep(.12)

    def capture(self,name):
        self.alive()
        raw=self.work/'frame.ppm'
        self.call('screendump',filename=str(raw))
        with Image.open(raw) as im:
            self.size=im.size
            im.save(self.out/(name+'.png'))
        return self.out/(name+'.png')

    def wait(self,name,pattern,timeout=100,interval=3):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            time.sleep(interval)
            p=self.capture(name)
            text=subprocess.check_output(['tesseract',str(p),'stdout','-l','chi_sim+eng','--psm','11'],
                                         stderr=subprocess.DEVNULL,text=True,timeout=15)
            text=re.sub(r'\s+','',text)
            if re.search(pattern,text,re.I):
                print('Observed',name,self.size,flush=True)
                return text
            if re.search('安装失败|InstallationFailed|InstallationError',text,re.I):
                raise RuntimeError('Calamares reported failure')
        raise RuntimeError('timed out at '+name)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=20)


def exercise(vm,iso):
    vm.boot('live',iso)
    vm.wait('live','选择安装方式|继续试用|选择安装位置|未分配空间',120)
    if vm.size != (1280,800):
        raise RuntimeError('unexpected Live display size')
    # First X11 click can be consumed to focus a new window. Check actual
    # button colour after each click, never apply the same toggle blindly.
    for step in range(3):
        if step == 0:
            vm.click(533,267)
        elif step == 1:
            vm.key('down')
            vm.key('spc')
        else:
            vm.key('tab')
            vm.key('down')
            vm.key('spc')
        time.sleep(1)
        with Image.open(vm.capture('mode-'+str(step))) as im:
            r,g,b=im.getpixel((851,497))
            if g>r+35 and g<180:
                break
    else:
        raise RuntimeError('whole disk policy was not selected')
    if step == 0:
        vm.click(810,507)
    else:
        vm.key('tab')
        vm.key('tab')
        vm.key('spc')
    time.sleep(4)
    vm.capture('after-mode')
    vm.wait('partition',r'/dev/vda|48[.,]00GiB|引导加载程序|擦除磁盘',25)
    # Do not accept an unverified wizard page.
    raise RuntimeError('partition screen needs review before advancing')


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('media',type=Path)
    ap.add_argument('out',type=Path)
    ap.add_argument('firmware',choices=['bios','uefi'])
    args=ap.parse_args()
    iso=verified_iso(args.media.resolve())
    out=args.out.resolve()
    out.mkdir(exist_ok=False)
    shutil.copyfile(iso.parent/'build.json',out/'build.json')
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        vm=VM(Path(tmp),out,args.firmware)
        try:
            exercise(vm,iso)
        finally:
            vm.stop()
            for serial in vm.work.glob('*.serial'):
                rows=[s[:220] for s in serial.read_text(errors='replace').splitlines()
                      if re.search(r'Linux version|panic|error|failed|MING27|Unable to|squashfs|live-boot',s,re.I)]
                (out/serial.name).write_text('\n'.join(rows[-60:]))


if __name__=='__main__':
    main()
