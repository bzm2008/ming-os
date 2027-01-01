"""Disposable storage host in the marked guest. No hardware or external network."""
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import time


DMI = Path('/sys/class/dmi/id')
DATA = Path('/usr/lib/ming-os/qa-fixture.json')


def require(condition):
    if not condition:
        raise ValueError('unexpected guest environment')


def mark(value):
    with open('/dev/ttyS0', 'w') as fp:
        fp.write('MING_DRIVE_STAGE=' + value + '\n')


def emit(record):
    with open('/dev/ttyS0', 'w') as fp:
        fp.write('MING_STORAGE:' + json.dumps(record, separators=(',', ':')) + '\n')


def verify_scratch(disk, phase, external, expected_size):
    # Linux virtio enumeration is asynchronous. Derive identity from the
    # fixed filesystem UUID (caller), bus, serial, extent and root ancestry.
    virtio = phase == 'joined' and not external
    require(re.fullmatch('vd[a-z]+' if virtio else 'sd[a-z]+', disk.name))
    node = Path('/sys/class/block', disk.name).resolve(strict=True)
    require(any(c.startswith('usb') for c in node.parts) == external)
    require(not (node/'partition').exists() and (node/'ro').read_text().strip() == '0')
    require(4*1024**3 <= expected_size <= 24*1024**3 and
            int((node/'size').read_text()) * 512 == expected_size)
    for point in ('/', '/boot', '/home'):
        dev = os.stat(point).st_dev
        system = Path('/sys/dev/block', f'{os.major(dev)}:{os.minor(dev)}').resolve(strict=True)
        require(node != system and node not in system.parents)
    if virtio:
        require((node/'serial').read_text().strip() == 'MingData')
    elif not external:
        require(any(re.fullmatch('ata[0-9]+', c) for c in node.parts))


def mount_extra(uid, target, user, phase, external, expected_size):
    require(re.fullmatch('[a-f0-9-]{36}', uid) and target in ('extra', 'rejoined', 'portable', 'cut'))
    link = Path('/dev/disk/by-uuid') / uid
    deadline = time.monotonic() + 35
    while not link.exists() and time.monotonic() < deadline:
        time.sleep(.2)
    disk = link.resolve(strict=True)
    require(stat.S_ISBLK(disk.stat().st_mode))
    # Only standalone filesystems on designated non-boot drives can be used.
    verify_scratch(disk, phase, external, expected_size)
    directory = Path('/mnt') / target
    require(not directory.exists())
    directory.mkdir()
    # Only this UUID/size/ancestry-checked private data image on two boots can run the
    # benign AppImage fixtures. The external disk and first mount always stay noexec.
    probe = Path('/usr/lib/ming-os/storage-app-probe.py')
    allow = (not external and phase in ('cut','returned') and probe.is_file()
             and probe.resolve(strict=True) == probe and probe.stat().st_uid == 0
             and not probe.stat().st_mode & 0o022)
    options = 'nodev,nosuid,exec' if allow else 'nodev,nosuid,noexec'
    subprocess.run(['mount', '-t', 'ext4', '-o', options, str(disk),
                    str(directory)], timeout=20, check=True)
    require(directory.stat().st_dev == disk.stat().st_rdev)
    if phase == 'joined':
        require(set(os.listdir(directory)) <= {'lost+found'})
        library = directory/'Library'
        library.mkdir(mode=0o700)
        os.chown(library, user.pw_uid, user.pw_gid)


