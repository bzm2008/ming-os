#!/usr/bin/env python3
"""Boot only. Does not certify Calamares, installed OS, online services, or hardware."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


def main():
    iso, out = (Path(arg).resolve() for arg in sys.argv[1:])
    out.mkdir(mode=0o700, exist_ok=False)
    fw = Path('/usr/share/OVMF')
    variables = out / 'vars.fd'
    shutil.copyfile(fw / 'OVMF_VARS_4M.fd', variables)
    ppm = out / 'last.ppm'
    look = re.compile(r'(欢迎使用.{0,8}Ming\s*OS|开始设置|连接到网络|\bWelcome to Ming OS\b|\bGet started\b)', re.I)
    with (out / 'qemu.log').open('w') as log:
        p = subprocess.Popen([
            'qemu-system-x86_64', '-machine', 'q35,accel=tcg', '-cpu', 'max',
            '-m', '4096', '-smp', '4', '-nic', 'none', '-display', 'none',
            '-vga', 'virtio', '-no-reboot', '-qmp', 'stdio',
            '-serial', f'file:{out / "serial.log"}',
            '-drive', f'if=pflash,unit=0,format=raw,readonly=on,file={fw / "OVMF_CODE_4M.fd"}',
            '-drive', f'if=pflash,unit=1,format=raw,file={variables}',
            '-cdrom', str(iso), '-boot', 'order=d',
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, bufsize=1)
        try:
            def read():
                value = p.stdout.readline()
                if not value:
                    raise RuntimeError('QEMU stopped before Live acceptance')
                return json.loads(value)
            def qmp(command, **arguments):
                p.stdin.write(json.dumps({'execute':command, 'arguments':arguments}) + '\n')
                p.stdin.flush()
                while True:
                    m = read()
                    if 'return' in m:
                        return m['return']
                    if 'error' in m:
                        raise RuntimeError(m['error'])
            read()
            qmp('qmp_capabilities')
            memory = qmp('query-memory-size-summary')
            if memory['base-memory'] != 4 * 1024**3 or memory.get('plugged-memory'):
                raise RuntimeError(f'Incorrect guest RAM: {memory}')
            evidence = []
            for _ in range(72):
                time.sleep(8)
                qmp('screendump', filename=str(ppm))
                scan = subprocess.run(['tesseract', str(ppm), 'stdout', '-l', 'chi_sim+eng'],
                                      capture_output=True, timeout=15, text=True)
                compact = ' '.join(scan.stdout.split())
                if compact and compact not in evidence:
                    evidence.append(compact)
                if look.search(compact) and not re.search(r'GNU GRUB|UEFI Interactive Shell', compact, re.I):
                    print('Offline UEFI Live desktop confirmed at 4096 MiB.')
                    print(compact[:350])
                    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as f:
                        print('\n### 4 GiB offline UEFI Live boot passed\n'
                              'Desktop UI was detected without any virtual NIC or writable target disk. '
                              'An installed-system boot and app workload are not asserted by this job.', file=f)
                    return
            print('Last readable synthetic guest UI:', repr(evidence[-5:])[:1600], file=sys.stderr)
            raise RuntimeError('The offline Live desktop did not pass the visibility gate')
        finally:
            p.terminate()
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


if __name__ == '__main__':
    main()
