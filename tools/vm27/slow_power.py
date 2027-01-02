"""Summarize systemd stop delays from a powered-off disposable QEMU disk."""
import json
import re
import subprocess
import tempfile
from pathlib import Path


def collect(vm, action):
    if vm.proc.poll() is None or vm.disk != vm.work/'disposable.qcow2' or not vm.disk.is_file():
        raise ValueError('expected the stopped test guest')
    report = {'action': action, 'log_found': False, 'units': []}
    with tempfile.TemporaryDirectory(dir=vm.work) as scratch:
        tmp = Path(scratch)
        raw = tmp/'guest.raw'
        subprocess.run(['qemu-img','convert','-O','raw',vm.disk,raw],check=True,timeout=80)
        table = json.loads(subprocess.check_output(['sfdisk','--json',raw]))['partitiontable']
        if table['unit'] != 'sectors':
            raise ValueError('unknown partition table')
        sector = table['sectorsize']
        for i, part in enumerate(table['partitions']):
            if part['size']*sector < 5*1024**3:
                continue
            fs = tmp/('fs-%d.raw'%i)
            opts = 'driver=raw,file.driver=file,file.filename=%s,offset=%d,size=%d'%(
                raw,part['start']*sector,part['size']*sector)
            subprocess.run(['qemu-img','convert','--image-opts','-O','raw',opts,fs],
                           check=True,timeout=80)
            root = tmp/('log-%d'%i)
            root.mkdir()
            subprocess.run(['debugfs','-R','rdump /var/log/journal '+str(root),fs],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25)
            for directory in (root/'journal').glob('*'):
                if not (directory/'system.journal').is_file():
                    continue
                rows = subprocess.check_output(['journalctl','--directory',directory,
                    '--boot=0','-o','json','--no-pager','_COMM=systemd'],
                    stderr=subprocess.DEVNULL,timeout=30)
                report['log_found'] = bool(rows)
                starts = {}
                for line in rows.splitlines():
                    row = json.loads(line)
                    unit = row.get('UNIT') or row.get('USER_UNIT') or ''
                    if not re.fullmatch(r'[A-Za-z0-9@_.:-]{1,80}\.(service|scope|mount|socket)',unit):
                        continue
                    msg = str(row.get('MESSAGE','')).lower()
                    stamp = int(row['__MONOTONIC_TIMESTAMP'])
                    if msg.startswith('stopping '):
                        starts[unit] = stamp
                    timeout = 'timed out' in msg or 'timeout' in msg
                    if not timeout and not msg.startswith(('stopped ',unit.lower()+': deactivated')):
                        continue
                    elapsed = (stamp - starts.pop(unit,stamp))/1000000
                    if timeout or elapsed >= 3:
                        report['units'].append(dict(unit=unit,seconds=round(elapsed,2),timeout=timeout))
                break
            if report['log_found']:
                break
    return report