def exercise():
    require(os.geteuid() == 0 and (DMI/'sys_vendor').read_text().strip() == 'QEMU')
    require((DMI/'product_name').read_text().strip() == 'MingQAStorage')
    mark('started')
    phase = (DMI/'product_serial').read_text().strip()
    require(phase in ('joined', 'cut', 'absent', 'returned') and set(os.listdir('/sys/class/net')) == {'lo'})
    receipt = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    fixed = json.loads(DATA.read_bytes())
    require(receipt['profile'] == 'release-candidate' and receipt['release_eligible'] is True
            and receipt['version'] == fixed['version'] and receipt['version'] in ('27.0.0', '27.0.1', '27.0.2')
            and receipt['source_commit'] == fixed['commit'] and receipt['architecture'] == 'amd64'
            and re.fullmatch('[0-9a-f]{40}',receipt['source_commit'])
            and re.fullmatch(receipt['version'].replace('.', '')+'-release-'+receipt['source_commit'][:12]+r'-[0-9]{8}T[0-9]{6}Z',receipt['build_id'])
            and receipt['build_id'] == fixed['build'] and not Path('/run/live/medium').exists()
            and Path('/etc/ming-ota-slot').read_text().strip() == 'A')
    user = pwd.getpwnam('mingtester')
    require(user.pw_uid >= 1000 and user.pw_dir == '/home/mingtester'
            and (user.pw_name == 'ming') == (receipt['version'] in ('27.0.1', '27.0.2')))
    if receipt["version"] == "27.0.2":
        require(fixed.get("files") is True and phase == "returned" and user.pw_uid == 1000
                and DATA.resolve(strict=True) == DATA and DATA.stat().st_uid == 0 and not DATA.stat().st_mode & 0o022
                and not os.path.lexists("/usr/lib/ming-os/storage-app-probe.py"))
    step = 'prepare'
    try:
        mark('verified')
        present = phase != 'absent'
        if present:
            step = 'data'
            mount_extra(fixed['data'], {'joined':'extra', 'cut':'cut', 'returned':'rejoined'}[phase],
                        user, phase, False, fixed['extent'])
        if fixed.get("files") is True:
            require(phase == "returned" and receipt["version"] in ("27.0.1", "27.0.2") and user.pw_name == "ming")
            import runpy
            step = 'files'
            helper = Path("/usr/lib/ming-os/storage-gui.py")
            require(helper.resolve(strict=True) == helper and helper.stat().st_uid == 0
                    and not helper.stat().st_mode & 0o022)
            runpy.run_path(str(helper), run_name="ming_drive_gui")["setup"](user, mark)
            return
        if phase == 'joined':
            step = 'usb'
            mount_extra(fixed['usb'], 'portable', user, phase, True, fixed['extent'])
        step = 'check'
        for key, attached in (('data', present), ('usb', phase == 'joined')):
            require((Path('/dev/disk/by-uuid')/fixed[key]).exists() == attached)
        step = 'program'
        mark('mounted')
        command = ['runuser', '-u', 'mingtester', '--', '/usr/bin/env', '-i',
                                  'HOME=/home/mingtester', 'USER=mingtester', 'PATH=/usr/bin:/bin',
                                  'LC_ALL=C.UTF-8', '/usr/bin/python3', '-IB',
                                  '/usr/lib/ming-os/storage-user.py', phase]
        if phase == 'cut':
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as writer:
                line = writer.stdout.readline(3072)
                if line.lstrip().startswith(b'{'):
                    failed = json.loads(line)
                    require(failed.get('passed') is False and type(failed.get('failed_line')) is int)
                    emit(dict(phase=phase,passed=False,failed_line=failed['failed_line'],
                              probe_line=int(failed.get('probe_line',0))))
                    return
                require(line.strip() == b'MIDWRITE')
                mark('midwrite')
                writer.wait(timeout=50)
                raise RuntimeError('host did not interrupt')
        process = subprocess.run(command, timeout=105, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        mark('completed')
        require(0 < len(process.stdout) < 3072)
        result = json.loads(process.stdout)
        require(result['phase'] == phase and (process.returncode == 0) == (result['passed'] is True))
        # Only fixed-name measurements and generated content checksums.
        require(all(re.fullmatch('[a-z_0-9]+', key) and (type(value) in (bool,int) or
            (key == 'phase' and value == phase) or (key.endswith('_sha256') and
            re.fullmatch('[a-f0-9]{64}', value))) for key,value in result.items()))
        if phase == 'joined' and result['passed']:
            Path('/run/ming-storage-joined').touch(exist_ok=False)
        os.sync()
        emit(result)
    except Exception as exc:
        import traceback
        if fixed.get("files") is True:
            locations = [fr.lineno for fr in traceback.extract_tb(exc.__traceback__)
                         if Path(fr.filename).name in ("storage-guest.py","storage-gui.py")]
            with open("/dev/ttyS0","w") as port:
                port.write("MING_DRIVE_ERROR=" + ",".join(map(str,locations[-6:]))+"\n")
        emit({'phase':phase, 'passed':False, 'step':step, 'type':type(exc).__name__,
              'lines':[f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]})
        raise SystemExit(1) from None


if __name__ == '__main__':
    exercise()
