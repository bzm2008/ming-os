"""Proof of boot from a two-deployment read-only transport. No installed disk."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'vm27'))
from run import VM


def require(ok,message):
    if not ok:
        raise RuntimeError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


class DeployVM(VM):
    def __init__(self,work,out):
        self.work=work
        self.out=out
        self.monitor=work/'qmp'
        self.seq=0
        self.terminal_events=[]
        self.proc=None

    def show(self,root,branch,phase):
        serial=self.work/'serial'
        source=root/'trees.iso'
        params=['qemu-system-x86_64','-machine','q35,accel=kvm','-cpu','host','-m','4096','-smp','4',
                '-nodefaults','-device','VGA','-display','none','-nic','none','-no-reboot',
                '-device','qemu-xhci','-device','usb-tablet','-device','usb-kbd',
                '-qmp','unix:'+str(self.monitor)+',server=on,wait=off',
                '-drive','file='+str(source)+',if=virtio,format=raw,readonly=on',
                '-serial','file:'+str(serial),'-smbios','type=1,manufacturer=QEMU,product=MingQATree',
                '-kernel',str(root/(branch+'-kernel')),'-initrd',str(root/(branch+'-initrd')),
                '-append','rdinit=/ming-tree-boot boot=live noprompt quiet panic=2 console=ttyS0,115200 console=tty0 locales=zh_CN.UTF-8 ming.target='+branch]
        started=time.monotonic()
        self.proc=subprocess.Popen(params,stdin=subprocess.DEVNULL)
        try:
            for _ in range(150):
                self.alive()
                if self.monitor.exists():
                    break
                time.sleep(.1)
            self.sock=socket.socket(socket.AF_UNIX)
            self.sock.settimeout(20)
            self.sock.connect(str(self.monitor))
            self.stream=self.sock.makefile('rwb')
            require('QMP' in json.loads(self.stream.readline()),'missing QMP')
            self.call('qmp_capabilities')
            require(self.call('query-kvm')['enabled'] is True, 'expected hardware virtualization')
            disks=[d['inserted'] for d in self.call('query-block') if 'inserted' in d]
            require(len(disks)==1 and disks[0]['ro'] and disks[0]['drv']=='raw'
                    and Path(disks[0]['file'])==source, 'unexpected disk attached')
            self.wait(phase+'-live','选择安装方式|继续试用|选择安装位置',110,2)
            visible=round(time.monotonic()-started,2)
            require(self.size==(1280,800),'unexpected desktop size')
            records=serial.read_text(errors='replace')
            rows=re.findall(r'MING_TREE_ITEM=([a-zA-Z0-9_./-]+) ([0-9a-f]{64})',records)
            names=['etc/ming-os-build.json','usr/bin/ming-wm','usr/local/bin/ming-files']
            expected=(root/(branch+'-root.sha256')).read_text().splitlines()
            require(len(expected)==3 and rows==list(zip(names,expected))
                    and 'MING_TREE_SWITCH='+branch in records and 'MING_TREE_SELECTED='+branch in records,
                    'guest did not enter the requested deployment')
            # Close only the welcome window. No installation controls are used.
            self.key('alt+f4')
            time.sleep(2)
            self.capture(phase+'-desktop')
            self.click(74,65)
            self.wait(phase+'-files','最近使用|新建文件夹|管理空间|所有文件',25,1)
            self.key('alt+f4')
            time.sleep(1)
            return dict(phase=phase,deployment=branch,root_sha256=dict(rows),
                        boot_to_live_observed_seconds=visible,files_opened=True,
                        disks=1,readonly=True,network=False,kvm=True)
        except Exception:
            if self.proc and self.proc.poll() is None and getattr(self,'stream',None):
                self.capture(phase+'-diagnostic')
            if serial.is_file():
                # Only fixed path diagnostics and counters from the boot hook.
                for line in serial.read_text(errors='replace').splitlines():
                    if line.startswith(('MING_TREE_','modprobe:','mount:','losetup:','switch_root:',
                                        '/ming-tree-boot:', 'busybox:', 'sh: ')):
                        print(line[:216],flush=True)
            raise
        finally:
            self.stop()
            if getattr(self,'stream',None):
                self.stream.close()
                self.sock.close()


def main():
    base=Path(os.environ['RUNNER_TEMP'])
    require(os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('MING_TREE_BOOT_QA')=='1'
            and os.getuid()!=0 and str(base)=='/home/runner/work/_temp' and base.resolve()==base,
            'disposable Linux CI only')
    root=base/'boot-bundle'
    require(not root.is_symlink() and root.stat().st_uid==0,'unexpected presentation directory')
    subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=root,check=True)
    out=base/'tree-observation'
    out.mkdir()
    composition=json.loads((root/'compose.json').read_bytes())
    require(composition['alpha']['commit']!=composition['beta']['commit'],'same revision')
    require((root/'alpha-root.sha256').read_bytes()!=(root/'beta-root.sha256').read_bytes(),
            'identical deployment markers')
    proof=dict(mode='isolated-direct-kernel-squashfs',same_physical_install=False,
               persistent_home=False,native_ostree_admin=False,iso_replaced=False,
               transport_sha256=digest(root/'trees.iso'),transport_bytes=(root/'trees.iso').stat().st_size,
               starts=[])
    phases=[('first','alpha'),('upgrade','beta'),('return','alpha')]
    preservation=os.environ.get('MING_PRESERVATION_TREE')=='1'
    if preservation:
        require(composition.get('aliases')=={'alpha':'public RC3 C04','beta':'release candidate'},
                'expected authenticated release pair')
        phases.append(('reentry','beta'))
    for phase,branch in phases:
        print('Starting',branch,phase,flush=True)
        with tempfile.TemporaryDirectory(prefix='tree-boot-',dir='/tmp') as tmp:
            record=DeployVM(Path(tmp),out).show(root,branch,phase)
        record.update(commit=composition[branch]['commit'],
                      iso_sha256=composition[branch]['identity']['iso_sha256'])
        proof['starts'].append(record)
        (out/'observations.json').write_text(json.dumps(proof,indent=2))
    require(proof['starts'][0]['root_sha256']==proof['starts'][2]['root_sha256'],
            'failed to restore previous deployment')
    if preservation:
        require(proof['starts'][1]['root_sha256']==proof['starts'][3]['root_sha256'],
                'failed to return to release checkout')
    require(digest(root/'trees.iso')==proof['transport_sha256'],'transport changed')
    (out/'passed.txt').write_text('Cold starts from both checked out roots and a return to the original, with Files\n')


if __name__=='__main__':
    main()
