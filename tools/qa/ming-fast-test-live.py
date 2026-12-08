#!/usr/bin/env python3
"""Offline Live proof only. Does not certify installation, online services, or hardware."""
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import sys
import time


def is_live_install_picker(raw):
    # All three labels are emitted by the real stock chooser. OCR may miss
    # its window title or corrupt a word in the banner, but never accept a
    # bare install label, a GRUB menu, or installed-mode text alone.
    text = re.sub(r'\s+', '', raw).casefold()
    bad = ('gnugrub', 'uefiinteractiveshell', 'kernelpanic-notsyncing', '安装失败')
    return not any(marker in text for marker in bad) and all(marker in text for marker in (
        '当前为live模式', '请先选择安装方式', '使用整块磁盘', '保留双系统', '继续安装',
    ))


def is_desktop(raw):
    compressed = re.sub(r'\s+', '', raw).casefold()
    if any(token in compressed for token in ('gnugrub', 'uefiinteractiveshell', 'kernelpanic-notsyncing')):
        return False
    if is_live_install_picker(raw):
        return True
    if '欢迎使用mingos' in compressed and ('开始设置' in compressed or '开始使用' in compressed):
        return True
    if '连接到网络' in compressed and '跳过' in compressed:
        return True
    if 'welcometomingos' in compressed and ('getstarted' in compressed or 'next' in compressed):
        return True
    desktop = ('文件管理器', '回收站', '主目录', 'filemanager', 'trash')
    return ('安装mingos' in compressed or 'installmingos' in compressed) and any(
        entry in compressed for entry in desktop
    )


def scan_frame(ppm, psm, budget=35):
    env = {**os.environ, 'OMP_THREAD_LIMIT': '1', 'OMP_NUM_THREADS': '1'}
    try:
        result = subprocess.run(
            ['tesseract', str(ppm), 'stdout', '-l', 'chi_sim+eng', '--dpi', '96', '--psm', str(psm)],
            capture_output=True, timeout=budget, text=True, env=env,
        )
    except subprocess.TimeoutExpired:
        return None
    if result.returncode:
        raise RuntimeError(f'OCR failed: {result.stderr[:400]}')
    return ' '.join(result.stdout.split())


class QMP:
    def __init__(self, process):
        self.process = process
        self.poll = selectors.DefaultSelector()
        self.poll.register(process.stdout, selectors.EVENT_READ)
        self.buffer = bytearray()
        self.sequence = 0

    def close(self):
        self.poll.close()

    def read(self, deadline):
        while b'\n' not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.poll.select(remaining):
                raise TimeoutError('QMP did not respond in time')
            packet = os.read(self.process.stdout.fileno(), 65536)
            if not packet:
                raise RuntimeError(f'QEMU stopped unexpectedly ({self.process.poll()})')
            self.buffer.extend(packet)
        line, rest = self.buffer.split(b'\n', 1)
        self.buffer[:] = rest
        return json.loads(line)

    def query(self, command, **arguments):
        self.sequence += 1
        self.process.stdin.write((json.dumps({
            'execute': command, 'arguments': arguments, 'id': self.sequence,
        }) + '\n').encode())
        self.process.stdin.flush()
        deadline = time.monotonic() + 30
        while True:
            response = self.read(deadline)
            if response.get('id') == self.sequence:
                if 'error' in response:
                    raise RuntimeError(response['error'])
                return response['return']


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def tail(path, lines=12):
    if not path.exists():
        return ''
    return '\n'.join(path.read_text(errors='replace').splitlines()[-lines:])[-3500:]


