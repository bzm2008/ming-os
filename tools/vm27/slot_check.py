"""Read back an offline, disposable install and exercise transaction logic in memory only."""
import hashlib
import json
import re
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


def rehearsal(controller, layout, build, uuid):
    status = controller['layout_status'](layout, uuid, layout['home']['uuid'], layout['boot']['uuid'])
    if status['active_slot'] != 'A' or status['inactive_slot'] != 'B':
        raise RuntimeError('fresh installation must start on A')
    pending = controller['begin_transaction'](layout, 'A', 'B', build['version'],
                                               build['iso_sha256'], build['build_id'])
    observe = controller['observe_boot']
    healthy = observe(pending, 'B', True, build['build_id'])
    unhealthy = observe(pending, 'B', False, build['build_id'])
    returned = observe(unhealthy, 'A', True)
    if (healthy['status'], unhealthy['status'], returned['status'], returned['boot_target']) != (
            'confirmed', 'rollback_required', 'rolled_back', 'A'):
        raise RuntimeError('inconsistent activation decision')
    try:
        observe(pending, 'B', True, 'wrong-build')
    except controller['ContractError']:
        pass
    else:
        raise RuntimeError('unexpected identity was accepted')
    return dict(simulated=True, healthy=healthy['status'], failed=unhealthy['status'],
                fallback=returned['status'], mismatched_build_rejected=True)


def offline_read(fs, path, retried, out):
    """Bound host-side reads independently of guest boot/interaction deadlines."""
    cmd = ["debugfs", "-R", "cat " + path, fs]
    try:
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=20)
    except subprocess.TimeoutExpired:
        # A runner can stall on sparse file I/O just after qemu-img convert.
        # Discard all partial output. One identical, read-only retry per
        # powered-off disk audit. Never retry an exit code or content error.
        if retried:
            raise
        retried.append(True)
        event = out / "slot-read-timeout.json"
        with event.open("x") as stream:
            json.dump({"phase":"host-offline-read","first_timeout_s":20,
                       "read_only_retry":True,"retry_timeout_s":40}, stream)
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=40)


