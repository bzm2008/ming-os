"""Real hosted QEMU hardware syntax precheck; never start a guest or load disk."""
import json,os,socket,subprocess,tempfile,time
from pathlib import Path
if __name__=='__main__':
    assert os.geteuid()==0 and Path('/dev/kvm').is_char_device()
    with tempfile.TemporaryDirectory(prefix='ming-qa22-',dir='/tmp') as d:
        root=Path(d);qmp=root/'qmp';port=root/'port'
        proc=subprocess.Popen(['qemu-system-x86_64','-machine','q35,accel=kvm','-cpu','host','-m','128','-smp','1',
            '-S','-nodefaults','-display','none','-nic','none','-monitor','none','-serial','none',
            '-qmp',f'unix:{qmp},server=on,wait=off',
            '-chardev',f'socket,id=qa-focus,path={port},server=on,wait=off',
            '-device','virtio-serial-pci,id=qa-virtio',
            '-device','virtserialport,bus=qa-virtio.0,chardev=qa-focus,name=org.ming.qa.focus22'],
            stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        try:
            deadline=time.monotonic()+8
            while not (qmp.is_socket() and port.is_socket()):
                if proc.poll() is not None or time.monotonic()>deadline:raise RuntimeError('private device creation failed')
                time.sleep(.1)
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
                s.settimeout(3);s.connect(str(qmp));f=s.makefile('rwb')
                assert 'QMP' in json.loads(f.readline())
                def call(name):
                    f.write(json.dumps({'execute':name}).encode()+b'\n');f.flush()
                    while True:
                        row=json.loads(f.readline())
                        if 'event' not in row:
                            assert 'return' in row;return row['return']
                call('qmp_capabilities');assert call('query-kvm')['enabled'] is True
                assert any(x['label']=='qa-focus' for x in call('query-chardev'))
                # Device declaration only; no ISO/disk, no guest CPU allowed.
                assert call('query-status')['running'] is False
                call('quit')
            assert proc.wait(timeout=5)==0
            print('private stopped QEMU virtio-serial declaration verified')
        finally:
            if proc.poll() is None:proc.kill();proc.wait()