def main():
    iso, out = (Path(arg).resolve(strict=False) for arg in sys.argv[1:])
    out.mkdir(mode=0o700, exist_ok=False)
    fw = Path(os.environ.get('MING_QA_OVMF_DIR', '/usr/share/OVMF'))
    variables = out/'vars.fd'
    shutil.copyfile(fw/'OVMF_VARS_4M.fd', variables)
    ppm = out/'last.ppm'
    serial = out/'serial.log'
    qemu_log = out/'qemu.log'
    use_kvm = os.environ.get('MING_QA_USE_KVM') == '1' and os.access('/dev/kvm', os.R_OK | os.W_OK)
    if os.environ.get('MING_QA_REQUIRE_KVM') == '1' and not use_kvm:
        raise RuntimeError('KVM became unavailable immediately before Live launch; refusing TCG')
    accel = 'kvm' if use_kvm else 'tcg'
    with qemu_log.open('w') as log:
        process = subprocess.Popen([
            'qemu-system-x86_64', '-machine', f'q35,accel={accel}',
            '-cpu', 'host' if use_kvm else 'max',
            '-m', '4096', '-smp', '4', '-nic', 'none', '-display', 'none',
            '-vga', 'virtio', '-no-reboot', '-qmp', 'stdio',
            '-serial', f'file:{serial}',
            '-drive', f'if=pflash,unit=0,format=raw,readonly=on,file={fw/"OVMF_CODE_4M.fd"}',
            '-drive', f'if=pflash,unit=1,format=raw,file={variables}',
            '-cdrom', str(iso), '-boot', 'order=d',
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        qmp = QMP(process)
        evidence = []
        try:
            if 'QMP' not in qmp.read(time.monotonic() + 30):
                raise RuntimeError('QMP handshake mismatch')
            qmp.query('qmp_capabilities')
            information = qmp.query('query-kvm')
            if (information.get('enabled') is True) != use_kvm:
                raise RuntimeError('Live VM QMP acceleration does not match requested mode')
            memory = qmp.query('query-memory-size-summary')
            if memory['base-memory'] != 4 * 1024**3 or memory.get('plugged-memory'):
                raise RuntimeError(f'Incorrect guest RAM: {memory}')
            print(f'QMP confirms 4096 MiB, UEFI, no NIC, ISO only; accelerator={accel}.', flush=True)
            deadline = time.monotonic() + 720
            frame_counts = {}
            seen = 0
            while time.monotonic() < deadline:
                time.sleep(7)
                qmp.query('screendump', filename=str(ppm))
                sha = hashlib.sha256(ppm.read_bytes()).hexdigest()
                attempts = frame_counts.get(sha,0)
                if attempts >= 2:
                    continue
                frame_counts[sha] = attempts + 1
                seen += 1
                mode = 11 if not attempts else 6
                compact = scan_frame(ppm, mode)
                if compact is None:
                    print(f'Frame {seen}: OCR timed out; continuing guest polling.', flush=True)
                    continue
                if compact and compact not in evidence:
                    evidence.append(compact)
                with serial.open('rb') as boot_serial:
                    optical_boot = b'UEFI QEMU DVD-ROM' in boot_serial.read(65536)
                if is_desktop(compact) and optical_boot:
                    proof = {
                        'source': 'offline QMP screen + OCR and UEFI serial',
                        'guest_mib': 4096, 'network': 'none', 'target_disk': 'none',
                        'frame_sha256': sha, 'accelerator': accel,
                        'screen': 'stock_live_install_picker' if is_live_install_picker(compact) else 'live_desktop_or_oobe',
                        'recognized_text': compact[:350],
                        'optical_uefi_boot': True,
                    }
                    print('MING_QA_LIVE_PROOF '+json.dumps(proof,ensure_ascii=False),flush=True)
                    summary = os.environ.get('GITHUB_STEP_SUMMARY')
                    if summary:
                        with open(summary,'a') as f:
                            print('\n### 4 GiB offline UEFI Live boot passed\n'
                                  'Desktop UI was detected without a virtual NIC or writable target disk. '
                                  'This does not assert installation or the app workload.', file=f)
                    return
            print('Last readable synthetic guest UI:', repr(evidence[-5:])[:1800], file=sys.stderr)
            raise RuntimeError('No verified offline Live desktop before the deadline')
        except BaseException:
            print('Final UEFI serial evidence:\n'+tail(serial), file=sys.stderr)
            print('Final QEMU diagnostics:\n'+tail(qemu_log), file=sys.stderr)
            raise
        finally:
            qmp.close()
            stop(process)


if __name__ == '__main__':
    main()
