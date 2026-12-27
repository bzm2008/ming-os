"""Exercise an installed Ming session on a private Debian CI X display."""
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time


def ping(path):
    data = b'{"type":"ping"}'
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(1)
        channel.connect(str(path))
        channel.sendall(struct.pack('<I', len(data)) + data)
        with channel.makefile('rb') as response:
            size, = struct.unpack('<I', response.read(4))
            if not 0 < size <= 65536:
                raise ValueError('invalid frame')
            return json.loads(response.read(size))['result'] == 'ok'


def main():
    if os.getuid() == 0 or os.environ.get('MING_DISPOSABLE_X11') != '1':
        sys.exit('requires an isolated non-root Xvfb session')
    target = Path(sys.argv[1]).resolve()
    runtime = Path(os.environ['XDG_RUNTIME_DIR']) / 'ming'
    config = Path.home() / '.config/ming'
    config.mkdir(parents=True, exist_ok=True)
    if (config / 'settings.json').exists():
        raise RuntimeError('requires an unused profile')
    proc = subprocess.Popen(['ming-session'])
    try:
        until = time.monotonic() + 50
        while time.monotonic() < until:
            if proc.poll() is not None:
                raise RuntimeError(f'session exited {proc.returncode}')
            try:
                # Session control is restricted to its managed child processes.
                # Check its listener and process; ping the two public readiness endpoints.
                if (runtime / 'session.sock').is_socket() and all(
                        ping(runtime / (name + '.sock')) for name in ('shell', 'notifications')):
                    break
            except (OSError, struct.error):
                pass
            time.sleep(.5)
        else:
            raise RuntimeError('session or shell IPC not ready')
        time.sleep(3)
        # A disposable, empty profile is NOT an installed owner. First check
        # that the session itself did not infer "new install" from missing JSON.
        if subprocess.run(["pgrep", "-u", str(os.getuid()), "-f",
                           r"(^|/| )ming-oobe( |$)"], check=False,
                          stdout=subprocess.DEVNULL).returncode != 1:
            raise RuntimeError("welcome opened without installer enrollment")
        # Exercise the standalone UI as well. Genuine auto-launch is tested
        # after actual disk installation in the four virtual machines.
        welcome = subprocess.Popen(["/usr/bin/ming-oobe"])
        time.sleep(3)
        if welcome.poll() is not None:
            raise RuntimeError("manual welcome did not start")
        # First-run must actually be readable over the running compositor.
        subprocess.run(['import', '-window', 'root', str(target / 'first-screen.png')], check=True)
        (target / 'first-tree.txt').write_bytes(subprocess.check_output(['xwininfo', '-root', '-tree']))
        raw = subprocess.check_output(['convert', str(target / 'first-screen.png'),
                                       '-crop', '400x490+770+190', '+repage','-depth','8','rgb:-'])
        bright = sum(min(r,g,b) > 236 for r,g,b in zip(*[iter(raw)] * 3))
        if bright < 115000:
            raise RuntimeError(f'first run card is not visible: {bright} light pixels')
        subprocess.run(['xdotool','key','Escape'],check=True)
        if welcome.wait(timeout=8) != 0:
            raise RuntimeError("welcome did not acknowledge skip")
        if not json.loads((config/'settings.json').read_text())['oobe']['completed']:
            raise RuntimeError('welcome failed to persist completion')
        prop = subprocess.check_output(['xprop', '-root', '_NET_SUPPORTING_WM_CHECK'], universal_newlines=True)
        if 'window id # 0x' not in prop or prop.strip().endswith(' 0x0'):
            raise RuntimeError(prop)
        tree = subprocess.check_output(['xwininfo', '-root', '-tree'], universal_newlines=True)
        (target / 'windows.txt').write_text(tree)
        # An X window tree can be perfect while a broken compositor displays
        # a solid root. Reject both empty captures and flat taskbar regions.
        def pixels(region):
            return subprocess.check_output([
                'convert', str(target / 'desktop.png'), '-crop', region, '+repage',
                '-depth', '8', 'rgb:-'])
        # Exiting the fullscreen process is earlier than the composited
        # taskbar's first new frame. Retain the original visual thresholds
        # and bound the wait by elapsed time, not a fixed post-exit delay.
        start = time.monotonic()
        visible = 0
        samples = []
        while time.monotonic() - start < 6:
            subprocess.run(['import', '-window', 'root', str(target / 'desktop.png')],
                           check=True, timeout=5)
            background = pixels('600x420+280+135')
            present = len(set(background)) >= 48
            counts = []
            for left, width in ((22, 179), (620, 200), (1131, 287)):
                rgb = pixels(f'{width}x60+{left}+817')
                bright = sum(min(r, g, b) > 160 for r, g, b in zip(*[iter(rgb)] * 3))
                counts.append(bright)
                present = present and bright >= width * 10
            samples.append({"ms": round(1000*(time.monotonic()-start)), "bright": counts})
            visible = visible + 1 if present else 0
            if visible == 2:
                break
            time.sleep(.10)
        (target/'dock-after-welcome.json').write_text(json.dumps(samples))
        if visible != 2:
            raise RuntimeError('Desktop and all three taskbar sections did not settle')
        for title in ('Ming 桌面', 'Ming 开始', 'Ming dock', 'Ming 状态'):
            if title not in tree:
                raise RuntimeError(f'expected Ming 27 surface missing: {title}: {tree}')
        subprocess.run([sys.executable, str(Path(__file__).with_name("desktop27-pointer.py"))],
                       check=True, timeout=12)
        if proc.poll() is not None or not ping(runtime / 'shell.sock'):
            raise RuntimeError('shell stopped during screenshot')
        print('Ming desktop: active session, shell, notifications, X11 WM', prop)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=30)


if __name__ == '__main__':
    main()