def check(vm):
    if (vm.proc.poll() != 0 or vm.disk != vm.work/'disposable.qcow2'
            or not vm.disk.is_file() or vm.disk.is_symlink()):
        raise RuntimeError('expected a powered-off disposable VM')
    build = json.loads((vm.out/'build.json').read_text())
    owner = 'ming' if getattr(vm,'fresh_owner',False) else 'mingtester'
    assets = Path(__file__).resolve().parents[2]/'assets'
    sys.path.insert(0, str(assets))
    engine = assets/'ming-ota-ab.py'
    controller = runpy.run_path(str(engine))
    with tempfile.TemporaryDirectory(dir=vm.work) as temp:
        raw = Path(temp)/'guest.raw'
        subprocess.run(['qemu-img','convert','-O','raw',vm.disk,raw],check=True,timeout=120)
        layout = None
        uuid = None
        volumes = set()
        readers = {}
        retried = []
        table = json.loads(subprocess.check_output(['sfdisk','--json',raw]))['partitiontable']
        if table['unit'] != 'sectors':
            raise RuntimeError('unexpected guest disk units')
        sector = table['sectorsize']
        for i, part in enumerate(table['partitions']):
            fs = Path(temp)/('partition-%d.raw'%i)
            opts = 'driver=raw,file.driver=file,file.filename=%s,offset=%d,size=%d'%(
                raw,part['start']*sector,part['size']*sector)
            subprocess.run(['qemu-img','convert','--image-opts','-O','raw',opts,fs],
                           check=True,timeout=120)
            info = subprocess.run(['blkid','-p','-o','value','-s','UUID',fs],
                                  stdout=subprocess.PIPE,check=False)
            if not info.stdout.strip():
                continue
            value = info.stdout.strip().decode().lower()
            volumes.add(value)
            def read(path, fs=fs):
                return offline_read(fs, path, retried, vm.out)
            readers[value]=read
            if part['size']*sector < 5*1024**3:
                continue
            data = read('/etc/ming-update/slots.json')
            if not data:
                continue
            if layout is not None or read('/usr/local/sbin/ming-ota-ab') != engine.read_bytes():
                raise RuntimeError('installed slot controller mismatch')
            receipt = json.loads(read('/etc/ming-os-build.json'))
            if (any(receipt.get(k)!=build[k] for k in ('build_id','source_commit','version','profile','architecture'))
                    or receipt.get('release_eligible') is not build['release_eligible']):
                raise RuntimeError('installed system identity mismatch')
            layout = controller['validate_layout'](json.loads(data))
            uuid = value
        if not layout or not {v['uuid'] for v in [*layout['slots'].values(), layout['home'], layout['boot']]} <= volumes:
            raise RuntimeError('missing managed filesystems')
        if getattr(vm,'extended',False):
            # Only count fixed event names in this synthetic account. Never
            # include raw desktop output, arbitrary names or arguments.
            read_home=readers[layout['home']['uuid']]
            xlog=read_home('/'+owner+'/.xsession-errors')
            # A first-login app failure can precede the reboot. Preserve
            # bounded shortcut diagnostics before the independent OOBE check,
            # which correctly rejects that incomplete test.
            sl=read_home('/'+owner+'/.local/state/ming/session.log')
            counts={tag:xlog.count(tag.encode()) for tag in (
                'keybind <Super>space', 'launcher.search', 'shell-keys: launcher-search',
                'keybind <Alt>F4', 'window.close', 'keybind <Super>a', 'window.toggle_above',
                'keybind <Super>d', 'shell.show_desktop', 'focus fallback', 'event=close-unsupported',
                'Traceback (most recent call last)', 'Unable to acquire', 'cannot open display',
                'Too many open files', 'Connection refused', 'cannot open', 'ming-search',
                'Resource temporarily unavailable','XIO:','GDBus.Error','X Error',
                'Gtk-WARNING','Error','Failed to register','No space left on device')}
            # Report only whitelisted Ming program names / Python error classes.
            # Arbitrary command arguments and exception contents stay private.
            failures=[]
            for block in xlog.decode('utf-8','replace').split('Traceback (most recent call last):')[1:]:
                lines=block.splitlines()[:24]
                files=[]
                names=[]
                for line in lines:
                    match=re.match(r'  File "(/usr/(?:local/)?(?:bin|lib)/[a-zA-Z0-9_/.-]+)"',line)
                    error=re.match(r'^([A-Za-z0-9_]{1,48}Error):',line)
                    if match:
                        files.append(Path(match[1]).name)
                    if error:
                        names.append(error[1])
                failures.append({'programs':files[:5],'class':names[:1]})
            counts['errors']=failures[:5]
            counts['has_session_log']=bool(sl)
            counts['has_xlog']=bool(xlog)
            counts['child_exits']=sl.count(b'event=exit')
            print('Shortcut counts',counts,flush=True)
            (vm.out/'shortcut-counts.json').write_text(json.dumps(counts,indent=2))
            if build['version'] in ('27.0.0-beta.3', '27.0.0-rc.1', '27.0.0-rc.2', '27.0.0-rc.3', '27.0.0', '27.0.1', '27.0.2', '27.0.3'):
                enrollment=json.loads(read_home('/.ming-first-run/installation.json'))
                answer=read_home('/.ming-first-run/answer')
                completed=json.loads(read_home('/'+owner+'/.config/ming/settings.json'))['oobe']
                if not (enrollment['build_id']==build['build_id'] and enrollment['uid']>=1000
                        and re.fullmatch(r'[a-f0-9]{32}',enrollment['id'])
                        and answer==('S '+enrollment['id']+'\n').encode()
                        and completed['completed'] is True and b'oobe: launched' not in xlog):
                    raise RuntimeError('onboarding state was not retained across reboot')
                (vm.out/'first-run.json').write_text(json.dumps({
                    'owner_enrolled': True, 'skip_persisted': True,
                    'repeated_launch': False, 'legacy_complete': True}))
        if getattr(vm,'lightweight_check',False):
            read_home=readers[layout['home']['uuid']]
            data=json.loads(read_home('/'+owner+'/.config/ming/settings.json'))
            # Only a boolean from this disposable fixture leaves the guest.
            enabled=data.get('appearance',{}).get('lightweight') is True
            (vm.out/'light-settings.json').write_text(json.dumps({'enabled':enabled}))
        if getattr(vm,'metrics',False):
            from metrics import collect
            collect(vm, readers[layout['home']['uuid']])
        report = dict(build_id=build['build_id'], distinct_filesystems=4,
                      controller_sha256=hashlib.sha256(engine.read_bytes()).hexdigest(),
                      decisions=rehearsal(controller, layout, build, uuid))
        (vm.out/'slot-rehearsal.json').write_text(json.dumps(report,indent=2))
        print('Verified offline A/B layout and simulated activation and rollback decisions',flush=True)
