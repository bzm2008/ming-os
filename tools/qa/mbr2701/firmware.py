"""Isolated SeaBIOS read test. No installed OS, no device access or write commands."""
import json
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from PIL import Image

MARKER = """bits 16
org 0x7c00
    cli
    xor ax,ax
    mov ss,ax
    mov sp,0x7c00
    mov ds,ax
    sti
    mov al,'B'
    out 0xe9,al
    mov si,packet
    mov ah,0x42
    int 0x13
    jc refused
    xor ax,ax
    mov ds,ax
    cmp word [0x8000],0x4d52
    jne refused
    mov al,'R'
    out 0xe9,al
    jmp done
refused:
    mov al,'F'
    out 0xe9,al
done:
    cli
    hlt
    jmp done
align 4
packet:
    db 16,0
    dw 1
    dw 0x8000,0
    dq 2048
times 446-($-$$) db 0
    db 0x80,0,2,0,0x83,0xfe,0xff,0xff
    dd 2048,129024
times 510-($-$$) db 0
    dw 0xaa55
"""


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def observe(folder, image, which, explicit, out):
    disk = 'nvme' if which=='nvme' else 'ide-hd,bus=ide.0'
    label=which+('-first' if explicit else '-default')
    marker=folder/(label+'.log')
    sock=folder/(label+'.sock')
    # Disk opens through a throwaway overlay. No install ISO, firmware
    # commands, guest credentials or data other than the read marker.
    args=['qemu-system-x86_64','-machine','q35,accel=kvm','-cpu','host','-smp','4','-m','4096',
      '-nic','none','-device','qemu-xhci','-device','usb-tablet','-vga','std','-display','none','-no-reboot',
      '-monitor','unix:'+str(sock)+',server=on,wait=off',
      '-drive','file='+str(image)+',if=none,id=target,format=raw,snapshot=on',
      '-device',disk+',drive=target,serial=MINGMBR'+(',bootindex=1' if explicit else ''),
      '-boot','strict=on' if explicit else 'order=c','-debugcon','file:'+str(marker)]
    with subprocess.Popen(args, stdin=subprocess.DEVNULL) as vm:
        try:
            for _ in range(65):
                time.sleep(.2)
                assert vm.poll() is None
                if marker.exists() and marker.stat().st_size>=2:break
            raw=marker.read_bytes()
            assert raw in (b'',b'B',b'BF',b'BR')
            snap=folder/(label+'.ppm')
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as mon:
                mon.settimeout(4);mon.connect(str(sock))
                mon.sendall(('screendump '+str(snap)+'\n').encode('ascii'))
                time.sleep(1)
            with Image.open(snap) as im:
                im.save(out/(label+'.png'))
            return dict(executed=raw.startswith(b'B'),read_lba2048=raw==b'BR',
                        read_refused=raw==b'BF',controller=which,bootindex=explicit)
        finally:
            vm.terminate()
            vm.wait(timeout=10)


def main():
    assert sys.flags.isolated and __debug__ and sys.platform=='linux'
    assert os.environ['GITHUB_REPOSITORY']=='bzm2008/ming-os' and os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
    assert os.environ['GITHUB_REF']=='refs/heads/codex/ming-os-27-0-1' and socket.if_nameindex()==[(1,'lo')]
    out=Path('/home/runner/work/_temp/mbr-results')
    assert out.resolve()==out
    out.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(prefix="ming-bios-",dir="/tmp") as t:
        folder=Path(t);asm=folder/'read.asm';disk=folder/'control.img'
        asm.write_text(MARKER)
        subprocess.run(['nasm','-f','bin',str(asm),'-o',str(folder/'read.bin')],timeout=6,check=True)
        body=(folder/'read.bin').read_bytes()
        assert len(body)==512 and body[-2:]==b'\x55\xaa'
        with disk.open('xb') as stream:
            stream.write(body);stream.seek(2048*512);stream.write(b'RM');stream.truncate(64*1024**3)
        digest=hashlib.sha256(body).hexdigest()
        result={'control_only':True,'os_loaded':False,'capacity_gib':64,'sector_sha256':digest,
                'platform':subprocess.check_output(['dpkg-query','-W','seabios','qemu-system-x86']).decode(),
                'observations':[]}
        for bus in ['sata','nvme']:
            for explicit in (False,True):
                result['observations'].append(observe(folder,disk,bus,explicit,out))
                (out/'report.json').write_text(json.dumps(result,indent=2))
        assert all(x['read_lba2048'] for x in result['observations'][:2])
        print(json.dumps(result),flush=True)


if __name__=='__main__':
    main()
